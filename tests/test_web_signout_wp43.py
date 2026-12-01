"""WP43: a working Sign out control in the owner app (and landing).

Before WP43, POST /auth/logout existed in serve_web.py and cleared
the session cookie (covered by WP28's tests), but no page referenced
it — a signed-in owner had no way to sign out. Proven here, against
the real HTTP server (serve_web) with WP28's faked provider seams:

* the served app document carries the control in the settings view's
  Account section, wired to POST /auth/logout, leaving for the
  landing page only on success and carrying the plain failure line;
* the section ships hidden and its reveal is gated on /api/me
  answering with a signed-in owner — the reveal itself is client
  side, so what is proven here is the shipped state and the gate in
  the script, plus the endpoint behaviour the browser then relies
  on: after logout's cleared cookie, /api/me is 401;
* the landing page, whose header is its account surface, carries
  the same working control (Log in gives way to Sign out).
"""
from __future__ import annotations

import http.client
import json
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
PIN = "481516"
APP_HTML = (ROOT / "ui" / "app" / "index.html").read_text(encoding="utf-8")
LANDING_HTML = (ROOT / "ui" / "landing" / "index.html").read_text(encoding="utf-8")


def fake_post_form(url: str, form: dict) -> dict:
    return {"access_token": "tok-abc", "token_type": "Bearer"}


def fake_get_json(url: str, access_token: str) -> dict:
    if "openidconnect.googleapis.com" in url:
        return dict(GOOGLE_PROFILE)
    raise AssertionError(f"unexpected profile URL: {url}")


def make_config(tmp_path: Path) -> WebAuthConfig:
    return WebAuthConfig(
        public_base_url="https://example.test",
        google_client_id=web_auth.GOOGLE_CLIENT_ID,
        google_client_secret="google-secret",
        ms_client_id=web_auth.MS_CLIENT_ID,
        ms_client_secret="ms-secret",
        ms_tenant=web_auth.MS_TENANT,
        session_secret="session-secret",
        accounts_db=tmp_path / "accounts.db",
        workspaces_dir=tmp_path / "workspaces",
        company_template=ROOT / "examples" / "company.yaml",
    )


class RunningServer:
    def __init__(self, tmp_path: Path):
        self.config = make_config(tmp_path)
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

    def request(self, method: str, path: str, cookie: str | None = None,
                body: bytes | None = None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {}
        if cookie:
            headers["Cookie"] = cookie
        if body is not None:
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        text = resp.read().decode("utf-8")
        result = (resp.status, dict(resp.getheaders()), text)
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
        return headers["Set-Cookie"].split(";", 1)[0]

    def complete_wizard(self, cookie: str) -> None:
        raw = json.dumps({
            "business_does": "Sourdough and wedding cakes.",
            "plan": "workpal",
            "owner_mobile": "+1 555 123 4567",
            "call_permission": True,
            "pin": PIN,
        }).encode()
        status, _, body = self.request("PUT", "/api/wizard", cookie=cookie, body=raw)
        assert status == 200
        assert json.loads(body)["wizard_complete"] is True


@pytest.fixture()
def server(tmp_path):
    running = RunningServer(tmp_path)
    yield running
    running.stop()


# ---------------------------------------------------------------------------
# The app document carries the control, in Settings, shipped hidden

def test_app_document_carries_the_sign_out_control(server):
    status, _, body = server.request("GET", "/app/")
    assert status == 200
    # The Account section sits in the settings view, after Plan and
    # before the Done foot, and it ships hidden: the logged-out
    # preview never shows a sign-out control.
    assert 'id="account-section" hidden' in body
    assert 'id="sign-out"' in body
    assert ">Sign out</button>" in body
    assert body.index('aria-label="Plan"') < body.index('id="account-section"')
    assert body.index('id="account-section"') < body.index('<div class="settings-foot">')


def test_app_sign_out_script_is_wired_and_gated(server):
    status, _, body = server.request("GET", "/app/")
    assert status == 200
    block = body[body.index("WP43"):body.index("WP30")]
    # The reveal waits for /api/me to name a signed-in owner.
    assert "fetch('/api/me'" in block
    assert "if (!me || !me.email) return;" in block
    assert "section.hidden = false" in block
    # The control POSTs the real logout route, leaves for the
    # landing page only on success, and owns the plain failure line.
    assert "fetch('/auth/logout'" in block
    assert "method: 'POST'" in block
    assert "window.location.replace('/')" in block
    assert "Could not sign out. Try again." in block


def test_signed_in_owner_is_served_the_control(server):
    cookie = server.login("google")
    server.complete_wizard(cookie)
    status, _, body = server.request("GET", "/app/", cookie=cookie)
    assert status == 200
    assert 'id="sign-out"' in body


# ---------------------------------------------------------------------------
# The flow the browser runs: logout clears the session it presents

def test_sign_out_flow_ends_the_session(server):
    cookie = server.login("google")
    status, _, _ = server.request("GET", "/api/me", cookie=cookie)
    assert status == 200
    status, headers, body = server.request("POST", "/auth/logout", cookie=cookie)
    assert status == 200
    assert json.loads(body)["ok"] is True
    cleared = headers["Set-Cookie"]
    assert cleared.startswith("mwp_session=;")
    assert "Max-Age=0" in cleared
    # What the browser holds after logout is the cleared cookie,
    # and /api/me no longer answers to it.
    status, _, _ = server.request("GET", "/api/me", cookie="mwp_session=")
    assert status == 401


# ---------------------------------------------------------------------------
# The landing page's header carries the same working control

def test_landing_document_carries_the_sign_out_control(server):
    status, _, body = server.request("GET", "/")
    assert status == 200
    assert 'id="nav-sign-out" hidden' in body
    assert ">Sign out</button>" in body
    block = body[body.index("WP43"):]
    assert "fetch('/api/me'" in block
    assert "fetch('/auth/logout'" in block
    assert "method: 'POST'" in block
    assert "window.location.replace('/')" in block
    assert "Could not sign out. Try again." in block


# ---------------------------------------------------------------------------
# The controls ship in the files serve_web serves, not copies

def test_ui_files_are_the_served_documents():
    assert 'id="account-section" hidden' in APP_HTML
    assert "fetch('/auth/logout'" in APP_HTML
    assert 'id="nav-sign-out" hidden' in LANDING_HTML
    assert "fetch('/auth/logout'" in LANDING_HTML
