"""WP41: the onboarding gate — a new account meets the wizard first.

Proven here, against the real HTTP server (serve_web) with WP28's
faked provider seams: a fresh sign-in's callback goes to the setup
wizard, not the app home; the app document itself is never served
to a signed-in owner whose wizard is unfinished (the gate redirects
/app, /app/ and /app/index.html to the wizard); a wizard-complete
owner reaches the app normally and is sent there by the callback;
the logged-out preview is untouched (the sample home still serves,
sample markers and all); a wizard state that will not load gets a
plain could-not-load page with a retry, never the sample home; and
the app's own client-side guard (the second line, for a page that
reached the browser anyway) is present in the served document,
ahead of the WP30 queue script.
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
MS_PROFILE = {"id": "ms-id-1", "mail": "grace@example.com", "displayName": "Grace Hopper"}
PIN = "481516"
WIZARD_URL = "/#/welcome/1"
APP_HTML = (ROOT / "ui" / "app" / "index.html").read_text(encoding="utf-8")

# The sample home's fingerprints: the sample queue item, the sample
# WorkPal number, and the demo brief's opening claim.
SAMPLE_MARKERS = ("John Tan", "+1 609 555 0148", "Your brief is ready")


def fake_post_form(url: str, form: dict) -> dict:
    return {"access_token": "tok-abc", "token_type": "Bearer"}


def fake_get_json(url: str, access_token: str) -> dict:
    if "openidconnect.googleapis.com" in url:
        return dict(GOOGLE_PROFILE)
    if "graph.microsoft.com" in url:
        return dict(MS_PROFILE)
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

    def callback(self, provider: str):
        """Run a full fake sign-in; return (callback headers, cookie)."""
        status, headers, _ = self.request("GET", f"/auth/{provider}/start")
        assert status == 302
        state = urllib.parse.parse_qs(
            urllib.parse.urlsplit(headers["Location"]).query
        )["state"][0]
        status, headers, _ = self.request(
            "GET", f"/auth/{provider}/callback?code=code-1&state={state}"
        )
        assert status == 302
        return headers, headers["Set-Cookie"].split(";", 1)[0]

    def login(self, provider: str) -> str:
        return self.callback(provider)[1]

    def put_wizard(self, cookie: str, payload) -> tuple[int, dict]:
        raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        status, _, body = self.request("PUT", "/api/wizard", cookie=cookie, body=raw)
        return status, json.loads(body) if body else {}

    def complete_wizard(self, cookie: str) -> None:
        """One merged PUT carrying steps 2, 5 and 6 (WP29's rule)."""
        status, state = self.put_wizard(cookie, {
            "business_does": "Sourdough and wedding cakes.",
            "plan": "workpal",
            "owner_mobile": "+1 555 123 4567",
            "call_permission": True,
            "pin": PIN,
        })
        assert status == 200
        assert state["wizard_complete"] is True


@pytest.fixture()
def server(tmp_path):
    running = RunningServer(tmp_path)
    yield running
    running.stop()


# ---------------------------------------------------------------------------
# The callback sends a new owner to the wizard

def test_new_owner_callback_goes_to_the_wizard(server):
    headers, _cookie = server.callback("google")
    assert headers["Location"] == WIZARD_URL


def test_new_owner_callback_goes_to_the_wizard_microsoft(server):
    headers, _cookie = server.callback("microsoft")
    assert headers["Location"] == WIZARD_URL


def test_completed_owner_callback_goes_to_the_app(server):
    cookie = server.login("google")
    server.complete_wizard(cookie)
    headers, _ = server.callback("google")
    assert headers["Location"] == "/app/"


# ---------------------------------------------------------------------------
# The gate: the app document is never served mid-onboarding

@pytest.mark.parametrize("path", ["/app", "/app/", "/app/index.html"])
def test_app_document_redirects_an_incomplete_owner(server, path):
    cookie = server.login("google")
    status, headers, body = server.request("GET", path, cookie=cookie)
    assert status == 302
    # WP44: the bounce names the missing fields in the query the
    # wizard renders, instead of a silent restart at step 1.
    assert headers["Location"] == (
        WIZARD_URL + "?missing=business,plan,mobile,pin"
    )
    for marker in SAMPLE_MARKERS:
        assert marker not in body


def test_app_document_serves_a_completed_owner(server):
    cookie = server.login("google")
    server.complete_wizard(cookie)
    status, _, body = server.request("GET", "/app/", cookie=cookie)
    assert status == 200
    assert 'class="account"' in body


def test_gate_watches_only_the_app_document(server):
    cookie = server.login("google")
    # The landing page (the wizard's own home) is not gated.
    status, _, _ = server.request("GET", "/", cookie=cookie)
    assert status == 200
    # Neither is a non-document file under /app/.
    status, _, _ = server.request("GET", "/app/README.md", cookie=cookie)
    assert status == 200


# ---------------------------------------------------------------------------
# The logged-out preview is untouched

def test_logged_out_preview_still_shows_the_sample_home(server):
    status, _, body = server.request("GET", "/app/")
    assert status == 200
    assert "Sample data" in body
    for marker in SAMPLE_MARKERS:
        assert marker in body


def test_a_bad_cookie_is_the_preview_not_an_error(server):
    status, _, body = server.request(
        "GET", "/app/", cookie="mwp_session=nonsense"
    )
    assert status == 200
    assert "Sample data" in body


# ---------------------------------------------------------------------------
# A wizard state that will not load: the honest error page

def test_wizard_failure_shows_setup_error_not_sample(server, monkeypatch):
    cookie = server.login("google")

    def broken_wizard_state(owner_id):
        raise web_auth.AuthError("the store is not answering")

    monkeypatch.setattr(server.service, "wizard_state", broken_wizard_state)
    status, _, body = server.request("GET", "/app/", cookie=cookie)
    assert status == 503
    assert "Could not load your setup" in body
    assert "Try again" in body
    for marker in SAMPLE_MARKERS:
        assert marker not in body
    assert "Sample data" not in body


# ---------------------------------------------------------------------------
# The client-side guard rides in the served document

def test_app_document_carries_the_client_side_guard(server):
    status, _, body = server.request("GET", "/app/")
    assert status == 200
    # The guard reads the same source of truth as the server gate.
    assert "WP41" in body
    assert "fetch('/api/wizard'" in body
    assert "window.location.replace(WIZARD_URL)" in body
    # The owner state it swaps in: an empty queue and the setup path.
    assert "Nothing waiting yet." in body
    assert "Could not load your setup" in body
    # It runs ahead of the WP30 queue takeover, so the sample cards
    # are settled before the queue script can present them.
    assert body.index("WP41") < body.index("WP30")
    # The static sample content itself is still in the file: the
    # logged-out preview keeps it, badged as sample.
    for marker in SAMPLE_MARKERS:
        assert marker in body


def test_app_html_file_is_the_served_document():
    # The guard ships in the file serve_web serves, not a copy.
    assert "WP41" in APP_HTML
    assert APP_HTML.index("WP41") < APP_HTML.index("WP30")
