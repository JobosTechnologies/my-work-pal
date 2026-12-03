"""WP30: the app reads the real queue — the web side of the bridge.

Runs against the real HTTP server (serve_web) with WP28's faked
provider seams and a faked worker-API seam. Proven here: the queue
routes refuse anonymous callers; an unmapped owner gets the honest
``wired: false`` state; the pilot mapping matches only by the immutable
business id (WP50: never by name, never by being the only business);
a mapped owner's queue and scan pass through from the worker
untouched; approve/reject forward the worker's verdicts (including
the 409 gate reasons); and a silent worker becomes a 502 with
``reachable: false`` — never fabricated items.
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

WORKER_QUEUE = {
    "items": [
        {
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
    ],
    "counts": {"waiting": 1, "total": 3, "by_state": {"requested": 1, "executed": 2}},
}
WORKER_SCAN = {
    "scan": {
        "run_id": "20261130T080000Z-bbbbbb",
        "date": "2026-11-30",
        "outcome": "success",
        "started_at": "2026-11-30T08:00:00+00:00",
        "finished_at": "2026-11-30T08:01:00+00:00",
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
    """The worker-API seam: canned answers, recorded calls."""

    def __init__(self):
        self.calls: list[tuple] = []
        self.queue_result: tuple[int, dict] = (200, dict(WORKER_QUEUE))
        self.scan_result: tuple[int, dict] = (200, dict(WORKER_SCAN))
        self.approve_result: tuple[int, dict] = (
            200,
            {"id": "act-1", "state": "executed", "execution": {"ok": True}},
        )
        self.reject_result: tuple[int, dict] = (200, {"id": "act-1", "state": "cancelled"})
        self.unreachable = False

    def __call__(self, method, url, token, body, timeout):
        self.calls.append((method, url, token, body))
        if self.unreachable:
            raise WorkerApiUnreachable("no answer")
        if url.endswith("/internal/queue"):
            return self.queue_result
        if url.endswith("/internal/scan"):
            return self.scan_result
        if url.endswith("/approve"):
            return self.approve_result
        if url.endswith("/reject"):
            return self.reject_result
        raise AssertionError(f"unexpected worker URL: {url}")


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

    def get_json(self, path: str, cookie: str) -> tuple[int, dict]:
        status, _, body = self.request("GET", path, cookie=cookie)
        return status, json.loads(body)

    def post_json(self, path: str, cookie: str, payload=None) -> tuple[int, dict]:
        raw = json.dumps(payload).encode() if payload is not None else b""
        status, _, body = self.request("POST", path, cookie=cookie, body=raw)
        return status, json.loads(body)


@pytest.fixture()
def server(tmp_path):
    running = RunningServer(tmp_path)
    yield running
    running.stop()


# ---------------------------------------------------------------------------
# Sign-in is required


def test_queue_routes_require_signin(server):
    for method, path in (
        ("GET", "/api/queue"),
        ("GET", "/api/scan"),
        ("POST", "/api/queue/act-1/approve"),
        ("POST", "/api/queue/act-1/reject"),
    ):
        status, _, _ = server.request(method, path, body=b"{}")
        assert status == 401, (method, path)


# ---------------------------------------------------------------------------
# The mapping


def test_unconfigured_worker_means_not_wired(tmp_path):
    running = RunningServer(tmp_path, worker_api_base="", worker_api_token="")
    try:
        cookie = running.login("google")
        status, payload = running.get_json("/api/queue", cookie)
        assert status == 200
        assert payload["wired"] is False
        assert payload["items"] == []
        status, payload = running.post_json(
            "/api/queue/act-1/approve", cookie, {"readback_confirmed": True}
        )
        assert status == 409
        assert payload["error"] == "not_wired"
        assert running.worker.calls == []
    finally:
        running.stop()


def test_name_variable_never_maps_an_owner(tmp_path):
    """WP50: MWP_PILOT_BUSINESS_NAME is ignored, even when it matches.

    Before WP50 a matching name wired the owner, so any account could
    claim the pilot by renaming its business.
    """
    running = RunningServer(
        tmp_path, pilot_business_name="Ada Lovelace's business"
    )
    running.service.no_autopin = True  # no MWP_PILOT_BUSINESS_ID set
    try:
        cookie = running.login("google")  # business: "Ada Lovelace's business"
        status, payload = running.get_json("/api/queue", cookie)
        assert status == 200
        assert payload["wired"] is False
        assert running.worker.calls == []
    finally:
        running.stop()


def test_a_lone_business_is_not_wired_without_an_id(tmp_path):
    """WP50: being the store's only business no longer maps anyone.

    Before WP50 the lone business was wired, and the moment a second
    owner signed up the pilot silently lost its worker.
    """
    running = RunningServer(tmp_path)
    running.service.no_autopin = True
    try:
        cookie = running.login("google")
        status, payload = running.get_json("/api/queue", cookie)
        assert payload["wired"] is False
        assert running.worker.calls == []
    finally:
        running.stop()


def test_no_business_id_means_nobody_is_wired(tmp_path):
    """WP50: base URL + token without an id fail closed, loudly."""
    config = make_config(tmp_path)
    assert config.worker_mappings() == []
    assert any("MWP_PILOT_BUSINESS_ID" in line for line in config.mapping_warnings())
    named = make_config(tmp_path, pilot_business_name="Anything")
    assert any("MWP_PILOT_BUSINESS_NAME" in line for line in named.mapping_warnings())
    pinned = make_config(tmp_path, pilot_business_id="biz-1")
    assert pinned.mapping_warnings() == []


def test_rename_attack_on_a_name_pinned_deployment(tmp_path):
    """WP50: the live pilot's exact shape before WP50 — name pin only.

    A stranger renames its business to the pilot's name. Before WP50
    that wired the stranger to the pilot's worker (queue, PIN, sends).
    """
    running = RunningServer(
        tmp_path, pilot_business_name="Ada Lovelace's business"
    )
    running.service.no_autopin = True  # MWP_PILOT_BUSINESS_ID never set
    try:
        running.login("google")  # the pilot: "Ada Lovelace's business"
        stranger = running.login("microsoft")
        status, _, _ = running.request(
            "PUT",
            "/api/wizard",
            cookie=stranger,
            body=json.dumps({"business_name": "Ada Lovelace's business"}).encode(),
        )
        assert status == 200
        status, payload = running.get_json("/api/queue", stranger)
        assert payload["wired"] is False
        assert running.worker.calls == []
    finally:
        running.stop()


def test_an_id_matching_no_record_is_warned_at_boot(tmp_path):
    running = RunningServer(tmp_path, pilot_business_id="biz_typo")
    try:
        running.login("google")
        lines = running.service.mapping_warnings()
        assert any("matches no business record" in line for line in lines)
        assert all("biz_typo" not in line for line in lines)  # never the value
    finally:
        running.stop()


def test_renaming_to_the_pilots_name_does_not_take_over_the_pilot(server):
    """WP50: a name-alike account never inherits the pilot's worker."""
    pilot = server.login("google")  # first business: pinned as the pilot
    status, payload = server.get_json("/api/queue", pilot)
    assert payload["wired"] is True
    pilot_owner = server.service.store.get_owner("google", "google-sub-1")
    pilot_name = server.service.store.get_business(pilot_owner["id"])["business_name"]
    stranger = server.login("microsoft")
    status, _, _ = server.request(
        "PUT",
        "/api/wizard",
        cookie=stranger,
        body=json.dumps({"business_name": pilot_name}).encode(),
    )
    assert status == 200
    status, payload = server.get_json("/api/queue", stranger)
    assert payload["wired"] is False
    calls_before = len(server.worker.calls)
    status, payload = server.post_json("/api/queue/act-1/approve", stranger, {
        "readback_confirmed": True,
    })
    assert len(server.worker.calls) == calls_before  # nothing reached the worker


def test_a_second_signup_does_not_unmap_the_pilot(server):
    """WP50: the old lone-business fallback cut the pilot off here."""
    first = server.login("google")
    status, payload = server.get_json("/api/queue", first)
    assert payload["wired"] is True
    second = server.login("microsoft")
    status, payload = server.get_json("/api/queue", second)
    assert payload["wired"] is False  # a stranger never shares the pilot's data
    status, payload = server.get_json("/api/queue", first)
    assert payload["wired"] is True  # and the pilot keeps its worker


# ---------------------------------------------------------------------------
# Pass-through


def test_queue_and_scan_pass_through(server):
    cookie = server.login("google")
    status, payload = server.get_json("/api/queue", cookie)
    assert status == 200
    assert payload["wired"] is True
    assert payload["reachable"] is True
    assert payload["items"] == WORKER_QUEUE["items"]
    assert payload["counts"] == WORKER_QUEUE["counts"]
    assert payload["scan"] == WORKER_SCAN["scan"]
    status, payload = server.get_json("/api/scan", cookie)
    assert status == 200
    assert payload["scan"] == WORKER_SCAN["scan"]
    # The seam saw the configured base and the shared secret.
    method, url, token, _ = server.worker.calls[0]
    assert method == "GET"
    assert url == "http://my-work-pal.railway.internal:8765/internal/queue"
    assert token == "shared-secret"


def test_approve_forwards_readback_and_returns_the_verdict(server):
    cookie = server.login("google")
    status, payload = server.post_json(
        "/api/queue/act-1/approve", cookie, {"readback_confirmed": True}
    )
    assert status == 200
    assert payload["state"] == "executed"
    assert payload["wired"] is True
    method, url, _, body = server.worker.calls[-1]
    assert method == "POST"
    assert url.endswith("/internal/queue/act-1/approve")
    assert body == {"readback_confirmed": True}


def test_approve_gate_reasons_pass_through(server):
    server.worker.approve_result = (
        409,
        {"error": "pin_required", "id": "act-1", "state": "requested"},
    )
    cookie = server.login("google")
    status, payload = server.post_json(
        "/api/queue/act-1/approve", cookie, {"readback_confirmed": True}
    )
    assert status == 409
    assert payload["error"] == "pin_required"
    assert payload["state"] == "requested"


def test_reject_passes_through(server):
    cookie = server.login("google")
    status, payload = server.post_json("/api/queue/act-1/reject", cookie)
    assert status == 200
    assert payload["state"] == "cancelled"
    method, url, _, _ = server.worker.calls[-1]
    assert url.endswith("/internal/queue/act-1/reject")


# ---------------------------------------------------------------------------
# Silence is a 502, never data


def test_unreachable_worker_is_502_without_invented_items(server):
    server.worker.unreachable = True
    cookie = server.login("google")
    status, payload = server.get_json("/api/queue", cookie)
    assert status == 502
    assert payload["wired"] is True
    assert payload["reachable"] is False
    assert "items" not in payload
    status, payload = server.post_json(
        "/api/queue/act-1/approve", cookie, {"readback_confirmed": True}
    )
    assert status == 502
    assert payload["reachable"] is False


def test_worker_error_status_is_502_not_data(server):
    server.worker.queue_result = (500, {"error": "internal"})
    cookie = server.login("google")
    status, payload = server.get_json("/api/queue", cookie)
    assert status == 502
    assert payload["error"] == "workspace_api_error"
    assert "items" not in payload


def test_scan_passes_connection_health_through(server):
    # WP53: the worker's connection statuses reach the app unchanged.
    connections = {"checked_at": "2026-12-03T08:00:00+00:00",
                   "problems": {"email": "reconnect"}}
    server.worker.scan_result = (200, {**WORKER_SCAN, "connections": connections})
    cookie = server.login("google")
    status, payload = server.get_json("/api/scan", cookie)
    assert status == 200
    assert payload["connections"] == connections


def test_scan_passes_the_owner_brief_through(server):
    # WP57b: the brief card's words reach the mapped owner unchanged.
    view = {"is_today": True, "label": "From your 7:31 AM call",
            "sentences": ["At 2 PM, Q1 quote review with Dana Ruiz."],
            "next_brief": "7:30 AM", "timezone": "America/New_York"}
    server.worker.scan_result = (200, {**WORKER_SCAN, "owner_brief": view})
    cookie = server.login("google")
    status, payload = server.get_json("/api/scan", cookie)
    assert status == 200
    assert payload["owner_brief"] == view
    stranger = server.login("microsoft")
    status, payload = server.get_json("/api/scan", stranger)
    assert payload["wired"] is False  # the business-ID mapping refused it
    assert payload.get("owner_brief") is None  # never another business's brief


def test_api_answers_are_never_cached(server):
    # WP57b: the brief carries the owner's own names and amounts.
    cookie = server.login("google")
    status, headers, _ = server.request("GET", "/api/scan", cookie=cookie)
    assert status == 200
    assert dict(headers).get("Cache-Control") == "no-store"
