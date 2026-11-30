"""WP32: Stripe billing — trials from Settings, plans from webhooks.

Runs against the real HTTP server (serve_web) with WP28's faked
provider seams and a faked Stripe seam. Proven here: the billing
routes refuse anonymous callers (the webhook refuses everyone
without Stripe's signature instead); starting a trial creates the
Stripe customer once and a Checkout Session carrying
``trial_period_days=14`` and the chosen plan's price; the record's
plan does NOT move on the browser flow — only a signature-verified
webhook moves it; a bad or stale signature is a 400 with the record
untouched; a deleted subscription returns the record to free/none;
a failed payment marks it past_due; the portal needs a customer
first; an unknown customer is a 200 ``ignored``, never a 500; and
with no Stripe keys set the whole surface answers honestly
(503 ``billing_not_configured``, GET reports ``configured: false``).
"""
from __future__ import annotations

import hashlib
import hmac
import http.client
import json
import sys
import threading
import time
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import serve_web  # noqa: E402
import web_auth  # noqa: E402
from web_auth import AuthService, WebAuthConfig  # noqa: E402

GOOGLE_PROFILE = {"sub": "google-sub-1", "email": "ada@example.com", "name": "Ada Lovelace"}

WEBHOOK_SECRET = "test-webhook-secret"
PRICE_WORKPAL = "price_workpal_test"
PRICE_TEAM = "price_team_test"
CUSTOMER_ID = "cus_test_1"
SUBSCRIPTION_ID = "sub_test_1"
TRIAL_END = 1798000000
PERIOD_END = 1799000000


def fake_post_form(url: str, form: dict) -> dict:
    return {"access_token": "tok-abc", "token_type": "Bearer"}


def fake_get_json(url: str, access_token: str) -> dict:
    if "openidconnect.googleapis.com" in url:
        return dict(GOOGLE_PROFILE)
    raise AssertionError(f"unexpected profile URL: {url}")


def subscription_object(**overrides) -> dict:
    sub = {
        "id": SUBSCRIPTION_ID,
        "object": "subscription",
        "customer": CUSTOMER_ID,
        "status": "trialing",
        "trial_end": TRIAL_END,
        "current_period_end": PERIOD_END,
        "items": {"data": [{"price": {"id": PRICE_WORKPAL}}]},
    }
    sub.update(overrides)
    return sub


class StripeFake:
    """The Stripe seam: canned answers, recorded calls."""

    def __init__(self):
        self.calls: list[tuple] = []
        self.customers_created = 0
        self.checkout_forms: list[dict] = []
        self.subscription = subscription_object()

    def __call__(self, method, path, secret_key, form):
        self.calls.append((method, path, form))
        if path == "/v1/customers":
            self.customers_created += 1
            return 200, {"id": CUSTOMER_ID, "email": (form or {}).get("email")}
        if path == "/v1/checkout/sessions":
            self.checkout_forms.append(form or {})
            return 200, {
                "id": "cs_test_1",
                "url": "https://checkout.stripe.test/pay/cs_test_1",
            }
        if path == "/v1/billing_portal/sessions":
            return 200, {"url": "https://billing.stripe.test/session/xyz"}
        if path == f"/v1/subscriptions/{SUBSCRIPTION_ID}":
            return 200, dict(self.subscription)
        raise AssertionError(f"unexpected Stripe call: {method} {path}")


def make_config(tmp_path: Path, **overrides) -> WebAuthConfig:
    values = dict(
        public_base_url="https://example.test",
        google_client_id=web_auth.GOOGLE_CLIENT_ID,
        google_client_secret="test-google-secret",
        ms_client_id=web_auth.MS_CLIENT_ID,
        ms_client_secret="test-ms-secret",
        ms_tenant=web_auth.MS_TENANT,
        session_secret="test-session-secret",
        accounts_db=tmp_path / "accounts.db",
        workspaces_dir=tmp_path / "workspaces",
        company_template=ROOT / "examples" / "company.yaml",
        stripe_secret_key="test-stripe-secret",
        stripe_webhook_secret=WEBHOOK_SECRET,
        stripe_price_workpal=PRICE_WORKPAL,
        stripe_price_team=PRICE_TEAM,
    )
    values.update(overrides)
    return WebAuthConfig(**values)


class RunningServer:
    def __init__(self, tmp_path: Path, **config_overrides):
        self.config = make_config(tmp_path, **config_overrides)
        self.stripe = StripeFake()
        self.service = AuthService(
            self.config,
            http_post=fake_post_form,
            http_get=fake_get_json,
            stripe_http=self.stripe,
        )
        self.httpd = serve_web.make_server(0, self.service)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def request(self, method: str, path: str, cookie: str | None = None,
                body: bytes | None = None, headers: dict | None = None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        all_headers = dict(headers or {})
        if cookie:
            all_headers["Cookie"] = cookie
        if body is not None and "Content-Type" not in all_headers:
            all_headers["Content-Type"] = "application/json"
        conn.request(method, path, body=body, headers=all_headers)
        resp = conn.getresponse()
        text = resp.read().decode("utf-8")
        result = (resp.status, dict(resp.getheaders()), text)
        conn.close()
        return result

    def login(self, provider: str) -> str:
        status, headers, _ = self.request("GET", f"/auth/{provider}/start")
        assert status == 302
        state = urllib.parse.parse_qs(
            urllib.parse.urlsplit(headers["Location"]).query
        )["state"][0]
        status, headers, _ = self.request(
            "GET", f"/auth/{provider}/callback?code=code-1&state={state}"
        )
        assert status == 302
        return headers["Set-Cookie"].split(";", 1)[0]

    def get_json(self, path: str, cookie: str) -> tuple[int, dict]:
        status, _, body = self.request("GET", path, cookie=cookie)
        return status, json.loads(body)

    def post_json(self, path: str, cookie: str | None, payload=None) -> tuple[int, dict]:
        raw = json.dumps(payload).encode() if payload is not None else b""
        status, _, body = self.request("POST", path, cookie=cookie, body=raw)
        return status, json.loads(body)

    def post_webhook(self, event: dict, *, secret: str = WEBHOOK_SECRET,
                     timestamp: int | None = None,
                     header: str | None = None) -> tuple[int, dict]:
        raw = json.dumps(event).encode()
        if header is None:
            ts = int(time.time()) if timestamp is None else timestamp
            signature = hmac.new(
                secret.encode(), f"{ts}.".encode() + raw, hashlib.sha256
            ).hexdigest()
            header = f"t={ts},v1={signature}"
        status, _, body = self.request(
            "POST", "/api/billing/webhook", body=raw,
            headers={"Stripe-Signature": header},
        )
        return status, json.loads(body)

    def business(self, cookie: str) -> dict:
        owner_id = web_auth.read_session_value(
            cookie.split("=", 1)[1], self.config.session_secret
        )
        assert owner_id is not None
        business = self.service.store.get_business(owner_id)
        assert business is not None
        return business


@pytest.fixture()
def server(tmp_path):
    running = RunningServer(tmp_path)
    yield running
    running.stop()


def iso(unix_seconds: int) -> str:
    return datetime.fromtimestamp(unix_seconds, timezone.utc).isoformat()


def subscription_event(event_type: str, **sub_overrides) -> dict:
    return {
        "id": "evt_test_1",
        "type": event_type,
        "data": {"object": subscription_object(**sub_overrides)},
    }


# ---------------------------------------------------------------------------
# Sign-in is required (the webhook answers to Stripe's signature)


def test_billing_routes_require_signin(server):
    status, _, _ = server.request("GET", "/api/billing")
    assert status == 401
    for path in ("/api/billing/start-trial", "/api/billing/portal"):
        status, payload = server.post_json(path, None, {"plan": "workpal"})
        assert status == 401, path
        assert payload["error"] == "not signed in"


def test_webhook_without_a_signature_is_refused(server):
    status, payload = server.post_webhook(
        subscription_event("customer.subscription.created"), header="t=1,v1=nope"
    )
    assert status == 400
    assert payload["error"] == "bad_signature"


# ---------------------------------------------------------------------------
# Starting a trial


def test_start_trial_creates_customer_once_and_a_trial_session(server):
    cookie = server.login("google")
    status, payload = server.post_json(
        "/api/billing/start-trial", cookie, {"plan": "workpal"}
    )
    assert status == 200
    assert payload["url"] == "https://checkout.stripe.test/pay/cs_test_1"

    # The customer was created once, with the owner's email and the
    # business metadata, and its id landed on the record.
    assert server.stripe.customers_created == 1
    method, path, form = server.stripe.calls[0]
    assert (method, path) == ("POST", "/v1/customers")
    assert form["email"] == "ada@example.com"
    business = server.business(cookie)
    assert business["billing"]["stripe_customer_id"] == CUSTOMER_ID

    # The Checkout Session: subscription mode, the plan's price, a
    # 14-day trial, the card collected at trial start.
    assert len(server.stripe.checkout_forms) == 1
    form = server.stripe.checkout_forms[0]
    assert form["mode"] == "subscription"
    assert form["customer"] == CUSTOMER_ID
    assert form["line_items[0][price]"] == PRICE_WORKPAL
    assert form["subscription_data[trial_period_days]"] == "14"
    assert form["payment_method_collection"] == "always"
    assert form["success_url"].startswith("https://example.test/app/")

    # The browser flow alone never moves the plan: only a webhook does.
    status, billing = server.get_json("/api/billing", cookie)
    assert status == 200
    assert billing["plan"] == "free"
    assert billing["billing_status"] == "none"
    assert billing["configured"] is True


def test_start_trial_uses_the_team_price_for_the_team_plan(server):
    cookie = server.login("google")
    status, _ = server.post_json(
        "/api/billing/start-trial", cookie, {"plan": "team"}
    )
    assert status == 200
    assert server.stripe.checkout_forms[0]["line_items[0][price]"] == PRICE_TEAM


def test_start_trial_rejects_free_and_unknown_plans(server):
    cookie = server.login("google")
    for plan in ("free", "enterprise"):
        status, payload = server.post_json(
            "/api/billing/start-trial", cookie, {"plan": plan}
        )
        assert status == 400, plan
        assert "plan must be one of" in payload["error"]
    assert server.stripe.calls == []  # nothing reached Stripe


def test_second_start_while_trialing_is_a_conflict(server):
    cookie = server.login("google")
    status, _ = server.post_json(
        "/api/billing/start-trial", cookie, {"plan": "workpal"}
    )
    assert status == 200
    status, _ = server.post_webhook(
        subscription_event("customer.subscription.created")
    )
    assert status == 200
    status, payload = server.post_json(
        "/api/billing/start-trial", cookie, {"plan": "team"}
    )
    assert status == 409
    assert payload["error"] == "already_subscribed"
    assert server.stripe.customers_created == 1  # still the one customer


# ---------------------------------------------------------------------------
# Webhooks move the plan


def test_subscription_created_webhook_flips_plan_status_and_trial_end(server):
    cookie = server.login("google")
    server.post_json("/api/billing/start-trial", cookie, {"plan": "workpal"})
    status, payload = server.post_webhook(
        subscription_event("customer.subscription.created")
    )
    assert status == 200
    assert payload["received"] is True

    status, billing = server.get_json("/api/billing", cookie)
    assert billing["plan"] == "workpal"
    assert billing["billing_status"] == "trialing"
    assert billing["trial_end"] == iso(TRIAL_END)
    assert billing["current_period_end"] == iso(PERIOD_END)
    business = server.business(cookie)
    assert business["billing"]["stripe_subscription_id"] == SUBSCRIPTION_ID
    # /api/me reads the same record: the app agrees with the registry.
    status, me = server.get_json("/api/me", cookie)
    assert me["plan"] == "workpal"


def test_checkout_completed_applies_the_subscription_it_names(server):
    cookie = server.login("google")
    server.post_json("/api/billing/start-trial", cookie, {"plan": "workpal"})
    event = {
        "id": "evt_test_2",
        "type": "checkout.session.completed",
        "data": {
            "object": {
                "id": "cs_test_1",
                "customer": CUSTOMER_ID,
                "subscription": SUBSCRIPTION_ID,
                "mode": "subscription",
            }
        },
    }
    status, payload = server.post_webhook(event)
    assert status == 200
    assert payload["ignored"] is False
    # The session named the subscription; the service fetched it
    # back from Stripe and applied it — plan, status, trial dates.
    assert ("GET", f"/v1/subscriptions/{SUBSCRIPTION_ID}") in [
        (m, p) for m, p, _ in server.stripe.calls
    ]
    status, billing = server.get_json("/api/billing", cookie)
    assert billing["plan"] == "workpal"
    assert billing["billing_status"] == "trialing"
    assert billing["trial_end"] == iso(TRIAL_END)


def test_webhook_with_a_bad_signature_changes_nothing(server):
    cookie = server.login("google")
    server.post_json("/api/billing/start-trial", cookie, {"plan": "workpal"})
    status, payload = server.post_webhook(
        subscription_event("customer.subscription.created"),
        secret="the-wrong-secret",
    )
    assert status == 400
    assert payload["error"] == "bad_signature"
    status, billing = server.get_json("/api/billing", cookie)
    assert billing["plan"] == "free"
    assert billing["billing_status"] == "none"


def test_webhook_with_a_stale_timestamp_is_a_replay_and_refused(server):
    cookie = server.login("google")
    server.post_json("/api/billing/start-trial", cookie, {"plan": "workpal"})
    status, payload = server.post_webhook(
        subscription_event("customer.subscription.created"),
        timestamp=int(time.time()) - 3600,
    )
    assert status == 400
    assert payload["error"] == "bad_signature"
    status, billing = server.get_json("/api/billing", cookie)
    assert billing["plan"] == "free"


def test_subscription_deleted_returns_the_record_to_free(server):
    cookie = server.login("google")
    server.post_json("/api/billing/start-trial", cookie, {"plan": "workpal"})
    server.post_webhook(subscription_event("customer.subscription.created"))
    status, _ = server.post_webhook(
        subscription_event("customer.subscription.deleted", status="canceled")
    )
    assert status == 200
    status, billing = server.get_json("/api/billing", cookie)
    assert billing["plan"] == "free"
    assert billing["billing_status"] == "none"
    assert billing["trial_end"] is None
    assert billing["current_period_end"] is None
    business = server.business(cookie)
    # The customer survives (portal, re-subscribing); the sub is gone.
    assert business["billing"]["stripe_customer_id"] == CUSTOMER_ID
    assert business["billing"]["stripe_subscription_id"] is None


def test_payment_failed_marks_the_record_past_due(server):
    cookie = server.login("google")
    server.post_json("/api/billing/start-trial", cookie, {"plan": "workpal"})
    server.post_webhook(
        subscription_event("customer.subscription.updated", status="active")
    )
    status, billing = server.get_json("/api/billing", cookie)
    assert billing["billing_status"] == "active"
    event = {
        "id": "evt_test_3",
        "type": "invoice.payment_failed",
        "data": {"object": {"id": "in_test_1", "customer": CUSTOMER_ID}},
    }
    status, _ = server.post_webhook(event)
    assert status == 200
    status, billing = server.get_json("/api/billing", cookie)
    assert billing["billing_status"] == "past_due"
    assert billing["plan"] == "workpal"  # a failed card is not a cancel


def test_webhook_for_an_unknown_customer_is_ignored_not_an_error(server):
    cookie = server.login("google")
    status, payload = server.post_webhook(
        subscription_event(
            "customer.subscription.created", customer="cus_someone_else"
        )
    )
    assert status == 200
    assert payload["ignored"] is True
    status, billing = server.get_json("/api/billing", cookie)
    assert billing["plan"] == "free"
    assert billing["billing_status"] == "none"


# ---------------------------------------------------------------------------
# The billing portal


def test_portal_needs_a_customer_then_returns_a_url(server):
    cookie = server.login("google")
    status, payload = server.post_json("/api/billing/portal", cookie)
    assert status == 409
    assert payload["error"] == "no_billing_account"

    server.post_json("/api/billing/start-trial", cookie, {"plan": "workpal"})
    status, payload = server.post_json("/api/billing/portal", cookie)
    assert status == 200
    assert payload["url"] == "https://billing.stripe.test/session/xyz"
    method, path, form = server.stripe.calls[-1]
    assert (method, path) == ("POST", "/v1/billing_portal/sessions")
    assert form["customer"] == CUSTOMER_ID


# ---------------------------------------------------------------------------
# Not configured: the honest surface


@pytest.fixture()
def unconfigured(tmp_path):
    running = RunningServer(
        tmp_path, stripe_secret_key="", stripe_webhook_secret=""
    )
    yield running
    running.stop()


def test_billing_unconfigured_answers_honestly(unconfigured):
    cookie = unconfigured.login("google")
    status, billing = unconfigured.get_json("/api/billing", cookie)
    assert status == 200
    assert billing["configured"] is False
    assert billing["plan"] == "free"

    status, payload = unconfigured.post_json(
        "/api/billing/start-trial", cookie, {"plan": "workpal"}
    )
    assert status == 503
    assert payload["error"] == "billing_not_configured"

    status, payload = unconfigured.post_json("/api/billing/portal", cookie)
    assert status == 503
    assert payload["error"] == "billing_not_configured"

    status, payload = unconfigured.post_webhook(
        subscription_event("customer.subscription.created")
    )
    assert status == 503
    assert payload["error"] == "billing_not_configured"
    assert unconfigured.stripe.calls == []
