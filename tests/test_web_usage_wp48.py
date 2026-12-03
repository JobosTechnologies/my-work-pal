"""WP48: usage on the web tier — /api/usage and the app document.

Runs against the real HTTP server (serve_web) with WP28's faked
provider seams and a faked worker-API seam, in the WP47 style.

Proven here: the anonymous route refuses (401); a signed-in
owner's read is forwarded to the worker's /internal/usage and
the worker's summary comes back with the wired flags; an
unmapped owner gets the honest not-wired error and the worker is
never called; an unreachable worker is a 502 with no fabricated
payload; and the app document carries the hidden Usage section
with the plain empty-state copy while the anonymous document is
otherwise unchanged.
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
from _worker_pin import pin_pilot  # noqa: E402
from web_auth import AuthService, WebAuthConfig, WorkerApiUnreachable  # noqa: E402

GOOGLE_PROFILE = {"sub": "google-sub-1", "email": "ada@example.com", "name": "Ada Lovelace"}

WORKER_USAGE = {
    "generated_at": "2026-12-01T15:00:00+00:00",
    "month": {
        "period": "2026-12",
        "calls_placed": 1,
        "calls_answered": 1,
        "scans_run": 1,
        "jobs_run": 1,
        "jobs_by_kind": {"inbox_triage": 1},
        "approvals_executed": 1,
        "approvals_rejected": 0,
        "paid_data_calls": 1,
        "recorded_cost": {"USD": 2.5},
    },
    "last_30_days": {
        "calls_placed": 3,
        "calls_answered": 1,
        "scans_run": 2,
        "jobs_run": 2,
        "approvals_executed": 1,
        "approvals_rejected": 1,
        "paid_data_calls": 2,
        "recorded_cost": {"USD": 3.75},
    },
    "last_7_days": [],
    "any_records": True,
}


def fake_post_form(url: str, form: dict) -> dict:
    return {"access_token": "tok-abc", "token_type": "Bearer"}


def fake_get_json(url: str, access_token: str) -> dict:
    if "openidconnect.googleapis.com" in url:
        return dict(GOOGLE_PROFILE)
    raise AssertionError(f"unexpected profile URL: {url}")


class WorkerFake:
    """The worker-API seam: canned answers, recorded calls."""

    def __init__(self):
        self.calls: list[tuple] = []
        self.unreachable = False

    def __call__(self, method, url, token, body, timeout):
        self.calls.append((method, url, token, body))
        if self.unreachable:
            raise WorkerApiUnreachable("no answer")
        if url.endswith("/internal/usage") and method == "GET":
            return 200, {"usage": dict(WORKER_USAGE)}
        raise AssertionError(f"unexpected worker URL: {url}")

    def calls_to(self, suffix: str) -> list[tuple]:
        return [c for c in self.calls if c[1].endswith(suffix)]


def make_config(tmp_path: Path, **overrides) -> WebAuthConfig:
    values = dict(
        public_base_url="https://example.test",
        google_client_id=web_auth.GOOGLE_CLIENT_ID,
        google_client_secret="google-secret",
        ms_client_id=web_auth.MS_CLIENT_ID,
        ms_client_secret="ms-secret",
        ms_tenant=web_auth.MS_TENANT,
        session_secret="test-session-secret",
        accounts_db=tmp_path / "accounts.db",
        workspaces_dir=tmp_path / "workspaces",
        company_template=ROOT / "examples" / "company.yaml",
        worker_api_base="http://my-work-pal.railway.internal:8765",
        worker_api_token="worker-token",
        pilot_business_name="",
    )
    values.update(overrides)
    return WebAuthConfig(**values)


class RunningServer:
    def __init__(self, tmp_path: Path, **config_overrides):
        self.config = make_config(tmp_path, **config_overrides)
        self.worker = WorkerFake()
        self.service = AuthService(
            self.config,
            http_post=fake_post_form,
            http_get=fake_get_json,
            worker_http=self.worker,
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
        status, headers, _ = self.request("GET", f"/auth/{provider}/start")
        assert status == 302
        state = urllib.parse.parse_qs(
            urllib.parse.urlsplit(headers["Location"]).query
        )["state"][0]
        status, headers, _ = self.request(
            "GET", f"/auth/{provider}/callback?code=code-1&state={state}"
        )
        assert status == 302
        cookie = headers["Set-Cookie"].split(";", 1)[0]
        pin_pilot(self.service)  # WP50: the first business plays the pilot
        return cookie

    def get_json(self, path: str, cookie: str | None = None) -> tuple[int, dict]:
        status, _, body = self.request("GET", path, cookie)
        return status, json.loads(body)


@pytest.fixture()
def server(tmp_path):
    running = RunningServer(tmp_path)
    yield running
    running.stop()


# -- session gating ---------------------------------------------------------------


def test_anonymous_usage_route_refuses(server):
    status, _ = server.get_json("/api/usage")
    assert status == 401
    assert server.worker.calls == []


# -- the forward --------------------------------------------------------------------


def test_usage_forwards_to_the_worker_and_returns_its_summary(server):
    cookie = server.login("google")
    status, payload = server.get_json("/api/usage", cookie)
    assert status == 200
    assert payload["wired"] is True
    assert payload["reachable"] is True
    assert payload["usage"] == WORKER_USAGE
    calls = server.worker.calls_to("/internal/usage")
    assert len(calls) == 1
    method, _url, _token, body = calls[0]
    assert method == "GET"
    assert body is None


def test_unreachable_worker_is_502_and_nothing_is_fabricated(server):
    cookie = server.login("google")
    server.worker.unreachable = True
    status, payload = server.get_json("/api/usage", cookie)
    assert status == 502
    assert payload["reachable"] is False
    assert "usage" not in payload


# -- the unmapped owner ---------------------------------------------------------------


@pytest.fixture()
def unmapped_server(tmp_path):
    running = RunningServer(
        tmp_path, pilot_business_id="biz-someone-else"
    )
    yield running
    running.stop()


def test_unmapped_owner_gets_the_honest_error(unmapped_server):
    cookie = unmapped_server.login("google")
    status, payload = unmapped_server.get_json("/api/usage", cookie)
    assert status == 409
    assert payload == {"wired": False, "error": "not_wired"}
    assert unmapped_server.worker.calls == []


# -- the app document -------------------------------------------------------------------


def test_app_document_carries_the_usage_section(server):
    _status, _headers, text = server.request("GET", "/app/")
    assert 'id="usage-section"' in text
    assert 'id="usage-body"' in text
    # The section ships hidden; only a confirmed session reveals it.
    assert 'aria-label="Usage" id="usage-section" hidden' in text
    # The plain empty state the script renders when nothing is
    # recorded yet ships with the document.
    assert (
        "No work recorded yet. Usage appears here after WorkPal has "
        "run scans, jobs, or calls for your business."
    ) in text
    # No credits system: WorkPal does not sell credits, and the
    # usage section never speaks of them.
    section = text.split('id="usage-section"', 1)[1].split('id="pin-section"', 1)[0]
    assert "credit" not in section.lower()
