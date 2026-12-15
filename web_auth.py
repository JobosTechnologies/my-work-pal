#!/usr/bin/env python3
"""Accounts and OAuth sign-in for the My Work Pal web service (WP28).

Until WP28 the web service (``serve_web.py``) only served files: the
landing page's "Start with Google" / "Continue with Microsoft" buttons
were front-end decoration that routed to the onboarding preview. This
module is the small backend behind them — audit item 8 in
docs/wiring-audit-2026-11-30.md. It adds:

* ``GET /auth/google/start`` and ``GET /auth/microsoft/start`` —
  redirect to the provider's authorize URL with a random, single-use,
  ten-minute ``state`` kept server-side.
* ``GET /auth/google/callback`` and ``GET /auth/microsoft/callback`` —
  verify the state, exchange the code, read the profile, find-or-create
  the owner, set a signed session cookie, and redirect to ``/app/``.
* ``GET /api/me`` — the signed-in owner's email, name, business name
  and plan as JSON, or 401.
* ``POST /auth/logout`` — ends the owner's sessions on every device
  (WP52: bumps the server-side session version) and clears the cookie.
* ``GET /api/wizard`` and ``PUT /api/wizard`` (WP29) — the setup
  wizard's state, read and merged per signed-in owner. The wizard's
  step 6 PIN is accepted only here, hashed on arrival with the
  worker's exact PBKDF2 scheme (see :func:`hash_pin`), and stored as
  a hash in the business record; the raw PIN is never kept, logged,
  or echoed.
* ``GET /api/queue``, ``GET /api/scan`` and
  ``POST /api/queue/<id>/approve|reject`` (WP30) — the app's road to
  the real Review Queue. The queue lives in the voice worker's
  workspace, which this service cannot read, so these routes proxy
  the worker's internal workspace API (see
  :class:`WorkerApiClient`) for the one mapped business — the pilot.
  An owner with no mapping gets the honest ``{"wired": false}``
  state; a mapped owner whose worker does not answer gets a 502
  with ``reachable: false``. Nothing here fabricates queue data.
* ``GET /api/settings`` and ``PUT /api/settings`` (WP31) — the app's
  Settings, wired to the same config the worker reads. For a mapped
  owner the worker's resolved settings are the truth: GET reads
  them through, and PUT forwards the cleaned fields to the worker
  (its verdict is final — a 400 passes through and nothing is
  mirrored) and mirrors only what the worker accepted into the
  business record. For an unmapped owner the record is the only
  store and the answer carries ``wired: false``. A mapped owner
  whose worker does not answer gets a 502 and nothing is mirrored.
* ``PUT /api/settings/pin`` (WP45) — Settings' Call PIN card. The
  PIN is validated (digits, 6–12, typed twice), hashed on arrival
  with the wizard's scheme (:func:`hash_pin`), and only the hash
  moves on — to the worker's ``POST /internal/pin`` for a mapped
  owner, onto the business record for an unmapped one. The PIN
  itself is never stored, logged, or answered back.
* ``GET /api/everyday-jobs`` and ``PUT /api/everyday-jobs`` (WP49)
  — Settings' Everyday jobs switches: the four standing behaviours
  the worker's daily loop runs (daily run, meeting notes, notes
  upkeep, urgent calls). Thin forwards over the worker's settings
  payload, like WP48's usage: GET reads the ``daily_jobs`` object
  out of ``GET /internal/settings``; PUT validates the switches
  locally (unknown keys and non-boolean values are a 400 and the
  worker is never called) and writes them back through
  ``POST /internal/settings``, whose verdict is final. Nothing is
  stored on the web side — an unmapped owner gets the honest
  not-wired 409 and an unreachable worker a 502.
* ``GET /api/billing``, ``POST /api/billing/start-trial``,
  ``POST /api/billing/portal`` and ``POST /api/billing/webhook``
  (WP32) — Stripe billing, in web_billing.py. A paid plan starts
  from Settings as a 14-day trial with the card taken at trial
  start; the record's ``plan`` moves only on a signature-verified
  webhook, never on the browser's return from Checkout. With no
  Stripe key set, the surface answers 503 ``billing_not_configured``.
* Provisioning (WP44) — when the wizard completes, the record is
  handed to the worker's ``POST /internal/provision`` so the
  business exists on the worker (registry entry + workspace), not
  just in this store. The record's ``provisioning`` flag tracks it
  and sign-in retries until it lands. The wizard's plan choice is
  ``plan_interest`` only; it never writes ``plan``.
* ``POST /api/admin/import-google-token`` (WP44) — a one-delivery
  relay for a consented Google token record, gated by
  ``MWP_IMPORT_KEY`` (503 while unset), forwarding to the worker's
  ``POST /internal/google-token``. The body is never logged.

Accounts live in a SQLite database (``MWP_ACCOUNTS_DB``): an ``owners``
table keyed by (provider, provider_subject) and a ``businesses`` table
holding one BusinessRecord-shaped JSON document per owner (the same
field shape as the worker's ``voice/mwp_voice/business_registry.py``,
plus ``plan``, default ``"free"`` — the worker-side record gains the
same field as a follow-up; its ``from_dict`` already ignores unknown
keys, so records written here stay readable there). A first signup
also creates the business's workspace directory under
``MWP_WORKSPACES_DIR`` with a ``company.yaml`` seeded from
``examples/company.yaml``.

Configuration is environment only. Client *secrets* are never in code:
``MWP_GOOGLE_OAUTH_CLIENT_SECRET`` and ``MWP_MS_OAUTH_CLIENT_SECRET``
must be set or that provider's sign-in answers 503. Client *IDs* are
public identifiers (they appear in every authorize URL), so they
default to the registered apps and can be overridden by
``MWP_GOOGLE_CLIENT_ID`` / ``MWP_MS_CLIENT_ID`` / ``MWP_MS_TENANT``.
Sessions are stateless HMAC-signed cookies (``MWP_SESSION_SECRET``);
logout clears the browser's cookie, and a token itself expires within
thirty days. See docs/WEB_ACCOUNTS.md for the deployment checklist.

Standard library only, like the server it extends.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
import urllib.error

_log = logging.getLogger("web_auth")
CALLS_GATE_RESEND_SECONDS = 24 * 3600  # WP82c-4c: heals a worker rollback
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from web_billing import BillingError, BillingService, plan_ends, plan_set_to_cancel

# The registered apps (public identifiers, not secrets).
GOOGLE_CLIENT_ID = "405208189499-3q9gbpc4idggq2eq8bmupncvkk3hk6md.apps.googleusercontent.com"
MS_CLIENT_ID = "9808d71a-8438-4deb-b87e-9426f24ce5d9"
MS_TENANT = "fd7dcfd0-c758-4166-a1ae-b490b81e7542"

SESSION_COOKIE = "mwp_session"
SESSION_TTL_SECONDS = 30 * 24 * 60 * 60
STATE_TTL_SECONDS = 10 * 60
SCOPES = "openid email profile"

_REPO_ROOT = Path(__file__).resolve().parent


# WP84c: mirrors voice_config.GMAIL_READ_SCOPES (the web never imports the
# worker package): scopes that let the brief read the inbox.
_GMAIL_READ_SCOPES = frozenset({
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.modify",
    "https://mail.google.com/",
})


class AuthError(Exception):
    """A sign-in step failed in a way the user can be told about."""


class NotConfigured(AuthError):
    """The provider's OAuth client secret is not set on this server."""


class WizardError(AuthError):
    """A wizard update failed validation; nothing was stored."""


class SettingsError(AuthError):
    """A settings update failed validation; nothing was stored."""


class SamePinRefused(AuthError):
    """WP82a-3b: "use the same PIN" was refused; nothing was stored.

    ``code`` is the machine reason (pin_incorrect, pin_locked,
    pin_paused, unavailable); the message is the owner's words.
    """

    def __init__(self, code: str, words: str) -> None:
        super().__init__(words)
        self.code = code


@dataclass(frozen=True)
class Provider:
    name: str
    client_id: str
    client_secret: str
    authorize_url: str
    token_url: str
    userinfo_url: str


@dataclass(frozen=True)
class WorkerApiMapping:
    """One road to a worker workspace API (WP30).

    WP50: a per-business mapping serves exactly the business whose
    immutable record id equals ``business_id`` — never a business
    matched by name, and never "whichever business is alone in the
    store". Business names are owner-editable (the wizard sets
    them), so matching on a name let any signed-in account claim a
    mapped business by renaming its own; and the lone-business
    fallback silently unmapped the pilot the moment a second owner
    signed up.

    ``business_id`` is None only for the deployment road
    (``WebAuthConfig.deployment_mapping``), which provisioning and
    the token relay use: there the worker identifies the business by
    the id carried inside the request, so no per-owner match applies.
    """

    base_url: str
    token: str
    business_id: str | None = None


@dataclass(frozen=True)
class WebAuthConfig:
    public_base_url: str
    google_client_id: str
    google_client_secret: str
    ms_client_id: str
    ms_client_secret: str
    ms_tenant: str
    session_secret: str
    accounts_db: Path
    workspaces_dir: Path
    company_template: Path
    # WP30: the pilot's worker workspace API (see WorkerApiMapping).
    worker_api_base: str = ""
    worker_api_token: str = ""
    # WP50: read only so a deployment that still sets
    # MWP_PILOT_BUSINESS_NAME is told it is ignored. It never maps.
    pilot_business_name: str = ""
    # WP44/WP50: the pilot business's immutable record id. The only
    # way an owner is mapped to the worker; unset means nobody is.
    pilot_business_id: str = ""
    # WP44: the shared key for the one-off token relay
    # (POST /api/admin/import-google-token). Empty means the relay
    # answers 503 — it exists only while a delivery is being made.
    import_key: str = ""
    # WP32: Stripe billing (web_billing.py). The secret key and the
    # webhook secret are secrets, env only, never in code; the price
    # ids are identifiers Stripe issues per product, also env so a
    # test-mode and a live-mode deployment never share a record.
    stripe_secret_key: str = ""
    stripe_webhook_secret: str = ""
    stripe_price_workpal: str = ""
    stripe_price_team: str = ""
    # WP78b: the Composio bridge for Google data. On only when this
    # service and the worker both set MWP_COMPOSIO_GOOGLE=1. The web
    # holds no Composio key: the worker makes every Composio call.
    composio_google: bool = False
    # WP79a: the owner connects their own apps (QuickBooks first). On
    # only when this service and the worker both set MWP_COMPOSIO_APPS=1.
    composio_apps: bool = False
    # WP70a: Slack events. On only with MWP_SLACK_EVENTS=1 here and on
    # the worker. The signing secret is a secret: env only, never logged.
    slack_events: bool = False
    slack_signing_secret: str = ""
    # WP79c: the owner's own morning-brief questions. On only with
    # MWP_BRIEF_QUESTIONS=1 here and on the worker.
    brief_questions: bool = False
    # WP79e-1: routines (scheduled drafts). On only with MWP_ROUTINES=1
    # here and on the worker.
    routines: bool = False
    # WP82c-8: the owner's own number as the number WorkPal calls from.
    # On only with MWP_OWN_CALLER_ID=1 here and on the worker.
    own_caller_id: bool = False
    # WP71: the meeting bot's chat webhook token (a secret: env only).
    recall_webhook_token: str = ""
    # WP82a-3: one account, several businesses. On only with
    # MWP_MULTI_BUSINESS=1 here; the worker must be on first (WP82a-2).
    multi_business: bool = False
    # WP82b-2b: calling in on a shared line needs the keypad PIN. Read
    # here only to show the "Set a call PIN" card; the worker enforces.
    shared_line_pin: bool = False

    @classmethod
    def from_env(cls, env: dict | None = None) -> "WebAuthConfig":
        env = os.environ if env is None else env
        return cls(
            public_base_url=env.get("MWP_PUBLIC_BASE_URL", "http://localhost:8080").rstrip("/"),
            google_client_id=env.get("MWP_GOOGLE_CLIENT_ID", GOOGLE_CLIENT_ID),
            google_client_secret=env.get("MWP_GOOGLE_OAUTH_CLIENT_SECRET", ""),
            ms_client_id=env.get("MWP_MS_CLIENT_ID", MS_CLIENT_ID),
            ms_client_secret=env.get("MWP_MS_OAUTH_CLIENT_SECRET", ""),
            ms_tenant=env.get("MWP_MS_TENANT", MS_TENANT),
            # With no secret set (local dev), sessions use an ephemeral
            # key: sign-in works, but a server restart signs everyone
            # out. Production must set MWP_SESSION_SECRET.
            session_secret=env.get("MWP_SESSION_SECRET", "") or secrets.token_hex(32),
            accounts_db=Path(env.get("MWP_ACCOUNTS_DB", "accounts.db")),
            workspaces_dir=Path(env.get("MWP_WORKSPACES_DIR", "workspaces")),
            company_template=_REPO_ROOT / "examples" / "company.yaml",
            worker_api_base=env.get("MWP_WORKER_API_BASE", "").rstrip("/"),
            worker_api_token=env.get("MWP_WORKER_API_TOKEN", ""),
            pilot_business_name=env.get("MWP_PILOT_BUSINESS_NAME", "").strip(),
            pilot_business_id=env.get("MWP_PILOT_BUSINESS_ID", "").strip(),
            import_key=env.get("MWP_IMPORT_KEY", ""),
            stripe_secret_key=env.get("STRIPE_SECRET_KEY", ""),
            stripe_webhook_secret=env.get("STRIPE_WEBHOOK_SECRET", ""),
            stripe_price_workpal=env.get("STRIPE_PRICE_WORKPAL", ""),
            stripe_price_team=env.get("STRIPE_PRICE_TEAM", ""),
            composio_google=str(env.get("MWP_COMPOSIO_GOOGLE", "")).strip() == "1",
            composio_apps=str(env.get("MWP_COMPOSIO_APPS", "")).strip() == "1",
            slack_events=str(env.get("MWP_SLACK_EVENTS", "")).strip() == "1",
            slack_signing_secret=env.get("MWP_SLACK_SIGNING_SECRET", ""),
            brief_questions=str(env.get("MWP_BRIEF_QUESTIONS", "")).strip() == "1",
            routines=str(env.get("MWP_ROUTINES", "")).strip() == "1",
            own_caller_id=str(env.get("MWP_OWN_CALLER_ID", "")).strip() == "1",
            recall_webhook_token=env.get("MWP_RECALL_WEBHOOK_TOKEN", ""),
            multi_business=str(env.get("MWP_MULTI_BUSINESS", "")).strip() == "1",
            shared_line_pin=str(env.get("MWP_SHARED_LINE_PIN", "")).strip() == "1",
        )

    def worker_mappings(self) -> list[WorkerApiMapping]:
        """The configured business → worker-API mappings (WP30, WP50).

        Today the environment describes at most one: the pilot's,
        keyed by MWP_PILOT_BUSINESS_ID. No base URL, no token, or no
        business id means no mapping at all — the queue routes then
        answer ``wired: false`` for every owner (fail closed).
        """
        if not self.worker_api_base or not self.worker_api_token:
            return []
        if not self.pilot_business_id:
            return []
        return [
            WorkerApiMapping(
                base_url=self.worker_api_base,
                token=self.worker_api_token,
                business_id=self.pilot_business_id,
            )
        ]

    def deployment_mapping(self) -> WorkerApiMapping | None:
        """The deployment's worker road, independent of any owner.

        Provisioning and the token relay need the worker whichever
        business asks; the worker decides by the id inside the record.
        """
        if not self.worker_api_base or not self.worker_api_token:
            return None
        return WorkerApiMapping(
            base_url=self.worker_api_base, token=self.worker_api_token
        )

    def mapping_warnings(self) -> list[str]:
        """Operator-facing lines about the mapping, for the startup log.

        Names variables only, never values, so the lines are safe to
        print in deploy logs.
        """
        warnings_: list[str] = []
        if self.pilot_business_name:
            warnings_.append(
                "MWP_PILOT_BUSINESS_NAME is set but ignored since WP50: owners "
                "are mapped to the worker only by MWP_PILOT_BUSINESS_ID. "
                "Remove it."
            )
        if self.worker_api_base and self.worker_api_token and not self.pilot_business_id:
            warnings_.append(
                "MWP_WORKER_API_BASE and MWP_WORKER_API_TOKEN are set but "
                "MWP_PILOT_BUSINESS_ID is not: no owner is mapped to the worker, "
                "so every app shows wired: false. Set MWP_PILOT_BUSINESS_ID to "
                "the pilot business record's id."
            )
        return warnings_

    def provider(self, name: str) -> Provider:
        if name == "google":
            return Provider(
                name="google",
                client_id=self.google_client_id,
                client_secret=self.google_client_secret,
                authorize_url="https://accounts.google.com/o/oauth2/v2/auth",
                token_url="https://oauth2.googleapis.com/token",
                userinfo_url="https://openidconnect.googleapis.com/v1/userinfo",
            )
        if name == "microsoft":
            base = f"https://login.microsoftonline.com/{self.ms_tenant}/oauth2/v2.0"
            return Provider(
                name="microsoft",
                client_id=self.ms_client_id,
                client_secret=self.ms_client_secret,
                authorize_url=f"{base}/authorize",
                token_url=f"{base}/token",
                userinfo_url="https://graph.microsoft.com/v1.0/me",
            )
        raise AuthError(f"unknown sign-in provider: {name}")

    def redirect_uri(self, provider_name: str) -> str:
        return f"{self.public_base_url}/auth/{provider_name}/callback"


# ---------------------------------------------------------------------------
# Provider HTTP (the two injectable seams the tests fake)


def http_post_form(url: str, form: dict[str, str]) -> dict:
    """POST a form, return the JSON body. Raises AuthError on failure."""
    body = urllib.parse.urlencode(form).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception as exc:  # HTTPError, URLError, bad JSON
        raise AuthError(f"token exchange with {url} failed: {exc.__class__.__name__}") from exc


def http_get_json(url: str, access_token: str) -> dict:
    """GET JSON with a bearer token. Raises AuthError on failure."""
    req = urllib.request.Request(
        url, headers={"Authorization": f"Bearer {access_token}"}, method="GET"
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        raise AuthError(f"profile read from {url} failed: {exc.__class__.__name__}") from exc


# ---------------------------------------------------------------------------
# The worker workspace API client (WP30)
#
# The voice worker serves its workspace (queue, latest scan, gateway
# approvals) over a small internal HTTP API on Railway's private
# network, gated by a shared secret. This client is the web service's
# only road to it. The HTTP call sits behind one injectable seam
# (``worker_http_json``) that the tests fake, exactly like the OAuth
# provider calls above.

WORKER_API_TIMEOUT_SECONDS = 5.0
# WP82c-carrier: provisioning may wire a phone number through LiveKit
# (several API calls), so it gets longer than the default.
WORKER_PROVISION_TIMEOUT_SECONDS = 30.0
# WP63: an approval runs the action inside the same request (a send, or
# a calendar insert, maybe after a token refresh). Five seconds cut the
# first live approval off mid-run, and the app then said "nothing was
# sent" while the worker was still working. Approvals get a minute.
WORKER_APPROVE_TIMEOUT_SECONDS = 60.0

# WP47: the starter job kinds the app can start. The worker's
# jobs.JOB_KINDS is the same list; the web validates against its
# own copy first so an unknown kind is a plain 400 here and never
# reaches the worker.
JOB_KINDS = ("inbox_triage", "day_brief", "invoice_chase", "tomorrow_prep")


class WorkerApiUnreachable(Exception):
    """The worker's workspace API did not answer (or answered nonsense)."""


WORKER_BUSINESS_HEADER = "X-MWP-Business-Id"


def worker_http_json(
    method: str, url: str, token: str, body: dict | None, timeout: float,
    *, business_id: str | None = None,
) -> tuple[int, dict]:
    """One JSON call to the worker API. Returns (status, payload).

    A non-2xx status is still a *response* — the worker's 401/404/409
    payloads are part of the contract and are returned, not raised.
    Only a transport failure (no answer, a timeout, a body that is
    not a JSON object) raises WorkerApiUnreachable: the caller must
    never mistake silence for data.
    """
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            **({WORKER_BUSINESS_HEADER: business_id} if business_id else {}),
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status, raw = resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        status, raw = exc.code, exc.read()
    except Exception as exc:  # URLError, timeout, connection refused
        raise WorkerApiUnreachable(
            f"worker API {method} {url} did not answer: {exc.__class__.__name__}"
        ) from exc
    try:
        payload = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise WorkerApiUnreachable(
            f"worker API {method} {url} answered with a non-JSON body"
        ) from exc
    if not isinstance(payload, dict):
        raise WorkerApiUnreachable(
            f"worker API {method} {url} answered with a non-object body"
        )
    return status, payload


class WorkerApiClient:
    """Calls one worker's workspace API through the injectable seam.

    WP82a-3: a client built for a business carries that business's id
    on every call it makes (the worker's ``X-MWP-Business-Id``). It is
    set once, here, by the server, never per call and never from the
    browser, so no call site can forget it: a worker whose
    multi-business switch is off would otherwise answer a call with no
    id from the pilot's workspace.
    """

    def __init__(
        self,
        mapping: WorkerApiMapping,
        *,
        http_json: Callable[..., tuple[int, dict]] | None = None,
        timeout: float = WORKER_API_TIMEOUT_SECONDS,
        business_id: str | None = None,
    ) -> None:
        self._base = mapping.base_url.rstrip("/")
        self._token = mapping.token
        self._http = http_json or worker_http_json
        self._timeout = timeout
        self.business_id = business_id or None

    def _call(
        self,
        method: str,
        path: str,
        body: dict | None = None,
        *,
        timeout: float | None = None,
    ) -> tuple[int, dict]:
        args = (
            method,
            f"{self._base}{path}",
            self._token,
            body,
            self._timeout if timeout is None else timeout,
        )
        if self.business_id:
            return self._http(*args, business_id=self.business_id)
        return self._http(*args)

    def queue(self) -> tuple[int, dict]:
        return self._call("GET", "/internal/queue")

    def scan(self) -> tuple[int, dict]:
        return self._call("GET", "/internal/scan")

    def meetings(self) -> tuple[int, dict]:
        return self._call("GET", "/internal/meetings")

    def approve(
        self, action_id: str, readback_confirmed: bool, pin: str | None = None
    ) -> tuple[int, dict]:
        quoted = urllib.parse.quote(action_id, safe="")
        body: dict = {"readback_confirmed": readback_confirmed}
        if pin:
            # WP44: the app collects the owner's PIN for a critical
            # item and the worker judges it against the same hash
            # the phone gate uses. The PIN rides this one request;
            # it is never stored here or logged.
            body["pin"] = pin
        return self._call(
            "POST",
            f"/internal/queue/{quoted}/approve",
            body,
            timeout=max(self._timeout, WORKER_APPROVE_TIMEOUT_SECONDS),
        )

    def provision(self, payload: dict) -> tuple[int, dict]:
        """WP44: register + create this business on the worker."""
        return self._call("POST", "/internal/provision", payload,
                          timeout=WORKER_PROVISION_TIMEOUT_SECONDS)

    def own_number(self, action: str, body: dict) -> tuple[int, dict]:
        """WP82c-8: the owner's own number (status, start, verify, remove)."""
        return self._call("POST", f"/internal/own-number/{action}", body)

    def calls_gate(self, body: dict) -> tuple[int, dict]:
        """WP82c-4c: a plan went live (calls on) or ended (calls off)."""
        return self._call("POST", "/internal/calls-gate", body)

    def release_phone_line(self, body: dict) -> tuple[int, dict]:
        """WP82c-2: a plan ended; the worker gives the number back."""
        return self._call("POST", "/internal/phone-line/release", body,
                          timeout=WORKER_PROVISION_TIMEOUT_SECONDS)

    def import_google_token(self, record: dict) -> tuple[int, dict]:
        """WP44: deliver a consented Google token record to the worker."""
        return self._call("POST", "/internal/google-token", record)

    def reject(self, action_id: str) -> tuple[int, dict]:
        quoted = urllib.parse.quote(action_id, safe="")
        return self._call("POST", f"/internal/queue/{quoted}/reject", {})

    def revise(self, action_id: str, fields: dict) -> tuple[int, dict]:
        """WP79b-3b: change a waiting app item before the yes."""
        quoted = urllib.parse.quote(action_id, safe="")
        # The worker reads the app again to plan the change (several calls),
        # so this gets the approval's minute, not five seconds: a timeout here
        # would tell the owner "nothing changed" while the worker finished.
        return self._call(
            "POST",
            f"/internal/queue/{quoted}/revise",
            {"fields": fields},
            timeout=max(self._timeout, WORKER_APPROVE_TIMEOUT_SECONDS),
        )

    def edit_options(self, action_id: str) -> tuple[int, dict]:
        """WP79d-1b-2: the Edit form's pick lists (the worker reads the app)."""
        quoted = urllib.parse.quote(action_id, safe="")
        return self._call("POST", f"/internal/queue/{quoted}/options", {},
                          timeout=max(self._timeout, WORKER_APPROVE_TIMEOUT_SECONDS))

    def save_email(self, action_id: str) -> tuple[int, dict]:
        """WP79d-1d: queue saving a sent invoice's typed address (the worker reads the app)."""
        quoted = urllib.parse.quote(action_id, safe="")
        return self._call("POST", f"/internal/queue/{quoted}/save_email", {},
                          timeout=max(self._timeout, WORKER_APPROVE_TIMEOUT_SECONDS))

    def get_settings(self) -> tuple[int, dict]:
        return self._call("GET", "/internal/settings")

    def update_settings(self, fields: dict) -> tuple[int, dict]:
        return self._call("POST", "/internal/settings", fields)

    def set_pin_hash(
        self, pin_hash: str, current_pin: str | None = None
    ) -> tuple[int, dict]:
        """WP45: deliver a new call-PIN hash to the worker.

        The new PIN rides only as its hash. WP51: changing a PIN that
        is already set needs the current one, and the worker judges
        it with its own PinGate (so failures count against the
        account-wide lock) — it rides this one request, exactly as
        an approval's PIN does, and is never stored or logged here.
        """
        body: dict = {"pin_hash": pin_hash}
        if current_pin:
            body["current_pin"] = current_pin
        return self._call("POST", "/internal/pin", body)

    def verify_pin(self, pin: str) -> tuple[int, dict]:
        """WP82a-3b: check this business's PIN for another business's setup.

        Judged by this workspace's own PinGate (its failure count and
        lock); nothing is written. The PIN rides this one request and is
        never stored or logged here.
        """
        return self._call("POST", "/internal/pin/verify", {"pin": pin})

    def reset_pin_hash(self, pin_hash: str) -> tuple[int, dict]:
        """WP56: set a new PIN hash after a re-sign-in reset.

        The worker trusts the web tier's re-sign-in (this API is
        reached only with the shared bearer token), sets the hash with
        no current PIN, and clears the PIN lockouts.
        """
        return self._call("POST", "/internal/pin/reset", {"pin_hash": pin_hash})

    def create_job(self, kind: str) -> tuple[int, dict]:
        """WP47: record a starter job on the worker for this workspace."""
        return self._call("POST", "/internal/jobs", {"kind": kind})

    def list_jobs(self) -> tuple[int, dict]:
        """WP47: the workspace's most recent starter jobs."""
        return self._call("GET", "/internal/jobs")

    def voice_session(self, business_id: str | None) -> tuple[int, dict]:
        """An in-app call room for the owner (WP61). Never logged."""
        body = {"business_id": business_id} if business_id else {}
        return self._call("POST", "/internal/voice-session", body)

    def usage(self) -> tuple[int, dict]:
        """WP48: the workspace's usage summary, from its own records."""
        return self._call("GET", "/internal/usage")

    def meeting_chat(self, body: dict) -> tuple[int, dict]:
        """WP71: one chat line from a notes bot (bot id + text only)."""
        return self._call("POST", "/internal/meetings/chat", body)

    def meeting_choice(self, body: dict) -> tuple[int, dict]:
        return self._call("POST", "/internal/meetings/choice", body)

    def brief_questions(self) -> tuple[int, dict]:
        """WP79c: the owner's own brief questions and the reads for them."""
        return self._call("GET", "/internal/brief-questions")

    def change_brief_questions(self, body: dict) -> tuple[int, dict]:
        # WP79c: adding runs the read and one model turn now; allow it
        # the approve time, so a slow check is never a false "failed".
        return self._call("POST", "/internal/brief-questions", body,
                          timeout=max(self._timeout, WORKER_APPROVE_TIMEOUT_SECONDS))

    def routines(self) -> tuple[int, dict]:
        """WP79e-1: the owner's routines and any drafts waiting from a run."""
        return self._call("GET", "/internal/routines")

    def change_routines(self, body: dict) -> tuple[int, dict]:
        """WP79e-1: preview, create, pause, resume or remove one routine."""
        return self._call("POST", "/internal/routines", body)

    def approve_run(self, body: dict) -> tuple[int, dict]:
        """WP79e-1: one yes for the named drafts of one run. Each item is
        sent in turn, so allow the approve time per item."""
        count = len(body.get("ids") or []) or 1
        return self._call("POST", "/internal/routines/approve-run", body,
                          timeout=max(self._timeout, WORKER_APPROVE_TIMEOUT_SECONDS) * min(count, 10))

    def meeting_ask(self, body: dict) -> tuple[int, dict]:
        # WP71b: a search plus one model turn; allow it the time.
        return self._call("POST", "/internal/meetings/ask", body, timeout=45)

    def meeting_note(self, key: str) -> tuple[int, dict]:
        quoted = urllib.parse.quote(key, safe="")
        return self._call("GET", f"/internal/meetings/note?key={quoted}")

    def slack_event(self, body: dict) -> tuple[int, dict]:
        """WP70a: one checked, slimmed Slack event for the worker."""
        return self._call("POST", "/internal/slack/event", body)

    def support_reconnect(self, body: dict) -> tuple[int, dict]:
        """WP81: record the owner's ask for support to reconnect a
        Google connection in the workspace, as a reconnect card."""
        return self._call("POST", "/internal/support/reconnect", body)

    def composio(self, step: str, body: dict) -> tuple[int, dict]:
        """WP78b: link, confirm, status or disconnect one business's
        Composio Google connection. The business id rides in the body."""
        return self._call("POST", f"/internal/composio/{step}", body)

    def connected_app(self, step: str, body: dict) -> tuple[int, dict]:
        """WP79a: link, confirm, status or disconnect one of a business's
        own apps (QuickBooks first). The business id rides in the body."""
        return self._call("POST", f"/internal/composio-apps/{step}", body)


def normalize_profile(provider_name: str, raw: dict) -> dict:
    """A provider profile as {subject, email, name}."""
    if provider_name == "google":
        subject, email, name = raw.get("sub"), raw.get("email"), raw.get("name")
    elif provider_name == "microsoft":
        subject = raw.get("id")
        email = raw.get("mail") or raw.get("userPrincipalName")
        name = raw.get("displayName")
    else:
        raise AuthError(f"unknown sign-in provider: {provider_name}")
    if not subject or not email:
        raise AuthError(f"the {provider_name} profile came back without an id or email")
    return {"subject": str(subject), "email": str(email), "name": str(name or "")}


# ---------------------------------------------------------------------------
# The accounts store

# WP82a-1: businesses one account may hold (the first plus further ones).
MAX_BUSINESSES_PER_ACCOUNT = 5
# The only business id shape the store accepts for a further business: the
# id becomes a workspace directory name, so it must never carry a path.
BUSINESS_ID_RE = re.compile(r"biz_[0-9a-f]{32}")


def new_business_record(
    *, business_id: str, business_name: str, workspace_root: str, owner_name: str
) -> dict:
    """A BusinessRecord-shaped dict (worker registry shape) plus plan.

    Mirrors voice/mwp_voice/business_registry.py's BusinessRecord field
    for field; ``plan`` is the one addition (default "free"), to be
    added to the worker-side record as a follow-up.
    """
    return {
        "business_id": business_id,
        "business_name": business_name,
        "workspace_root": workspace_root,
        "owner_phone": "",
        "assistant_name": "Pal",
        "owner_name": owner_name,
        "number": "",
        "caller_id": "",
        "timezone": "America/New_York",
        "morning_time": "",
        "quiet_start": "",
        "quiet_end": "",
        "urgent_limit": None,
        "followup_gap_hours": None,
        "followup_cap": None,
        "plan": "free",
        # WP32: the Stripe billing state (web_billing.py). ``plan``
        # above stays the app's source of truth and moves only on a
        # verified webhook; this section carries Stripe's ids and
        # the subscription's own state beside it.
        "billing": {
            "stripe_customer_id": None,
            "stripe_subscription_id": None,
            "billing_status": "none",
            "trial_end": None,
            "current_period_end": None,
        },
    }


class AccountStore:
    """Owners and their businesses in one SQLite database.

    A fresh database (or a fresh, empty Railway volume) is fine: the
    tables are created on open and the parent directory on demand.
    """

    def __init__(self, db_path: Path | str) -> None:
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # WP82c-2: re-entrant, so update_business_keys re-reads and saves
        # under one hold.
        self._lock = threading.RLock()
        self._pin = threading.local()  # WP82a-3: see pin_business
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS owners (
                    id TEXT PRIMARY KEY,
                    provider TEXT NOT NULL,
                    provider_subject TEXT NOT NULL,
                    email TEXT NOT NULL,
                    name TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    UNIQUE (provider, provider_subject)
                );
                CREATE TABLE IF NOT EXISTS businesses (
                    owner_id TEXT PRIMARY KEY REFERENCES owners (id),
                    record TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS extra_businesses (
                    business_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL REFERENCES owners (id),
                    record TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS extra_businesses_by_owner
                    ON extra_businesses (owner_id, created_at);
                """
            )
            # WP82a-1: an account's FIRST business stays in ``businesses``
            # (one row per owner, the store of record it always was), so
            # code from before WP82 reads and writes it unchanged and a
            # revert and redeploy can never roll its billing, PIN or
            # provisioning back. Only further businesses live in
            # ``extra_businesses``; old code ignores them (hidden, kept).
            self._add_owner_column(conn, "active_business_id", "TEXT")
            # WP52: the server-side session version. A database from
            # before WP52 gains the column at 0, which is exactly the
            # version an unversioned cookie counts as, so nobody is
            # signed out by the upgrade.
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(owners)")}
            if "session_version" not in columns:
                try:
                    conn.execute(
                        "ALTER TABLE owners ADD COLUMN session_version "
                        "INTEGER NOT NULL DEFAULT 0"
                    )
                except sqlite3.OperationalError:
                    # Another process (an overlapping deploy, a CLI)
                    # added it first; only a still-missing column is
                    # a real failure.
                    columns = {
                        row["name"] for row in conn.execute("PRAGMA table_info(owners)")
                    }
                    if "session_version" not in columns:
                        raise

    @staticmethod
    def _add_owner_column(conn: sqlite3.Connection, name: str, decl: str) -> None:
        """Add one owners column if missing; tolerant of a racing deploy."""
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(owners)")}
        if name in columns:
            return
        try:
            conn.execute(f"ALTER TABLE owners ADD COLUMN {name} {decl}")
        except sqlite3.OperationalError:
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(owners)")}
            if name not in columns:
                raise

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    def get_owner(self, provider: str, subject: str) -> dict | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM owners WHERE provider = ? AND provider_subject = ?",
                (provider, subject),
            ).fetchone()
        return dict(row) if row else None

    def get_owner_by_id(self, owner_id: str) -> dict | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM owners WHERE id = ?", (owner_id,)
            ).fetchone()
        return dict(row) if row else None

    def session_version(self, owner_id: str) -> int | None:
        """The owner's current session version (WP52); None if unknown."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT session_version FROM owners WHERE id = ?", (owner_id,)
            ).fetchone()
        return int(row["session_version"]) if row else None

    def bump_session_version(self, owner_id: str) -> None:
        """End every session this owner holds, on every device (WP52)."""
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE owners SET session_version = session_version + 1 WHERE id = ?",
                (owner_id,),
            )

    def count_businesses(self) -> int:
        with self._connect() as conn:
            first = conn.execute("SELECT COUNT(*) AS n FROM businesses").fetchone()
            extra = conn.execute("SELECT COUNT(*) AS n FROM extra_businesses").fetchone()
        return int(first["n"]) + int(extra["n"])

    # -- several businesses per account (WP82a-1) ---------------------------
    # The store only. Nothing here is reachable from a route until
    # WP82a-3, behind MWP_MULTI_BUSINESS; ``get_business`` still returns
    # the account's first business, exactly as before.

    def businesses_for(self, owner_id: str) -> list[dict]:
        """Every business this account holds: the first, then the rest in
        the order they were added."""
        out: list[dict] = []
        with self._connect() as conn:
            first = conn.execute(
                "SELECT record FROM businesses WHERE owner_id = ?", (owner_id,)
            ).fetchone()
            rest = conn.execute(
                "SELECT record FROM extra_businesses WHERE owner_id = ?"
                " ORDER BY created_at, rowid",
                (owner_id,),
            ).fetchall()
        for row in ([first] if first else []) + list(rest):
            try:
                out.append(json.loads(row["record"]))
            except ValueError:
                import logging

                logging.getLogger(__name__).warning(
                    "accounts store: a business record could not be read; skipped")
                continue
        return out

    def business_by_id(self, owner_id: str, business_id: str) -> dict | None:
        """This account's business with this id, or None (never another
        account's, whatever the id)."""
        if not owner_id or not business_id:
            return None
        for record in self.businesses_for(owner_id):
            if record.get("business_id") == business_id:
                return record
        return None

    def add_business(self, owner_id: str, business: dict, *, created_at: str) -> bool:
        """Add a further business to an account. False when the account is
        unknown, the id is missing or taken, or the account is at its cap."""
        business_id = business.get("business_id") if isinstance(business, dict) else None
        if not isinstance(business_id, str) or not BUSINESS_ID_RE.fullmatch(business_id):
            return False
        with self._lock, self._connect() as conn:
            if not conn.execute("SELECT 1 FROM owners WHERE id = ?", (owner_id,)).fetchone():
                return False
            if self._business_id_taken(conn, business_id):
                return False
            first = conn.execute(
                "SELECT COUNT(*) AS n FROM businesses WHERE owner_id = ?", (owner_id,)
            ).fetchone()
            rest = conn.execute(
                "SELECT COUNT(*) AS n FROM extra_businesses WHERE owner_id = ?", (owner_id,)
            ).fetchone()
            if int(first["n"]) + int(rest["n"]) >= MAX_BUSINESSES_PER_ACCOUNT:
                return False
            conn.execute(
                "INSERT INTO extra_businesses (business_id, owner_id, record, created_at)"
                " VALUES (?, ?, ?, ?)",
                (business_id, owner_id, json.dumps(business), created_at),
            )
        return True

    @staticmethod
    def _business_id_taken(conn: sqlite3.Connection, business_id: str) -> bool:
        if conn.execute(
            "SELECT 1 FROM extra_businesses WHERE business_id = ?", (business_id,)
        ).fetchone():
            return True
        for row in conn.execute("SELECT record FROM businesses").fetchall():
            try:
                if json.loads(row["record"]).get("business_id") == business_id:
                    return True
            except ValueError:
                continue
        return False

    def active_business_id(self, owner_id: str) -> str | None:
        """The business this account last switched to; the first business
        when none is set, or when the stored one is no longer this
        account's (which is then cleared)."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT active_business_id FROM owners WHERE id = ?", (owner_id,)
            ).fetchone()
        if row is None:
            return None
        held = self.businesses_for(owner_id)
        ids = [b.get("business_id") for b in held if b.get("business_id")]
        stored = row["active_business_id"]
        if stored and stored in ids:
            return stored
        if stored:
            with self._lock, self._connect() as conn:
                conn.execute(
                    "UPDATE owners SET active_business_id = NULL WHERE id = ?"
                    " AND active_business_id = ?",
                    (owner_id, stored),
                )
        return ids[0] if ids else None

    def set_active_business(self, owner_id: str, business_id: str) -> bool:
        """Switch the account to one of its own businesses; False otherwise."""
        if self.business_by_id(owner_id, business_id) is None:
            return False
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE owners SET active_business_id = ? WHERE id = ?",
                (business_id, owner_id),
            )
        return True

    # WP82a-3: the business this request acts for. The web pins it once
    # at the start of a signed-in request (serve_web's dispatcher) and
    # clears it in a finally, so every ``get_business`` during that
    # request (the wizard, settings, billing, the worker calls) answers
    # for that one business, and a switch in another tab mid-request
    # cannot move it. The pin answers only for its own account: any
    # other owner id gets that owner's first business, as before.

    def pin_business(self, owner_id: str, business_id: str) -> None:
        self._pin.value = (owner_id, business_id)

    def clear_pin(self) -> None:
        self._pin.value = None

    def pinned_business_id(self, owner_id: str) -> str | None:
        held = getattr(self._pin, "value", None)
        if held and held[0] == owner_id:
            return held[1]
        return None

    def get_business(self, owner_id: str) -> dict | None:
        pinned = self.pinned_business_id(owner_id)
        if pinned:
            return self.business_by_id(owner_id, pinned)
        with self._connect() as conn:
            row = conn.execute(
                "SELECT record FROM businesses WHERE owner_id = ?", (owner_id,)
            ).fetchone()
        return json.loads(row["record"]) if row else None

    def find_business_by_stripe_customer(
        self, customer_id: str
    ) -> tuple[str, dict] | None:
        """(owner_id, record) whose billing names this Stripe customer.

        The webhook's road back to a record (WP32): Stripe events
        carry the customer id, not the owner. The store is small (one
        row per owner), so a scan is the honest lookup; records
        written before WP32 have no billing section and never match.
        """
        if not customer_id:
            return None
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT owner_id, record FROM businesses"
                " UNION ALL SELECT owner_id, record FROM extra_businesses"
            ).fetchall()
        for row in rows:
            try:
                record = json.loads(row["record"])
            except ValueError:
                continue
            billing = record.get("billing")
            if (
                isinstance(billing, dict)
                and billing.get("stripe_customer_id") == customer_id
            ):
                return row["owner_id"], record
        return None

    def update_business_keys(self, owner_id: str, business_id: str, merge) -> dict | None:
        """WP82c-2: change only some keys of a business, on its latest
        record. ``merge(current)`` returns the keys to set (or nothing). A
        slow request can then never write back a whole stale record over a
        change made meanwhile (a plan ending, a number released)."""
        with self._lock:
            current = self.business_by_id(owner_id, business_id)
            if current is None:
                return None
            changes = merge(current) or {}
            if changes:
                current.update(changes)
                self.save_business(owner_id, current)
            return current

    def all_owner_ids(self) -> list[str]:
        with self._connect() as conn:
            return [row["id"] for row in conn.execute("SELECT id FROM owners").fetchall()]

    def save_business(self, owner_id: str, business: dict) -> None:
        """Replace one of an owner's business records (the wizard's writes).

        WP82a-1: written where it lives, by its business id and this owner
        together. A record naming a business this account does not hold is
        refused (ValueError) rather than written over the first business.
        """
        business_id = business.get("business_id") if isinstance(business, dict) else None
        payload = json.dumps(business)
        with self._lock, self._connect() as conn:
            if business_id:
                cur = conn.execute(
                    "UPDATE extra_businesses SET record = ?"
                    " WHERE business_id = ? AND owner_id = ?",
                    (payload, business_id, owner_id),
                )
                if cur.rowcount:
                    return
                first = conn.execute(
                    "SELECT record FROM businesses WHERE owner_id = ?", (owner_id,)
                ).fetchone()
                if first is not None:
                    try:
                        first_id = json.loads(first["record"]).get("business_id")
                    except ValueError:
                        # A damaged first record is never written over by a
                        # record naming some business.
                        raise ValueError("this account's first business can't be read")
                    if first_id and first_id != business_id:
                        raise ValueError("that business is not this account's")
            conn.execute(
                "UPDATE businesses SET record = ? WHERE owner_id = ?",
                (payload, owner_id),
            )

    def create_owner_with_business(self, owner: dict, business: dict) -> None:
        with self._lock, self._connect() as conn:
            business_id = business.get("business_id") if isinstance(business, dict) else None
            if business_id and self._business_id_taken(conn, business_id):
                # WP82a-1: ids are unique across both tables and accounts.
                raise ValueError("that business id is already taken")
            conn.execute(
                "INSERT INTO owners (id, provider, provider_subject, email, name, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (
                    owner["id"],
                    owner["provider"],
                    owner["provider_subject"],
                    owner["email"],
                    owner["name"],
                    owner["created_at"],
                ),
            )
            conn.execute(
                "INSERT INTO businesses (owner_id, record) VALUES (?, ?)",
                (owner["id"], json.dumps(business)),
            )


# ---------------------------------------------------------------------------
# OAuth state and session cookies


class StateStore:
    """Single-use OAuth state tokens, ten-minute life, in memory.

    WP56: a state carries its purpose — an ordinary sign-in, or a PIN
    reset bound to the signed-in owner who started it — so a reset
    round trip can never be replayed as a sign-in, or the other way.
    """

    def __init__(self) -> None:
        self._states: dict[str, tuple[str, float, str, str | None]] = {}
        self._lock = threading.Lock()

    def issue(
        self, provider_name: str, purpose: str = "sign_in", owner_id: str | None = None
    ) -> str:
        state = secrets.token_urlsafe(32)
        with self._lock:
            self._states[state] = (
                provider_name, time.time() + STATE_TTL_SECONDS, purpose, owner_id
            )
        return state

    def consume_entry(self, state: str | None, provider_name: str) -> dict | None:
        """The state's purpose and owner, once; None if unknown or stale."""
        if not state:
            return None
        with self._lock:
            entry = self._states.pop(state, None)
        if entry is None:
            return None
        provider, expires, purpose, owner_id = entry
        if provider != provider_name or time.time() > expires:
            return None
        return {"purpose": purpose, "owner_id": owner_id}

    def purpose_of(self, state: str | None) -> str | None:
        """The purpose of a live state without spending it (WP56).

        Lets the callback route a reset's failures (a cancel at the
        provider arrives with no code) back into the app, instead of
        a plain error page.
        """
        if not state:
            return None
        with self._lock:
            entry = self._states.get(state)
        return entry[2] if entry else None

    def discard(self, state: str | None) -> None:
        if state:
            with self._lock:
                self._states.pop(state, None)

    def consume(self, state: str | None, provider_name: str) -> bool:
        entry = self.consume_entry(state, provider_name)
        return entry is not None and entry["purpose"] == "sign_in"


class PinResetRefused(AuthError):
    """WP56: a PIN-reset round trip that did not prove the owner.

    ``why`` is a short machine reason the app turns into the owner's
    words: ``account`` (a different account signed in), ``cancelled``
    (the owner backed out at the provider), ``expired`` (the round
    trip's state was stale or already used), ``session`` (this browser
    is no longer signed in as the owner who started it).
    """

    def __init__(self, why: str) -> None:
        super().__init__(f"PIN reset refused: {why}")
        self.why = why


# The support contact the app shows (CEO, 2026-12-03): one address and
# a one-business-day reply.
SUPPORT_EMAIL = "support@jobos.us"

PIN_RESET_COOKIE = "mwp_pin_reset"
PIN_RESET_TTL_SECONDS = 10 * 60


class PinResetGrants:
    """WP56: single-use PIN-reset grants, ten-minute life, in memory.

    A grant is issued only after the owner has signed in again with
    the same provider account (see AuthService.complete_callback); it
    is bound to that owner and lets exactly one new PIN be set without
    the old one. It rides an HttpOnly cookie scoped to the reset route,
    never a URL. A restart drops every grant — the owner signs in again.
    """

    def __init__(self) -> None:
        self._grants: dict[str, tuple[str, float, str]] = {}
        self._lock = threading.Lock()

    def issue(self, owner_id: str, now: float | None = None, *,
              business_id: str | None = None) -> str:
        grant = secrets.token_urlsafe(32)
        now = time.time() if now is None else now
        with self._lock:
            self._grants[grant] = (owner_id, now + PIN_RESET_TTL_SECONDS, business_id or "")
        return grant

    def consume(self, grant: str | None, owner_id: str, now: float | None = None, *,
                business_id: str | None = None) -> bool:
        """WP82a-3: a grant issued in one business never resets another's PIN."""
        if not grant:
            return False
        now = time.time() if now is None else now
        with self._lock:
            entry = self._grants.pop(grant, None)
        if entry is None:
            return False
        bound, expires, bound_business = entry
        return (hmac.compare_digest(bound, owner_id) and now <= expires
                and hmac.compare_digest(bound_business, business_id or ""))


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def make_session_value(
    owner_id: str, secret: str, *, now: float | None = None, version: int = 0
) -> str:
    """A signed session cookie value: owner, expiry, session version.

    WP52: the version is signed in, as ``v<n>``, so signing out (which
    bumps the owner's server-side version) ends this cookie everywhere
    even though it has not expired.
    """
    exp = int(now if now is not None else time.time()) + SESSION_TTL_SECONDS
    payload = f"{owner_id}.{exp}.v{int(version)}"
    sig = hmac.new(secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).digest()
    return f"{payload}.{_b64encode(sig)}"


def read_session(
    value: str | None, secret: str, *, now: float | None = None
) -> tuple[str, int] | None:
    """(owner id, session version) for a valid cookie value, else None.

    A cookie from before WP52 carries no version and counts as v0, so
    the upgrade signs no one out; the first sign-out ends it too.
    """
    if not value:
        return None
    try:
        parts = value.split(".")
        if len(parts) == 4:
            owner_id, exp_text, version_text, sig_text = parts
            if not version_text.startswith("v"):
                return None
            version = int(version_text[1:])
            payload = f"{owner_id}.{exp_text}.{version_text}"
        elif len(parts) == 3:
            owner_id, exp_text, sig_text = parts
            version = 0
            payload = f"{owner_id}.{exp_text}"
        else:
            return None
        expected = hmac.new(
            secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256
        ).digest()
        if not hmac.compare_digest(expected, _b64decode(sig_text)):
            return None
        if int(exp_text) < int(now if now is not None else time.time()):
            return None
    except Exception:
        return None
    return owner_id, version


def read_session_value(value: str | None, secret: str, *, now: float | None = None) -> str | None:
    """The owner id in a session cookie value, or None if not valid.

    Signature and expiry only; AuthService.owner_for_session also
    checks the server-side session version (WP52).
    """
    found = read_session(value, secret, now=now)
    return found[0] if found else None


# ---------------------------------------------------------------------------
# The call PIN hash (WP29) — the worker's scheme, copied exactly
#
# The wizard's step 6 collects the owner's call PIN. The worker judges
# PINs on a call with voice/mwp_voice/pin_gate.py (railway-worker
# branch): PBKDF2-HMAC-SHA256, 200,000 iterations, a 16-byte random
# salt, stored as "pbkdf2_sha256$<iterations>$<salt hex>$<digest hex>".
# The two functions below reproduce that scheme byte for byte so a
# hash written here verifies there. If pin_gate's parameters ever
# change, these must change with it — the WP29 tests pin the format.

_PIN_HASH_SCHEME = "pbkdf2_sha256"
_PIN_HASH_ITERATIONS = 200_000
_PIN_SALT_BYTES = 16


def hash_pin(pin: str) -> str:
    """The stored form of a PIN: scheme, iterations, salt, digest."""
    salt = secrets.token_bytes(_PIN_SALT_BYTES)
    digest = hashlib.pbkdf2_hmac("sha256", pin.encode("utf-8"), salt, _PIN_HASH_ITERATIONS)
    return f"{_PIN_HASH_SCHEME}${_PIN_HASH_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_pin_hash(stored: str | None, pin: str) -> bool:
    """Constant-time check of a candidate PIN against a stored hash.

    Mirrors pin_gate.verify_pin_hash: a malformed stored value is
    simply False, never an exception.
    """
    if not stored or not pin:
        return False
    try:
        scheme, iterations, salt_hex, digest_hex = stored.split("$")
        if scheme != _PIN_HASH_SCHEME:
            return False
        candidate = hashlib.pbkdf2_hmac(
            "sha256", pin.encode("utf-8"), bytes.fromhex(salt_hex), int(iterations)
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(candidate.hex(), digest_hex)


# ---------------------------------------------------------------------------
# The service the HTTP handler calls


_FALLBACK_COMPANY_YAML = """\
company:
  name: "{name}"

delivery:
  timezone: "America/New_York"
"""


# WP61: how often one owner may start an in-app voice session. Each
# start opens a LiveKit room and an agent; a tight loop (a stuck tab, a
# script) must not run up speech minutes. In memory, so it resets on a
# deploy, which is fine for the pilot.
VOICE_SESSION_LIMIT = 6
VOICE_SESSION_WINDOW_SECONDS = 10 * 60


class VoiceRateLimit:
    """At most ``limit`` starts per owner in a sliding window."""

    def __init__(
        self,
        limit: int = VOICE_SESSION_LIMIT,
        window: float = VOICE_SESSION_WINDOW_SECONDS,
    ) -> None:
        self._limit = limit
        self._window = window
        self._starts: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def allow(self, owner_id: str, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        with self._lock:
            recent = [t for t in self._starts.get(owner_id, []) if now - t < self._window]
            if len(recent) >= self._limit:
                self._starts[owner_id] = recent
                return False
            recent.append(now)
            self._starts[owner_id] = recent
            return True


class AuthService:
    """The WP28 sign-in flow, independent of the HTTP layer."""

    def __init__(
        self,
        config: WebAuthConfig,
        *,
        http_post: Callable[[str, dict], dict] | None = None,
        http_get: Callable[[str, str], dict] | None = None,
        worker_http: Callable[..., tuple[int, dict]] | None = None,
        stripe_http: Callable[..., tuple[int, dict]] | None = None,
    ) -> None:
        self.config = config
        self.store = AccountStore(config.accounts_db)
        self.states = StateStore()
        self.pin_reset_grants = PinResetGrants()
        self._http_post = http_post or http_post_form
        self._http_get = http_get or http_get_json
        self._worker_http = worker_http
        self.voice_limit = VoiceRateLimit()
        # WP82a-3: adds per account in the last hour (in memory; the cap
        # of 5 is the store's and survives restarts).
        self._adds: dict[str, list[float]] = {}
        self._add_lock = threading.Lock()
        self._round_trips: dict[tuple[str, str], tuple[str, float]] = {}
        # WP82c-2: /api/me phone-line refreshes, per business.
        self._refreshed: dict[str, float] = {}
        self._refresh_lock = threading.Lock()
        # WP32: Stripe billing over the same store (web_billing.py).
        self.billing = BillingService(
            secret_key=config.stripe_secret_key,
            webhook_secret=config.stripe_webhook_secret,
            prices={
                "workpal": config.stripe_price_workpal,
                "team": config.stripe_price_team,
            },
            public_base_url=config.public_base_url,
            store=self.store,
            http=stripe_http,
            on_live=self.plan_live,
            on_ended=self.plan_ended,
        )
        # Boot on a fresh volume must just work: create the roots.
        self.config.workspaces_dir.mkdir(parents=True, exist_ok=True)

    # -- the flow ---------------------------------------------------------

    def authorize_url(self, provider_name: str) -> str:
        provider = self.config.provider(provider_name)
        if not provider.client_secret:
            raise NotConfigured(
                f"{provider_name} sign-in is not configured on this server yet"
            )
        state = self.states.issue(provider_name)
        params = {
            "client_id": provider.client_id,
            "redirect_uri": self.config.redirect_uri(provider_name),
            "response_type": "code",
            "scope": SCOPES,
            "state": state,
        }
        return f"{provider.authorize_url}?{urllib.parse.urlencode(params)}"

    def pin_reset_url(self, owner_id: str) -> str:
        """WP56: the provider sign-in that proves a PIN reset.

        The owner signs in again with the account they signed up with
        (same provider; ``login_hint`` steers to it). Microsoft is
        asked to re-prompt for credentials; Google has no such switch,
        so it shows its account chooser. Either way a stolen app
        session alone cannot finish this: it needs the owner's own
        Google or Microsoft account.
        """
        owner = self.store.get_owner_by_id(owner_id)
        if owner is None:
            raise AuthError("sign in first")
        provider_name = owner["provider"]
        provider = self.config.provider(provider_name)
        if not provider.client_secret:
            raise NotConfigured(
                f"{provider_name} sign-in is not configured on this server yet"
            )
        state = self.states.issue(provider_name, purpose="pin_reset", owner_id=owner_id)
        params = {
            "client_id": provider.client_id,
            "redirect_uri": self.config.redirect_uri(provider_name),
            "response_type": "code",
            "scope": SCOPES,
            "state": state,
            "prompt": "login" if provider_name == "microsoft" else "select_account",
        }
        if owner.get("email"):
            params["login_hint"] = owner["email"]
        return f"{provider.authorize_url}?{urllib.parse.urlencode(params)}"

    def handle_callback(self, provider_name: str, code: str, state: str | None) -> dict:
        """Finish a sign-in; returns the owner row. Raises AuthError."""
        purpose, owner = self.complete_callback(provider_name, code, state)
        if purpose != "sign_in":
            raise AuthError("this sign-in link has expired or was already used")
        return owner

    def complete_callback(
        self, provider_name: str, code: str, state: str | None
    ) -> tuple[str, dict]:
        """Finish a provider round trip: (purpose, owner). Raises AuthError.

        ``sign_in`` finds or creates the owner, as always. ``pin_reset``
        (WP56) creates nothing: the account that signed in must be the
        very owner who started the reset — same provider, same subject
        — or the reset is refused.
        """
        provider = self.config.provider(provider_name)
        if not provider.client_secret:
            raise NotConfigured(
                f"{provider_name} sign-in is not configured on this server yet"
            )
        if not code:
            raise AuthError("the sign-in callback arrived without a code")
        entry = self.states.consume_entry(state, provider_name)
        if entry is None:
            raise AuthError("this sign-in link has expired or was already used")
        token = self._http_post(
            provider.token_url,
            {
                "client_id": provider.client_id,
                "client_secret": provider.client_secret,
                "code": code,
                "redirect_uri": self.config.redirect_uri(provider_name),
                "grant_type": "authorization_code",
            },
        )
        access_token = token.get("access_token")
        if not access_token:
            raise AuthError(f"{provider_name} did not return an access token")
        profile = normalize_profile(
            provider_name, self._http_get(provider.userinfo_url, access_token)
        )
        if entry["purpose"] == "pin_reset":
            owner = self.store.get_owner(provider_name, profile["subject"])
            if owner is None or owner["id"] != entry["owner_id"]:
                raise PinResetRefused("account")
            return "pin_reset", owner
        if entry["purpose"] != "sign_in":
            raise AuthError("this sign-in link has expired or was already used")
        owner = self._find_or_create(provider_name, profile)
        # WP44: sign-in is the provisioning retry point — a business
        # whose wizard finished but whose worker setup has not landed
        # yet gets another try on every sign-in until it does. The
        # attempt never blocks or fails the sign-in. WP82a-3: every
        # business of the account gets its try, each pinned in turn.
        self._attempt_provisioning_all(owner["id"])
        self.retry_releases(owner["id"])  # WP82c-2
        return "sign_in", owner

    PHONE_REFRESH_SECONDS = 5 * 60

    def retry_phone_line(self, owner_id: str, business_id: str) -> None:
        """WP82c-carrier: a plan just went live; claim its number now.
        Never raises: the next sign-in tries again anyway."""
        previous = getattr(self.store._pin, "value", None)
        try:
            self.store.pin_business(owner_id, business_id)
            self._attempt_provisioning(owner_id)
        except Exception:
            pass
        finally:
            self.store._pin.value = previous

    def _attempt_provisioning_all(self, owner_id: str) -> None:
        previous = getattr(self.store._pin, "value", None)
        try:
            for business in self.store.businesses_for(owner_id):
                business_id = business.get("business_id")
                if not business_id:
                    continue
                try:
                    self.store.pin_business(owner_id, business_id)
                    self._attempt_provisioning(owner_id)
                except Exception:
                    pass
        finally:
            self.store._pin.value = previous

    # -- WP82a-3b: round trips finish in the business they started in -----

    ROUND_TRIP_SECONDS = 15 * 60

    def note_round_trip(self, owner_id: str, kind: str, business_id: str) -> None:
        """Record where a round trip started. Two of the same kind started
        in two businesses at once can't be told apart on return, so the
        record becomes a conflict: the next return is refused (and clears
        it), and the owner starts again."""
        now = time.time()
        with self._add_lock:
            held = self._round_trips.get((owner_id, kind))
            if held is not None and held[1] >= now and held[0] != business_id:
                business_id = None  # conflict
            self._round_trips[(owner_id, kind)] = (business_id, now + self.ROUND_TRIP_SECONDS)

    def round_trip_ok(self, owner_id: str, kind: str, active: str) -> bool:
        """True when this return may finish for ``active``.

        Off: always. On: the round trip must have started in the active
        business. One that started before this process (a deploy or
        restart) carries no record: fine with one business, refused with
        two or more, since nobody can say where it began.
        """
        if not self.config.multi_business:
            return True
        with self._add_lock:
            held = self._round_trips.pop((owner_id, kind), None)
        if held is None or held[1] < time.time():
            return len(self.store.businesses_for(owner_id)) <= 1
        return held[0] is not None and held[0] == active

    # -- WP82a-3: several businesses on one account -------------------------

    ADD_BUSINESS_PER_HOUR = 3
    NEW_BUSINESS_NAME = "New business"

    def businesses_view(self, owner_id: str) -> dict:
        """GET /api/businesses: this account's businesses and the active one."""
        out = []
        for record in self.store.businesses_for(owner_id):
            business_id = record.get("business_id")
            if not business_id:
                continue
            out.append({
                "id": business_id,
                "name": record.get("business_name") or self.NEW_BUSINESS_NAME,
                "setup_done": bool((record.get("wizard") or {}).get("wizard_complete")),
            })
        return {"active": self.store.active_business_id(owner_id), "businesses": out}

    @staticmethod
    def _phone_tail(record: dict) -> str:
        """The record's owner phone as digits (the worker registers the same)."""
        raw = record.get("owner_phone") or (record.get("wizard") or {}).get("owner_mobile") or ""
        return "".join(ch for ch in str(raw) if ch.isdigit())

    @staticmethod
    def _same_phone(da: str, db: str) -> bool:
        """The worker's business_registry.numbers_match, on digits."""
        if not da or not db:
            return False
        if da == db:
            return True
        return len(da) >= 10 and len(db) >= 10 and da[-10:] == db[-10:]

    def shared_line(self, owner_id: str, business: dict) -> bool:
        """WP82b-2b: with both switches on, this business's mobile is shared
        with another business on the account (calling in opens locked)."""
        if not (self.config.multi_business and self.config.shared_line_pin):
            return False
        tail = self._phone_tail(business)
        if not tail:
            return False
        same = [r for r in self.store.businesses_for(owner_id)
                if self._same_phone(tail, self._phone_tail(r))]
        return len(same) >= 2

    def call_pin_needed(self, owner_id: str, business: dict) -> bool:
        """WP82b-2b: show "Set a call PIN" (shared line, no PIN yet)."""
        return not business.get("pin_hash") and self.shared_line(owner_id, business)

    def switch_business(self, owner_id: str, payload: object) -> tuple[int, dict]:
        """POST /api/businesses/active: switch to one of this account's own."""
        business_id = payload.get("business_id") if isinstance(payload, dict) else None
        if not isinstance(business_id, str) or not self.store.set_active_business(
                owner_id, business_id):
            return 404, {"error": "unknown_business"}
        return 200, self.businesses_view(owner_id)

    def add_business(self, owner_id: str, current: dict) -> tuple[int, dict]:
        """POST /api/businesses: a new, empty business on this account.

        The server makes the id; nothing is taken from the request. The
        new record starts on Free with its own fresh workspace, and
        carries from the business the owner is in only the owner's name
        and time zone: never its billing (a shared Stripe customer would
        send one business's payments to the other), PIN, provisioning,
        number or setup state.
        """
        held = self.store.businesses_for(owner_id)
        if len(held) >= MAX_BUSINESSES_PER_ACCOUNT:
            return 409, {"error": "business_cap", "cap": MAX_BUSINESSES_PER_ACCOUNT}
        now = time.time()
        with self._add_lock:
            recent = [t for t in self._adds.get(owner_id, []) if now - t < 3600]
            if len(recent) >= self.ADD_BUSINESS_PER_HOUR:
                self._adds[owner_id] = recent
                return 429, {"error": "rate_limited"}
            business_id = f"biz_{uuid.uuid4().hex}"
            workspace = self.config.workspaces_dir / business_id
            try:
                self._create_workspace(workspace, self.NEW_BUSINESS_NAME)
            except OSError:
                return 500, {"error": "add_failed"}
            record = new_business_record(
                business_id=business_id,
                business_name=self.NEW_BUSINESS_NAME,
                workspace_root=str(workspace),
                owner_name=str(current.get("owner_name") or ""),
            )
            if current.get("timezone"):
                record["timezone"] = current["timezone"]
            if not self.store.add_business(
                    owner_id, record, created_at=datetime.now(timezone.utc).isoformat()):
                import shutil

                shutil.rmtree(workspace, ignore_errors=True)  # never an orphan folder
                if len(self.store.businesses_for(owner_id)) >= MAX_BUSINESSES_PER_ACCOUNT:
                    return 409, {"error": "business_cap", "cap": MAX_BUSINESSES_PER_ACCOUNT}
                return 500, {"error": "add_failed"}
            recent.append(now)
            self._adds[owner_id] = recent
        self.store.set_active_business(owner_id, business_id)
        return 200, {"business_id": business_id, "name": self.NEW_BUSINESS_NAME,
                     "wizard_url": "/#/welcome/1"}

    def _find_or_create(self, provider_name: str, profile: dict) -> dict:
        owner = self.store.get_owner(provider_name, profile["subject"])
        if owner is not None:
            return owner
        owner_id = f"own_{uuid.uuid4().hex}"
        business_id = f"biz_{uuid.uuid4().hex}"
        owner_name = profile["name"] or profile["email"]
        # The wizard (audit item 9) collects the real business name;
        # until then the record carries an honest placeholder.
        business_name = (
            f"{profile['name']}'s business" if profile["name"] else "My business"
        )
        workspace = self.config.workspaces_dir / business_id
        self._create_workspace(workspace, business_name)
        owner = {
            "id": owner_id,
            "provider": provider_name,
            "provider_subject": profile["subject"],
            "email": profile["email"],
            "name": profile["name"],
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        business = new_business_record(
            business_id=business_id,
            business_name=business_name,
            workspace_root=str(workspace),
            owner_name=owner_name,
        )
        try:
            self.store.create_owner_with_business(owner, business)
        except sqlite3.IntegrityError:
            # A concurrent first sign-in for the same person won the
            # race; their record is the one that counts.
            existing = self.store.get_owner(provider_name, profile["subject"])
            if existing is not None:
                return existing
            raise
        return owner

    def _create_workspace(self, workspace: Path, business_name: str) -> None:
        workspace.mkdir(parents=True, exist_ok=True)
        company_yaml = workspace / "company.yaml"
        if company_yaml.exists():
            return
        try:
            text = self.config.company_template.read_text(encoding="utf-8")
        except OSError:
            text = _FALLBACK_COMPANY_YAML
        safe_name = business_name.replace('"', "").replace("\n", " ")
        if "Example Consulting Pte Ltd" in text:
            text = text.replace("Example Consulting Pte Ltd", safe_name)
        elif "{name}" in text:
            text = text.replace("{name}", safe_name)
        company_yaml.write_text(text, encoding="utf-8")

    # -- sessions -----------------------------------------------------------

    def session_value_for(self, owner_id: str) -> str:
        version = self.store.session_version(owner_id) or 0
        return make_session_value(owner_id, self.config.session_secret, version=version)

    def sign_out(self, value: str | None) -> bool:
        """End every session of the cookie's owner, everywhere (WP52).

        Only a currently valid cookie can sign its owner out, so a
        stale or forged cookie bumps nothing. True when a sign-out
        happened.
        """
        found = self.owner_for_session(value)
        if found is None:
            return False
        self.store.bump_session_version(found[0]["id"])
        return True

    def owner_for_session(self, value: str | None) -> tuple[dict, dict] | None:
        """(owner, business) for a session cookie value, or None.

        WP52: the cookie's version must match the owner's server-side
        version, so a signed-out cookie is dead even if copied or
        replayed before it expires.
        """
        found = read_session(value, self.config.session_secret)
        if found is None:
            return None
        owner_id, version = found
        owner = self.store.get_owner_by_id(owner_id)
        if owner is None:
            return None
        if int(owner.get("session_version") or 0) != version:
            return None
        business = self.store.get_business(owner_id)
        if business is None:
            return None
        return owner, business

    # -- the setup wizard (WP29) -----------------------------------------
    #
    # The wizard's choices live in the business record under "wizard",
    # and the ones the worker's record shape already names are mirrored
    # onto it: business_name, assistant_name, owner_phone (the owner's
    # mobile), number (the chosen WorkPal number) and pin_hash. The
    # plan is WP44's exception: the wizard's choice is plan_interest
    # and stays in the wizard dict — the record's plan belongs to
    # billing. The mailbox connection itself stays the connector hub's
    # job: the wizard records which mailbox the owner picked
    # (email_provider + email_address), it does not pretend to have
    # connected it. On completion the record is handed to the worker
    # (see _attempt_provisioning below).

    def wizard_state(self, owner_id: str) -> dict:
        """The owner's public wizard state (never the PIN or its hash)."""
        business = self.store.get_business(owner_id)
        if business is None:
            raise AuthError("this account has no business record")
        state = _public_wizard_state(business)
        source = self._setup_source(owner_id, business)
        if source is not None:
            # WP82a-3b: an added business starts from the owner's first
            # set-up business: the owner's own details only, never the
            # business's details, email address, number, jobs, PIN or
            # connections. Nothing is saved until the owner saves a step.
            wizard = business.get("wizard") or {}
            done = source.get("wizard") or {}
            prefill = {k: done[k] for k in _PREFILL_WIZARD_KEYS
                       if done.get(k) and not wizard.get(k)}
            if source.get("timezone"):
                prefill["timezone"] = source["timezone"]
            state["prefill"] = prefill
            state["prefill_from"] = source.get("business_name") or ""
            if source.get("pin_hash"):
                state["same_pin_from"] = {"id": source["business_id"],
                                          "name": source.get("business_name") or ""}
        return state

    def _setup_source(self, owner_id: str, business: dict) -> dict | None:
        """The account's first set-up business, when ``business`` is an
        unfinished other one and the multi-business switch is on."""
        if not self.config.multi_business:
            return None
        if (business.get("wizard") or {}).get("wizard_complete"):
            return None
        for other in self.store.businesses_for(owner_id):
            if (other.get("business_id") and other.get("business_id") != business.get("business_id")
                    and (other.get("wizard") or {}).get("wizard_complete")):
                return other
        return None

    def _judge_same_pin(self, owner_id: str, business: dict, source_id: object,
                        pin: object) -> None:
        """Raise SamePinRefused unless ``pin`` is the source business's PIN.

        WP82a-3b: judged by the source business's OWN PIN gate, so every
        wrong try counts against its failure record and lockout, exactly
        as a PIN change in its Settings would. Nothing on the source is
        written. Never falls back to a weaker check.
        """
        here = business.get("business_name") or "this business"
        source = self._setup_source(owner_id, business)
        if (source is None or not isinstance(source_id, str)
                or source.get("business_id") != source_id or not source.get("pin_hash")):
            raise WizardError("The same PIN can't be used here. Set a new PIN.")
        name = source.get("business_name") or "your other business"
        if (not isinstance(pin, str) or not pin.isascii() or not pin.isdigit()
                or not 6 <= len(pin) <= 12):
            raise WizardError(f"Enter your {name} PIN: 6 to 12 digits.")
        wrong = f"That isn't your {name} PIN. Try again, or set a new PIN."
        locked = (f"Too many wrong tries, so {name} approvals are paused for 30 minutes. "
                  f"Set a new PIN for {here} instead.")
        paused = (f"PIN approvals for {name} are paused to keep your account safe. "
                  f"Set a new PIN for {here} instead.")
        unavailable = (f"Couldn't check your {name} PIN just now. Try again in a moment, "
                       "or set a new PIN.")
        client = self._worker_for(source)
        if client is None:
            if (source.get("provisioning") or {}).get("status") == "done":
                # The worker holds this PIN; its gate is the only judge.
                raise SamePinRefused("unavailable", unavailable)
            with _PIN_CHANGE_LOCK:
                fresh = self.store.business_by_id(owner_id, source_id)
                if fresh is None or not fresh.get("pin_hash"):
                    raise WizardError("The same PIN can't be used here. Set a new PIN.")
                refusal = _record_pin_change_refusal(fresh, pin)
                self.store.save_business(owner_id, fresh)
            if refusal is None:
                return
            if refusal.get("code") == "pin_locked":
                raise SamePinRefused("pin_locked", locked)
            raise SamePinRefused("pin_incorrect", wrong)
        try:
            status, result = client.verify_pin(pin)
        except WorkerApiUnreachable:
            raise SamePinRefused("unavailable", unavailable) from None
        if status == 200 and result.get("verified") is True:
            return
        error = result.get("error") if isinstance(result, dict) else None
        if status == 409 and error == "pin_incorrect":
            raise SamePinRefused("pin_incorrect", wrong)
        if status == 409 and error == "pin_locked":
            if result.get("scope") == "store":
                raise SamePinRefused("pin_paused", paused)
            raise SamePinRefused("pin_locked", locked)
        raise SamePinRefused("unavailable", unavailable)

    def update_wizard(self, owner_id: str, payload: object) -> dict:
        """Validate and merge one wizard update; returns the new state.

        Validation is all-or-nothing: any bad field raises WizardError
        before anything is stored. The PIN, when present, is hashed
        here and only the hash is kept — the raw value never reaches
        the store, a log, or the response.
        """
        business = self.store.get_business(owner_id)
        if business is None:
            raise AuthError("this account has no business record")
        same_as = None
        if isinstance(payload, dict) and "pin_same_as" in payload:
            # WP82a-3b: "use the same PIN as <first business>". Its PIN is
            # 6 to 12 digits (Settings allows 12), judged below.
            payload = dict(payload)
            same_as = (payload.pop("pin_same_as"), payload.pop("pin", None))
            if not self.config.multi_business:
                raise WizardError("The same PIN can't be used here. Set a new PIN.")
        cleaned, pin = _validate_wizard_payload(payload)
        if (pin is not None or same_as is not None) and business.get("pin_hash") and (
                (business.get("wizard") or {}).get("wizard_complete")):
            # A finished business changes its PIN in Settings, where the
            # current PIN is asked; the wizard never replaces it.
            raise WizardError("change your PIN in Settings")
        if same_as is not None:
            # The source business says yes before anything here is merged
            # or saved: a refusal leaves this business exactly as it was.
            self._judge_same_pin(owner_id, business, same_as[0], same_as[1])
            pin = same_as[1]
        wizard = dict(business.get("wizard") or {})
        wizard.update(cleaned)
        if pin is not None:
            business["pin_hash"] = hash_pin(pin)
        # Mirror the fields the worker's record shape already names.
        # WP44: the plan is NOT one of them any more — the wizard's
        # choice stays plan_interest in the wizard dict, and the
        # record's plan moves only through billing (WP32).
        if "business_name" in cleaned:
            business["business_name"] = cleaned["business_name"]
        if "number_choice" in cleaned:
            business["number"] = cleaned["number_choice"]
        if "assistant_name" in cleaned:
            business["assistant_name"] = cleaned["assistant_name"]
        if "owner_mobile" in cleaned:
            business["owner_phone"] = cleaned["owner_mobile"]
        # The call-permission rule is judged on the merged state: a
        # permission granted in an earlier step still needs its mobile.
        if wizard.get("call_permission"):
            digits = sum(ch.isdigit() for ch in wizard.get("owner_mobile", ""))
            if digits < 7:
                raise WizardError(
                    "a mobile number with at least 7 digits is needed "
                    "when WorkPal may call you"
                )
        wizard["wizard_complete"] = _wizard_complete(wizard, business)
        business["wizard"] = wizard
        self.store.save_business(owner_id, business)
        self._sync_company_yaml(business)
        if wizard["wizard_complete"]:
            # WP44: a finished wizard provisions its business on the
            # worker. A failure never fails the wizard save — the
            # record keeps a pending flag and the next sign-in (or
            # the next save) tries again.
            self._attempt_provisioning(owner_id)
            business = self.store.get_business(owner_id) or business
        return _public_wizard_state(business)

    def wizard_missing(self, owner_id: str) -> list[str]:
        """The completion fields this owner's wizard still lacks."""
        business = self.store.get_business(owner_id)
        if business is None:
            raise AuthError("this account has no business record")
        return _wizard_missing(business.get("wizard") or {}, business)

    # -- provisioning (WP44) -------------------------------------------
    #
    # When the wizard completes, the web service hands the worker
    # the wizard record over the same internal API the queue uses:
    # the worker registers the business and creates its workspace
    # (voice/mwp_voice/workspace_provision.py). The record's
    # ``provisioning`` section is the flag: status "done" only when
    # the worker answered 200. Anything else — no worker configured,
    # an unreachable worker, a refusal — leaves it "pending", the
    # wizard shows its still-finishing state, and the next sign-in
    # retries. The PIN travels only as its stored hash.

    def _provisioning_payload(self, owner: dict, business: dict) -> dict:
        wizard = business.get("wizard") or {}
        return {
            "business_id": business.get("business_id", ""),
            "business_name": business.get("business_name", ""),
            "business_does": wizard.get("business_does", ""),
            "business_based": wizard.get("business_based", ""),
            "kind_of_work": wizard.get("kind_of_work", ""),
            "jobs": wizard.get("jobs", []),
            "email_provider": wizard.get("email_provider", ""),
            "email_address": wizard.get("email_address", ""),
            "assistant_name": business.get("assistant_name", ""),
            "voice": wizard.get("voice", ""),
            "opening_style": business.get("opening_style", ""),
            "owner_name": business.get("owner_name", ""),
            "owner_email": owner.get("email", ""),
            "owner_mobile": wizard.get("owner_mobile", ""),
            "call_permission": bool(wizard.get("call_permission")),
            "number_choice": wizard.get("number_choice", ""),
            "plan_interest": (
                wizard.get("plan_interest") or wizard.get("plan") or ""
            ),
            "timezone": business.get("timezone", ""),
            "pin_hash": business.get("pin_hash", ""),
            # WP82b-2b: which businesses share an account, as an opaque tag.
            "account": _account_tag(owner.get("id", "")),
            # WP82c-carrier: owner decision 2026-12-14, a business number
            # only for a business on a trial or a paid plan.
            "number_wanted": _number_wanted(business),
        }

    def _attempt_provisioning(self, owner_id: str) -> bool:
        """One provisioning try for a completed wizard. Never raises.

        Returns True when the worker holds the business. The flag on
        the record is the durable outcome either way.
        """
        business = self.store.get_business(owner_id)
        owner = self.store.get_owner_by_id(owner_id)
        if business is None or owner is None:
            return False
        wizard = business.get("wizard") or {}
        if not wizard.get("wizard_complete"):
            return False
        current = business.get("provisioning") or {}
        mobile = str(wizard.get("owner_mobile", "") or "")
        if current.get("status") == "done" and "mobile_sent" not in current:
            # WP82c-8b: a business provisioned before the phone was tracked
            # takes today's phone as the baseline; later changes are sent.
            business_id = business.get("business_id") or ""
            if business_id:
                self.store.update_business_keys(owner_id, business_id, lambda latest: {
                    "provisioning": {**(latest.get("provisioning") or {}), "mobile_sent": mobile}})
            current = {**current, "mobile_sent": mobile}
        phone_changed = current.get("status") == "done" and current.get("mobile_sent") != mobile
        if current.get("status") == "done" and not _phone_line_due(business) and not phone_changed:
            return True
        # WP82c-carrier: a finished business retried only for its phone
        # line stays "done" if the retry fails; only the line waits.
        line_only = current.get("status") == "done"
        attempts = int(current.get("attempts") or 0) + 1
        status = "pending"
        error: str | None = None
        line: dict | None = None
        asked_for_number = _number_wanted(business)
        client = self._deployment_worker(business.get("business_id"))
        if client is None:
            error = "worker_not_configured"
        else:
            try:
                code, payload = client.provision(
                    self._provisioning_payload(owner, business)
                )
                if code == 200:
                    status = "done"
                    line = _phone_line_from(payload)
                else:
                    error = f"worker_status_{code}"
            except WorkerApiUnreachable:
                error = "worker_not_reachable"
        if line_only and status != "done":
            status, error = "done", current.get("last_error")
        provisioning = {
            "status": status,
            "attempts": attempts,
            "last_error": error,
            "updated_at": datetime.now(timezone.utc).isoformat(),
            # WP82c-8b: the owner phone the worker holds, so a later change
            # in the app is sent again (drivers and own-number checks use it).
            "mobile_sent": (mobile if error is None
                            else str(current.get("mobile_sent", mobile))),
        }

        def merge(latest: dict) -> dict:
            changes: dict = {"provisioning": provisioning}
            was = latest.get("phone_line") or {}
            if line is None and was.get("status") == "refused":
                # WP82c-5: a failed try (worker unreachable) still counts as
                # today's try, so a cap retry runs once a day, not every refresh.
                changes["phone_line"] = {**was, "at": time.time()}
            if line is not None:
                new_line = line
                if line.get("status") in ("pending", "refused"):
                    # WP82c-3/5: keep the day it started waiting across
                    # retries, through pending and refused alike.
                    waiting = was.get("status") in ("pending", "refused") and was.get("since")
                    new_line = {**line, "since": was["since"] if waiting else time.time()}
                if line.get("status") == "refused":
                    new_line["at"] = time.time()  # WP82c-5: every refused try
                if (asked_for_number and not _number_wanted(latest)
                        and line.get("status") in ("held", "pending", "refused")):
                    # The plan ended while this claim ran (whatever the line
                    # said meanwhile): give the number back, and drop any
                    # waiting-list entry, through a due release.
                    changes["phone_line"] = {"status": "release_due",
                                             "number": line.get("number", ""),
                                             "ended_at": time.time()}
                else:
                    changes["phone_line"] = new_line
            return changes

        business_id = business.get("business_id") or ""
        if business_id:
            self.store.update_business_keys(owner_id, business_id, merge)
        else:
            business.update(merge(business))
            self.store.save_business(owner_id, business)
        if status == "done" and business_id:
            # WP82c-4c: a new record starts with calls on; say the plan's word
            # now, not at the next sweep (a Free signup gets no calls meanwhile).
            try:
                latest = self.store.business_by_id(owner_id, business_id) or business
                self._sync_one_gate(owner_id, latest, time.time())
            except Exception:  # noqa: BLE001 - the sweep resends
                pass
        return status == "done"

    # -- WP82c-2: the number goes back when a plan ends -------------------

    def plan_ended(self, owner_id: str, business_id: str,
                   ended_at: float | None = None) -> None:
        """WP82c-3: a Stripe webhook says a plan ended. Mark the release due
        now (so nothing is lost if this process stops), then give the number
        back in the background: the webhook never waits on the worker. The
        sweep and the sign-in retry back it up."""
        ended = float(ended_at if ended_at is not None else time.time())
        # WP82c-4c: calls stop whatever the line's state (no number, Free,
        # a hand-made line): the worker keeps the newer of on and off.
        self._quiet_calls_gate(owner_id, business_id, on=False, at=ended)

        def merge(current: dict) -> dict:
            line = current.get("phone_line") or {}
            if str(line.get("status") or "") not in _RELEASABLE:
                return {}  # on hold already, no line, or a line set by hand
            return {"phone_line": {"status": "release_due",
                                   "number": str(line.get("number") or ""),
                                   "ended_at": ended}}  # the newest end wins

        latest = self.store.update_business_keys(owner_id, business_id, merge)
        line = (latest or {}).get("phone_line") or {}
        if line.get("status") != "release_due":
            return
        threading.Thread(target=self._quiet_release, args=(owner_id, business_id, ended),
                         name="phone-line-release", daemon=True).start()

    def plan_live(self, owner_id: str, business_id: str) -> None:
        """WP82c-4c: a plan went live (trial or paid): calls back on, then
        the number claim as before."""
        self._quiet_calls_gate(owner_id, business_id, on=True, at=time.time())
        self.retry_phone_line(owner_id, business_id)

    def _quiet_calls_gate(self, owner_id: str, business_id: str, *, on: bool,
                          at: float) -> None:
        threading.Thread(target=self.send_calls_gate, args=(owner_id, business_id),
                         kwargs={"on": on, "at": at}, name="calls-gate",
                         daemon=True).start()

    def send_calls_gate(self, owner_id: str, business_id: str, *, on: bool,
                        at: float) -> bool:
        """Tell the worker whether this business's calls are on, stamped with
        when. Never raises. Records what was sent, so the sweep resends only
        what the worker hasn't had."""
        if not business_id:
            return False
        client = self._deployment_worker(business_id)
        if client is None:
            return False
        body = {"business_id": business_id, "account": _account_tag(owner_id),
                "on": bool(on), "at": float(at)}
        try:
            code, _payload = client.calls_gate(body)
        except Exception as exc:  # noqa: BLE001 - unreachable: the sweep resends
            _log.warning("calls gate for %s not sent (%s)", business_id, type(exc).__name__)
            return False
        # 200 is the answer; 400 and 403 (a bad body, another account's
        # business) are final and never resent. Anything else (a 404 from a
        # worker older than WP82c-4c, a 401 token mismatch, a 503) is resent
        # by the sweep.
        sent = code in (200, 400, 403)
        if code == 200 and isinstance(_payload, dict) and \
                _payload.get("reason") == "unknown_business":
            # The worker hasn't registered it yet: resend, or a record made
            # later would start with calls on and stay that way.
            sent = False

        def merge(current: dict) -> dict:
            last = current.get("calls_gate") or {}
            if float(last.get("at") or 0) > float(at):
                return {}  # a newer word was already recorded
            return {"calls_gate": {"on": bool(on), "at": float(at), "sent": sent,
                                   "sent_at": time.time() if sent else 0.0}}

        try:
            self.store.update_business_keys(owner_id, business_id, merge)
        except Exception:  # noqa: BLE001
            pass
        if code != 200:
            _log.warning("calls gate for %s: worker answered %s%s", business_id, code,
                         "" if sent else "; the sweep resends")
        return sent

    def sync_calls_gates(self, owner_id: str) -> None:
        """The sweep's half (WP82c-4c): every business's calls follow its plan
        (trial or paid: on; anything else: off). Sent when the worker hasn't
        had this word yet; the first sweep after deploy brings every older
        business in line."""
        # Stamped with when billing was read, not when it is sent: a webhook
        # that lands meanwhile carries a later stamp and wins at the worker.
        read_at = time.time()
        try:
            businesses = self.store.businesses_for(owner_id)
        except Exception:  # noqa: BLE001
            return
        for business in businesses:
            self._sync_one_gate(owner_id, business, read_at)

    def _sync_one_gate(self, owner_id: str, business: dict, read_at: float) -> None:
        """Send this business's calls word unless the worker already has it.
        Resent once a day anyway, so a worker rolled back and redeployed
        (which drops the word) is brought back in line by itself."""
        business_id = str(business.get("business_id") or "")
        if not business_id:
            return
        wanted = _number_wanted(business)
        last = business.get("calls_gate") or {}
        fresh = time.time() - float(last.get("sent_at") or 0) < CALLS_GATE_RESEND_SECONDS
        if last.get("sent") and bool(last.get("on")) == wanted and fresh:
            return
        self.send_calls_gate(owner_id, business_id, on=wanted, at=read_at)

    def _quiet_release(self, owner_id: str, business_id: str, ended_at: float) -> None:
        try:
            self.release_phone_line(owner_id, business_id, ended_at=ended_at)
        except Exception as exc:  # noqa: BLE001
            _log.warning("phone line release for %s failed (%s)",
                         business_id, type(exc).__name__)

    def release_phone_line(self, owner_id: str, business_id: str,
                           ended_at: float | None = None) -> str:
        """A plan ended: ask the worker to give the number back. Never
        raises. Returns ``released``, ``final`` (nothing to do, or refused
        for good), ``kept`` (a live subscription remains) or ``due``."""
        business = self.store.business_by_id(owner_id, business_id)
        owner = self.store.get_owner_by_id(owner_id)
        if business is None or owner is None:
            return "final"
        line = business.get("phone_line") or {}
        # "refused" (the pool was unreadable) may still sit on the waiting
        # list: the worker's release drops that entry too.
        if str(line.get("status") or "") not in _RELEASABLE:
            return "final"
        ended = float(ended_at if ended_at is not None
                      else line.get("ended_at") or time.time())
        # One release per business in this process at a time (the webhook's
        # thread, the sweep and /api/me can all ask).
        with _RELEASES_LOCK:
            if business_id in _RELEASES_IN_FLIGHT:
                return "due"
            _RELEASES_IN_FLIGHT.add(business_id)
        try:
            return self._release_once(owner_id, business_id, owner, business, line, ended)
        finally:
            with _RELEASES_LOCK:
                _RELEASES_IN_FLIGHT.discard(business_id)

    def _release_once(self, owner_id: str, business_id: str, owner: dict, business: dict,
                      line: dict, ended: float) -> str:
        def mark(value: dict) -> None:
            # Compare-and-set: only a line still waiting on this release
            # changes; a newer answer (on hold, a re-claimed number) stays.
            def merge(current: dict) -> dict:
                now_line = current.get("phone_line") or {}
                if str(now_line.get("status") or "") not in _RELEASABLE:
                    return {}
                if value.get("status") == "release_due":
                    newest = max(float(now_line.get("ended_at") or 0), float(value["ended_at"]))
                    return {"phone_line": {**value, "ended_at": newest}}
                return {"phone_line": value}
            self.store.update_business_keys(owner_id, business_id, merge)

        try:
            live = self.billing.has_live_subscription(business)
        except Exception:
            live = None
        if live is True:
            # The plan is live after all. The number may be half-released,
            # so re-claim it (the claim re-wires the same number), in the
            # background so a webhook never waits on it.
            mark({"status": "pending"})
            threading.Thread(target=self._quiet_retry, args=(owner_id, business_id),
                             name="phone-line-reclaim", daemon=True).start()
            return "kept"
        due = {"status": "release_due", "number": str(line.get("number") or ""),
               "ended_at": ended}
        if live is None:
            mark(due)
            return "due"
        client = self._deployment_worker(business_id)
        if client is None:
            mark(due)
            return "due"
        try:
            code, payload = client.release_phone_line({
                "business_id": business_id,
                "account": _account_tag(owner_id),
                "ended_at": ended,
                "owner_email": owner.get("email", ""),
            })
        except WorkerApiUnreachable:
            mark(due)
            return "due"
        if code == 200 and isinstance(payload, dict) and payload.get("released"):
            # The worker did release it: that is the truth, whatever the
            # line says now.
            self.store.update_business_keys(owner_id, business_id, lambda _c: {
                "phone_line": {"status": "on_hold",
                               "number": str(payload.get("number") or "")[:32],
                               "hold_until": str(payload.get("hold_until") or "")[:40]}})
            return "released"
        if code == 200 and isinstance(payload, dict) and payload.get("reason") == "stale":
            # A claim stamped the number as wanted after this plan ended. Stripe
            # just said no plan is live, so that claim was a late one (a slow
            # provision), not a restart: release again from now. The next try
            # re-checks Stripe first, so a real restart still keeps it.
            mark({"status": "release_due", "number": str(line.get("number") or ""),
                  "ended_at": time.time()})
            return "due"
        if code in (200, 400):
            # A final answer (nothing held, the served business, a hand-made
            # line...): stop asking. The app shows the plan line. A 401/403
            # (a web/worker token mismatch) stays due and is retried. A line
            # already on hold, or held again, keeps its words.
            mark({"status": "not_eligible"})
            return "final"
        _log.warning("phone line release for %s: worker answered %s; will retry",
                     business_id, code)
        mark(due)
        return "due"

    def _quiet_retry(self, owner_id: str, business_id: str) -> None:
        try:
            self.retry_phone_line(owner_id, business_id)
        except Exception as exc:  # noqa: BLE001
            _log.warning("phone line re-claim for %s failed (%s)",
                         business_id, type(exc).__name__)

    def retry_releases(self, owner_id: str) -> None:
        """Every business of this account whose release is still due."""
        for business in self.store.businesses_for(owner_id):
            line = business.get("phone_line") or {}
            if line.get("status") == "release_due" and business.get("business_id"):
                try:
                    self.release_phone_line(owner_id, business["business_id"])
                except Exception as exc:  # noqa: BLE001
                    _log.warning("phone line release retry for %s failed (%s)",
                                 business["business_id"], type(exc).__name__)

    def sweep_phone_lines(self) -> None:
        """WP82c-2: an owner who cancelled may never sign in again; retry
        due releases for every account (serve_web runs this on a timer)."""
        try:
            owner_ids = self.store.all_owner_ids()
        except Exception as exc:  # noqa: BLE001
            _log.warning("phone line sweep could not list accounts (%s)", type(exc).__name__)
            return
        for owner_id in owner_ids:
            self.retry_releases(owner_id)
        # WP82c-4c: calls follow each business's plan.
        for owner_id in owner_ids:
            try:
                self.sync_calls_gates(owner_id)
            except Exception as exc:  # noqa: BLE001
                _log.warning("calls gate sweep failed (%s)", type(exc).__name__)
        # WP82c-5: then cap refusals due their daily retry (after the
        # releases: each try can wait on the worker).
        for owner_id in owner_ids:
            try:
                businesses = self.store.businesses_for(owner_id)
            except Exception:  # noqa: BLE001
                continue
            for business in businesses:
                line = business.get("phone_line") or {}
                if (line.get("status") == "refused" and line.get("reason") == "account_cap"
                        and business.get("business_id") and _phone_line_due(business)):
                    try:
                        self.retry_phone_line(owner_id, business["business_id"])
                    except Exception as exc:  # noqa: BLE001
                        _log.warning("phone line cap retry for %s failed (%s)",
                                     business["business_id"], type(exc).__name__)

    def refresh_phone_line(self, owner_id: str, business: dict) -> None:
        """/api/me: at most every 5 minutes per business, in the background,
        pick up a number that arrived, or retry a due release."""
        line = business.get("phone_line") or {}
        status = str(line.get("status") or "")
        business_id = str(business.get("business_id") or "")
        if not business_id or status not in ("pending", "release_due", "on_hold", "not_eligible",
                                             "refused"):
            return
        if status != "release_due" and not _number_wanted(business):
            return
        if status == "refused" and (line.get("reason") != "account_cap"
                                    or not _phone_line_due(business)):
            return  # WP82c-5: only a cap refusal, once a day; others as before
        now = time.monotonic()
        with self._refresh_lock:
            last = self._refreshed.get(business_id)
            if last is not None and now - last < self.PHONE_REFRESH_SECONDS:
                return
            self._refreshed[business_id] = now

        def run() -> None:
            if status == "release_due":
                self.release_phone_line(owner_id, business_id)
            else:
                self.retry_phone_line(owner_id, business_id)

        threading.Thread(target=run, daemon=True).start()

    def _sync_company_yaml(self, business: dict) -> None:
        """Rewrite the workspace company.yaml from the record.

        Only the lines the record owns change — the business name under
        ``company:``, and the assistant name / voice when the file's
        shape has an ``assistant:`` section carrying those keys. Every
        other line (comments, sections this service does not own) is
        preserved exactly.
        """
        workspace_root = business.get("workspace_root") or ""
        if not workspace_root:
            return
        workspace = Path(workspace_root)
        path = workspace / "company.yaml"
        if not path.exists():
            self._create_workspace(workspace, business.get("business_name") or "My business")
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            return
        wizard = business.get("wizard") or {}
        updated = _set_yaml_section_value(
            text, "company", "name", business.get("business_name") or ""
        )
        if wizard.get("assistant_name"):
            updated = _set_yaml_section_value(
                updated, "assistant", "name", wizard["assistant_name"]
            )
        if wizard.get("voice"):
            updated = _set_yaml_section_value(
                updated, "assistant", "voice", wizard["voice"]
            )
        if business.get("opening_style"):
            updated = _set_yaml_section_value(
                updated, "assistant", "opening_style", business["opening_style"]
            )
        if updated != text:
            path.write_text(updated, encoding="utf-8")

    # -- the real queue (WP30) -----------------------------------------
    #
    # The Review Queue lives in the worker's workspace, not in this
    # store. For the one mapped business (the pilot) these methods
    # proxy the worker's internal workspace API; every other owner
    # gets the honest not-wired state, and a mapped owner whose
    # worker does not answer gets a 502 — never invented items.

    def _business_or_raise(self, owner_id: str) -> dict:
        business = self.store.get_business(owner_id)
        if business is None:
            raise AuthError("this account has no business record")
        return business

    def _worker_for(self, business: dict) -> WorkerApiClient | None:
        """The worker client for this business, or None when unmapped.

        WP50: identity only. A mapping serves the business whose
        immutable record id equals the mapping's id; names and store
        size never map anyone.
        """
        business_id = business.get("business_id")
        if not business_id:
            return None
        for mapping in self.config.worker_mappings():
            if mapping.business_id and business_id == mapping.business_id:
                if not self.config.multi_business:
                    return WorkerApiClient(mapping, http_json=self._worker_http)
                # WP82a-3: the pilot names itself when the worker serves
                # several businesses; a worker that does not (yet) knows
                # it only as the business it serves, so it gets today's
                # call with no id (which that worker answers as the pilot).
                named = WorkerApiClient(
                    mapping, http_json=self._worker_http, business_id=business_id)
                if self._worker_serves(named):
                    return named
                return WorkerApiClient(mapping, http_json=self._worker_http)
        if not self.config.multi_business:
            return None
        # WP82a-3: any other business of this deployment, once the worker
        # holds it, is served by the same worker under its own id.
        if (business.get("provisioning") or {}).get("status") != "done":
            return None
        mapping = self.config.deployment_mapping()
        if mapping is None:
            return None
        client = WorkerApiClient(
            mapping, http_json=self._worker_http, business_id=business_id)
        return client if self._worker_serves(client) else None

    # A worker that does not serve a business answers 404 unknown_business
    # (its switch is off, or the business is not on it yet) or 400
    # business_required. That is "not connected", never a 502: the answer
    # is kept for a minute per business so screens stay quiet and cheap.
    _SERVES_TTL_SECONDS = 60.0

    def _worker_serves(self, client: WorkerApiClient) -> bool:
        key = client.business_id or ""
        now = time.monotonic()
        cache = self.__dict__.setdefault("_serves_cache", {})
        held = cache.get(key)
        if held is not None and now - held[1] < self._SERVES_TTL_SECONDS:
            return held[0]
        try:
            status, payload = client.queue()
        except WorkerApiUnreachable:
            return True  # silence is not a refusal: the real call reports it
        serves = not (
            (status == 404 and payload.get("error") == "unknown_business")
            or (status == 400 and payload.get("error") == "business_required")
        )
        cache[key] = (serves, now)
        return serves

    def mapping_warnings(self) -> list[str]:
        """Boot-time mapping warnings, config plus the store (WP50).

        Adds the case config alone cannot see: an id that is set but
        matches no business record (a typo, or a truncated paste),
        which would otherwise leave every app at ``wired: false`` with
        a clean boot log. Never prints the id's value.
        """
        lines = list(self.config.mapping_warnings())
        wanted = {m.business_id for m in self.config.worker_mappings() if m.business_id}
        if wanted:
            with self.store._connect() as conn:
                rows = conn.execute("SELECT record FROM businesses").fetchall()
            known = {json.loads(r["record"]).get("business_id") for r in rows}
            if not wanted & known:
                lines.append(
                    "MWP_PILOT_BUSINESS_ID is set but matches no business record in "
                    "the accounts store: no owner is wired. Check the value against "
                    "the pilot business record's id."
                )
        if self.config.multi_business:
            if self.config.public_base_url.startswith(("http://localhost", "http://127.0.0.1")):
                lines.append(
                    "MWP_MULTI_BUSINESS is on but MWP_PUBLIC_BASE_URL is a local address: "
                    "every change in the app from the real site will be refused (403 "
                    "bad_origin). Set MWP_PUBLIC_BASE_URL to the app's exact address."
                )
            if not self.config.pilot_business_id:
                lines.append(
                    "MWP_MULTI_BUSINESS is on but MWP_PILOT_BUSINESS_ID is unset: in-app "
                    "voice is refused for every business."
                )
        return lines

    def _deployment_worker(self, business_id: str | None = None) -> WorkerApiClient | None:
        """The deployment's worker client, whichever business asks.

        Provisioning and the token relay are deployment-level roads:
        the worker decides which business a record belongs to (by
        the id inside it), so these calls need only the base URL and
        token, not the per-business mapping.
        """
        mapping = self.config.deployment_mapping()
        if mapping is None:
            return None
        # WP82a-3: with several businesses on, a call about one business
        # names it (the same id the body carries); off, today's call.
        named = business_id if self.config.multi_business else None
        return WorkerApiClient(mapping, http_json=self._worker_http, business_id=named)

    @staticmethod
    def _not_wired_queue() -> dict:
        return {
            "wired": False,
            "items": [],
            "counts": {"waiting": 0, "total": 0, "by_state": {}},
            "scan": None,
        }

    @staticmethod
    def _unreachable(error: str) -> tuple[int, dict]:
        return 502, {"wired": True, "reachable": False, "error": error}

    def queue_for(self, owner_id: str) -> tuple[int, dict]:
        """(status, payload) for GET /api/queue: items + latest scan."""
        client = self._worker_for(self._business_or_raise(owner_id))
        if client is None:
            return 200, self._not_wired_queue()
        try:
            status, payload = client.queue()
        except WorkerApiUnreachable:
            return self._unreachable("workspace_not_reachable")
        if status != 200:
            return self._unreachable("workspace_api_error")
        scan = None
        brief = None
        try:
            scan_status, scan_payload = client.scan()
            if scan_status == 200:
                scan = scan_payload.get("scan")
                brief = scan_payload.get("brief")
        except WorkerApiUnreachable:
            scan = None  # the queue answered; the scan is best-effort
        return 200, {
            "wired": True,
            "reachable": True,
            "items": payload.get("items", []),
            "counts": payload.get("counts", {}),
            # WP64: the call's connect cards, shown in the moment.
            "notices": payload.get("notices", []),
            "scan": scan,
            "brief": brief,
        }

    def scan_for(self, owner_id: str) -> tuple[int, dict]:
        """(status, payload) for GET /api/scan: the latest daily run."""
        client = self._worker_for(self._business_or_raise(owner_id))
        if client is None:
            return 200, {"wired": False, "scan": None}
        try:
            status, payload = client.scan()
        except WorkerApiUnreachable:
            return self._unreachable("workspace_not_reachable")
        if status != 200:
            return self._unreachable("workspace_api_error")
        return 200, {
            "wired": True,
            "reachable": True,
            "scan": payload.get("scan"),
            "brief": payload.get("brief"),
            "connections": payload.get("connections"),
            "owner_brief": payload.get("owner_brief"),
        }

    def meetings_for(self, owner_id: str) -> tuple[int, dict]:
        """(status, payload) for GET /api/meetings: WP71's recent notes card."""
        client = self._worker_for(self._business_or_raise(owner_id))
        if client is None:
            return 200, {"wired": False, "meetings": []}
        try:
            status, payload = client.meetings()
        except WorkerApiUnreachable:
            return self._unreachable("workspace_not_reachable")
        if status != 200:
            return self._unreachable("workspace_api_error")
        meetings = payload.get("meetings")
        upcoming = payload.get("upcoming")
        return 200, {
            "wired": True,
            "reachable": True,
            "enabled": payload.get("enabled") is True,
            "scope": payload.get("scope") if isinstance(payload.get("scope"), str) else None,
            "meetings": meetings if isinstance(meetings, list) else [],
            "upcoming": upcoming if isinstance(upcoming, list) else [],
        }

    def approve_for(
        self, owner_id: str, action_id: str, payload: object
    ) -> tuple[int, dict]:
        """(status, payload) for POST /api/queue/<id>/approve."""
        readback = (
            isinstance(payload, dict) and payload.get("readback_confirmed") is True
        )
        # WP44: the owner's PIN, when the app collected one for a
        # critical item, rides along for the worker to judge. It is
        # forwarded, never stored or logged here.
        pin = None
        if isinstance(payload, dict):
            candidate = payload.get("pin")
            if isinstance(candidate, str) and candidate:
                pin = candidate
        return self._queue_action(
            owner_id, lambda client: client.approve(action_id, readback, pin)
        )

    def reject_for(self, owner_id: str, action_id: str) -> tuple[int, dict]:
        """(status, payload) for POST /api/queue/<id>/reject."""
        return self._queue_action(
            owner_id, lambda client: client.reject(action_id)
        )

    def revise_for(
        self, owner_id: str, action_id: str, payload: object
    ) -> tuple[int, dict]:
        """(status, payload) for POST /api/queue/<id>/revise (WP79b-3b).

        Only string fields go through; the worker plans and checks them."""
        fields = payload.get("fields") if isinstance(payload, dict) else None
        if not isinstance(fields, dict) or not all(
            isinstance(k, str) and isinstance(v, str) for k, v in fields.items()
        ):
            return 400, {"error": "bad_fields"}
        return self._queue_action(
            owner_id, lambda client: client.revise(action_id, fields)
        )

    def edit_options_for(self, owner_id: str, action_id: str) -> tuple[int, dict]:
        """(status, payload) for POST /api/queue/<id>/options (WP79d-1b-2)."""
        return self._queue_action(owner_id, lambda client: client.edit_options(action_id))

    def save_email_for(self, owner_id: str, action_id: str) -> tuple[int, dict]:
        """(status, payload) for POST /api/queue/<id>/save_email (WP79d-1d)."""
        return self._queue_action(owner_id, lambda client: client.save_email(action_id))

    def _queue_action(self, owner_id: str, call) -> tuple[int, dict]:
        client = self._worker_for(self._business_or_raise(owner_id))
        if client is None:
            return 409, {"wired": False, "error": "not_wired"}
        try:
            status, payload = call(client)
        except WorkerApiUnreachable:
            return self._unreachable("workspace_not_reachable")
        if status in (200, 404, 409):
            # The worker's own verdict (settled, or a gate's 409 with
            # its machine-readable reason) passes through untouched.
            return status, {**payload, "wired": True, "reachable": True}
        return self._unreachable("workspace_api_error")

    # -- settings (WP31) ---------------------------------------------
    #
    # The app's Settings write the same config the worker reads. For
    # a mapped owner the worker's resolved values are the truth: GET
    # reads them through, PUT forwards the cleaned fields and mirrors
    # only what the worker accepted. For an unmapped owner the
    # business record is the only store — the record fields the
    # worker's registry shape already names (morning_time,
    # quiet_start, quiet_end, urgent_limit, followup_gap_hours,
    # followup_cap, assistant_name), plus the voice in the wizard
    # dict where the wizard keeps it, and the opening_style on the
    # record itself.

    def settings_for(self, owner_id: str) -> tuple[int, dict]:
        """(status, payload) for GET /api/settings."""
        business = self._business_or_raise(owner_id)
        client = self._worker_for(business)
        if client is None:
            return 200, {"wired": False, "settings": _record_settings(business)}
        try:
            status, payload = client.get_settings()
        except WorkerApiUnreachable:
            return self._unreachable("workspace_not_reachable")
        if status != 200:
            return self._unreachable("workspace_api_error")
        return 200, {
            "wired": True,
            "reachable": True,
            "settings": payload.get("settings", {}),
        }

    def update_settings_for(
        self, owner_id: str, payload: object
    ) -> tuple[int, dict]:
        """(status, payload) for PUT /api/settings.

        Local validation runs first (SettingsError -> 400, nothing
        stored, the worker never called). For a mapped owner the
        worker's verdict is final: its 200 mirrors the accepted
        fields into the record, its 400 passes through with nothing
        mirrored, and an unreachable worker is a 502 with nothing
        mirrored.
        """
        business = self._business_or_raise(owner_id)
        cleaned = _validate_settings_payload(payload)
        client = self._worker_for(business)
        if client is None:
            _mirror_settings_into_record(business, cleaned)
            self.store.save_business(owner_id, business)
            self._sync_company_yaml(business)
            return 200, {"wired": False, "settings": _record_settings(business)}
        try:
            status, result = client.update_settings(cleaned)
        except WorkerApiUnreachable:
            return self._unreachable("workspace_not_reachable")
        if status == 400:
            # The worker refused the update: its field errors pass
            # through and the record keeps the old values.
            return 400, {**result, "wired": True, "reachable": True}
        if status != 200:
            return self._unreachable("workspace_api_error")
        if "voice" in cleaned:
            # WP85: mirror the id the worker stored (an older worker speaks
            # it too), never the menu key; a same-choice resend changes nothing.
            stored = result.get("voice_stored") if isinstance(result, dict) else None
            cleaned = dict(cleaned)
            if isinstance(stored, str) and stored:
                cleaned["voice"] = stored
            else:
                cleaned.pop("voice")
        _mirror_settings_into_record(business, cleaned)
        self.store.save_business(owner_id, business)
        self._sync_company_yaml(business)
        return 200, {
            "wired": True,
            "reachable": True,
            "settings": result.get("settings", {}),
        }

    # -- the call PIN (WP45) ---------------------------------------------
    #
    # Settings' Call PIN card. The PIN arrives here once, over the
    # owner's own session; it is validated, hashed with the wizard's
    # scheme (hash_pin above — the worker's pin_gate format), and
    # only the hash moves on: to the worker's POST /internal/pin for
    # a mapped owner, or onto the business record for an unmapped
    # one (the record provisioning reads when the workspace is
    # created). The PIN itself is never stored, logged, or answered
    # back.

    def update_pin_for(self, owner_id: str, payload: object) -> tuple[int, dict]:
        """(status, payload) for PUT /api/settings/pin.

        Raises SettingsError on an unusable PIN (the handler answers
        400 with the plain message); nothing is stored or forwarded
        in that case. A mapped owner whose worker does not answer
        gets a 502 and the record keeps the old hash.
        """
        business = self._business_or_raise(owner_id)
        pin = _validate_pin_payload(payload)
        current_pin = _current_pin_of(payload)
        pin_hash = hash_pin(pin)
        client = self._worker_for(business)
        if client is None:
            # WP51: an unwired owner's PIN lives on the record (the
            # hash provisioning will hand the worker), so the record
            # judges the current PIN, with the same failure limit
            # the worker's gate applies.
            # One lock around load, judge and save: the server is
            # threaded, and without it a burst of parallel guesses
            # would each append to the same stale failure list and
            # count as one (the last save wins).
            with _PIN_CHANGE_LOCK:
                business = self._business_or_raise(owner_id)
                refusal = _record_pin_change_refusal(business, current_pin)
                if refusal is not None:
                    self.store.save_business(owner_id, business)
                    return 409, refusal
                business["pin_hash"] = pin_hash
                self.store.save_business(owner_id, business)
            return 200, {"wired": False, "pin_configured": True}
        try:
            status, result = client.set_pin_hash(pin_hash, current_pin)
        except WorkerApiUnreachable:
            return self._unreachable("workspace_not_reachable")
        if status == 409 and result.get("error") in _PIN_CHANGE_WORDS:
            code = result["error"]
            words = _PIN_CHANGE_WORDS[code]
            if code == "pin_locked" and result.get("scope") == "store":
                # WP79e-1b-2b: the PIN record can't be read, not too many tries.
                words = _PIN_CHANGE_STORE_WORDS
            return 409, {"error": words, "code": code,
                         "wired": True, "reachable": True}
        if status != 200:
            return self._unreachable("workspace_api_error")
        # The record keeps the same hash, so a later provisioning
        # writes the PIN the owner just set, not the wizard's older
        # one.
        business["pin_hash"] = pin_hash
        self.store.save_business(owner_id, business)
        return 200, {"wired": True, "reachable": True, "pin_configured": True}

    def reset_pin_for(
        self, owner_id: str, grant: str | None, payload: object
    ) -> tuple[int, dict]:
        """(status, payload) for PUT /api/settings/pin/reset (WP56).

        A forgotten PIN is replaced without the old one, but only with
        a reset grant — issued after the owner signed in again with
        their own account, bound to them, single use, ten minutes.
        The new PIN is validated before the grant is spent, so a typo
        does not cost the sign-in. On the worker the reset also clears
        the PIN lockouts: the fresh sign-in is the proof they guard.
        """
        business = self._business_or_raise(owner_id)
        pin = _validate_pin_payload(payload)
        if not self.pin_reset_grants.consume(
                grant, owner_id, business_id=self.store.pinned_business_id(owner_id)):
            return 403, {
                "error": "Your reset has expired. Tap Forgot your PIN and sign in again.",
                "code": "reset_expired",
            }
        pin_hash = hash_pin(pin)
        client = self._worker_for(business)
        if client is None:
            with _PIN_CHANGE_LOCK:
                business = self._business_or_raise(owner_id)
                business["pin_hash"] = pin_hash
                business.pop("pin_change_failures", None)
                business.pop("pin_change_locked_until", None)
                self.store.save_business(owner_id, business)
            return 200, {"wired": False, "pin_configured": True}
        try:
            status, result = client.reset_pin_hash(pin_hash)
        except WorkerApiUnreachable:
            return self._unreachable("workspace_not_reachable")
        if status == 409 and result.get("error") == "pin_overridden":
            return 409, {
                "error": "Your PIN is managed by WorkPal support on this workspace, "
                         "so it could not be reset here. Email " + SUPPORT_EMAIL
                         + " and we’ll reply within one business day.",
                "code": "pin_overridden", "wired": True, "reachable": True,
            }
        if status != 200:
            return self._unreachable("workspace_api_error")
        business["pin_hash"] = pin_hash
        self.store.save_business(owner_id, business)
        return 200, {"wired": True, "reachable": True, "pin_configured": True}

    # -- starter jobs (WP47) ---------------------------------------------
    #
    # The app home's starter chips. A start is forwarded to the
    # owner's mapped worker, which records the job in the workspace
    # and runs it on the daily loop's next tick; the list reads the
    # same store back. Nothing is stored on the web side: an
    # unmapped owner gets an honest not-wired answer, and an
    # unreachable worker a 502, exactly like the queue roads.

    def start_job_for(self, owner_id: str, payload: object) -> tuple[int, dict]:
        """(status, payload) for POST /api/jobs."""
        business = self._business_or_raise(owner_id)
        kind = payload.get("kind") if isinstance(payload, dict) else None
        if kind not in JOB_KINDS:
            return 400, {"error": "unknown job kind"}
        client = self._worker_for(business)
        if client is None:
            return 409, {"wired": False, "error": "not_wired"}
        try:
            status, result = client.create_job(kind)
        except WorkerApiUnreachable:
            return self._unreachable("workspace_not_reachable")
        if status != 200:
            return self._unreachable("workspace_api_error")
        return 200, {**result, "wired": True, "reachable": True}

    def jobs_for(self, owner_id: str) -> tuple[int, dict]:
        """(status, payload) for GET /api/jobs."""
        client = self._worker_for(self._business_or_raise(owner_id))
        if client is None:
            return 200, {"wired": False, "jobs": []}
        try:
            status, payload = client.list_jobs()
        except WorkerApiUnreachable:
            return self._unreachable("workspace_not_reachable")
        if status != 200:
            return self._unreachable("workspace_api_error")
        return 200, {
            "wired": True,
            "reachable": True,
            "jobs": payload.get("jobs", []),
        }

    def voice_session_for(self, owner_id: str) -> tuple[int, dict]:
        """(status, payload) for POST /api/voice/session (WP61).

        The worker mints the room and its join token; this service
        holds no LiveKit secret and only passes the answer through to
        the signed-in owner. Voice that cannot be had here (no worker
        mapped, a worker without LiveKit, a worker older than this
        route) is one honest 503 ``voice_not_ready``, so a deploy in
        the wrong order fails soft. Too many starts is a 429.
        """
        business = self._business_or_raise(owner_id)
        # WP82b: every business the worker serves gets in-app voice; the
        # session is stamped with that business's own workspace, and a
        # business the worker doesn't serve has no client (voice_not_ready).
        client = self._worker_for(business)
        if client is None:
            return 503, {"error": "voice_not_ready"}
        if not self.voice_limit.allow(owner_id):
            return 429, {"error": "voice_rate_limited"}
        try:
            status, payload = client.voice_session(business.get("business_id"))
        except WorkerApiUnreachable:
            return 502, {"error": "voice_unreachable"}
        if status in (404, 503):
            return 503, {"error": "voice_not_ready"}
        if status != 200:
            return 502, {"error": "voice_unreachable"}
        url, token, room = payload.get("url"), payload.get("token"), payload.get("room")
        if not all(isinstance(v, str) and v for v in (url, token, room)):
            return 502, {"error": "voice_unreachable"}
        return 200, {"url": url, "token": token, "room": room}

    def usage_for(self, owner_id: str) -> tuple[int, dict]:
        """(status, payload) for GET /api/usage (WP48).

        A thin forward to the worker's /internal/usage: the numbers
        are the worker's records or they are nothing. An unmapped
        owner gets the honest not-wired error (409, the WP47 job
        start's shape) — there is no record-side fallback to invent
        a summary from — and an unreachable worker is a 502.
        """
        client = self._worker_for(self._business_or_raise(owner_id))
        if client is None:
            return 409, {"wired": False, "error": "not_wired"}
        try:
            status, payload = client.usage()
        except WorkerApiUnreachable:
            return self._unreachable("workspace_not_reachable")
        if status != 200:
            return self._unreachable("workspace_api_error")
        return 200, {
            "wired": True,
            "reachable": True,
            "usage": payload.get("usage", {}),
        }

    # -- everyday jobs (WP49) ------------------------------------------
    #
    # Settings' Everyday jobs page: the owner's switches over the
    # daily loop's standing work. The switches live in the worker's
    # settings (the daily_jobs object), so both roads are thin
    # forwards over the settings routes and nothing is stored here:
    # an unmapped owner gets the honest not-wired 409 (the WP48
    # usage shape) and an unreachable worker a 502.

    def everyday_jobs_for(self, owner_id: str) -> tuple[int, dict]:
        """(status, payload) for GET /api/everyday-jobs."""
        client = self._worker_for(self._business_or_raise(owner_id))
        if client is None:
            return 409, {"wired": False, "error": "not_wired"}
        try:
            status, payload = client.get_settings()
        except WorkerApiUnreachable:
            return self._unreachable("workspace_not_reachable")
        if status != 200:
            return self._unreachable("workspace_api_error")
        jobs = _daily_jobs_of(payload)
        if jobs is None:
            # A settings payload without the switches is a worker
            # that predates WP49: an API error, never invented
            # defaults presented as the worker's truth.
            return self._unreachable("workspace_api_error")
        return 200, {"wired": True, "reachable": True, "daily_jobs": jobs}

    def update_everyday_jobs_for(
        self, owner_id: str, payload: object
    ) -> tuple[int, dict]:
        """(status, payload) for PUT /api/everyday-jobs.

        Local validation runs first (a 400 naming the fields,
        nothing forwarded). For a mapped owner the worker's verdict
        is final: its 200 answers with its own resolved switches,
        its 400 passes through. An unmapped owner gets the honest
        not-wired 409 and an unreachable worker a 502; nothing is
        stored on the web side either way.
        """
        business = self._business_or_raise(owner_id)
        jobs, errors = _validate_daily_jobs_payload(payload)
        if errors:
            return 400, {"error": "invalid_daily_jobs", "fields": errors}
        client = self._worker_for(business)
        if client is None:
            return 409, {"wired": False, "error": "not_wired"}
        try:
            status, result = client.update_settings({"daily_jobs": jobs})
        except WorkerApiUnreachable:
            return self._unreachable("workspace_not_reachable")
        if status == 400:
            # The worker refused the update: its field errors pass
            # through and nothing was written anywhere.
            return 400, {**result, "wired": True, "reachable": True}
        if status != 200:
            return self._unreachable("workspace_api_error")
        resolved = _daily_jobs_of(result)
        if resolved is None:
            return self._unreachable("workspace_api_error")
        return 200, {"wired": True, "reachable": True, "daily_jobs": resolved}

    # -- billing (WP32) ---------------------------------------------
    #
    # Stripe billing lives in web_billing.py's BillingService over
    # this same store. The plan the app shows is the record's
    # ``plan`` field, and it moves only when a signature-verified
    # webhook says so — the browser's return from Checkout is never
    # evidence of anything.

    def billing_for(self, owner_id: str) -> tuple[int, dict]:
        """(status, payload) for GET /api/billing."""
        return 200, self.billing.summary(self._business_or_raise(owner_id), owner_id)

    def start_trial_for(
        self, owner_id: str, payload: object
    ) -> tuple[int, dict]:
        """(status, payload) for POST /api/billing/start-trial.

        Raises BillingError on a bad plan (the handler answers 400).
        """
        self._business_or_raise(owner_id)
        return self.billing.start_trial(owner_id, payload)

    def portal_for(self, owner_id: str) -> tuple[int, dict]:
        """(status, payload) for POST /api/billing/portal."""
        self._business_or_raise(owner_id)
        return self.billing.portal(owner_id)

    def handle_billing_webhook(
        self, raw_body: bytes, signature_header: str | None
    ) -> tuple[int, dict]:
        """(status, payload) for POST /api/billing/webhook (no session)."""
        return self.billing.handle_webhook(raw_body, signature_header)

    # -- the token relay (WP44) -----------------------------------------
    #
    # POST /api/admin/import-google-token exists for one job: the
    # pilot's re-consented Google token has to reach the worker's
    # workspace, and this service is the only public road to the
    # worker's internal API. It is gated by a shared key
    # (MWP_IMPORT_KEY) compared in constant time; with no key set it
    # answers 503, so the relay exists only while a delivery is
    # being made. The posted record is forwarded untouched and is
    # never logged or stored here; the worker's answer (scope names
    # only) is what comes back.

    # -- WP78b: Google data through the Composio bridge --------------------
    # The owner's own business id is the only one ever sent: it comes
    # from the signed-in owner's record, never from the request.

    GOOGLE_DATA_CALLBACK = "/connect/google-data/callback"

    def _google_data_road(self, owner_id: str) -> tuple[WorkerApiClient | None, str | None]:
        business = self._business_or_raise(owner_id)
        business_id = str(business.get("business_id") or "").strip() or None
        return self._deployment_worker(business_id), business_id

    def google_data_status_for(self, owner_id: str) -> tuple[int, dict]:
        """(status, payload) for GET /api/google-data."""
        client, business_id = self._google_data_road(owner_id)
        if client is None or business_id is None:
            return 200, {"available": False, "via": None, "paused": False}
        try:
            status, result = client.composio("status", {"business_id": business_id})
        except WorkerApiUnreachable:
            return 502, {"error": "workspace_not_reachable"}
        if status == 404:  # not provisioned on the worker yet, or an older worker
            return 200, {"available": False, "via": None, "paused": False}
        if status != 200:
            return 502, {"error": "workspace_api_error"}
        via = result.get("via") if result.get("via") in ("composio", "own") else None
        return 200, {
            "available": bool(self.config.composio_google and result.get("available")),
            "via": via,
            "paused": bool(result.get("paused")),
        }

    def google_data_start_for(self, owner_id: str) -> tuple[int, dict]:
        """(status, {"redirect": url}) for GET /connect/google-data/start."""
        if not self.config.composio_google:
            return 404, {"error": "not_found"}
        client, business_id = self._google_data_road(owner_id)
        if client is None or business_id is None:
            return 503, {"error": "not_ready"}
        callback = self.config.public_base_url + self.GOOGLE_DATA_CALLBACK
        try:
            status, result = client.composio(
                "link", {"business_id": business_id, "callback_url": callback}
            )
        except WorkerApiUnreachable:
            return 502, {"error": "workspace_not_reachable"}
        redirect = str(result.get("redirect_url") or "") if status == 200 else ""
        host = (urllib.parse.urlsplit(redirect).hostname or "").lower()
        if not redirect.startswith("https://") or not (
            host == "composio.dev" or host.endswith(".composio.dev")
        ):
            return 502, {"error": "not_started"}
        return 200, {"redirect": redirect}

    def google_data_finish_for(self, owner_id: str, query: dict) -> str:
        """The outcome word for GET /connect/google-data/callback:
        "connected", "partial" (Gmail was not ticked) or "failed"."""
        if not self.config.composio_google:
            return "failed"

        def one(name: str) -> str:
            values = query.get(name) or [""]
            return str(values[0] or "")

        if one("status").lower() != "success":
            return "failed"
        client, business_id = self._google_data_road(owner_id)
        if client is None or business_id is None:
            return "failed"
        try:
            status, result = client.composio("confirm", {
                "business_id": business_id,
                "connected_account_id": one("connected_account_id"),
                "state": one("state"),
            })
        except WorkerApiUnreachable:
            return "failed"
        if status != 200 or not result.get("connected"):
            return "failed"
        scopes = result.get("scopes")
        # WP84c: Gmail counts only when the grant can read the inbox.
        if isinstance(scopes, list) and not any(
            (str(s).strip() if "://" in str(s) else
             "https://www.googleapis.com/auth/" + str(s).strip()) in _GMAIL_READ_SCOPES
            for s in scopes
        ):
            return "partial"
        return "connected"

    def google_data_disconnect_for(self, owner_id: str) -> tuple[int, dict]:
        """(status, payload) for POST /api/google-data/disconnect."""
        client, business_id = self._google_data_road(owner_id)
        if client is None or business_id is None:
            return 503, {"error": "not_ready"}
        try:
            status, result = client.composio("disconnect", {"business_id": business_id})
        except WorkerApiUnreachable:
            return 502, {"error": "workspace_not_reachable"}
        if status != 200:
            return 502, {"error": "not_disconnected"}
        return 200, {"removed": bool(result.get("removed"))}

    # -- WP79a: the owner's own apps (QuickBooks first) ----------------------
    # The same road as WP78b, per app. The business id always comes from
    # the signed-in owner's record, never from the request; the app key
    # is checked against the short list below before anything is sent.

    APPS_CALLBACK = "/connect/app/callback"
    CONNECTABLE_APPS = ("quickbooks", "hubspot", "outlook")
    # WP79g: the kinds of change the owner switches, and their states.
    SWITCH_KINDS = ("quickbooks", "quickbooks_records", "quickbooks_messages",
                    "quickbooks_customers", "hubspot", "hubspot_records", "outlook")
    SWITCH_STATES = ("on", "off", "not_ready", "paused")

    @classmethod
    def _clean_switches(cls, raw: Any) -> list[dict] | None:
        """The worker's per-kind states, kept to known kinds and fields."""
        if not isinstance(raw, list):
            return None
        out = []
        for one in raw:
            if (not isinstance(one, dict) or one.get("kind") not in cls.SWITCH_KINDS
                    or one.get("state") not in cls.SWITCH_STATES):
                continue
            entry = {"kind": one["kind"], "state": one["state"]}
            week = str(one.get("ready_week") or "")
            if one["state"] == "not_ready" and re.fullmatch(r"\d{4}-\d{2}-\d{2}", week):
                entry["ready_week"] = week
            if one["state"] == "paused":
                entry["chosen"] = bool(one.get("chosen"))
            waiting = one.get("waiting")
            if isinstance(waiting, int) and not isinstance(waiting, bool) and 0 <= waiting < 10000:
                entry["waiting"] = waiting
            out.append(entry)
        return out

    def apps_status_for(self, owner_id: str) -> tuple[int, dict]:
        """(status, payload) for GET /api/apps/connections."""
        empty = {"apps": {k: {"available": False, "connected": False, "paused": False,
                              "own_app": False, "writes": False,
                              "records": False}
                          for k in self.CONNECTABLE_APPS}}
        if not self.config.composio_apps:
            # Off here: no worker round-trip on every app load. A
            # connection made earlier is still listed by the worker's
            # own status once the switch is back on.
            return 200, empty
        client, business_id = self._google_data_road(owner_id)
        if client is None or business_id is None:
            return 200, empty
        try:
            status, result = client.connected_app("status", {"business_id": business_id})
        except WorkerApiUnreachable:
            return 502, {"error": "workspace_not_reachable"}
        if status == 404:  # not provisioned yet, or an older worker
            return 200, empty
        if status != 200 or not isinstance(result.get("apps"), dict):
            return 502, {"error": "workspace_api_error"}
        out = {}
        for key in self.CONNECTABLE_APPS:
            one = result["apps"].get(key)
            one = one if isinstance(one, dict) else {}
            out[key] = {
                "available": bool(self.config.composio_apps and one.get("available")),
                "connected": bool(one.get("connected")),
                "paused": bool(one.get("paused")),
                "own_app": bool(one.get("own_app")),
                "writes": bool(one.get("writes")),
                "records": bool(one.get("records")),
            }
            switches = self._clean_switches(one.get("switches"))
            if switches is not None:
                out[key]["switches"] = switches
        return 200, {"apps": out}

    def app_switch_for(self, owner_id: str, kind: Any, on: Any) -> tuple[int, dict]:
        """(status, payload) for POST /api/apps/switch (WP79g). The owner's
        own on/off for one kind of change; the business is always the
        signed-in owner's. Works with the apps switch off: turning a kind
        off must always be possible."""
        if kind not in self.SWITCH_KINDS:
            return 400, {"error": "unknown_kind"}
        if not isinstance(on, bool):
            return 400, {"error": "on_must_be_true_or_false"}
        client, business_id = self._google_data_road(owner_id)
        if client is None or business_id is None:
            return 503, {"error": "not_ready"}
        try:
            status, result = client.connected_app("switch", {
                "business_id": business_id, "kind": kind, "on": on, "owner_id": owner_id})
        except WorkerApiUnreachable:
            return 502, {"error": "workspace_not_reachable"}
        if status in (400, 404, 409):
            return status, {"error": str(result.get("error") or "refused")}
        if status != 200:
            return 502, {"error": "not_switched"}
        out = {"kind": kind, "on": bool(result.get("on"))}
        if not on:
            out["cancelled"] = int(result.get("cancelled") or 0)
            if result.get("cancel_failed"):
                out["cancel_failed"] = True
            if result.get("list_failed"):
                out["list_failed"] = True
        return 200, out

    def app_start_for(self, owner_id: str, app: str) -> tuple[int, dict]:
        """(status, {"redirect": url}) for GET /connect/app/start?app=…"""
        if not self.config.composio_apps or app not in self.CONNECTABLE_APPS:
            return 404, {"error": "not_found"}
        client, business_id = self._google_data_road(owner_id)
        if client is None or business_id is None:
            return 503, {"error": "not_ready"}
        callback = self.config.public_base_url + self.APPS_CALLBACK
        try:
            status, result = client.connected_app(
                "link", {"business_id": business_id, "app": app, "callback_url": callback})
        except WorkerApiUnreachable:
            return 502, {"error": "workspace_not_reachable"}
        redirect = str(result.get("redirect_url") or "") if status == 200 else ""
        host = (urllib.parse.urlsplit(redirect).hostname or "").lower()
        if not redirect.startswith("https://") or not (
            host == "composio.dev" or host.endswith(".composio.dev")
        ):
            return 502, {"error": "not_started"}
        return 200, {"redirect": redirect}

    def app_finish_for(self, owner_id: str, query: dict) -> tuple[str, str]:
        """(app, outcome) for GET /connect/app/callback; the outcome is
        "connected" or "failed", and the app "" when it isn't one of ours."""
        def one(name: str) -> str:
            values = query.get(name) or [""]
            return str(values[0] or "")

        app = one("app")
        if app not in self.CONNECTABLE_APPS:
            return "", "failed"
        if not self.config.composio_apps or one("status").lower() != "success":
            return app, "failed"
        client, business_id = self._google_data_road(owner_id)
        if client is None or business_id is None:
            return app, "failed"
        try:
            status, result = client.connected_app("confirm", {
                "business_id": business_id,
                "app": app,
                "connected_account_id": one("connected_account_id"),
                "state": one("state"),
            })
        except WorkerApiUnreachable:
            return app, "failed"
        if status != 200 or not result.get("connected"):
            return app, "failed"
        return app, "connected"

    def app_disconnect_for(self, owner_id: str, app: str) -> tuple[int, dict]:
        """(status, payload) for POST /api/apps/disconnect. Works with the
        switch off: disconnecting must always be possible."""
        if app not in self.CONNECTABLE_APPS:
            return 400, {"error": "unknown_app"}
        client, business_id = self._google_data_road(owner_id)
        if client is None or business_id is None:
            return 503, {"error": "not_ready"}
        try:
            status, result = client.connected_app(
                "disconnect", {"business_id": business_id, "app": app})
        except WorkerApiUnreachable:
            return 502, {"error": "workspace_not_reachable"}
        if status != 200:
            return 502, {"error": "not_disconnected"}
        return 200, {"removed": bool(result.get("removed"))}

    # -- WP70a: Slack events ------------------------------------------------

    def slack_events(self, raw: bytes, headers: Any) -> tuple[int, dict]:
        """(status, payload) for POST /slack/events (see web_slack.py).

        Slack must hear back within 3 seconds, so the event is handed to
        the worker on a background thread and the answer is immediate.
        The worker serves the pilot only at launch (WP70a).
        """
        import threading

        import web_slack

        def forward(event: dict) -> None:
            client = self._deployment_worker()
            if client is None:
                return

            def send() -> None:
                try:
                    client.slack_event(event)
                except WorkerApiUnreachable:
                    # No body or ids: just that one was dropped. Slack
                    # retries, and the retry is forwarded.
                    import logging

                    logging.getLogger("web_auth").warning(
                        "slack: the worker did not answer; event not delivered")

            threading.Thread(target=send, name="slack-forward", daemon=True).start()

        return web_slack.handle(
            raw, headers,
            enabled=self.config.slack_events,
            secret=self.config.slack_signing_secret,
            forward=forward,
        )

    def recall_chat(self, raw: bytes, token: str | None) -> tuple[int, dict]:
        """(status, payload) for POST /recall/chat (see web_recall.py)."""
        import threading

        import web_recall

        def forward(chat: dict) -> None:
            client = self._deployment_worker()
            if client is None:
                return

            def send() -> None:
                try:
                    client.meeting_chat(chat)
                except WorkerApiUnreachable:
                    import logging

                    logging.getLogger("web_auth").warning(
                        "meeting chat: the worker did not answer; line not delivered")

            threading.Thread(target=send, name="recall-forward", daemon=True).start()

        return web_recall.handle(raw, token, secret=self.config.recall_webhook_token,
                                 forward=forward)

    def meeting_choice_for(self, owner_id: str, payload: object) -> tuple[int, dict]:
        """(status, payload) for POST /api/meetings/choice (WP71)."""
        if not isinstance(payload, dict):
            return 400, {"error": "a JSON object is needed"}
        body = {k: payload.get(k) for k in ("meeting_id", "choice", "scope") if k in payload}
        client = self._worker_for(self._business_or_raise(owner_id))
        if client is None:
            return 409, {"error": "workspace_not_wired"}
        try:
            return client.meeting_choice(body)
        except WorkerApiUnreachable:
            return self._unreachable("workspace_not_reachable")

    # -- the owner's brief questions (WP79c) ---------------------------
    #
    # Thin forwards to the worker, which keeps the questions and does
    # every check. Off (404) here unless MWP_BRIEF_QUESTIONS=1.

    def brief_questions_for(self, owner_id: str) -> tuple[int, dict]:
        """(status, payload) for GET /api/brief-questions."""
        if not self.config.brief_questions:
            return 404, {"error": "not found"}
        client = self._worker_for(self._business_or_raise(owner_id))
        if client is None:
            return 409, {"wired": False, "error": "not_wired"}
        try:
            status, payload = client.brief_questions()
        except WorkerApiUnreachable:
            return self._unreachable("workspace_not_reachable")
        if status == 404:
            return 404, {"error": "not found"}
        if status != 200:
            return self._unreachable("workspace_api_error")
        return 200, payload

    def change_brief_questions_for(self, owner_id: str, payload: object) -> tuple[int, dict]:
        """(status, payload) for POST /api/brief-questions: add or remove."""
        if not self.config.brief_questions:
            return 404, {"error": "not found"}
        if not isinstance(payload, dict):
            return 400, {"error": "a JSON object is needed"}
        action = payload.get("action")
        if action == "remove":
            body = {"action": "remove", "id": str(payload.get("id") or "")[:40]}
        elif action == "add":
            fields = {}
            for key, limit in (("question", 200), ("source", 120), ("query", 120)):
                value = payload.get(key, "")
                if not isinstance(value, str):
                    return 400, {"error": f"{key} must be text"}
                fields[key] = value[:limit]
            body = {"action": "add", **fields}
        else:
            return 400, {"error": "bad_action"}
        client = self._worker_for(self._business_or_raise(owner_id))
        if client is None:
            return 409, {"wired": False, "error": "not_wired"}
        try:
            status, answer = client.change_brief_questions(body)
        except WorkerApiUnreachable:
            return self._unreachable("workspace_not_reachable")
        if status == 404 and action == "add":
            return 404, {"error": "not found"}
        if status not in (200, 400, 404, 409):
            return self._unreachable("workspace_api_error")
        return status, answer

    # -- routines (WP79e-1) -------------------------------------------
    #
    # Thin forwards to the worker, which keeps the routines, writes every
    # read-back and does every check. Off (404) here unless MWP_ROUTINES=1.

    _ROUTINE_ACTIONS = ("preview", "create", "pause", "resume", "remove")

    _OWN_NUMBER_ACTIONS = ("status", "start", "verify", "remove")

    def own_number_for(self, owner_id: str, payload: object) -> tuple[int, dict]:
        """(status, payload) for POST /api/phone/own-number (WP82c-8).

        The worker holds the carrier key and records "verified" only after
        its own check of the code; this relays, bound to the request's
        business and the account tag. Trial and paid plans only."""
        if not self.config.own_caller_id:
            return 404, {"error": "not found"}
        if not isinstance(payload, dict) or payload.get("action") not in self._OWN_NUMBER_ACTIONS:
            return 400, {"error": "bad_action"}
        action = payload["action"]
        business = self._business_or_raise(owner_id)
        if not _number_wanted(business) and action != "remove":
            # Removing stays open whatever the plan: an owner can always
            # withdraw their own number.
            self._note_own_number(owner_id, str(business.get("business_id") or ""),
                                  "off", {})
            if action == "status":
                return 200, {"available": False, "reason": "plan_needed"}
            return 200, {"status": "plan_needed"}
        business_id = str(business.get("business_id") or "")
        body: dict = {"business_id": business_id, "account": _account_tag(owner_id)}
        if action == "start":
            number, method = payload.get("number"), payload.get("method", "call")
            if not isinstance(number, str) or not isinstance(method, str):
                return 400, {"error": "number_required"}
            body.update(number=number[:40], method="sms" if method == "sms" else "call")
        if action == "verify":
            code = payload.get("code")
            if not isinstance(code, str):
                return 400, {"error": "code_required"}
            body["code"] = code.strip()[:8]
        if action in ("verify", "status"):
            # WP82c-8b: where the one email goes if the number later needs
            # confirming again; refreshed whenever the page loads.
            owner = self.store.get_owner_by_id(owner_id) or {}
            body["owner_email"] = str(owner.get("email") or "")[:254]
        client = self._deployment_worker(business_id)
        if client is None:
            return 409, {"wired": False, "error": "not_wired"}
        try:
            status, answer = client.own_number(action, body)
        except WorkerApiUnreachable:
            return self._unreachable("workspace_not_reachable")
        if status in (403, 404, 409):
            # Off, not allowlisted, another account, or the pilot: one answer.
            self._note_own_number(owner_id, business_id, "off", {})
            if action == "status":
                return 200, {"available": False, "reason": "not_available"}
            return 200, {"status": "not_available"}
        if status != 200 or not isinstance(answer, dict):
            return self._unreachable("workspace_api_error")
        self._note_own_number(owner_id, business_id, action, answer)
        return 200, answer

    def _note_own_number(self, owner_id: str, business_id: str, action: str,
                         answer: dict) -> None:
        """WP82c-8c: keep a yes/no on the business record (never the number)
        so the setup screen can warn that a new mobile means verifying the
        business number again."""
        if action == "verify" and answer.get("status") == "verified":
            has = True
        elif action == "remove" and answer.get("status") == "removed":
            has = False
        elif action == "status":
            has = (bool(answer.get("available")) and bool(answer.get("verified_number"))
                   and bool(answer.get("in_use")))
        elif action == "off":  # plan ended, switched off, or not this account's
            has = False
        else:
            return
        try:
            self.store.update_business_keys(
                owner_id, business_id,
                lambda cur: ({"own_number_verified": has}
                             if bool(cur.get("own_number_verified")) != has else None))
        except Exception as exc:  # noqa: BLE001 - only a hint for the setup screen
            _log.warning("own number note failed (%s)", type(exc).__name__)

    def routines_for(self, owner_id: str) -> tuple[int, dict]:
        """(status, payload) for GET /api/routines."""
        if not self.config.routines:
            return 404, {"error": "not found"}
        client = self._worker_for(self._business_or_raise(owner_id))
        if client is None:
            return 409, {"wired": False, "error": "not_wired"}
        try:
            status, payload = client.routines()
        except WorkerApiUnreachable:
            return self._unreachable("workspace_not_reachable")
        if status == 404:
            return 404, {"error": "not found"}
        if status != 200:
            return self._unreachable("workspace_api_error")
        return 200, payload

    def change_routines_for(self, owner_id: str, payload: object) -> tuple[int, dict]:
        """(status, payload) for POST /api/routines."""
        if not self.config.routines:
            return 404, {"error": "not found"}
        if not isinstance(payload, dict) or payload.get("action") not in self._ROUTINE_ACTIONS:
            return 400, {"error": "bad_action"}
        body: dict = {"action": payload["action"]}
        if payload["action"] in ("preview", "create"):
            kind, cadence, when = payload.get("kind", "chase_invoices"), payload.get("cadence"), payload.get("time")
            if not all(isinstance(v, str) for v in (kind, cadence, when)):
                return 400, {"error": "bad_schedule"}
            body.update(kind=kind[:40], cadence=cadence[:20], time=when[:5])
            days = payload.get("days")
            if days is not None:
                if not isinstance(days, list) or len(days) > 7 or not all(
                        isinstance(d, int) and not isinstance(d, bool) for d in days):
                    return 400, {"error": "bad_schedule"}
                body["days"] = days
            dom = payload.get("day_of_month")
            if dom is not None:
                if not isinstance(dom, int) or isinstance(dom, bool):
                    return 400, {"error": "bad_schedule"}
                body["day_of_month"] = dom
            if payload["action"] == "create":
                body["readback_confirmed"] = payload.get("readback_confirmed") is True
        else:
            body["id"] = str(payload.get("id") or "")[:40]
        client = self._worker_for(self._business_or_raise(owner_id))
        if client is None:
            return 409, {"wired": False, "error": "not_wired"}
        try:
            status, answer = client.change_routines(body)
        except WorkerApiUnreachable:
            return self._unreachable("workspace_not_reachable")
        if status not in (200, 400, 404, 409):
            return self._unreachable("workspace_api_error")
        return status, answer

    def approve_run_for(self, owner_id: str, payload: object) -> tuple[int, dict]:
        """(status, payload) for POST /api/routines/approve-run: the batch
        yes. The PIN, when given, is forwarded and never stored or logged."""
        if not self.config.routines:
            return 404, {"error": "not found"}
        if not isinstance(payload, dict):
            return 400, {"error": "bad_request"}
        run_id, ids = payload.get("run_id"), payload.get("ids")
        if not isinstance(run_id, str) or not isinstance(ids, list) or len(ids) > 50 \
                or not all(isinstance(i, str) for i in ids):
            return 400, {"error": "bad_request"}
        body: dict = {"run_id": run_id[:40], "ids": [i[:64] for i in ids],
                      "readback_confirmed": payload.get("readback_confirmed") is True}
        pin = payload.get("pin")
        if isinstance(pin, str) and pin:
            body["pin"] = pin
        return self._queue_action(owner_id, lambda client: client.approve_run(body))

    def meeting_ask_for(self, owner_id: str, payload: object) -> tuple[int, dict]:
        """(status, payload) for POST /api/meetings/ask (WP71b)."""
        question = payload.get("question") if isinstance(payload, dict) else None
        if not isinstance(question, str) or not question.strip():
            return 400, {"error": "question_needed"}
        client = self._worker_for(self._business_or_raise(owner_id))
        if client is None:
            return 409, {"error": "workspace_not_wired"}
        try:
            return client.meeting_ask({"question": question.strip()[:300]})
        except WorkerApiUnreachable:
            return self._unreachable("workspace_not_reachable")

    def support_reconnect_for(self, owner_id: str, payload: object) -> tuple[int, dict]:
        """(status, payload) for POST /api/support/reconnect (WP81).

        The ask is the signed-in owner's own, for their own
        workspace: only "what" (email or calendar) is taken from
        the request, and the worker records it only while its
        health record says that connection needs reconnecting.
        """
        what = payload.get("what") if isinstance(payload, dict) else None
        if what not in ("email", "calendar"):
            return 400, {"error": "what_needed"}
        client = self._worker_for(self._business_or_raise(owner_id))
        if client is None:
            return 409, {"error": "workspace_not_wired"}
        try:
            return client.support_reconnect({"what": what})
        except WorkerApiUnreachable:
            return self._unreachable("workspace_not_reachable")

    def meeting_note_for(self, owner_id: str, key: str) -> tuple[int, dict]:
        """(status, payload) for GET /api/meetings/note?key= (WP71)."""
        client = self._worker_for(self._business_or_raise(owner_id))
        if client is None:
            return 404, {"error": "not found"}
        try:
            return client.meeting_note(key)
        except WorkerApiUnreachable:
            return self._unreachable("workspace_not_reachable")

    def import_google_token(
        self, payload: object, key: str | None
    ) -> tuple[int, dict]:
        """(status, payload) for POST /api/admin/import-google-token."""
        if not self.config.import_key:
            return 503, {"error": "import_not_configured"}
        if not key or not hmac.compare_digest(key, self.config.import_key):
            return 401, {"error": "unauthorized"}
        if not isinstance(payload, dict):
            return 400, {"error": "the token record must be a JSON object"}
        client = self._deployment_worker()
        if client is None:
            return 503, {"error": "worker_not_configured"}
        try:
            status, result = client.import_google_token(payload)
        except WorkerApiUnreachable:
            return 502, {"error": "workspace_not_reachable"}
        if status in (200, 400, 404):
            return status, result
        return 502, {"error": "workspace_api_error"}


# ---------------------------------------------------------------------------
# The wizard's field rules (WP29)

WIZARD_PLANS = ("free", "workpal", "team")

# WP82a-3b: the owner's own details an added business's wizard starts
# from (never the business's details, email address, number or jobs).
_PREFILL_WIZARD_KEYS = ("owner_mobile", "assistant_name", "voice", "email_provider")

# String fields the wizard may send, with their length caps. "pin" is
# deliberately not one of them: it is handled apart and never stored.
_WIZARD_STRING_FIELDS = {
    "business_name": 120,
    "business_does": 500,
    "business_based": 120,
    "kind_of_work": 60,
    "email_provider": 40,
    "email_address": 254,
    "number_choice": 40,
    "voice": 80,
    "assistant_name": 80,
    "owner_mobile": 40,
}

# The wizard keys the public state exposes (pin_hash is not a wizard
# key at all; it lives on the record and is never returned).
_WIZARD_PUBLIC_KEYS = (
    "kind_of_work",
    "jobs",
    "business_name",
    "business_does",
    "business_based",
    "email_provider",
    "email_address",
    "plan_interest",
    "number_choice",
    "voice",
    "assistant_name",
    "owner_mobile",
    "call_permission",
)


def _number_wanted(business: dict) -> bool:
    billing = business.get("billing") or {}
    return str(billing.get("billing_status") or "") in ("trialing", "active")


def _phone_line_due(business: dict) -> bool:
    """A finished business still owed its number: retry provisioning."""
    line = business.get("phone_line")
    if not isinstance(line, dict):
        # Never asked (the pilot, and every business provisioned before
        # this): ask once, whatever the plan. A hand-made line comes back
        # as "held"; a worker with no pool says "off" and that settles it.
        return True
    if not _number_wanted(business):
        return False
    status = str(line.get("status") or "off")
    if status == "refused":
        if line.get("reason") != "account_cap":
            return True
        # WP82c-5: numbers cooling for sister businesses count toward the
        # cap for 90 days, so a cap refusal can lift by itself: retry once a
        # day. A line refused before this (no time) is due now.
        at = line.get("at")
        if not isinstance(at, (int, float)) or isinstance(at, bool):
            return True
        return time.time() - float(at) >= CAP_RETRY_SECONDS
    # WP82c-2: a number on hold comes back when the plan is live again; a
    # release still due is never re-claimed (release first).
    return status in ("pending", "not_eligible", "on_hold")


_RELEASABLE = ("held", "pending", "release_due", "refused")
_RELEASES_LOCK = threading.Lock()
_RELEASES_IN_FLIGHT: set[str] = set()
SLOW_NUMBER_SECONDS = 7 * 86400
CAP_RETRY_SECONDS = 86400
TRIAL_NOTICE_SECONDS = 3 * 86400


def public_phone_line(business: dict) -> dict:
    """What the app shows: ``ready`` (with the number), ``on_its_way``,
    ``plan_needed`` (Free: in-app voice only) or ``off`` (no pool here)."""
    line = business.get("phone_line") or {}
    status = str(line.get("status") or "off")
    if status == "held" and line.get("number"):
        out = {"status": "ready", "number": str(line["number"])}
        billing = business.get("billing") if isinstance(business.get("billing"), dict) else {}
        if plan_set_to_cancel(billing) and billing.get("billing_status") in ("trialing", "active"):
            # (A past-due plan shows the past-due words in Plan instead.)
            # WP82c-5: the owner set the plan to cancel: the number goes on
            # hold when it ends (shown with or without a date).
            out["plan_ending"] = True
            ends = plan_ends(billing)
            if ends:
                out["ends"] = ends
            return out
        # WP82c-3: a trial ending within 3 days says the number stays while
        # the plan runs (Stripe sends its own trial-ending email).
        trial_end = str(billing.get("trial_end") or "")
        if billing.get("billing_status") == "trialing" and trial_end:
            try:
                left = (datetime.fromisoformat(trial_end) - datetime.now(timezone.utc)).total_seconds()
            except (ValueError, TypeError):
                left = -1
            if 0 < left <= TRIAL_NOTICE_SECONDS:
                out["trial_ends"] = trial_end
        return out
    if status in ("on_hold", "release_due") and line.get("number"):
        # WP82c-2: the plan ended; the number waits 90 days for them.
        until = str(line.get("hold_until") or "")
        if until:
            try:
                if datetime.fromisoformat(until) <= datetime.now(timezone.utc):
                    return {"status": "plan_needed"}
            except ValueError:
                until = ""
        out = {"status": "on_hold", "number": str(line["number"])}
        if until:
            out["hold_until"] = until
        return out
    if status == "off":
        return {"status": "off"}
    if _number_wanted(business):
        out = {"status": "on_its_way"}
        since = line.get("since")
        if (status == "pending" and isinstance(since, (int, float))
                and time.time() - float(since) > SLOW_NUMBER_SECONDS):
            out["slow"] = True  # WP82c-3: tell the owner after a week
        return out
    return {"status": "plan_needed"}


def _phone_line_from(payload: Any) -> dict:
    line = payload.get("phone_line") if isinstance(payload, dict) else None
    if not isinstance(line, dict):
        return {"status": "off"}  # an older worker: no pool
    status = str(line.get("status") or "off")
    if status not in ("held", "pending", "not_eligible", "refused", "off"):
        status = "off"
    out = {"status": status}
    if status == "refused" and isinstance(line.get("reason"), str):
        out["reason"] = line["reason"][:32]
    if status == "held" and isinstance(line.get("number"), str):
        out["number"] = line["number"][:32]
    return out


def _account_tag(owner_id: str) -> str:
    """An opaque per-account tag for the worker (WP82b-2b): never the id."""
    if not owner_id:
        return ""
    return hashlib.sha256(("mwp-account:" + str(owner_id)).encode("utf-8")).hexdigest()[:24]


def _public_wizard_state(business: dict) -> dict:
    wizard = business.get("wizard") or {}
    public = {k: wizard[k] for k in _WIZARD_PUBLIC_KEYS if k in wizard}
    if "plan_interest" not in public and wizard.get("plan"):
        # A record written before WP44 carries the interest under
        # the old key; the wizard prefills from plan_interest now.
        public["plan_interest"] = wizard["plan"]
    provisioning = business.get("provisioning") or {}
    return {
        "business_id": business.get("business_id", ""),
        "wizard": public,
        "pin_set": bool(business.get("pin_hash")),
        "wizard_complete": bool(wizard.get("wizard_complete")),
        # WP82c-8c: a new mobile means the business number is verified again.
        "own_number_verified": bool(business.get("own_number_verified")),
        # WP44: where the worker provisioning stands — "done" only
        # when the worker has the business; anything else and the
        # wizard shows its still-finishing state instead of claiming
        # a setup that has not landed.
        "provisioning": provisioning.get("status", "pending"),
    }


def _wizard_complete(wizard: dict, business: dict) -> bool:
    """True when steps 2, 5 and 6 have all given the wizard their fields.

    Step 2 is the business details (what the business does, or the
    real name the signup carried), step 5 the plan interest (WP44;
    a legacy ``plan`` key from before WP44 counts), step 6 the
    mobile plus the PIN (judged by its stored hash, never the raw
    value).
    """
    step2 = bool(wizard.get("business_does") or wizard.get("business_name"))
    step5 = bool(wizard.get("plan_interest") or wizard.get("plan"))
    step6 = bool(wizard.get("owner_mobile")) and bool(business.get("pin_hash"))
    return step2 and step5 and step6


def _wizard_missing(wizard: dict, business: dict) -> list[str]:
    """The completion fields the wizard still lacks, by name (WP44).

    The names are the ones the wizard renders for the owner —
    ``business`` (step 2), ``plan`` (step 5), ``mobile`` and
    ``pin`` (step 6) — so a Finish that leaves the wizard
    incomplete, and the app gate's bounce, can say what is missing
    instead of silently starting over.
    """
    missing: list[str] = []
    if not (wizard.get("business_does") or wizard.get("business_name")):
        missing.append("business")
    if not (wizard.get("plan_interest") or wizard.get("plan")):
        missing.append("plan")
    if not wizard.get("owner_mobile"):
        missing.append("mobile")
    if not business.get("pin_hash"):
        missing.append("pin")
    return missing


def _validate_wizard_payload(payload: object) -> tuple[dict, str | None]:
    """A wizard PUT body as (cleaned fields, raw PIN or None).

    Raises WizardError on the first bad field; the caller stores
    nothing in that case. Unknown keys are ignored, so a newer wizard
    can send fields an older server does not know yet.
    """
    if not isinstance(payload, dict):
        raise WizardError("the wizard update must be a JSON object")
    cleaned: dict = {}
    for key, cap in _WIZARD_STRING_FIELDS.items():
        if key not in payload or payload[key] is None:
            continue
        value = payload[key]
        if not isinstance(value, str):
            raise WizardError(f"{key} must be text")
        value = value.strip()
        if len(value) > cap:
            raise WizardError(f"{key} is too long")
        cleaned[key] = value
    if "email_address" in cleaned and cleaned["email_address"] and "@" not in cleaned["email_address"]:
        raise WizardError("email_address does not look like an email address")
    # WP44: the wizard records plan INTEREST only. The record's
    # ``plan`` is billing's source of truth and moves only on a
    # verified Stripe webhook (WP32); a wizard that wrote it made
    # the app report a paid plan with no card, trial, or
    # subscription behind it. The legacy "plan" key is accepted and
    # lands in the same place, so an older wizard build cannot
    # resurrect the write.
    for key in ("plan_interest", "plan"):
        if key in payload and payload[key] is not None:
            if payload[key] not in WIZARD_PLANS:
                raise WizardError(
                    "plan must be one of: " + ", ".join(WIZARD_PLANS)
                )
            cleaned["plan_interest"] = payload[key]
            break
    if "jobs" in payload and payload["jobs"] is not None:
        jobs = payload["jobs"]
        if not isinstance(jobs, list) or any(not isinstance(j, str) for j in jobs):
            raise WizardError("jobs must be a list of job names")
        cleaned["jobs"] = [j.strip() for j in jobs if j.strip()][:50]
        if any(len(j) > 200 for j in cleaned["jobs"]):
            raise WizardError("a job name is too long")
    if "call_permission" in payload and payload["call_permission"] is not None:
        if not isinstance(payload["call_permission"], bool):
            raise WizardError("call_permission must be true or false")
        cleaned["call_permission"] = payload["call_permission"]
    pin: str | None = None
    if "pin" in payload and payload["pin"] is not None:
        candidate = payload["pin"]
        if not isinstance(candidate, str) or not re.fullmatch(r"[0-9]{6}", candidate):
            raise WizardError("the PIN must be exactly 6 digits")
        pin = candidate
    return cleaned, pin


def _set_yaml_section_value(text: str, section: str, key: str, value: str) -> str:
    """Set one ``key:`` under a top-level ``section:`` in YAML text.

    Line-based on purpose: the file is a template full of comments and
    sections this service does not own, so only the one value line
    changes and everything else is preserved byte for byte. A missing
    section or key leaves the text unchanged.
    """
    lines = text.split("\n")
    in_section = False
    for i, line in enumerate(lines):
        stripped = line.strip()
        if line and not line[0].isspace() and stripped.endswith(":") and not stripped.startswith("#"):
            in_section = stripped[:-1].strip() == section
            continue
        if in_section and re.match(rf"^\s+{re.escape(key)}\s*:", line):
            indent = line[: len(line) - len(line.lstrip())]
            lines[i] = f"{indent}{key}: {json.dumps(value, ensure_ascii=False)}"
            break
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# The settings field rules (WP31)
#
# The same vocabulary the worker's settings routes speak: the six
# call-rule fields plus assistant_name and voice, and the
# call-opening preference opening_style (one of the worker's two
# styles). Validation here is
# plan-level sanity (times are HH:MM, counts are non-negative); the
# worker re-validates with its own resolver and its verdict is final.

_SETTINGS_TIME_KEYS = ("morning_time", "quiet_start", "quiet_end")
_SETTINGS_COUNT_KEYS = ("urgent_limit", "followup_cap")
_SETTINGS_RULE_KEYS = _SETTINGS_TIME_KEYS + _SETTINGS_COUNT_KEYS + (
    "followup_gap_hours",
)
_TIME_SHAPE = re.compile(r"^(\d{1,2}):(\d{2})$")


def _settings_time(key: str, value: object) -> str:
    if not isinstance(value, str):
        raise SettingsError(f"{key} must be a time like 08:00")
    match = _TIME_SHAPE.match(value.strip())
    if match is None or int(match.group(1)) > 23 or int(match.group(2)) > 59:
        raise SettingsError(f"{key} must be a time like 08:00")
    return f"{int(match.group(1)):02d}:{int(match.group(2)):02d}"


def _settings_count(key: str, value: object) -> int:
    if isinstance(value, bool):
        raise SettingsError(f"{key} must be a whole number, 0 or more")
    if isinstance(value, int):
        number = value
    elif isinstance(value, float) and value.is_integer():
        number = int(value)
    elif isinstance(value, str) and value.strip().isdigit():
        number = int(value.strip())
    else:
        raise SettingsError(f"{key} must be a whole number, 0 or more")
    if number < 0:
        raise SettingsError(f"{key} must be 0 or more")
    return number


def _settings_gap(key: str, value: object) -> int | float:
    if isinstance(value, bool):
        raise SettingsError(f"{key} must be a number of hours, 0 or more")
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        try:
            number = float(value.strip())
        except ValueError:
            raise SettingsError(
                f"{key} must be a number of hours, 0 or more"
            ) from None
    else:
        raise SettingsError(f"{key} must be a number of hours, 0 or more")
    if number < 0:
        raise SettingsError(f"{key} must be 0 or more")
    return int(number) if number.is_integer() else number


def _validate_settings_payload(payload: object) -> dict:
    """A settings PUT body as cleaned fields in the worker's vocabulary.

    Raises SettingsError on the first bad field; the caller stores
    nothing in that case. Unknown keys and explicit Nones are ignored,
    so the app can send its whole panel and newer fields do not break
    an older server.
    """
    if not isinstance(payload, dict):
        raise SettingsError("the settings update must be a JSON object")
    cleaned: dict = {}
    for key in _SETTINGS_TIME_KEYS:
        if key in payload and payload[key] is not None:
            cleaned[key] = _settings_time(key, payload[key])
    for key in _SETTINGS_COUNT_KEYS:
        if key in payload and payload[key] is not None:
            cleaned[key] = _settings_count(key, payload[key])
    if "followup_gap_hours" in payload and payload["followup_gap_hours"] is not None:
        cleaned["followup_gap_hours"] = _settings_gap(
            "followup_gap_hours", payload["followup_gap_hours"]
        )
    for key, cap in (("assistant_name", 80), ("voice", 200)):
        if key not in payload or payload[key] is None:
            continue
        value = payload[key]
        if not isinstance(value, str) or not value.strip():
            raise SettingsError(f"{key} must be text")
        value = value.strip()
        if len(value) > cap:
            raise SettingsError(f"{key} is too long")
        cleaned[key] = value
    if "opening_style" in payload and payload["opening_style"] is not None:
        value = payload["opening_style"]
        if not isinstance(value, str) or value.strip().lower() not in (
            "check_in",
            "business",
        ):
            raise SettingsError("opening_style must be check_in or business")
        cleaned["opening_style"] = value.strip().lower()
    return cleaned


def _validate_pin_payload(payload: object) -> str:
    """The PIN a settings PIN update carries, or SettingsError (WP45).

    ASCII digits only, 6 to 12 of them (pin_gate's floor is six),
    typed twice and matching. The messages are the owner's words —
    the app shows them as they are.
    """
    if not isinstance(payload, dict):
        raise SettingsError("Enter your new PIN twice.")
    pin = payload.get("pin")
    if not isinstance(pin, str) or not pin:
        raise SettingsError("Enter a new PIN.")
    if any(char not in "0123456789" for char in pin):
        raise SettingsError("Your PIN can only be digits.")
    if not 6 <= len(pin) <= 12:
        raise SettingsError("Your PIN needs 6 to 12 digits.")
    if pin != payload.get("confirm"):
        raise SettingsError("The two PINs do not match. Type the same PIN twice.")
    return pin


# WP51: the owner's words for a refused PIN change. The app shows
# ``error`` as it is; ``code`` is the machine-readable reason.
_PIN_CHANGE_WORDS = {
    "current_pin_required": "Enter your current PIN to change it.",
    "current_pin_incorrect": "That is not your current PIN, so your PIN has not changed.",
    "pin_locked": (
        "Too many wrong PINs, so PIN changes and approvals are paused for 30 "
        "minutes. Your PIN is unchanged. Forgot it? Tap Forgot your PIN."
    ),
}
_PIN_CHANGE_STORE_WORDS = (
    "PIN approvals are paused to keep your account safe. It's not something you did. "
    "Your PIN is unchanged. Tap Forgot your PIN to reset it and turn approvals back on."
)

# The unwired record's change limit: the worker gate's defaults
# (pin_gate.DEFAULT_PIN_FAILURE_*), so both roads behave alike.
_PIN_CHANGE_FAILURE_LIMIT = 5
_PIN_CHANGE_FAILURE_WINDOW = 60 * 60
_PIN_CHANGE_LOCKOUT = 30 * 60
_PIN_CHANGE_LOCK = threading.Lock()


def _current_pin_of(payload: object) -> str | None:
    """The current PIN a settings PIN change carries, or None (WP51)."""
    if not isinstance(payload, dict):
        return None
    current = payload.get("current_pin")
    return current if isinstance(current, str) and current else None


def _record_pin_change_refusal(
    business: dict, current_pin: str | None, now: float | None = None
) -> dict | None:
    """Judge a PIN change against an unwired owner's record (WP51).

    None lets the change proceed: no PIN is set yet (a first-time set
    needs nothing), or the current PIN matches. Otherwise the refusal
    payload. Failures are counted on the record as timestamps only
    (never digits) inside a rolling window; reaching the limit locks
    changes for the cooldown. The caller saves the record either way.
    """
    stored = business.get("pin_hash")
    if not stored:
        return None
    now = time.time() if now is None else now
    locked_until = business.get("pin_change_locked_until")
    if isinstance(locked_until, (int, float)):
        if now < locked_until:
            return {"error": _PIN_CHANGE_WORDS["pin_locked"], "code": "pin_locked",
                    "wired": False}
        # An expired lock clears itself with its history, as the
        # worker gate's does, so the next episode starts clean.
        business.pop("pin_change_failures", None)
        business.pop("pin_change_locked_until", None)
    if current_pin is None:
        return {"error": _PIN_CHANGE_WORDS["current_pin_required"],
                "code": "current_pin_required", "wired": False}
    if verify_pin_hash(stored, current_pin):
        business.pop("pin_change_failures", None)
        business.pop("pin_change_locked_until", None)
        return None
    horizon = now - _PIN_CHANGE_FAILURE_WINDOW
    failures = [
        float(t) for t in business.get("pin_change_failures") or []
        if isinstance(t, (int, float)) and float(t) > horizon
    ]
    failures.append(now)
    business["pin_change_failures"] = failures
    if len(failures) >= _PIN_CHANGE_FAILURE_LIMIT:
        business["pin_change_locked_until"] = now + _PIN_CHANGE_LOCKOUT
        return {"error": _PIN_CHANGE_WORDS["pin_locked"], "code": "pin_locked",
                "wired": False}
    return {"error": _PIN_CHANGE_WORDS["current_pin_incorrect"],
            "code": "current_pin_incorrect", "wired": False}


_DAILY_JOB_KEYS = ("daily_run", "meeting_notes", "notes_upkeep", "urgent_calls")


def _daily_jobs_of(payload: object) -> dict | None:
    """The ``daily_jobs`` object of a worker settings payload (WP49).

    None when the payload carries no usable switches object — a
    worker that predates WP49 — so the caller answers an API error
    rather than presenting invented defaults as the worker's truth.
    """
    if not isinstance(payload, dict):
        return None
    settings = payload.get("settings")
    if not isinstance(settings, dict):
        return None
    jobs = settings.get("daily_jobs")
    if not isinstance(jobs, dict):
        return None
    if any(not isinstance(jobs.get(key), bool) for key in _DAILY_JOB_KEYS):
        return None
    return {key: jobs[key] for key in _DAILY_JOB_KEYS}


def _validate_daily_jobs_payload(payload: object) -> tuple[dict, dict]:
    """(jobs, errors) for a PUT /api/everyday-jobs body (WP49).

    The body carries ``{"daily_jobs": {...}}`` in the worker's own
    vocabulary: any of the four switches, each a boolean. Unknown
    keys and non-boolean values are named in ``errors`` and the
    whole update is refused — the same all-or-nothing rule the
    worker applies — so a mistyped body never becomes a partial
    write. An empty switch set is an error too: there is nothing
    to save.
    """
    if not isinstance(payload, dict) or not isinstance(
        payload.get("daily_jobs"), dict
    ):
        return {}, {"daily_jobs": "daily_jobs must be a set of switches"}
    given = payload["daily_jobs"]
    errors: dict = {}
    jobs: dict = {}
    for key, value in given.items():
        if key not in _DAILY_JOB_KEYS:
            errors[str(key)] = f"daily_jobs.{key} is not an everyday job"
        elif not isinstance(value, bool):
            errors[key] = f"daily_jobs.{key} must be true or false"
        else:
            jobs[key] = value
    if not errors and not jobs:
        errors["daily_jobs"] = "daily_jobs names no switches to save"
    return jobs, errors


def _record_settings(business: dict) -> dict:
    """The settings an unmapped owner's record holds, in API shape.

    Unset rule fields read as None (the record's "" / None), never as
    invented defaults: the worker's defaults are the worker's to
    state, and this owner has no worker yet.
    """
    wizard = business.get("wizard") or {}
    return {
        "morning_time": business.get("morning_time") or None,
        "quiet_start": business.get("quiet_start") or None,
        "quiet_end": business.get("quiet_end") or None,
        "urgent_limit": business.get("urgent_limit"),
        "followup_gap_hours": business.get("followup_gap_hours"),
        "followup_cap": business.get("followup_cap"),
        "assistant_name": business.get("assistant_name") or "Pal",
        "voice": wizard.get("voice"),
        # The call-opening preference; the worker's default when the
        # record never chose, as the assistant name's "Pal" is.
        "opening_style": business.get("opening_style") or "check_in",
        # WP45: the record's own hash (the wizard's, or a Settings
        # change) is this owner's PIN truth until a worker exists.
        "pin_configured": bool(business.get("pin_hash")),
    }


def _mirror_settings_into_record(business: dict, cleaned: dict) -> None:
    """Store accepted settings fields on the business record.

    The rule fields and the assistant name land on the record fields
    the worker's registry shape already names; the voice joins the
    wizard dict, where the wizard keeps it (and from where
    ``_sync_company_yaml`` writes it on).
    """
    for key in _SETTINGS_RULE_KEYS:
        if key in cleaned:
            business[key] = cleaned[key]
    if "assistant_name" in cleaned:
        business["assistant_name"] = cleaned["assistant_name"]
    if "opening_style" in cleaned:
        business["opening_style"] = cleaned["opening_style"]
    if "voice" in cleaned:
        wizard = dict(business.get("wizard") or {})
        wizard["voice"] = cleaned["voice"]
        business["wizard"] = wizard
