#!/usr/bin/env python3
"""Serve My Work Pal: landing page, the app, and accounts (WP28).

Stdlib only. The landing page (ui/landing) is served at the root and
routes in the browser by hash (#/signup, #/welcome/1, ...). Paths under
/app/ serve the app (ui/app), with /app and /app/ both serving its
index.html.

On top of the static files, the WP28 backend (web_auth.py) answers a
handful of routes before the file server sees them:

    GET  /auth/google/start, /auth/microsoft/start   begin OAuth sign-in
    GET  /auth/google/callback, /auth/microsoft/callback
    GET  /api/me                                     session as JSON
    GET  /api/wizard                                 the wizard's state
    PUT  /api/wizard                                 merge a wizard update
    GET  /api/queue                                  the real Review Queue (WP30)
    GET  /api/meetings                               recent meeting notes card (WP71)
    GET  /api/meetings/note?key=                     one full meeting note (WP71)
    POST /api/meetings/choice                        notes on/off for a meeting, or the scope (WP71)
    POST /api/meetings/ask                           a question about past meetings (WP71b)
    POST /recall/chat?token=                         the notes bot's chat webhook (WP71)
    GET  /api/scan                                   the latest daily scan (WP30)
    POST /api/queue/<id>/approve, /api/queue/<id>/reject
    POST /api/queue/<id>/options   the Edit form's pick lists, read fresh (WP79d-1b-2)
    GET  /api/settings                               the worker's settings (WP31)
    PUT  /api/settings                               save settings (WP31)
    PUT  /api/settings/pin                           set/change the call PIN (WP45)
    POST /api/jobs                                   start a starter job (WP47)
    GET  /api/jobs                                   the workspace's starter jobs (WP47)
    GET  /api/usage                                  the workspace's usage summary (WP48)
    GET  /api/brief-questions                        the owner's brief questions (WP79c)
    POST /api/brief-questions                        add or remove one (WP79c)
    GET  /api/routines                               the owner's routines (WP79e-1)
    POST /api/routines                               preview/create/pause/resume/remove (WP79e-1)
    POST /api/routines/approve-run                   one yes for one run's named drafts (WP79e-1)
    POST /api/voice/session                          an in-app call room (WP61)
    GET  /api/everyday-jobs                          the everyday-jobs switches (WP49)
    PUT  /api/everyday-jobs                          save the everyday-jobs switches (WP49)
    GET  /api/billing                                plan + billing state (WP32)
    POST /api/billing/start-trial                    begin a 14-day trial (WP32)
    POST /api/billing/portal                         Stripe billing portal (WP32)
    POST /api/billing/webhook                        Stripe webhooks (WP32)
    POST /api/admin/import-google-token              token relay (WP44)
    POST /auth/logout                                end sessions everywhere (WP52)
    GET  /api/google-data                            Google data connection status (WP78b)
    GET  /connect/google-data/start                  connect Google via the Composio bridge (WP78b)
    GET  /connect/google-data/callback               its return (WP78b)
    POST /api/google-data/disconnect                 remove it, at Composio too (WP78b)
    POST /api/support/reconnect                      record an owner's reconnect ask (WP81)
    GET  /api/apps/connections                       the owner's own apps: status (WP79a)
    GET  /connect/app/start?app=<app>                connect one through Composio (WP79a)
    GET  /connect/app/callback                       its return (WP79a)
    POST /api/apps/disconnect                        remove one, at Composio too (WP79a)
    POST /api/apps/switch                            the owner's on/off for one kind of change (WP79g)

WP41 adds the onboarding gate on top: a sign-in callback sends a
wizard-incomplete owner to the setup wizard (/#/welcome/1) instead
of the app, and the app document itself (/app, /app/, /app/index.html)
is never served to a signed-in owner whose wizard is unfinished —
the gate redirects them to the wizard, or, when the wizard state
will not load, serves a plain could-not-load page with a retry.
Signed out, the app document is the public preview, served as
always. See docs/WEB_ACCOUNTS.md.

Everything else is served exactly as before. See docs/WEB_ACCOUNTS.md
for the environment the auth routes need.
"""
from __future__ import annotations

import json
import logging
import os
import re
import sys
import urllib.parse
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from web_auth import (
    PIN_RESET_COOKIE,
    PIN_RESET_TTL_SECONDS,
    PinResetRefused,
    SESSION_COOKIE,
    SESSION_TTL_SECONDS,
    AuthError,
    AuthService,
    BillingError,
    NotConfigured,
    SamePinRefused,
    SettingsError,
    WebAuthConfig,
    public_phone_line,
    WizardError,
)

BASE = Path(__file__).resolve().parent / "ui"
LANDING_ROOT = BASE / "landing"
APP_ROOT = BASE / "app"

_PIN_RESET_PATH = "/api/settings/pin/reset"
_AUTH_STARTS = {"/auth/google/start": "google", "/auth/microsoft/start": "microsoft"}
_AUTH_CALLBACKS = {
    "/auth/google/callback": "google",
    "/auth/microsoft/callback": "microsoft",
}
_QUEUE_ACTION = re.compile(r"^/api/queue/([^/]+)/(approve|reject|revise|options|save_email)$")

# WP41: the setup wizard lives in the landing page's hash routes;
# step 1 is its door. The app document is the one page the
# onboarding gate watches.
WIZARD_URL = "/#/welcome/1"
_APP_INDEX_PATHS = {"/app", "/app/", "/app/index.html"}
_LEGAL_PATHS = {"/privacy": "/#/privacy", "/privacy/": "/#/privacy",
                "/terms": "/#/terms", "/terms/": "/#/terms"}

# WP82a-3: one account, several businesses (MWP_MULTI_BUSINESS=1).
# The app sends the business each page was loaded with; a page whose
# business is no longer the active one is refused before anything is
# read or written.
BUSINESS_HEADER = "X-MWP-Business"
# Plain links that start a round trip for one business: they carry the
# business as ?b= (the page adds it) and are refused for any other.
_BUSINESS_LINKS = {"/connect/google-data/start", "/connect/app/start", "/auth/pin-reset/start"}
# WP82a-3b: each round trip is bound at its start to the business it
# began in; its return is refused if the owner switched in between.
_ROUND_TRIP_KIND = {"/connect/google-data/start": "google", "/connect/app/start": "app",
                    "/auth/pin-reset/start": "pin_reset"}
_ROUND_TRIP_RETURN = {"/connect/google-data/callback": ("google", "/app/?google=switched"),
                      "/connect/app/callback": ("app", "/app/?connect=switched")}
# Account-level routes: not about one business, so no business check.
_ACCOUNT_ROUTES = {"/api/me", "/api/businesses", "/api/businesses/active"}
# Reached by Stripe or the operator, never by the app's pages: no
# same-origin or JSON-type check.
_CSRF_EXEMPT = {"/api/billing/webhook", "/api/admin/import-google-token"}


class Handler(SimpleHTTPRequestHandler):
    # WP82a-3: one request per connection. The business pin below lives
    # on this thread for one request; keep-alive would let a second
    # request on the same connection start with it (a test holds this).
    protocol_version = "HTTP/1.0"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(LANDING_ROOT), **kwargs)

    def handle_one_request(self):
        try:
            super().handle_one_request()
        finally:
            store = self._pinnable_store()
            if store is not None:
                store.clear_pin()

    def end_headers(self):
        # WP82a-3: no page of this service may be shown inside another
        # site's frame (a hidden frame could trick a click on Approve).
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "frame-ancestors 'none'")
        super().end_headers()

    def _pinnable_store(self):
        auth = getattr(self.server, "auth_service", None)
        store = getattr(auth, "store", None)
        return store if hasattr(store, "clear_pin") else None

    def _bound(self, route) -> None:
        """Run one request for exactly one business (WP82a-3).

        Off (the default), today's request, untouched. On: a state-
        changing API call must be the app's own (JSON, and its Origin,
        when sent, the app's public address); the signed-in account's
        active business is pinned for the whole request; and a page that
        was loaded for another business is refused with 409 before
        anything is read or written.
        """
        auth = getattr(self.server, "auth_service", None)
        config = getattr(auth, "config", None)
        if not getattr(config, "multi_business", False):
            route()
            return
        path = urllib.parse.urlsplit(self.path).path
        changing = self.command in ("POST", "PUT", "DELETE", "PATCH")
        if changing and path.startswith("/api/") and path not in _CSRF_EXEMPT:
            origin = (self.headers.get("Origin") or "").rstrip("/")
            if origin and origin != config.public_base_url.rstrip("/"):
                self._send_json(403, {"error": "bad_origin"})
                return
            kind = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if kind != "application/json":
                self._send_json(403, {"error": "json_required"})
                return
        store = self._auth.store
        owner_id = self._session_owner_id()
        active = store.active_business_id(owner_id) if owner_id else None
        if not active:
            route()
            return
        if path.startswith("/api/") and path not in _ACCOUNT_ROUTES:
            sent = (self.headers.get(BUSINESS_HEADER) or "").strip()
            stale = bool(sent) and sent != active
            if not sent and changing and len(store.businesses_for(owner_id)) > 1:
                stale = True  # an old page that names no business never acts
            if stale:
                record = store.business_by_id(owner_id, active) or {}
                self._send_json(409, {
                    "error": "business_changed",
                    "active_business_id": active,
                    "active_business_name": record.get("business_name") or "",
                })
                return
        if path in _BUSINESS_LINKS:
            named = (urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                     .get("b") or [""])[0].strip()
            if (named and named != active) or (
                    not named and len(store.businesses_for(owner_id)) > 1):
                record = store.business_by_id(owner_id, active) or {}
                name = record.get("business_name") or "another business"
                self._send_text(409, f"You switched to {name} in another tab, so nothing "
                                     "happened here. Open the app again to carry on.")
                return
            self._auth.note_round_trip(owner_id, _ROUND_TRIP_KIND[path], active)
        if path in _ROUND_TRIP_RETURN:
            kind, refused = _ROUND_TRIP_RETURN[path]
            if not self._auth.round_trip_ok(owner_id, kind, active):
                self._redirect(refused)
                return
        store.pin_business(owner_id, active)
        try:
            route()
        finally:
            store.clear_pin()

    # -- WP28 routes ----------------------------------------------------

    @property
    def _auth(self) -> AuthService:
        return self.server.auth_service  # type: ignore[attr-defined]

    def _send_json(
        self, status: int, payload: dict, extra_headers: list[tuple[str, str]] = ()
    ) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        # WP57b: API answers carry the owner's own data (the brief has
        # names, topics and amounts) and depend on the session cookie:
        # no browser or proxy may keep them.
        self.send_header("Cache-Control", "no-store")
        for name, value in extra_headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _send_text(self, status: int, text: str) -> None:
        body = text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _redirect(self, location: str, extra_headers: list[tuple[str, str]] = ()) -> None:
        self.send_response(302)
        self.send_header("Location", location)
        for name, value in extra_headers:
            self.send_header(name, value)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _cookie_header(
        self, value: str, max_age: int, *, name: str = SESSION_COOKIE, path: str = "/"
    ) -> str:
        parts = [
            f"{name}={value}",
            f"Path={path}",
            "HttpOnly",
            "SameSite=Lax",
            f"Max-Age={max_age}",
        ]
        if self._auth.config.public_base_url.startswith("https://"):
            parts.append("Secure")
        return "; ".join(parts)

    def _session_cookie_value(self) -> str | None:
        return self._cookie_value(SESSION_COOKIE)

    def _cookie_value(self, wanted: str) -> str | None:
        header = self.headers.get("Cookie") or ""
        for part in header.split(";"):
            name, _, value = part.strip().partition("=")
            if name == wanted:
                return value
        return None

    # -- WP56: PIN reset by signing in again ---------------------------------

    def _pin_reset_start(self) -> None:
        owner_id = self._session_owner_id()
        if owner_id is None:
            self._send_text(401, "Sign in first, then reset your PIN from Settings.")
            return
        try:
            url = self._auth.pin_reset_url(owner_id)
        except NotConfigured as exc:
            self._send_text(503, str(exc))
            return
        except AuthError as exc:
            self._send_text(400, f"PIN reset did not start: {exc}")
            return
        self._redirect(url)

    def _pin_reset_finish(self, owner: dict) -> None:
        # The browser finishing the round trip must still be signed in
        # as the owner who started it: the grant is for that session.
        if self._session_owner_id() != owner["id"]:
            self._pin_reset_failed("session")
            return
        # WP82a-3b: the reset finishes in the business it started in.
        active = self._auth.store.pinned_business_id(owner["id"])
        if active and not self._auth.round_trip_ok(owner["id"], "pin_reset", active):
            self._pin_reset_failed("switched")
            return
        # WP82a-3: the grant is for the business this round trip ended in.
        grant = self._auth.pin_reset_grants.issue(
            owner["id"], business_id=self._auth.store.pinned_business_id(owner["id"]))
        cookie = self._cookie_header(
            grant, PIN_RESET_TTL_SECONDS,
            name=PIN_RESET_COOKIE, path=_PIN_RESET_PATH,
        )
        self._redirect("/app/#pin-reset", [("Set-Cookie", cookie)])

    def _pin_reset_failed(self, why: str) -> None:
        self._redirect(f"/app/#pin-reset-failed={why}")

    def _api_settings_pin_reset_put(self) -> None:
        owner_id = self._session_owner_id()
        if owner_id is None:
            self._send_json(401, {"error": "not signed in"})
            return
        payload, error = self._read_json_body("the PIN reset")
        if error is not None:
            self._send_json(error[0], error[1])
            return
        try:
            status, result = self._auth.reset_pin_for(
                owner_id, self._cookie_value(PIN_RESET_COOKIE), payload
            )
        except (SettingsError, AuthError) as exc:
            self._send_json(400, {"error": str(exc)})
            return
        if status == 400:
            self._send_json(status, result)
            return
        # Spent or refused, the grant cookie is done either way.
        clear = self._cookie_header(
            "", 0, name=PIN_RESET_COOKIE, path=_PIN_RESET_PATH
        )
        self._send_json(status, result, [("Set-Cookie", clear)])

    def _auth_start(self, provider: str) -> None:
        try:
            url = self._auth.authorize_url(provider)
        except NotConfigured as exc:
            self._send_text(503, str(exc))
            return
        self._redirect(url)

    def _auth_callback(self, provider: str, query: dict) -> None:
        code = (query.get("code") or [""])[0]
        state = (query.get("state") or [None])[0]
        # WP56: a reset's failures go back into the app, not to a
        # plain error page. A cancel at the provider comes back with
        # no code, so the purpose is read before the state is spent.
        resetting = self._auth.states.purpose_of(state) == "pin_reset"
        if resetting and not code:
            self._auth.states.discard(state)
            self._pin_reset_failed("cancelled")
            return
        try:
            purpose, owner = self._auth.complete_callback(provider, code, state)
        except NotConfigured as exc:
            self._send_text(503, str(exc))
            return
        except PinResetRefused as exc:
            self._pin_reset_failed(exc.why)
            return
        except AuthError as exc:
            if resetting:
                self._pin_reset_failed("expired")
                return
            self._send_text(400, f"Sign-in did not complete: {exc}")
            return
        if purpose == "pin_reset":
            self._pin_reset_finish(owner)
            return
        cookie = self._cookie_header(
            self._auth.session_value_for(owner["id"]), SESSION_TTL_SECONDS
        )
        # WP41: a brand-new owner goes to the setup wizard first, not
        # to the app home; a finished owner goes straight to the app.
        # If the wizard state cannot be read here, the app gate makes
        # the same call when the app document is requested.
        try:
            complete = bool(
                self._auth.wizard_state(owner["id"])["wizard_complete"]
            )
        except AuthError:
            complete = True
        self._redirect(
            "/app/" if complete else WIZARD_URL, [("Set-Cookie", cookie)]
        )

    def _api_me(self) -> None:
        found = self._auth.owner_for_session(self._session_cookie_value())
        if found is None:
            self._send_json(401, {"error": "not signed in"})
            return
        owner, business = found
        me = {
            "email": owner["email"],
            "name": owner["name"],
            "provider": owner["provider"],
            "business_id": business["business_id"],
            "business_name": business["business_name"],
            "plan": business.get("plan", "free"),
            # WP82c-carrier: the business's own phone line, if any.
            "phone_line": public_phone_line(business),
        }
        # WP82c-2: pick up a number that arrived, or a due release, in the
        # background (at most every 5 minutes per business).
        try:
            self._auth.refresh_phone_line(owner["id"], business)
        except Exception as exc:  # noqa: BLE001
            logging.getLogger("serve_web").warning(
                "phone line refresh failed (%s)", type(exc).__name__)
        if self._multi_business_on():
            me["businesses"] = self._auth.businesses_view(owner["id"])["businesses"]
            me["call_pin_needed"] = self._auth.call_pin_needed(owner["id"], business)
            me["shared_line"] = self._auth.shared_line(owner["id"], business)
        self._send_json(200, me)

    # -- WP82a-3: several businesses ---------------------------------------

    def _api_businesses_get(self) -> None:
        owner_id = self._session_owner_id()
        if owner_id is None:
            self._send_json(401, {"error": "not signed in"})
            return
        self._send_json(200, self._auth.businesses_view(owner_id))

    def _api_businesses_switch(self) -> None:
        owner_id = self._session_owner_id()
        if owner_id is None:
            self._send_json(401, {"error": "not signed in"})
            return
        payload, error = self._read_json_body("the switch")
        if error is not None:
            self._send_json(error[0], error[1])
            return
        status, result = self._auth.switch_business(owner_id, payload)
        self._send_json(status, result)

    def _api_businesses_add(self) -> None:
        found = self._auth.owner_for_session(self._session_cookie_value())
        if found is None:
            self._send_json(401, {"error": "not signed in"})
            return
        owner, current = found
        status, result = self._auth.add_business(owner["id"], current)
        self._send_json(status, result)

    def _multi_business_on(self) -> bool:
        auth = getattr(self.server, "auth_service", None)
        return bool(getattr(getattr(auth, "config", None), "multi_business", False))

    # -- WP29 routes ------------------------------------------------------

    def _session_owner_id(self) -> str | None:
        found = self._auth.owner_for_session(self._session_cookie_value())
        return found[0]["id"] if found else None

    def _api_wizard_get(self) -> None:
        owner_id = self._session_owner_id()
        if owner_id is None:
            self._send_json(401, {"error": "not signed in"})
            return
        try:
            state = self._auth.wizard_state(owner_id)
        except AuthError as exc:
            self._send_json(400, {"error": str(exc)})
            return
        self._send_json(200, state)

    def _read_json_body(self, what: str):
        """(payload, None) or (None, (status, error payload)).

        An empty body reads as None; an oversized one is a 413 and a
        malformed one a 400, in the wizard handler's original terms.
        """
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length > 65536:
            return None, (413, {"error": f"{what} is too large"})
        raw = self.rfile.read(length) if length > 0 else b""
        try:
            payload = json.loads(raw.decode("utf-8")) if raw else None
        except (ValueError, UnicodeDecodeError):
            return None, (400, {"error": f"{what} must be JSON"})
        return payload, None

    def _api_wizard_put(self) -> None:
        owner_id = self._session_owner_id()
        if owner_id is None:
            self._send_json(401, {"error": "not signed in"})
            return
        payload, error = self._read_json_body("the wizard update")
        if error is not None:
            self._send_json(error[0], error[1])
            return
        # The body can carry the step 6 PIN: it is never logged here or
        # in web_auth — it is hashed on arrival and only the hash kept.
        try:
            state = self._auth.update_wizard(owner_id, payload)
        except SamePinRefused as exc:
            # WP82a-3b: the other business's PIN gate said no (its own
            # failure count and lockout); nothing here was saved.
            self._send_json(409, {"error": str(exc), "code": exc.code})
            return
        except WizardError as exc:
            self._send_json(400, {"error": str(exc)})
            return
        except AuthError as exc:
            self._send_json(400, {"error": str(exc)})
            return
        self._send_json(200, state)

    # -- WP30 routes ------------------------------------------------------

    def _api_queue(self) -> None:
        owner_id = self._session_owner_id()
        if owner_id is None:
            self._send_json(401, {"error": "not signed in"})
            return
        try:
            status, payload = self._auth.queue_for(owner_id)
        except AuthError as exc:
            self._send_json(400, {"error": str(exc)})
            return
        self._send_json(status, payload)

    def _api_scan(self) -> None:
        owner_id = self._session_owner_id()
        if owner_id is None:
            self._send_json(401, {"error": "not signed in"})
            return
        try:
            status, payload = self._auth.scan_for(owner_id)
        except AuthError as exc:
            self._send_json(400, {"error": str(exc)})
            return
        self._send_json(status, payload)

    def _api_meetings(self) -> None:
        owner_id = self._session_owner_id()
        if owner_id is None:
            self._send_json(401, {"error": "not signed in"})
            return
        try:
            status, payload = self._auth.meetings_for(owner_id)
        except AuthError as exc:
            self._send_json(400, {"error": str(exc)})
            return
        self._send_json(status, payload)

    def _api_meeting_note(self, query: dict) -> None:
        owner_id = self._session_owner_id()
        if owner_id is None:
            self._send_json(401, {"error": "not signed in"})
            return
        key = (query.get("key") or [""])[0]
        try:
            status, payload = self._auth.meeting_note_for(owner_id, key)
        except AuthError as exc:
            self._send_json(400, {"error": str(exc)})
            return
        self._send_json(status, payload)

    def _api_meeting_choice(self) -> None:
        owner_id = self._session_owner_id()
        if owner_id is None:
            self._send_json(401, {"error": "not signed in"})
            return
        payload, error = self._read_json_body("the choice")
        if error is not None:
            self._send_json(error[0], error[1])
            return
        try:
            status, body = self._auth.meeting_choice_for(owner_id, payload)
        except AuthError as exc:
            self._send_json(400, {"error": str(exc)})
            return
        self._send_json(status, body)

    def _api_brief_questions_get(self) -> None:
        owner_id = self._session_owner_id()
        if owner_id is None:
            self._send_json(401, {"error": "not signed in"})
            return
        try:
            status, body = self._auth.brief_questions_for(owner_id)
        except AuthError as exc:
            self._send_json(400, {"error": str(exc)})
            return
        self._send_json(status, body)

    def _api_brief_questions_post(self) -> None:
        owner_id = self._session_owner_id()
        if owner_id is None:
            self._send_json(401, {"error": "not signed in"})
            return
        payload, error = self._read_json_body("the question")
        if error is not None:
            self._send_json(error[0], error[1])
            return
        try:
            status, body = self._auth.change_brief_questions_for(owner_id, payload)
        except AuthError as exc:
            self._send_json(400, {"error": str(exc)})
            return
        self._send_json(status, body)

    # -- WP79e-1 routes ---------------------------------------------------

    def _api_routines_get(self) -> None:
        owner_id = self._session_owner_id()
        if owner_id is None:
            self._send_json(401, {"error": "not signed in"})
            return
        try:
            status, body = self._auth.routines_for(owner_id)
        except AuthError as exc:
            self._send_json(400, {"error": str(exc)})
            return
        self._send_json(status, body)

    def _api_routines_post(self, approve_run: bool = False) -> None:
        owner_id = self._session_owner_id()
        if owner_id is None:
            self._send_json(401, {"error": "not signed in"})
            return
        payload, error = self._read_json_body("the routine change")
        if error is not None:
            self._send_json(error[0], error[1])
            return
        try:
            if approve_run:
                status, body = self._auth.approve_run_for(owner_id, payload)
            else:
                status, body = self._auth.change_routines_for(owner_id, payload)
        except AuthError as exc:
            self._send_json(400, {"error": str(exc)})
            return
        self._send_json(status, body)

    def _api_own_number_post(self) -> None:
        """WP82c-8: the owner's own number as the number WorkPal calls from."""
        owner_id = self._session_owner_id()
        if owner_id is None:
            self._send_json(401, {"error": "not signed in"})
            return
        payload, error = self._read_json_body("the request")
        if error is not None:
            self._send_json(error[0], error[1])
            return
        try:
            status, body = self._auth.own_number_for(owner_id, payload)
        except AuthError as exc:
            self._send_json(400, {"error": str(exc)})
            return
        self._send_json(status, body)

    def _api_meeting_ask(self) -> None:
        owner_id = self._session_owner_id()
        if owner_id is None:
            self._send_json(401, {"error": "not signed in"})
            return
        payload, error = self._read_json_body("the question")
        if error is not None:
            self._send_json(error[0], error[1])
            return
        try:
            status, body = self._auth.meeting_ask_for(owner_id, payload)
        except AuthError as exc:
            self._send_json(400, {"error": str(exc)})
            return
        self._send_json(status, body)

    def _api_support_reconnect(self) -> None:
        owner_id = self._session_owner_id()
        if owner_id is None:
            self._send_json(401, {"error": "not signed in"})
            return
        payload, error = self._read_json_body("the request")
        if error is not None:
            self._send_json(error[0], error[1])
            return
        try:
            status, body = self._auth.support_reconnect_for(owner_id, payload)
        except AuthError as exc:
            self._send_json(400, {"error": str(exc)})
            return
        self._send_json(status, body)

    def _recall_chat(self, query: dict) -> None:
        # WP71: Recall is the caller; the URL token is the credential
        # (web_recall.py). No session, no cookie.
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length > 100_000:
            self._send_json(413, {"error": "too large"})
            return
        raw = self.rfile.read(length) if length > 0 else b""
        status, payload = self._auth.recall_chat(raw, (query.get("token") or [None])[0])
        self._send_json(status, payload)

    def _api_queue_action(self, action_id: str, action: str) -> None:
        owner_id = self._session_owner_id()
        if owner_id is None:
            self._send_json(401, {"error": "not signed in"})
            return
        try:
            if action == "approve":
                payload, error = self._read_json_body("the approval")
                if error is not None:
                    self._send_json(error[0], error[1])
                    return
                status, result = self._auth.approve_for(owner_id, action_id, payload)
            elif action == "revise":
                # WP79b-3b: change a waiting app item before the yes.
                payload, error = self._read_json_body("the change")
                if error is not None:
                    self._send_json(error[0], error[1])
                    return
                status, result = self._auth.revise_for(owner_id, action_id, payload)
            elif action == "options":
                # WP79d-1b-2: the Edit form's pick lists, read fresh (no body needed).
                status, result = self._auth.edit_options_for(owner_id, action_id)
            elif action == "save_email":
                # WP79d-1d: queue the billing-email save (no body needed).
                status, result = self._auth.save_email_for(owner_id, action_id)
            else:
                status, result = self._auth.reject_for(owner_id, action_id)
        except AuthError as exc:
            self._send_json(400, {"error": str(exc)})
            return
        self._send_json(status, result)

    # -- WP31 routes ------------------------------------------------------

    def _api_settings_get(self) -> None:
        owner_id = self._session_owner_id()
        if owner_id is None:
            self._send_json(401, {"error": "not signed in"})
            return
        try:
            status, payload = self._auth.settings_for(owner_id)
        except AuthError as exc:
            self._send_json(400, {"error": str(exc)})
            return
        self._send_json(status, payload)

    def _api_settings_put(self) -> None:
        owner_id = self._session_owner_id()
        if owner_id is None:
            self._send_json(401, {"error": "not signed in"})
            return
        payload, error = self._read_json_body("the settings update")
        if error is not None:
            self._send_json(error[0], error[1])
            return
        try:
            status, result = self._auth.update_settings_for(owner_id, payload)
        except SettingsError as exc:
            self._send_json(400, {"error": str(exc)})
            return
        except AuthError as exc:
            self._send_json(400, {"error": str(exc)})
            return
        self._send_json(status, result)

    # -- WP45 routes ------------------------------------------------------

    def _api_settings_pin_put(self) -> None:
        owner_id = self._session_owner_id()
        if owner_id is None:
            self._send_json(401, {"error": "not signed in"})
            return
        payload, error = self._read_json_body("the PIN update")
        if error is not None:
            self._send_json(error[0], error[1])
            return
        # The body carries the owner's new PIN once: it is hashed in
        # web_auth and never logged here; only the hash moves on.
        try:
            status, result = self._auth.update_pin_for(owner_id, payload)
        except SettingsError as exc:
            self._send_json(400, {"error": str(exc)})
            return
        except AuthError as exc:
            self._send_json(400, {"error": str(exc)})
            return
        self._send_json(status, result)

    # -- WP47 routes ------------------------------------------------------

    def _api_jobs_get(self) -> None:
        owner_id = self._session_owner_id()
        if owner_id is None:
            self._send_json(401, {"error": "not signed in"})
            return
        try:
            status, payload = self._auth.jobs_for(owner_id)
        except AuthError as exc:
            self._send_json(400, {"error": str(exc)})
            return
        self._send_json(status, payload)

    # -- WP61 routes ------------------------------------------------------

    def _api_voice_session(self) -> None:
        # The answer carries a room join token: no-store (as every
        # JSON answer here), and the request log never sees bodies.
        owner_id = self._session_owner_id()
        if owner_id is None:
            self._send_json(401, {"error": "not signed in"})
            return
        try:
            status, payload = self._auth.voice_session_for(owner_id)
        except AuthError as exc:
            self._send_json(400, {"error": str(exc)})
            return
        self._send_json(status, payload)

    # -- WP48 routes ------------------------------------------------------

    def _api_usage(self) -> None:
        owner_id = self._session_owner_id()
        if owner_id is None:
            self._send_json(401, {"error": "not signed in"})
            return
        try:
            status, payload = self._auth.usage_for(owner_id)
        except AuthError as exc:
            self._send_json(400, {"error": str(exc)})
            return
        self._send_json(status, payload)

    # -- WP49 routes ------------------------------------------------------

    def _api_everyday_jobs_get(self) -> None:
        owner_id = self._session_owner_id()
        if owner_id is None:
            self._send_json(401, {"error": "not signed in"})
            return
        try:
            status, payload = self._auth.everyday_jobs_for(owner_id)
        except AuthError as exc:
            self._send_json(400, {"error": str(exc)})
            return
        self._send_json(status, payload)

    def _api_everyday_jobs_put(self) -> None:
        owner_id = self._session_owner_id()
        if owner_id is None:
            self._send_json(401, {"error": "not signed in"})
            return
        payload, error = self._read_json_body("the everyday jobs update")
        if error is not None:
            self._send_json(error[0], error[1])
            return
        try:
            status, result = self._auth.update_everyday_jobs_for(owner_id, payload)
        except AuthError as exc:
            self._send_json(400, {"error": str(exc)})
            return
        self._send_json(status, result)

    def _api_jobs_post(self) -> None:
        owner_id = self._session_owner_id()
        if owner_id is None:
            self._send_json(401, {"error": "not signed in"})
            return
        payload, error = self._read_json_body("the job start")
        if error is not None:
            self._send_json(error[0], error[1])
            return
        try:
            status, result = self._auth.start_job_for(owner_id, payload)
        except AuthError as exc:
            self._send_json(400, {"error": str(exc)})
            return
        self._send_json(status, result)

    # -- WP32 routes ------------------------------------------------------

    def _api_billing_get(self) -> None:
        owner_id = self._session_owner_id()
        if owner_id is None:
            self._send_json(401, {"error": "not signed in"})
            return
        try:
            status, payload = self._auth.billing_for(owner_id)
        except AuthError as exc:
            self._send_json(400, {"error": str(exc)})
            return
        self._send_json(status, payload)

    def _api_billing_start_trial(self) -> None:
        owner_id = self._session_owner_id()
        if owner_id is None:
            self._send_json(401, {"error": "not signed in"})
            return
        payload, error = self._read_json_body("the trial request")
        if error is not None:
            self._send_json(error[0], error[1])
            return
        try:
            status, result = self._auth.start_trial_for(owner_id, payload)
        except BillingError as exc:
            self._send_json(400, {"error": str(exc)})
            return
        except AuthError as exc:
            self._send_json(400, {"error": str(exc)})
            return
        self._send_json(status, result)

    def _api_billing_portal(self) -> None:
        owner_id = self._session_owner_id()
        if owner_id is None:
            self._send_json(401, {"error": "not signed in"})
            return
        try:
            status, result = self._auth.portal_for(owner_id)
        except BillingError as exc:
            self._send_json(400, {"error": str(exc)})
            return
        except AuthError as exc:
            self._send_json(400, {"error": str(exc)})
            return
        self._send_json(status, result)

    def _api_billing_webhook(self) -> None:
        # No session here by design: Stripe is the caller, and the
        # signature over the raw body is the credential. The body is
        # read unparsed — parsing first would break the signature.
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length > 1_000_000:
            self._send_json(413, {"error": "the webhook payload is too large"})
            return
        raw = self.rfile.read(length) if length > 0 else b""
        status, payload = self._auth.handle_billing_webhook(
            raw, self.headers.get("Stripe-Signature")
        )
        self._send_json(status, payload)

    def _slack_events(self) -> None:
        # WP70a: Slack is the caller; its signature over the raw body is
        # the credential (web_slack.py). No session, no cookie.
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length > 200_000:
            self._send_json(413, {"error": "too large"})
            return
        raw = self.rfile.read(length) if length > 0 else b""
        status, payload = self._auth.slack_events(raw, self.headers)
        self._send_json(status, payload)

    # -- WP44 routes ------------------------------------------------------

    def _api_admin_import_google_token(self) -> None:
        # The one-delivery token relay. The body is a credential
        # record: it is read, forwarded, and never logged or stored
        # here. The gate (a shared key, 503 while unset) lives in
        # web_auth.import_google_token.
        payload, error = self._read_json_body("the token record")
        if error is not None:
            self._send_json(error[0], error[1])
            return
        status, result = self._auth.import_google_token(
            payload, self.headers.get("X-Import-Key")
        )
        self._send_json(status, result)

    # -- WP78b routes -----------------------------------------------------

    def _api_google_data(self) -> None:
        owner_id = self._session_owner_id()
        if owner_id is None:
            self._send_json(401, {"error": "not signed in"})
            return
        try:
            status, payload = self._auth.google_data_status_for(owner_id)
        except AuthError as exc:
            self._send_json(400, {"error": str(exc)})
            return
        self._send_json(status, payload)

    def _google_data_start(self) -> None:
        owner_id = self._session_owner_id()
        if owner_id is None:
            self._redirect("/")
            return
        try:
            status, payload = self._auth.google_data_start_for(owner_id)
        except AuthError:
            status, payload = 400, {}
        if status == 404:
            self._send_text(404, "Not found")
            return
        if status != 200:
            self._redirect("/app/?google=failed")
            return
        self._redirect(payload["redirect"])

    def _google_data_callback(self, query: dict) -> None:
        owner_id = self._session_owner_id()
        if owner_id is None:
            self._redirect("/")
            return
        try:
            outcome = self._auth.google_data_finish_for(owner_id, query)
        except AuthError:
            outcome = "failed"
        self._redirect("/app/?google=" + outcome)

    def _api_google_data_disconnect(self) -> None:
        owner_id = self._session_owner_id()
        if owner_id is None:
            self._send_json(401, {"error": "not signed in"})
            return
        try:
            status, payload = self._auth.google_data_disconnect_for(owner_id)
        except AuthError as exc:
            self._send_json(400, {"error": str(exc)})
            return
        self._send_json(status, payload)

    # -- WP79a routes -----------------------------------------------------

    def _api_apps_connections(self) -> None:
        owner_id = self._session_owner_id()
        if owner_id is None:
            self._send_json(401, {"error": "not signed in"})
            return
        try:
            status, payload = self._auth.apps_status_for(owner_id)
        except AuthError as exc:
            self._send_json(400, {"error": str(exc)})
            return
        self._send_json(status, payload)

    def _app_start(self, query: dict) -> None:
        owner_id = self._session_owner_id()
        if owner_id is None:
            self._redirect("/")
            return
        app = str((query.get("app") or [""])[0] or "")
        try:
            status, payload = self._auth.app_start_for(owner_id, app)
        except AuthError:
            status, payload = 400, {}
        if status == 404:
            self._send_text(404, "Not found")
            return
        if status != 200:
            self._redirect("/app/?app=" + urllib.parse.quote(app) + "&connect=failed")
            return
        self._redirect(payload["redirect"])

    def _app_callback(self, query: dict) -> None:
        owner_id = self._session_owner_id()
        if owner_id is None:
            self._redirect("/")
            return
        try:
            app, outcome = self._auth.app_finish_for(owner_id, query)
        except AuthError:
            app, outcome = "", "failed"
        self._redirect("/app/?app=" + urllib.parse.quote(app) + "&connect=" + outcome)

    def _api_app_disconnect(self) -> None:
        owner_id = self._session_owner_id()
        if owner_id is None:
            self._send_json(401, {"error": "not signed in"})
            return
        payload, error = self._read_json_body("the app")
        if error is not None:
            self._send_json(error[0], error[1])
            return
        app = str(payload.get("app") or "") if isinstance(payload, dict) else ""
        try:
            status, result = self._auth.app_disconnect_for(owner_id, app)
        except AuthError as exc:
            self._send_json(400, {"error": str(exc)})
            return
        self._send_json(status, result)

    def _api_app_switch(self) -> None:
        """WP79g: the owner's own on/off for one kind of change."""
        owner_id = self._session_owner_id()
        if owner_id is None:
            self._send_json(401, {"error": "not signed in"})
            return
        payload, error = self._read_json_body("the switch")
        if error is not None:
            self._send_json(error[0], error[1])
            return
        payload = payload if isinstance(payload, dict) else {}
        try:
            status, result = self._auth.app_switch_for(
                owner_id, payload.get("kind"), payload.get("on"))
        except AuthError as exc:
            self._send_json(400, {"error": str(exc)})
            return
        self._send_json(status, result)

    def _logout(self) -> None:
        # WP52: end the session on the server too — every cookie this
        # owner holds, on every device — not just this browser's copy.
        self._auth.sign_out(self._session_cookie_value())
        body = b'{"ok": true}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Set-Cookie", self._cookie_header("", 0))
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    # -- HTTP verbs -------------------------------------------------------

    def do_GET(self):
        self._bound(self._route_get)

    def do_POST(self):
        self._bound(self._route_post)

    def do_PUT(self):
        self._bound(self._route_put)

    def _route_get(self):
        parts = urllib.parse.urlsplit(self.path)
        if parts.path == "/api/businesses" and self._multi_business_on():
            self._api_businesses_get()
            return
        if parts.path == "/auth/pin-reset/start":
            self._pin_reset_start()
            return
        if parts.path in _AUTH_STARTS:
            self._auth_start(_AUTH_STARTS[parts.path])
            return
        if parts.path in _AUTH_CALLBACKS:
            query = urllib.parse.parse_qs(parts.query)
            self._auth_callback(_AUTH_CALLBACKS[parts.path], query)
            return
        if parts.path == "/api/me":
            self._api_me()
            return
        if parts.path == "/api/wizard":
            self._api_wizard_get()
            return
        if parts.path == "/api/queue":
            self._api_queue()
            return
        if parts.path == "/api/scan":
            self._api_scan()
            return
        if parts.path == "/api/meetings":
            self._api_meetings()
            return
        if parts.path == "/api/meetings/note":
            self._api_meeting_note(urllib.parse.parse_qs(parts.query))
            return
        if parts.path == "/api/settings":
            self._api_settings_get()
            return
        if parts.path == "/api/jobs":
            self._api_jobs_get()
            return
        if parts.path == "/api/usage":
            self._api_usage()
            return
        if parts.path == "/api/brief-questions":
            self._api_brief_questions_get()
            return
        if parts.path == "/api/routines":
            self._api_routines_get()
            return
        if parts.path == "/api/everyday-jobs":
            self._api_everyday_jobs_get()
            return
        if parts.path == "/api/billing":
            self._api_billing_get()
            return
        if parts.path == "/api/google-data":
            self._api_google_data()
            return
        if parts.path == "/connect/google-data/start":
            self._google_data_start()
            return
        if parts.path == "/connect/google-data/callback":
            self._google_data_callback(urllib.parse.parse_qs(parts.query))
            return
        if parts.path == "/api/apps/connections":
            self._api_apps_connections()
            return
        if parts.path == "/connect/app/start":
            self._app_start(urllib.parse.parse_qs(parts.query))
            return
        if parts.path == "/connect/app/callback":
            self._app_callback(urllib.parse.parse_qs(parts.query))
            return
        super().do_GET()

    def _route_post(self):
        parts = urllib.parse.urlsplit(self.path)
        if parts.path == "/api/businesses" and self._multi_business_on():
            self._api_businesses_add()
            return
        if parts.path == "/api/businesses/active" and self._multi_business_on():
            self._api_businesses_switch()
            return
        if parts.path == "/auth/logout":
            self._logout()
            return
        if parts.path == "/api/voice/session":
            self._api_voice_session()
            return
        if parts.path == "/api/jobs":
            self._api_jobs_post()
            return
        if parts.path == "/api/billing/start-trial":
            self._api_billing_start_trial()
            return
        if parts.path == "/api/billing/portal":
            self._api_billing_portal()
            return
        if parts.path == "/api/billing/webhook":
            self._api_billing_webhook()
            return
        if parts.path == "/slack/events":
            self._slack_events()
            return
        if parts.path == "/recall/chat":
            self._recall_chat(urllib.parse.parse_qs(parts.query))
            return
        if parts.path == "/api/meetings/choice":
            self._api_meeting_choice()
            return
        if parts.path == "/api/meetings/ask":
            self._api_meeting_ask()
            return
        if parts.path == "/api/brief-questions":
            self._api_brief_questions_post()
            return
        if parts.path == "/api/routines":
            self._api_routines_post()
            return
        if parts.path == "/api/routines/approve-run":
            self._api_routines_post(approve_run=True)
            return
        if parts.path == "/api/phone/own-number":
            self._api_own_number_post()
            return
        if parts.path == "/api/support/reconnect":
            self._api_support_reconnect()
            return
        if parts.path == "/api/admin/import-google-token":
            self._api_admin_import_google_token()
            return
        if parts.path == "/api/google-data/disconnect":
            self._api_google_data_disconnect()
            return
        if parts.path == "/api/apps/disconnect":
            self._api_app_disconnect()
            return
        if parts.path == "/api/apps/switch":
            self._api_app_switch()
            return
        match = _QUEUE_ACTION.match(parts.path)
        if match:
            self._api_queue_action(
                urllib.parse.unquote(match.group(1)), match.group(2)
            )
            return
        self._send_json(404, {"error": "not found"})

    def _route_put(self):
        parts = urllib.parse.urlsplit(self.path)
        if parts.path == "/api/wizard":
            self._api_wizard_put()
            return
        if parts.path == "/api/settings/pin":
            self._api_settings_pin_put()
            return
        if parts.path == _PIN_RESET_PATH:
            self._api_settings_pin_reset_put()
            return
        if parts.path == "/api/settings":
            self._api_settings_put()
            return
        if parts.path == "/api/everyday-jobs":
            self._api_everyday_jobs_put()
            return
        self._send_json(404, {"error": "not found"})

    # -- WP41: the onboarding gate ---------------------------------------
    #
    # The app document is never served to a signed-in owner whose
    # setup is unfinished: the gate sends them to the wizard first.
    # The wizard state (GET /api/wizard's source, the business
    # record's wizard_complete flag) is the only judge. Signed out,
    # the document is the logged-out preview and the gate steps
    # aside. A wizard state that will not load gets a plain
    # could-not-load page with a retry — never the sample home.

    def _app_gate(self) -> bool:
        """True when the gate answered the request itself."""
        cookie = self._session_cookie_value()
        if cookie is None:
            return False
        try:
            found = self._auth.owner_for_session(cookie)
            if found is None:
                return False
            owner, _business = found
            complete = bool(
                self._auth.wizard_state(owner["id"])["wizard_complete"]
            )
            missing = (
                [] if complete else self._auth.wizard_missing(owner["id"])
            )
        except Exception:
            self._send_setup_error()
            return True
        if complete:
            return False
        # WP44: the bounce names what is missing, in the query the
        # wizard renders — never a silent restart at step 1.
        target = WIZARD_URL
        if missing:
            target += "?missing=" + ",".join(missing)
        self._redirect(target)
        return True

    def _send_setup_error(self) -> None:
        body = (
            "<!DOCTYPE html>\n"
            '<html lang="en"><head><meta charset="utf-8">'
            "<title>My Work Pal — setup did not load</title></head><body>"
            "<h1>Could not load your setup</h1>"
            "<p>WorkPal could not load your setup just now, so it showed "
            "nothing rather than the wrong thing.</p>"
            '<p><a href="/app/">Try again</a></p>'
            "</body></html>\n"
        ).encode("utf-8")
        self.send_response(503)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    # -- static files (unchanged behavior) --------------------------------

    def send_head(self):
        # WP41: the onboarding gate watches the app document before
        # any file is served; when it answers, nothing else runs.
        path = self.path.split("?", 1)[0]
        if path in _APP_INDEX_PATHS and self._app_gate():
            return None
        # WP84j: Google's app verification needs plain addresses for the
        # privacy policy and terms; the pages themselves are hash routes.
        if path in _LEGAL_PATHS:
            self.send_response(302)
            self.send_header("Location", _LEGAL_PATHS[path])
            self.send_header("Content-Length", "0")
            self.end_headers()
            return None
        # Route /app and /app/... to the app tree, everything else to
        # the landing tree. self.directory is read per request, and a
        # connection can carry several requests, so set it every time.
        if path == "/app" or path.startswith("/app/"):
            self.directory = str(APP_ROOT)
            self.path = self.path[len("/app"):] or "/"
            if self.path.startswith("?"):
                self.path = "/" + self.path
        else:
            self.directory = str(LANDING_ROOT)
        return super().send_head()

    def log_request(self, code="-", size="-"):
        # Keep the access log to real errors (4xx/5xx). The old filter
        # compared against '"200"' and never matched, so every request
        # — OAuth callbacks with their code and state included — was
        # logged (WP52).
        try:
            status = int(getattr(code, "value", code))
        except (TypeError, ValueError):
            status = 0
        if status and status < 400:
            return
        super().log_request(code, size)

    def log_message(self, fmt, *args):
        # WP52: no query string ever reaches the log. Callback URLs
        # carry OAuth codes and states, and other routes may carry
        # anything; the path alone is enough to debug with.
        super().log_message(fmt, *(_redact_query(a) for a in args))


_QUERY = re.compile(r"\?\S*")


def _redact_query(value):
    """A log argument with every query string replaced (WP52)."""
    if isinstance(value, str):
        return _QUERY.sub("?[redacted]", value)
    return value


PHONE_SWEEP_SECONDS = 30 * 60


def start_phone_line_sweep(auth_service: AuthService, interval: float = PHONE_SWEEP_SECONDS):
    """WP82c-2: retry due number releases for owners who never come back."""
    import threading

    stop = threading.Event()

    def loop() -> None:
        while not stop.wait(interval):
            try:
                auth_service.sweep_phone_lines()
            except Exception as exc:  # noqa: BLE001
                logging.getLogger("serve_web").warning(
                    "phone line sweep failed (%s)", type(exc).__name__)

    threading.Thread(target=loop, name="phone-line-sweep", daemon=True).start()
    return stop


def make_server(port: int, auth_service: AuthService | None = None) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    server.auth_service = auth_service or AuthService(WebAuthConfig.from_env())  # type: ignore[attr-defined]
    return server


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    server = make_server(port)
    # WP50: say plainly, at boot, when no owner can reach the worker.
    for line in server.auth_service.mapping_warnings():  # type: ignore[attr-defined]
        print(f"WARNING worker mapping: {line}", file=sys.stderr, flush=True)
    start_phone_line_sweep(server.auth_service)  # type: ignore[attr-defined]
    server.serve_forever()
