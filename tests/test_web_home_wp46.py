"""WP46: the home view's top — Needs you and the finish-setup checklist.

Runs against the real HTTP server (serve_web) with WP28's faked
provider seams and a faked worker-API seam, in the WP45 style.
The two home sections are client-side: they render from the same
payloads the rest of the app already reads, so what is proven
here is the contract they render from, plus the document they
render into.

Proven here: the app document carries the Needs you section
(hidden, with its count, its list, and the calm empty line) and
the finish-setup checklist card (hidden and empty), wired to the
WP30 queue takeover (the same buildCard path, the first three
items) and to the /api/settings and /api/scan payloads; a
signed-in owner's settings payload reports pin_configured false
before the PIN is set and true after (the checklist's PIN row
shows on exactly that flag); the queue payload a signed-in owner
receives carries the waiting items, and an empty queue carries
none; an unreachable worker answers 502 with no items, so Needs
you stays hidden rather than showing anything stale; and the
anonymous document and routes are unchanged — the preview stands,
and the queue and settings routes refuse anonymous callers.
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
MS_PROFILE = {"id": "ms-id-1", "mail": "grace@example.com", "displayName": "Grace Hopper"}

PIN = "135790"

WORKER_ITEM = {
    "id": "act-1",
    "summary": "Send the follow-up to Marta",
    "what": "Send an email to marta@example.com",
    "why": "The proposal has been quiet for 8 days",
    "risk_level": "high",
    "risk_text": "high — sending email reaches outside",
    "reversal": "Send a correction afterwards",
    "to": "marta@example.com",
    "subject": "Following up",
    "body": "Hi Marta, following up on the proposal.",
    "state": "requested",
}
WORKER_QUEUE = {
    "items": [WORKER_ITEM, dict(WORKER_ITEM, id="act-2", summary="Pay the studio invoice")],
    "counts": {"waiting": 2, "total": 2, "by_state": {"requested": 2}},
}
EMPTY_QUEUE = {
    "items": [],
    "counts": {"waiting": 0, "total": 0, "by_state": {}},
}
WORKER_SCAN = {
    "scan": {
        "run_id": "20261201T080000Z-aaaaaa",
        "date": "2026-12-01",
        "outcome": "success",
        "started_at": "2026-12-01T08:00:00+00:00",
        "finished_at": "2026-12-01T08:01:00+00:00",
    }
}


def fake_post_form(url: str, form: dict) -> dict:
    return {"access_token": "tok-abc", "token_type": "Bearer"}


def fake_get_json(url: str, access_token: str) -> dict:
    if "openidconnect.googleapis.com" in url:
        return dict(GOOGLE_PROFILE)
    if "graph.microsoft.com" in url:
        return dict(MS_PROFILE)
    raise AssertionError(f"unexpected profile URL: {url}")


class WorkerFake:
    """The worker-API seam: canned answers, recorded calls.

    The settings answer carries pin_configured, which a PIN write
    flips — the same cause and effect the real worker has (WP45).
    """

    def __init__(self):
        self.calls: list[tuple] = []
        self.queue_result: tuple[int, dict] = (200, dict(WORKER_QUEUE))
        self.scan_result: tuple[int, dict] = (200, dict(WORKER_SCAN))
        self.pin_configured = False
        self.unreachable = False

    def __call__(self, method, url, token, body, timeout):
        self.calls.append((method, url, token, body))
        if self.unreachable:
            raise WorkerApiUnreachable("no answer")
        if url.endswith("/internal/queue"):
            return self.queue_result
        if url.endswith("/internal/scan"):
            return self.scan_result
        if url.endswith("/internal/settings"):
            return 200, {"settings": {"pin_configured": self.pin_configured}}
        if url.endswith("/internal/pin"):
            self.pin_configured = True
            return 200, {"pin_configured": True}
        raise AssertionError(f"unexpected worker URL: {url}")


def make_config(tmp_path: Path, **overrides) -> WebAuthConfig:
    values = dict(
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
        worker_api_base="http://my-work-pal.railway.internal:8765",
        worker_api_token="shared-secret",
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

    def put_json(self, path: str, cookie: str, payload=None) -> tuple[int, dict]:
        raw = json.dumps(payload).encode() if payload is not None else b""
        status, _, body = self.request("PUT", path, cookie, body=raw)
        return status, json.loads(body)


@pytest.fixture()
def server(tmp_path):
    running = RunningServer(tmp_path)
    yield running
    running.stop()


def app_html() -> str:
    return (ROOT / "ui" / "app" / "index.html").read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# The document carries both sections, hidden, with their wiring


def test_app_document_has_the_needs_you_section():
    html = app_html()
    assert 'id="needs-you-section"' in html
    assert 'id="needs-you-count"' in html
    assert 'id="needs-you-list"' in html
    assert 'id="needs-you-empty"' in html
    # The calm empty line, word for word.
    assert "Nothing needs you right now." in html
    # The section ships hidden: only a loaded real queue reveals it.
    section_at = html.index('id="needs-you-section"')
    assert "hidden" in html[section_at:section_at + 60]
    # Its wiring is the WP30 takeover's own render: the same
    # buildCard path, capped at the first three waiting items, and
    # the unreachable path hides the section again.
    assert "renderNeedsYou" in html
    assert "items.slice(0, 3)" in html
    assert "needsSection.hidden = true" in html
    assert "needsSection.hidden = false" in html


def test_app_document_has_the_finish_setup_checklist():
    html = app_html()
    assert 'id="finish-setup-card"' in html
    assert 'id="finish-setup-list"' in html
    card_at = html.index('id="finish-setup-card"')
    assert "hidden" in html[card_at:card_at + 80]
    # The rows and their judges: the PIN row on the settings
    # payload's pin_configured, the email row behind an explicit
    # connection signal only, both payloads the app already reads.
    assert "Set your call PIN" in html
    assert "Connect your email" in html
    assert "settings.pin_configured === false" in html
    assert "emailState" in html
    assert "'/api/settings'" in html
    assert "'/api/scan'" in html
    # The PIN row's action lands on the Settings Call PIN card.
    assert "pin-section" in html
    assert "scrollIntoView" in html


# ---------------------------------------------------------------------------
# Anonymous: the preview and the refusals are unchanged


def test_anonymous_app_document_is_the_preview(server):
    status, _, body = server.request("GET", "/app/")
    assert status == 200
    # Both WP46 sections are present but hidden, and the sample
    # home stands exactly as it was.
    assert 'id="needs-you-section"' in body
    assert 'id="finish-setup-card"' in body
    assert "data-approval-card" in body
    assert "Sample data" in body


def test_anonymous_queue_and_settings_are_refused(server):
    status, _ = server.get_json("/api/queue")
    assert status == 401
    status, _ = server.get_json("/api/settings")
    assert status == 401
    status, _ = server.get_json("/api/scan")
    assert status == 401


# ---------------------------------------------------------------------------
# The checklist's PIN row: the flag it renders from


def test_settings_payload_reports_pin_not_configured(server):
    cookie = server.login("google")
    status, payload = server.get_json("/api/settings", cookie)
    assert status == 200
    assert payload["settings"]["pin_configured"] is False


def test_settings_payload_reports_pin_configured_once_set(server):
    cookie = server.login("google")
    status, _ = server.put_json(
        "/api/settings/pin", cookie, {"pin": PIN, "confirm": PIN}
    )
    assert status == 200
    status, payload = server.get_json("/api/settings", cookie)
    assert status == 200
    assert payload["settings"]["pin_configured"] is True


# ---------------------------------------------------------------------------
# Needs you: the queue payload it renders from


def test_signed_in_queue_carries_the_waiting_items(server):
    cookie = server.login("google")
    status, payload = server.get_json("/api/queue", cookie)
    assert status == 200
    assert payload["wired"] is True
    assert payload["reachable"] is True
    assert payload["counts"]["waiting"] == 2
    assert [item["id"] for item in payload["items"]] == ["act-1", "act-2"]


def test_signed_in_queue_empty_carries_nothing_waiting(server):
    server.worker.queue_result = (200, dict(EMPTY_QUEUE))
    cookie = server.login("google")
    status, payload = server.get_json("/api/queue", cookie)
    assert status == 200
    assert payload["items"] == []
    assert payload["counts"]["waiting"] == 0


def test_unreachable_queue_fabricates_nothing(server):
    server.worker.unreachable = True
    cookie = server.login("google")
    status, payload = server.get_json("/api/queue", cookie)
    assert status == 502
    assert payload["reachable"] is False
    assert "items" not in payload
