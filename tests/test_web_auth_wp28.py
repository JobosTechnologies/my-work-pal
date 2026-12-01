"""WP28: real accounts and OAuth sign-in for the web service.

The whole flow runs against the real HTTP server (serve_web) with the
two provider HTTP seams faked: no network, no real client secrets. A
fresh signup must create an owner row, a BusinessRecord-shaped
business, and a workspace; a second sign-in for the same person must
return the same business (audit item 8's done-when).
"""
from __future__ import annotations

import http.client
import json
import sqlite3
import sys
import threading
import urllib.parse
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import serve_web  # noqa: E402
import web_auth  # noqa: E402
from web_auth import AuthService, WebAuthConfig  # noqa: E402

GOOGLE_PROFILE = {"sub": "google-sub-1", "email": "ada@example.com", "name": "Ada Lovelace"}
MS_PROFILE = {"id": "ms-id-1", "mail": "grace@example.com", "displayName": "Grace Hopper"}


def fake_post_form(url: str, form: dict) -> dict:
    assert form["grant_type"] == "authorization_code"
    assert form["code"]
    return {"access_token": "tok-abc", "token_type": "Bearer"}


def fake_get_json(url: str, access_token: str) -> dict:
    assert access_token == "tok-abc"
    if "openidconnect.googleapis.com" in url:
        return dict(GOOGLE_PROFILE)
    if "graph.microsoft.com" in url:
        return dict(MS_PROFILE)
    raise AssertionError(f"unexpected profile URL: {url}")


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
    )
    values.update(overrides)
    return WebAuthConfig(**values)


class RunningServer:
    def __init__(self, tmp_path: Path, **config_overrides):
        self.config = make_config(tmp_path, **config_overrides)
        self.service = AuthService(
            self.config, http_post=fake_post_form, http_get=fake_get_json
        )
        self.httpd = serve_web.make_server(0, self.service)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def request(self, method: str, path: str, cookie: str | None = None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {"Cookie": cookie} if cookie else {}
        conn.request(method, path, headers=headers)
        resp = conn.getresponse()
        body = resp.read().decode("utf-8")
        result = (resp.status, dict(resp.getheaders()), body)
        conn.close()
        return result

    def login(self, provider: str) -> str:
        """Run a full fake sign-in; return the session cookie pair."""
        status, headers, _ = self.request("GET", f"/auth/{provider}/start")
        assert status == 302
        state = urllib.parse.parse_qs(
            urllib.parse.urlsplit(headers["Location"]).query
        )["state"][0]
        status, headers, _ = self.request(
            "GET", f"/auth/{provider}/callback?code=code-1&state={state}"
        )
        assert status == 302
        # WP41: a fresh login belongs to a wizard-incomplete owner,
        # so the callback sends them to the setup wizard first; a
        # wizard-complete owner lands on /app/ instead.
        assert headers["Location"] == "/#/welcome/1"
        return headers["Set-Cookie"].split(";", 1)[0]


@pytest.fixture()
def server(tmp_path):
    running = RunningServer(tmp_path)
    yield running
    running.stop()


# ---------------------------------------------------------------------------
# The start routes


def test_google_start_redirects_with_state(server):
    status, headers, _ = server.request("GET", "/auth/google/start")
    assert status == 302
    parts = urllib.parse.urlsplit(headers["Location"])
    assert parts.scheme == "https"
    assert parts.netloc == "accounts.google.com"
    params = urllib.parse.parse_qs(parts.query)
    assert params["client_id"] == [web_auth.GOOGLE_CLIENT_ID]
    assert params["redirect_uri"] == ["https://example.test/auth/google/callback"]
    assert params["response_type"] == ["code"]
    assert params["scope"] == ["openid email profile"]
    assert params["state"] and len(params["state"][0]) >= 32


def test_microsoft_start_redirects_with_state(server):
    status, headers, _ = server.request("GET", "/auth/microsoft/start")
    assert status == 302
    parts = urllib.parse.urlsplit(headers["Location"])
    assert parts.netloc == "login.microsoftonline.com"
    assert web_auth.MS_TENANT in parts.path
    params = urllib.parse.parse_qs(parts.query)
    assert params["client_id"] == [web_auth.MS_CLIENT_ID]
    assert params["redirect_uri"] == ["https://example.test/auth/microsoft/callback"]
    assert params["scope"] == ["openid email profile"]
    assert params["state"]


def test_unconfigured_provider_answers_503(tmp_path):
    running = RunningServer(tmp_path, google_client_secret="")
    try:
        status, _, body = running.request("GET", "/auth/google/start")
        assert status == 503
        assert "not configured" in body
        status, _, _ = running.request(
            "GET", "/auth/google/callback?code=x&state=y"
        )
        assert status == 503
    finally:
        running.stop()


# ---------------------------------------------------------------------------
# The callback and account creation


def test_callback_with_bad_state_fails(server):
    status, headers, body = server.request(
        "GET", "/auth/google/callback?code=code-1&state=bogus-state"
    )
    assert status == 400
    assert "Set-Cookie" not in headers
    assert "expired or was already used" in body


def test_google_signup_creates_owner_business_and_workspace(server):
    cookie = server.login("google")

    # The session cookie is signed, HttpOnly, Secure (https base), Lax.
    status, headers, _ = server.request("GET", "/auth/google/start")
    assert status == 302  # (start still works after a login)

    status, _, body = server.request("GET", "/api/me", cookie=cookie)
    assert status == 200
    me = json.loads(body)
    assert me["email"] == "ada@example.com"
    assert me["name"] == "Ada Lovelace"
    assert me["provider"] == "google"
    assert me["business_name"] == "Ada Lovelace's business"
    assert me["plan"] == "free"

    # The store holds exactly one owner and one business, shaped like
    # the worker's BusinessRecord plus plan.
    owner = server.service.store.get_owner("google", "google-sub-1")
    assert owner is not None and owner["email"] == "ada@example.com"
    business = server.service.store.get_business(owner["id"])
    assert business["business_id"] == me["business_id"]
    for field_name in (
        "business_name", "workspace_root", "owner_phone", "assistant_name",
        "owner_name", "number", "caller_id", "timezone", "morning_time",
        "quiet_start", "quiet_end", "urgent_limit", "followup_gap_hours",
        "followup_cap", "plan",
    ):
        assert field_name in business

    # The workspace skeleton exists, seeded from examples/company.yaml.
    workspace = Path(business["workspace_root"])
    assert workspace.parent == server.config.workspaces_dir
    company_yaml = (workspace / "company.yaml").read_text(encoding="utf-8")
    assert "Ada Lovelace's business" in company_yaml
    assert "Example Consulting" not in company_yaml


def test_session_cookie_attributes(server):
    status, headers, _ = server.request("GET", "/auth/google/start")
    state = urllib.parse.parse_qs(
        urllib.parse.urlsplit(headers["Location"]).query
    )["state"][0]
    status, headers, _ = server.request(
        "GET", f"/auth/google/callback?code=code-1&state={state}"
    )
    assert status == 302
    set_cookie = headers["Set-Cookie"]
    assert set_cookie.startswith("mwp_session=")
    assert "HttpOnly" in set_cookie
    assert "Secure" in set_cookie
    assert "SameSite=Lax" in set_cookie
    assert "Path=/" in set_cookie


def test_second_login_returns_the_same_business(server):
    first_cookie = server.login("google")
    _, _, body = server.request("GET", "/api/me", cookie=first_cookie)
    first = json.loads(body)

    second_cookie = server.login("google")
    _, _, body = server.request("GET", "/api/me", cookie=second_cookie)
    second = json.loads(body)

    assert second["business_id"] == first["business_id"]
    with sqlite3.connect(server.config.accounts_db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM owners").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM businesses").fetchone()[0] == 1


def test_state_is_single_use(server):
    _, headers, _ = server.request("GET", "/auth/google/start")
    state = urllib.parse.parse_qs(
        urllib.parse.urlsplit(headers["Location"]).query
    )["state"][0]
    path = f"/auth/google/callback?code=code-1&state={state}"
    status, _, _ = server.request("GET", path)
    assert status == 302
    status, _, _ = server.request("GET", path)
    assert status == 400


def test_microsoft_signup_creates_account(server):
    cookie = server.login("microsoft")
    status, _, body = server.request("GET", "/api/me", cookie=cookie)
    assert status == 200
    me = json.loads(body)
    assert me["email"] == "grace@example.com"
    assert me["name"] == "Grace Hopper"
    assert me["provider"] == "microsoft"
    assert me["plan"] == "free"


# ---------------------------------------------------------------------------
# /api/me and logout


def test_api_me_without_cookie_is_401(server):
    status, _, body = server.request("GET", "/api/me")
    assert status == 401
    assert json.loads(body)["error"] == "not signed in"


def test_api_me_with_garbage_cookie_is_401(server):
    status, _, _ = server.request("GET", "/api/me", cookie="mwp_session=own_x.1.zzz")
    assert status == 401


def test_logout_clears_the_cookie(server):
    cookie = server.login("google")
    status, headers, body = server.request("POST", "/auth/logout", cookie=cookie)
    assert status == 200
    assert json.loads(body)["ok"] is True
    cleared = headers["Set-Cookie"]
    assert cleared.startswith("mwp_session=;")
    assert "Max-Age=0" in cleared


def test_session_value_roundtrip_and_tampering():
    value = web_auth.make_session_value("own_123", "secret")
    assert web_auth.read_session_value(value, "secret") == "own_123"
    assert web_auth.read_session_value(value, "other-secret") is None
    assert web_auth.read_session_value(value + "x", "secret") is None
    assert web_auth.read_session_value(None, "secret") is None
    expired = web_auth.make_session_value("own_123", "secret", now=0)
    assert web_auth.read_session_value(expired, "secret") is None


# ---------------------------------------------------------------------------
# Static serving is untouched


def test_static_pages_still_served(server):
    status, _, body = server.request("GET", "/")
    assert status == 200
    assert 'id="page-signup"' in body
    status, _, body = server.request("GET", "/app/")
    assert status == 200
    assert 'class="account"' in body
    status, _, _ = server.request("GET", "/no-such-page.html")
    assert status == 404
