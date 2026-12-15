#!/usr/bin/env python3
"""Stripe billing for the My Work Pal web service (WP32).

Audit item 13, the last item on the wiring list: the plan an owner
picked in the wizard (WP29) becomes a real subscription. The rules
come from docs/decisions-2026-11-29.md and they are not negotiable:

* "No card to start" stays the launch copy. Signing up and choosing
  a plan in the wizard never touches Stripe.
* A paid plan (WorkPal $79/mo, WorkPal Team $149/mo) starts with a
  14-day trial, and the card goes on file when the trial starts —
  not at signup. Starting the trial is a Settings action: it creates
  a Stripe Checkout Session in subscription mode with
  ``trial_period_days=14`` and payment collection on, so Stripe
  takes the card up front and charges it when the trial ends.
* The business record's ``plan`` field is the app's source of truth,
  and it changes only from a verified Stripe webhook event (or the
  subscription a ``checkout.session.completed`` event points at,
  fetched back from Stripe) — never from the browser returning from
  Checkout. A success URL is a browser claim; a signed webhook is
  Stripe's word.
* The WP22 safety gate stands: this code only ever runs on test-mode
  keys supplied by the environment, and with no key set the billing
  surface answers 503 ``billing_not_configured`` — never a fake
  checkout, never a dead button presented as live.

The record gains a ``billing`` section next to the top-level
``plan``::

    "billing": {
        "stripe_customer_id": "cus_..." | None,
        "stripe_subscription_id": "sub_..." | None,
        "billing_status": "none" | "trialing" | "active"
                          | "past_due" | "canceled",
        "trial_end": ISO-8601 | None,
        "current_period_end": ISO-8601 | None,
    }

Records written before WP32 have no section; every read merges the
defaults above, so they behave as free/none until a webhook says
otherwise.

All Stripe traffic goes through one injectable seam
(:func:`stripe_http`), the same pattern as the OAuth provider calls
in web_auth.py, and the webhook signature check is implemented here
(HMAC-SHA256 over ``<timestamp>.<raw body>``, five-minute tolerance)
because the service is standard-library only — no Stripe SDK.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Any, Callable

STRIPE_API_BASE = "https://api.stripe.com"
TRIAL_PERIOD_DAYS = 14
# WP82a-3: the free trial is once per account until the owner decides
# otherwise (one constant). A second business of an account whose trial
# was used subscribes with no trial; it is never refused a plan.
TRIAL_ONCE_PER_ACCOUNT = True
# WP82a-3b: a Checkout that offers a trial marks its business for this
# long (a Checkout Session's own life), so two checkouts started at once
# for two businesses of one account can't both include a trial.
TRIAL_OFFER_HOLD_SECONDS = 24 * 3600
_TRIAL_LOCKS: dict[str, threading.Lock] = {}
_TRIAL_LOCKS_GUARD = threading.Lock()


def _trial_lock(owner_id: str) -> threading.Lock:
    with _TRIAL_LOCKS_GUARD:
        return _TRIAL_LOCKS.setdefault(owner_id, threading.Lock())
WEBHOOK_TOLERANCE_SECONDS = 300

PAID_PLANS = ("workpal", "team")
# A subscription in one of these states already exists: starting
# another checkout would double-subscribe the owner.
LIVE_BILLING_STATUSES = ("trialing", "active", "past_due")

# Stripe subscription status -> the record's billing_status.
_STATUS_MAP = {
    "trialing": "trialing",
    "active": "active",
    "past_due": "past_due",
    "unpaid": "past_due",
    "paused": "past_due",
    "canceled": "canceled",
    "incomplete": "none",
    "incomplete_expired": "none",
}



def _keep_memory(business: dict, billing: dict) -> dict:
    """WP82c-2: a rebuilt billing record keeps the trial-used mark and the
    ended-subscription memory (billing_of drops keys it does not know)."""
    raw = business.get("billing") if isinstance(business.get("billing"), dict) else {}
    for key in ("trial_used", "ended_subscription_ids"):
        if key in raw:
            billing[key] = raw[key]
    return billing

class BillingError(Exception):
    """A billing request failed validation; nothing was stored."""


class StripeUnreachable(Exception):
    """Stripe did not answer (or answered nonsense)."""


def default_billing() -> dict:
    """The billing section of a business that has never paid."""
    return {
        "stripe_customer_id": None,
        "stripe_subscription_id": None,
        "billing_status": "none",
        "trial_end": None,
        "current_period_end": None,
        # WP82c-5: a plan set to cancel (Stripe's cancel_at_period_end, or a
        # cancel_at date), and when the last subscription event was made, so
        # an older event never undoes a newer one.
        "cancel_at_period_end": False,
        "cancel_at": None,
        "sub_event_at": None,
    }


def plan_set_to_cancel(billing: dict) -> bool:
    return bool(billing.get("cancel_at_period_end")) or bool(billing.get("cancel_at"))


def plan_ends(billing: dict) -> str:
    """WP82c-5: when a plan set to cancel ends: the cancel date, else the
    trial end (on a trial), else the period end. '' when not known."""
    if not plan_set_to_cancel(billing):
        return ""
    if billing.get("cancel_at"):
        return str(billing["cancel_at"])
    if billing.get("billing_status") == "trialing" and billing.get("trial_end"):
        return str(billing["trial_end"])
    return str(billing.get("current_period_end") or "")


def billing_of(business: dict) -> dict:
    """A record's billing section, defaults merged in."""
    section = default_billing()
    stored = business.get("billing")
    if isinstance(stored, dict):
        section.update({k: stored.get(k) for k in section})
    return section


# ---------------------------------------------------------------------------
# The Stripe HTTP seam (the tests fake this)


def stripe_http(
    method: str, path: str, secret_key: str, form: dict | None
) -> tuple[int, dict]:
    """One call to the Stripe API. Returns (status, payload).

    Stripe's API is form-encoded; ``form`` is a flat dict whose keys
    already carry Stripe's bracket notation (``line_items[0][price]``).
    A non-2xx status is still a *response* — Stripe's error payloads
    are part of the contract and are returned, not raised. Only a
    transport failure (or a body that is not a JSON object) raises
    StripeUnreachable: the caller must never mistake silence for data.
    """
    url = f"{STRIPE_API_BASE}{path}"
    data = None
    if form:
        encoded = urllib.parse.urlencode(form)
        if method == "GET":
            url = f"{url}?{encoded}"
        else:
            data = encoded.encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {secret_key}",
            "Content-Type": "application/x-www-form-urlencoded",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            status, raw = resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        status, raw = exc.code, exc.read()
    except Exception as exc:  # URLError, timeout, connection refused
        raise StripeUnreachable(
            f"Stripe {method} {path} did not answer: {exc.__class__.__name__}"
        ) from exc
    try:
        payload = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise StripeUnreachable(
            f"Stripe {method} {path} answered with a non-JSON body"
        ) from exc
    if not isinstance(payload, dict):
        raise StripeUnreachable(
            f"Stripe {method} {path} answered with a non-object body"
        )
    return status, payload


# ---------------------------------------------------------------------------
# Webhook signatures (Stripe's scheme, implemented — no SDK)


def verify_stripe_signature(
    raw_body: bytes,
    header: str | None,
    secret: str,
    *,
    now: float | None = None,
    tolerance: int = WEBHOOK_TOLERANCE_SECONDS,
) -> bool:
    """True when ``header`` is a live Stripe signature for the body.

    The header is ``t=<unix>,v1=<hex>[,v1=<hex>...]``; the signed
    payload is ``<t>.<raw body>`` under HMAC-SHA256 with the webhook
    secret. Any one matching ``v1`` is enough (Stripe sends several
    during secret rotation). A timestamp outside the tolerance is a
    replay and fails, exactly as Stripe's own libraries treat it.
    """
    if not header or not secret:
        return False
    timestamp: str | None = None
    signatures: list[str] = []
    for part in header.split(","):
        key, _, value = part.strip().partition("=")
        if key == "t":
            timestamp = value
        elif key == "v1":
            signatures.append(value)
    if timestamp is None or not signatures:
        return False
    try:
        sent_at = int(timestamp)
    except ValueError:
        return False
    current = int(time.time() if now is None else now)
    if abs(current - sent_at) > tolerance:
        return False
    signed = f"{timestamp}.".encode("utf-8") + raw_body
    expected = hmac.new(
        secret.encode("utf-8"), signed, hashlib.sha256
    ).hexdigest()
    return any(hmac.compare_digest(expected, sig) for sig in signatures)


def _iso(unix_seconds: object) -> str | None:
    """A Stripe unix timestamp as ISO-8601 UTC, or None."""
    if not unix_seconds:
        return None
    try:
        moment = datetime.fromtimestamp(int(unix_seconds), tz=timezone.utc)
    except (TypeError, ValueError, OSError):
        return None
    return moment.isoformat()


# ---------------------------------------------------------------------------
# The service


class BillingService:
    """Stripe billing over the accounts store (WP32).

    ``store`` is web_auth's AccountStore, taken duck-typed (this
    module imports nothing from web_auth): it needs ``get_business``,
    ``save_business``, ``get_owner_by_id`` and
    ``find_business_by_stripe_customer``.
    """

    def __init__(
        self,
        *,
        secret_key: str,
        webhook_secret: str,
        prices: dict[str, str],
        public_base_url: str,
        store,
        http: Callable[..., tuple[int, dict]] | None = None,
        on_live: Callable[[str, str], None] | None = None,
        on_ended: Callable[..., Any] | None = None,
    ) -> None:
        self._secret_key = secret_key
        self._webhook_secret = webhook_secret
        self._prices = dict(prices)
        self._base_url = public_base_url.rstrip("/")
        self._store = store
        self._http = http or stripe_http
        # WP82c-carrier: told (owner_id, business_id) when a business's
        # plan goes trialing or active, so it can claim its number.
        self._on_live = on_live
        # WP82c-2: told (owner_id, business_id, ended_at=...) when a
        # business's subscription ends, so its number goes back.
        self._on_ended = on_ended

    @property
    def configured(self) -> bool:
        """Billing is live only when a (test-mode) secret key is set."""
        return bool(self._secret_key)

    def price_for(self, plan: str) -> str:
        return self._prices.get(plan, "")

    def plan_for_price(self, price_id: object) -> str | None:
        for plan, configured_price in self._prices.items():
            if configured_price and configured_price == price_id:
                return plan
        return None

    def _call(
        self, method: str, path: str, form: dict | None = None
    ) -> tuple[int, dict]:
        return self._http(method, path, self._secret_key, form)

    def has_live_subscription(self, business: dict) -> bool | None:
        """WP82c-2: ask Stripe, before a number goes back, whether this
        business still has a trialing or active subscription. None when
        Stripe can't say (not configured, unreachable): try again later."""
        billing = business.get("billing") or {}
        customer = str(billing.get("stripe_customer_id") or "")
        if not customer:
            return False if billing.get("billing_status") not in ("trialing", "active") else None
        if not self.configured:
            return None
        try:
            status, payload = self._call("GET", "/v1/subscriptions",
                                         {"customer": customer, "status": "all", "limit": "100"})
        except StripeUnreachable:
            return None
        if status != 200 or not isinstance(payload.get("data"), list):
            return None
        for sub in payload["data"]:
            if not isinstance(sub, dict):
                continue
            meta = sub.get("metadata") if isinstance(sub.get("metadata"), dict) else {}
            if meta.get("business_id") and meta["business_id"] != business.get("business_id"):
                continue
            if sub.get("status") in ("trialing", "active"):
                return True
        return False

    @staticmethod
    def _not_configured() -> tuple[int, dict]:
        return 503, {"error": "billing_not_configured", "configured": False}

    # -- reads ------------------------------------------------------------

    def summary(self, business: dict, owner_id: str | None = None) -> dict:
        """GET /api/billing's payload, straight from the record."""
        billing = billing_of(business)
        out = {
            "plan": business.get("plan", "free"),
            "billing_status": billing["billing_status"],
            "trial_end": billing["trial_end"],
            "current_period_end": billing["current_period_end"],
            "configured": self.configured,
        }
        if plan_set_to_cancel(billing):
            out["set_to_cancel"] = True
            out["ends"] = plan_ends(billing)
        used_on = self.trial_used_on(owner_id, business) if owner_id else None
        if used_on is not None:
            out["trial_used_on"] = used_on
        return out

    def trial_used_on(self, owner_id: str, business: dict) -> str | None:
        """The name of another business of this account that used the
        trial, or None (WP82a-3; None whenever the rule is off)."""
        if not TRIAL_ONCE_PER_ACCOUNT:
            return None
        lister = getattr(self._store, "businesses_for", None)
        if lister is None:
            return None
        this_id = business.get("business_id")
        for other in lister(owner_id):
            if other.get("business_id") == this_id:
                continue
            held = billing_of(other)
            raw = other.get("billing") if isinstance(other.get("billing"), dict) else {}
            offered = raw.get("trial_offered_at")
            offered_live = isinstance(offered, (int, float)) and (
                time.time() - offered < TRIAL_OFFER_HOLD_SECONDS)
            if (raw.get("trial_used") or offered_live or held.get("trial_end")
                    or held.get("stripe_subscription_id")):
                return other.get("business_name") or "your other business"
        return None

    # -- starting a trial ---------------------------------------------------

    def start_trial(self, owner_id: str, payload: object) -> tuple[int, dict]:
        """POST /api/billing/start-trial: a Checkout URL for the trial.

        Creates the Stripe customer on first use and keeps it — the
        customer id is saved before the Checkout Session is made, so
        a failed session never orphans a second customer on retry.
        The record's plan does NOT change here: only a webhook moves
        it (see the module docstring).
        """
        if not isinstance(payload, dict):
            raise BillingError("the trial request must be a JSON object")
        plan = payload.get("plan")
        if plan not in PAID_PLANS:
            raise BillingError("plan must be one of: " + ", ".join(PAID_PLANS))
        if not self.configured or not self.price_for(plan):
            return self._not_configured()
        business = self._store.get_business(owner_id)
        if business is None:
            raise BillingError("this account has no business record")
        billing = billing_of(business)
        if billing["billing_status"] in LIVE_BILLING_STATUSES:
            return 409, {
                "error": "already_subscribed",
                "billing_status": billing["billing_status"],
            }
        customer_id = billing.get("stripe_customer_id")
        if not customer_id:
            owner = self._store.get_owner_by_id(owner_id) or {}
            try:
                status, created = self._call(
                    "POST",
                    "/v1/customers",
                    {
                        "email": owner.get("email", ""),
                        "name": business.get("business_name", ""),
                        "metadata[owner_id]": owner_id,
                        "metadata[business_id]": business.get("business_id", ""),
                    },
                )
            except StripeUnreachable:
                return 502, {"error": "stripe_unreachable"}
            if status != 200 or not created.get("id"):
                return 502, {"error": "stripe_error"}
            customer_id = created["id"]
            billing["stripe_customer_id"] = customer_id
            business["billing"] = billing
            self._save_billing(owner_id, business)
        # WP82a-3b: check and mark the trial offer under one lock per
        # account, so two checkouts for two businesses at once can't both
        # include a trial. Marked even with one business, so a business
        # added while this Checkout is open can't get a second trial.
        # The lock is per process: the web service runs as one process
        # (as its session store and round-trip records already assume).
        marked = False
        with _trial_lock(owner_id):
            offer = self.trial_used_on(owner_id, business) is None
            if offer:
                raw = business.get("billing") if isinstance(business.get("billing"), dict) else billing
                raw["trial_offered_at"] = time.time()
                # Which Checkout holds it is recorded once Stripe names it.
                raw.pop("trial_offer_session", None)
                business["billing"] = raw
                self._save_billing(owner_id, business)
                marked = True
        extra: dict = {}
        if offer:
            extra["subscription_data[trial_period_days]"] = str(TRIAL_PERIOD_DAYS)
            # The session ends inside the hold, so a hold never outlives it.
            extra["expires_at"] = str(int(time.time()) + TRIAL_OFFER_HOLD_SECONDS - 1800)
        try:
            status, session = self._call(
                "POST",
                "/v1/checkout/sessions",
                {
                    "mode": "subscription",
                    "customer": customer_id,
                    "client_reference_id": business.get("business_id", ""),
                    "line_items[0][price]": self.price_for(plan),
                    "line_items[0][quantity]": "1",
                    # The decisions record: 14-day trial, card on file
                    # when the trial starts (Checkout's collection is
                    # on by default; naming it keeps it that way).
                    "subscription_data[metadata][business_id]": business.get(
                        "business_id", ""
                    ),
                    "payment_method_collection": "always",
                    "metadata[owner_id]": owner_id,
                    "metadata[business_id]": business.get("business_id", ""),
                    "success_url": f"{self._base_url}/app/?billing=success",
                    "cancel_url": f"{self._base_url}/app/?billing=cancelled",
                    # WP82a-3: the trial once per account (see above).
                    **extra,
                },
            )
        except StripeUnreachable:
            self._clear_offer(owner_id, business, marked)
            return 502, {"error": "stripe_unreachable"}
        if status != 200 or not session.get("url"):
            self._clear_offer(owner_id, business, marked)
            return 502, {"error": "stripe_error"}
        if marked and session.get("id"):
            raw = business.get("billing")
            if isinstance(raw, dict):
                raw["trial_offer_session"] = str(session["id"])
                self._save_billing(owner_id, business)
        return 200, {"url": session["url"]}

    def _clear_offer(self, owner_id: str, business: dict, marked: bool) -> None:
        """A Checkout that was never made places no trial hold."""
        if not marked:
            return
        raw = business.get("billing")
        if isinstance(raw, dict) and raw.pop("trial_offered_at", None) is not None:
            raw.pop("trial_offer_session", None)
            self._save_billing(owner_id, business)

    # -- the billing portal -------------------------------------------------

    def portal(self, owner_id: str) -> tuple[int, dict]:
        """POST /api/billing/portal: a Billing Portal session URL."""
        if not self.configured:
            return self._not_configured()
        business = self._store.get_business(owner_id)
        if business is None:
            raise BillingError("this account has no business record")
        customer_id = billing_of(business).get("stripe_customer_id")
        if not customer_id:
            return 409, {"error": "no_billing_account"}
        try:
            status, session = self._call(
                "POST",
                "/v1/billing_portal/sessions",
                {
                    "customer": customer_id,
                    "return_url": f"{self._base_url}/app/",
                },
            )
        except StripeUnreachable:
            return 502, {"error": "stripe_unreachable"}
        if status != 200 or not session.get("url"):
            return 502, {"error": "stripe_error"}
        return 200, {"url": session["url"]}

    # -- webhooks -----------------------------------------------------------

    def handle_webhook(
        self, raw_body: bytes, signature_header: str | None
    ) -> tuple[int, dict]:
        """POST /api/billing/webhook: Stripe's word, applied.

        A bad signature is a 400 and the record is never touched.
        An event about a customer this service does not know is a
        200 ``ignored`` — Stripe retries non-200s for days, and an
        unknown customer is not an error worth retrying.
        """
        if not self._webhook_secret:
            return self._not_configured()
        if not verify_stripe_signature(raw_body, signature_header, self._webhook_secret):
            return 400, {"error": "bad_signature"}
        try:
            event = json.loads(raw_body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return 400, {"error": "bad_payload"}
        if not isinstance(event, dict):
            return 400, {"error": "bad_payload"}
        event_type = event.get("type", "")
        data = event.get("data")
        obj = data.get("object") if isinstance(data, dict) else None
        if not isinstance(obj, dict):
            obj = {}
        handled = True
        if event_type in (
            "customer.subscription.created",
            "customer.subscription.updated",
        ):
            handled = self._apply_subscription(obj, deleted=False,
                                               event_at=event.get("created"))
        elif event_type == "customer.subscription.deleted":
            handled = self._apply_subscription(obj, deleted=True,
                                               event_at=event.get("created"))
        elif event_type == "checkout.session.completed":
            handled = self._apply_checkout_completed(obj)
        elif event_type == "checkout.session.expired":
            handled = self._apply_checkout_expired(obj)
        elif event_type == "invoice.payment_failed":
            handled = self._apply_payment_failed(obj)
        else:
            return 200, {"received": True, "ignored": True}
        return 200, {"received": True, "ignored": not handled}

    def _find(self, customer_id: object) -> tuple[str, dict] | None:
        if not customer_id:
            return None
        return self._store.find_business_by_stripe_customer(str(customer_id))

    def _apply_subscription(self, sub: dict, *, deleted: bool,
                            event_at: object = None) -> bool:
        found = self._find(sub.get("customer"))
        if found is None:
            return False
        owner_id, business = found
        self._apply_subscription_to(owner_id, business, sub, deleted=deleted,
                                    event_at=event_at)
        return True

    def _apply_subscription_to(
        self, owner_id: str, business: dict, sub: dict, *, deleted: bool,
        event_at: object = None,
    ) -> None:
        """Fold one subscription object into the business record."""
        billing = billing_of(business)
        # WP82c-2: keep the record's own marks that billing_of doesn't list
        # (the trial-used mark, the ended subscriptions); dropping them here
        # would forget a used trial on the next Stripe update.
        raw = business.get("billing") if isinstance(business.get("billing"), dict) else {}
        for key in ("trial_used", "ended_subscription_ids"):
            if key in raw:
                billing[key] = raw[key]
        # WP82c-2: Stripe can deliver events late and out of order. An
        # event for a subscription that already ended, for another business,
        # or for an old subscription while a newer one is live, changes
        # nothing (it must never end, or revive, the current plan).
        sub_id = str(sub.get("id") or "")
        ended_ids = list(billing.get("ended_subscription_ids") or [])
        if sub_id and sub_id in ended_ids:
            return
        meta = sub.get("metadata") if isinstance(sub.get("metadata"), dict) else {}
        meta_business = str(meta.get("business_id") or "")
        if meta_business and business.get("business_id") and meta_business != business["business_id"]:
            return
        stored = str(billing.get("stripe_subscription_id") or "")
        if (stored and sub_id and sub_id != stored
                and billing.get("billing_status") in ("trialing", "active", "past_due")):
            return
        # WP82c-5: Stripe can deliver two updates of one subscription out of
        # order (cancel, then renew a minute later). An update made before
        # the last one applied changes nothing. A delete always applies.
        # Stripe's `created` is whole seconds: two updates in the same
        # second fall back to arrival order (a known edge, in the doc).
        stamp = event_at if isinstance(event_at, (int, float)) and not isinstance(
            event_at, bool) else None
        last = billing.get("sub_event_at")
        if (not deleted and stamp is not None and isinstance(last, (int, float))
                and sub_id and sub_id == stored and stamp < last):
            return
        ending = deleted or _STATUS_MAP.get(str(sub.get("status", ""))) == "canceled"
        if stamp is not None:
            billing["sub_event_at"] = stamp
        set_to_cancel = sub.get("cancel_at_period_end") is True or bool(sub.get("cancel_at"))
        billing["cancel_at_period_end"] = bool(set_to_cancel) and not ending
        billing["cancel_at"] = _iso(sub.get("cancel_at")) if set_to_cancel and not ending else None
        if sub.get("customer"):
            billing["stripe_customer_id"] = sub["customer"]
        billing["stripe_subscription_id"] = sub.get("id")
        billing["billing_status"] = _STATUS_MAP.get(
            str(sub.get("status", "")), billing["billing_status"]
        )
        billing["trial_end"] = _iso(sub.get("trial_end"))
        if billing["trial_end"]:
            # WP82a-3: once a trial has started it stays used, even after
            # the subscription is cancelled and these fields are cleared.
            billing["trial_used"] = True
        period_end = sub.get("current_period_end")
        items = sub.get("items")
        if not period_end and isinstance(items, dict):
            # Newer Stripe API versions keep the period on the item.
            first = (items.get("data") or [None])[0]
            if isinstance(first, dict):
                period_end = first.get("current_period_end")
        billing["current_period_end"] = _iso(period_end)
        price_id = None
        if isinstance(items, dict):
            data = items.get("data")
            if isinstance(data, list) and data and isinstance(data[0], dict):
                price = data[0].get("price")
                if isinstance(price, dict):
                    price_id = price.get("id")
        plan = self.plan_for_price(price_id)
        if plan is not None:
            business["plan"] = plan
        if deleted:
            # The subscription is gone: the record goes back to the
            # free plan with no live billing state. The customer id
            # stays — the portal and a future re-subscription need it.
            business["plan"] = "free"
            billing["billing_status"] = "none"
            billing["stripe_subscription_id"] = None
            billing["trial_end"] = None
            billing["current_period_end"] = None
            billing["cancel_at_period_end"] = False
            billing["cancel_at"] = None
        if ending and sub_id:
            billing["ended_subscription_ids"] = (ended_ids + [sub_id])[-10:]
        business["billing"] = billing
        self._save_billing(owner_id, business)
        if ending and self._on_ended is not None and business.get("business_id"):
            try:
                self._on_ended(owner_id, str(business["business_id"]),
                               ended_at=datetime.now(timezone.utc).timestamp())
            except Exception:  # noqa: BLE001 - never fail a webhook
                pass
        if (self._on_live is not None and business.get("business_id")
                and billing["billing_status"] in ("trialing", "active")):
            try:
                self._on_live(owner_id, str(business["business_id"]))
            except Exception:  # noqa: BLE001 - never fail a webhook
                pass

    def _save_billing(self, owner_id: str, business: dict) -> None:
        """WP82c-3: billing writes change only the billing and plan keys of
        the latest record. A phone-line release runs beside later webhooks
        and checkouts; a whole stale record written back would undo it."""
        keys: dict = {"billing": business.get("billing")}
        if "plan" in business:
            keys["plan"] = business["plan"]
        updater = getattr(self._store, "update_business_keys", None)
        if updater is not None and business.get("business_id"):
            updater(owner_id, str(business["business_id"]), lambda _c: keys)
        else:
            self._store.save_business(owner_id, business)

    def _apply_checkout_expired(self, session: dict) -> bool:
        """An abandoned Checkout frees the trial hold it placed (WP82a-3b)."""
        found = self._find(session.get("customer"))
        if found is None:
            return False
        owner_id, business = found
        raw = business.get("billing")
        # Only the Checkout that holds the offer frees it: an older,
        # abandoned one expiring never frees a newer one still open. A
        # hold not yet tied to a session is left to lapse on its own.
        if (isinstance(raw, dict) and raw.get("trial_offered_at") is not None
                and session.get("id") and raw.get("trial_offer_session") == session.get("id")):
            raw.pop("trial_offered_at", None)
            raw.pop("trial_offer_session", None)
            self._save_billing(owner_id, business)
        return True

    def _apply_checkout_completed(self, session: dict) -> bool:
        found = self._find(session.get("customer"))
        if found is None:
            return False
        owner_id, business = found
        billing = _keep_memory(business, billing_of(business))
        if session.get("customer"):
            billing["stripe_customer_id"] = session["customer"]
        subscription_id = session.get("subscription")
        if subscription_id:
            billing["stripe_subscription_id"] = subscription_id
        business["billing"] = billing
        self._save_billing(owner_id, business)
        # The session alone does not carry the plan or the trial
        # dates — the subscription does. Fetch it back and apply it;
        # if the fetch fails, the subscription's own events (created
        # / updated, which Stripe sends alongside) still land.
        if subscription_id and self.configured:
            try:
                status, sub = self._call(
                    "GET", f"/v1/subscriptions/{subscription_id}"
                )
            except StripeUnreachable:
                return True
            if status == 200 and isinstance(sub, dict) and sub.get("id"):
                self._apply_subscription_to(owner_id, business, sub, deleted=False)
        return True

    def _apply_payment_failed(self, invoice: dict) -> bool:
        found = self._find(invoice.get("customer"))
        if found is None:
            return False
        owner_id, business = found
        billing = _keep_memory(business, billing_of(business))
        if billing.get("stripe_subscription_id"):
            billing["billing_status"] = "past_due"
            business["billing"] = billing
            self._save_billing(owner_id, business)
        return True
