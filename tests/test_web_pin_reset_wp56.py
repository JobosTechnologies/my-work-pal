"""WP56: a forgotten PIN is reset by signing in again.

The owner taps Forgot your PIN, signs in again with the same Google or
Microsoft account, and comes back holding a single-use, ten-minute
reset grant (an HttpOnly cookie scoped to the reset route). Proven
here against the real HTTP server with faked provider and worker
seams:

* the round trip needs a signed-in session, and the grant goes only
  to the same owner (same provider account) in the same session;
* a reset state is never a sign-in, and a sign-in never a grant;
* the grant is spent once, bound to its owner, and expires;
* a bad new PIN does not spend the grant;
* on the worker road only the hash crosses, to /internal/pin/reset.
"""
from __future__ import annotations

import json
import sys
import urllib.parse
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "tests"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import web_auth  # noqa: E402
from test_web_pin_wp45 import PIN, RunningServer, WorkerFake  # noqa: E402

NEWER = "246810"


class ResetWorker(WorkerFake):
    def __init__(self):
        super().__init__()
        self.reset_result: tuple[int, dict] = (200, {"pin_configured": True})

    def __call__(self, method, url, token, body, timeout):
        if url.endswith("/internal/pin/reset"):
            self.calls.append((method, url, token, body))
            return self.reset_result
        return super().__call__(method, url, token, body, timeout)


def _start(running, cookie):
    status, headers, _ = running.request("GET", "/auth/pin-reset/start", cookie)
    return status, headers


def _round_trip(running, cookie):
    """Start a reset and finish the provider callback; (status, headers)."""
    status, headers = _start(running, cookie)
    assert status == 302
    state = urllib.parse.parse_qs(
        urllib.parse.urlsplit(headers["Location"]).query
    )["state"][0]
    status, headers, _ = running.request(
        "GET", f"/auth/google/callback?code=code-2&state={state}", cookie
    )
    return status, headers


def _grant_cookie(headers) -> str:
    raw = headers["Set-Cookie"]
    assert raw.startswith(web_auth.PIN_RESET_COOKIE + "=")
    return raw.split(";", 1)[0]


def _reset(running, cookie, grant_cookie, **payload):
    body = {"pin": NEWER, "confirm": NEWER, **payload}
    jar = f"{cookie}; {grant_cookie}" if grant_cookie else cookie
    status, _, text = running.request(
        "PUT", "/api/settings/pin/reset", jar, body=json.dumps(body).encode()
    )
    return status, json.loads(text)


@pytest.fixture()
def unmapped(tmp_path):
    running = RunningServer(tmp_path, worker_api_base="", worker_api_token="")
    yield running
    running.stop()


@pytest.fixture()
def owner(unmapped):
    """A signed-in owner whose PIN is set (and forgotten)."""
    cookie = unmapped.login("google")
    assert unmapped.put_json(
        "/api/settings/pin", cookie, {"pin": PIN, "confirm": PIN}
    )[0] == 200
    return cookie


# -- starting ------------------------------------------------------------------------


def test_start_needs_a_signed_in_owner(unmapped):
    status, _ = _start(unmapped, None)
    assert status == 401


def test_start_sends_the_owner_to_their_own_account(unmapped, owner):
    status, headers = _start(unmapped, owner)
    assert status == 302
    url = urllib.parse.urlsplit(headers["Location"])
    assert url.netloc == "accounts.google.com"
    query = urllib.parse.parse_qs(url.query)
    assert query["login_hint"] == ["ada@example.com"]
    assert query["prompt"] == ["select_account"]
    assert query["redirect_uri"] == ["https://example.test/auth/google/callback"]


# -- the round trip ------------------------------------------------------------------


def test_full_reset_sets_a_new_pin_without_the_old_one(unmapped, owner):
    status, headers = _round_trip(unmapped, owner)
    assert status == 302
    assert headers["Location"] == "/app/#pin-reset"
    raw = headers["Set-Cookie"]
    assert "HttpOnly" in raw and "Path=/api/settings/pin/reset" in raw
    assert "Max-Age=600" in raw and "Secure" in raw
    grant = _grant_cookie(headers)
    # The grant never rides the URL.
    assert grant.split("=", 1)[1] not in headers["Location"]

    status, payload = _reset(unmapped, owner, grant)
    assert (status, payload) == (200, {"wired": False, "pin_configured": True})
    record = unmapped.business(owner)
    assert web_auth.verify_pin_hash(record["pin_hash"], NEWER)
    assert NEWER not in json.dumps(record)


def test_the_reset_clears_the_change_lock(unmapped, owner):
    for _ in range(5):
        unmapped.put_json(
            "/api/settings/pin", owner,
            {"pin": NEWER, "confirm": NEWER, "current_pin": "000000"},
        )
    assert unmapped.business(owner).get("pin_change_locked_until")
    _, headers = _round_trip(unmapped, owner)
    assert _reset(unmapped, owner, _grant_cookie(headers))[0] == 200
    record = unmapped.business(owner)
    assert "pin_change_locked_until" not in record
    assert "pin_change_failures" not in record


def test_a_grant_is_spent_once(unmapped, owner):
    _, headers = _round_trip(unmapped, owner)
    grant = _grant_cookie(headers)
    assert _reset(unmapped, owner, grant)[0] == 200
    status, payload = _reset(unmapped, owner, grant, pin="135799", confirm="135799")
    assert (status, payload["code"]) == (403, "reset_expired")
    assert web_auth.verify_pin_hash(unmapped.business(owner)["pin_hash"], NEWER)


def test_no_grant_no_reset(unmapped, owner):
    status, payload = _reset(unmapped, owner, None)
    assert (status, payload["code"]) == (403, "reset_expired")
    assert web_auth.verify_pin_hash(unmapped.business(owner)["pin_hash"], PIN)


def test_a_bad_new_pin_does_not_spend_the_grant(unmapped, owner):
    _, headers = _round_trip(unmapped, owner)
    grant = _grant_cookie(headers)
    status, payload = _reset(unmapped, owner, grant, confirm="999999")
    assert status == 400 and "do not match" in payload["error"]
    assert _reset(unmapped, owner, grant)[0] == 200


def test_a_different_account_gets_no_grant(unmapped, owner):
    status, headers = _start(unmapped, owner)
    state = urllib.parse.parse_qs(
        urllib.parse.urlsplit(headers["Location"]).query
    )["state"][0]
    unmapped.service._http_get = lambda url, token: {
        "sub": "google-sub-someone-else", "email": "eve@example.com", "name": "Eve",
    }
    status, headers, _ = unmapped.request(
        "GET", f"/auth/google/callback?code=code-2&state={state}", owner
    )
    # Back into the app with the reason, not a plain error page.
    assert status == 302
    assert headers["Location"] == "/app/#pin-reset-failed=account"
    assert "Set-Cookie" not in headers
    # And no owner was created for the other account.
    assert unmapped.service.store.get_owner("google", "google-sub-someone-else") is None


def test_the_round_trip_must_finish_in_the_same_session(unmapped, owner):
    status, headers = _start(unmapped, owner)
    state = urllib.parse.parse_qs(
        urllib.parse.urlsplit(headers["Location"]).query
    )["state"][0]
    # Finished in a browser that is not signed in: no grant.
    status, headers, _ = unmapped.request(
        "GET", f"/auth/google/callback?code=code-2&state={state}", None
    )
    assert status == 302
    assert headers["Location"] == "/app/#pin-reset-failed=session"
    assert "Set-Cookie" not in headers


def _reset_state(running, cookie):
    _, headers = _start(running, cookie)
    return urllib.parse.parse_qs(
        urllib.parse.urlsplit(headers["Location"]).query
    )["state"][0]


def test_a_cancel_at_the_provider_lands_back_in_the_app(unmapped, owner):
    state = _reset_state(unmapped, owner)
    status, headers, _ = unmapped.request(
        "GET", f"/auth/google/callback?error=access_denied&state={state}", owner
    )
    assert status == 302
    assert headers["Location"] == "/app/#pin-reset-failed=cancelled"
    assert "Set-Cookie" not in headers
    # The state is spent: replaying it is an unknown state, refused.
    status, headers, _ = unmapped.request(
        "GET", f"/auth/google/callback?code=code-2&state={state}", owner
    )
    assert status == 400
    assert "Set-Cookie" not in headers


def test_a_reset_state_replayed_on_the_other_provider_is_refused(unmapped, owner):
    state = _reset_state(unmapped, owner)
    status, headers, _ = unmapped.request(
        "GET", f"/auth/microsoft/callback?code=code-2&state={state}", owner
    )
    assert status == 302
    assert headers["Location"] == "/app/#pin-reset-failed=expired"
    assert "Set-Cookie" not in headers


def test_microsoft_round_trip_reprompts_and_grants(tmp_path):
    running = RunningServer(tmp_path, worker_api_base="", worker_api_token="")
    try:
        cookie = running.login("microsoft")
        status, headers = _start(running, cookie)
        url = urllib.parse.urlsplit(headers["Location"])
        assert url.netloc == "login.microsoftonline.com"
        query = urllib.parse.parse_qs(url.query)
        assert query["prompt"] == ["login"]
        state = query["state"][0]
        status, headers, _ = running.request(
            "GET", f"/auth/microsoft/callback?code=code-2&state={state}", cookie
        )
        assert headers["Location"] == "/app/#pin-reset"
        assert _reset(running, cookie, _grant_cookie(headers))[0] == 200
    finally:
        running.stop()


def test_a_reset_state_is_never_a_sign_in(unmapped, owner):
    status, headers = _start(unmapped, owner)
    state = urllib.parse.parse_qs(
        urllib.parse.urlsplit(headers["Location"]).query
    )["state"][0]
    with pytest.raises(web_auth.AuthError):
        unmapped.service.handle_callback("google", "code-2", state)


def test_a_sign_in_never_yields_a_grant(unmapped):
    status, headers, _ = unmapped.request("GET", "/auth/google/start")
    state = urllib.parse.parse_qs(
        urllib.parse.urlsplit(headers["Location"]).query
    )["state"][0]
    status, headers, _ = unmapped.request(
        "GET", f"/auth/google/callback?code=code-1&state={state}"
    )
    assert status == 302
    assert headers["Set-Cookie"].startswith(web_auth.SESSION_COOKIE + "=")


# -- the grant itself ----------------------------------------------------------------


def test_grants_are_bound_to_their_owner_and_expire():
    grants = web_auth.PinResetGrants()
    grant = grants.issue("own_a", now=1000.0)
    assert grants.consume(grant, "own_b", now=1001.0) is False
    # A refused attempt spends it too: no second try by anyone.
    assert grants.consume(grant, "own_a", now=1002.0) is False
    late = grants.issue("own_a", now=1000.0)
    assert grants.consume(late, "own_a", now=1000.0 + web_auth.PIN_RESET_TTL_SECONDS + 1) is False
    fresh = grants.issue("own_a", now=1000.0)
    assert grants.consume(fresh, "own_a", now=1100.0) is True


# -- the worker road -----------------------------------------------------------------


@pytest.fixture()
def mapped(tmp_path):
    running = RunningServer(tmp_path)
    running.worker = ResetWorker()
    running.service._worker_http = running.worker
    yield running
    running.stop()


def test_mapped_reset_sends_only_the_hash_to_the_reset_road(mapped):
    cookie = mapped.login("google")
    _, headers = _round_trip(mapped, cookie)
    status, payload = _reset(mapped, cookie, _grant_cookie(headers))
    assert status == 200 and payload["wired"] is True
    resets = [c for c in mapped.worker.calls if c[1].endswith("/internal/pin/reset")]
    assert len(resets) == 1
    body = resets[0][3]
    assert set(body) == {"pin_hash"}
    assert web_auth.verify_pin_hash(body["pin_hash"], NEWER)


def test_mapped_reset_reports_an_operator_override(mapped):
    cookie = mapped.login("google")
    mapped.worker.reset_result = (409, {"error": "pin_overridden"})
    _, headers = _round_trip(mapped, cookie)
    status, payload = _reset(mapped, cookie, _grant_cookie(headers))
    assert (status, payload["code"]) == (409, "pin_overridden")
    assert "support@jobos.us" in payload["error"]
    assert "one business day" in payload["error"]


def test_the_pin_card_shows_the_support_contact():
    html = (ROOT / "ui" / "app" / "index.html").read_text(encoding="utf-8")
    section = html[html.index('id="pin-section"'):]
    section = section[:section.index("</section>")]
    assert 'href="mailto:support@jobos.us"' in section
    assert "one business day" in section
