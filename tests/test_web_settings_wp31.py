"""WP31: settings drive the worker — the web side of the bridge.

Runs against the real HTTP server (serve_web) with WP28's faked
provider seams and a faked worker-API seam. Proven here: the
settings routes refuse anonymous callers; a mapped owner's GET
reads the worker's resolved settings through; a mapped PUT
forwards the cleaned fields to the worker and mirrors what it
accepted into the business record; the worker's 400 passes through
with nothing mirrored; an unreachable worker is a 502 with nothing
mirrored; an unmapped owner stores in the record only and reads
``wired: false``; and a locally invalid update is a 400 that never
reaches the worker or the record.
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

WORKER_SETTINGS = {
    "settings": {
        "morning_time": "08:00",
        "quiet_start": "21:00",
        "quiet_end": "07:00",
        "urgent_limit": 3,
        "followup_gap_hours": 2,
        "followup_cap": 2,
        "assistant_name": "Pal",
        "voice": "jacqueline",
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
        self.settings_get_result: tuple[int, dict] = (200, dict(WORKER_SETTINGS))
        self.settings_post_result: tuple[int, dict] = (
            200,
            {"settings": dict(WORKER_SETTINGS["settings"]), "changed": []},
        )
        self.unreachable = False

    def __call__(self, method, url, token, body, timeout):
        self.calls.append((method, url, token, body))
        if self.unreachable:
            raise WorkerApiUnreachable("no answer")
        if url.endswith("/internal/settings"):
            if method == "GET":
                return self.settings_get_result
            return self.settings_post_result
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

    def put_json(self, path: str, cookie: str, payload=None) -> tuple[int, dict]:
        raw = json.dumps(payload).encode() if payload is not None else b""
        status, _, body = self.request("PUT", path, cookie=cookie, body=raw)
        return status, json.loads(body)

    def business(self, cookie: str) -> dict:
        """The signed-in owner's stored business record."""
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


UPDATE = {
    "assistant_name": "Wanda",
    "voice": "alistair",
    "morning_time": "6:30",
    "quiet_start": "22:00",
    "quiet_end": "07:00",
    "urgent_limit": 5,
}


# ---------------------------------------------------------------------------
# Sign-in is required


def test_settings_routes_require_signin(server):
    for method in ("GET", "PUT"):
        status, _, _ = server.request(method, "/api/settings", body=b"{}")
        assert status == 401, method


# ---------------------------------------------------------------------------
# Mapped: the worker's truth


def test_mapped_get_reads_the_worker_through(server):
    cookie = server.login("google")
    status, payload = server.get_json("/api/settings", cookie)
    assert status == 200
    assert payload["wired"] is True
    assert payload["reachable"] is True
    assert payload["settings"] == WORKER_SETTINGS["settings"]
    method, url, token, _ = server.worker.calls[0]
    assert (method, token) == ("GET", "shared-secret")
    assert url == "http://my-work-pal.railway.internal:8765/internal/settings"


def test_mapped_put_forwards_cleaned_fields_and_mirrors(server):
    server.worker.settings_post_result = (
        200,
        {
            "settings": {
                **WORKER_SETTINGS["settings"],
                "morning_time": "06:30",
                "assistant_name": "Wanda",
            },
            "changed": ["assistant_name", "morning_time"],
            # WP85: the worker names the id it stored; the web mirrors that.
            "voice_stored": "c8f7835e-28a3-4f0c-80d7-c1302ac62aae",
        },
    )
    cookie = server.login("google")
    status, payload = server.put_json("/api/settings", cookie, UPDATE)
    assert status == 200
    assert payload["wired"] is True
    assert payload["settings"]["morning_time"] == "06:30"
    # The worker received the cleaned fields (the time normalized).
    method, url, _, body = server.worker.calls[-1]
    assert method == "POST"
    assert url.endswith("/internal/settings")
    assert body["morning_time"] == "06:30"
    assert body["urgent_limit"] == 5
    assert body["assistant_name"] == "Wanda"
    # And the accepted values are mirrored into the business record.
    business = server.business(cookie)
    assert business["morning_time"] == "06:30"
    assert business["quiet_start"] == "22:00"
    assert business["quiet_end"] == "07:00"
    assert business["urgent_limit"] == 5
    assert business["assistant_name"] == "Wanda"
    assert business["wizard"]["voice"] == "c8f7835e-28a3-4f0c-80d7-c1302ac62aae"


def test_worker_400_passes_through_and_nothing_mirrors(server):
    server.worker.settings_post_result = (
        400,
        {
            "error": "invalid_settings",
            "fields": {"morning_time": "call_rules.morning_time is not a usable time"},
        },
    )
    cookie = server.login("google")
    before = dict(server.business(cookie))
    status, payload = server.put_json("/api/settings", cookie, UPDATE)
    assert status == 400
    assert payload["error"] == "invalid_settings"
    assert "morning_time" in payload["fields"]
    assert server.business(cookie) == before


def test_unreachable_worker_put_is_502_and_nothing_mirrors(server):
    server.worker.unreachable = True
    cookie = server.login("google")
    before = dict(server.business(cookie))
    status, payload = server.put_json("/api/settings", cookie, UPDATE)
    assert status == 502
    assert payload["wired"] is True
    assert payload["reachable"] is False
    assert server.business(cookie) == before
    # The GET is honest too: a 502, never stale record values dressed
    # up as the worker's.
    status, payload = server.get_json("/api/settings", cookie)
    assert status == 502
    assert payload["reachable"] is False


# ---------------------------------------------------------------------------
# Unmapped: the record is the only store


def test_unmapped_stores_locally_with_wired_false(tmp_path):
    running = RunningServer(tmp_path, worker_api_base="", worker_api_token="")
    try:
        cookie = running.login("google")
        status, payload = running.get_json("/api/settings", cookie)
        assert status == 200
        assert payload["wired"] is False
        assert payload["settings"]["morning_time"] is None
        assert payload["settings"]["assistant_name"] == "Pal"
        status, payload = running.put_json("/api/settings", cookie, UPDATE)
        assert status == 200
        assert payload["wired"] is False
        assert payload["settings"]["morning_time"] == "06:30"
        assert payload["settings"]["urgent_limit"] == 5
        assert payload["settings"]["voice"] == "alistair"
        assert running.worker.calls == []  # no worker was ever called
        business = running.business(cookie)
        assert business["morning_time"] == "06:30"
        assert business["assistant_name"] == "Wanda"
    finally:
        running.stop()


# ---------------------------------------------------------------------------
# Local validation: a 400 before the worker or the record


@pytest.mark.parametrize(
    "bad",
    [
        {"morning_time": "25:99"},
        {"morning_time": "8am"},
        {"quiet_start": 21},
        {"urgent_limit": -1},
        {"urgent_limit": True},
        {"followup_gap_hours": -0.5},
        {"followup_cap": "many"},
        {"assistant_name": ""},
        {"assistant_name": "x" * 81},
        {"voice": ""},
    ],
)
def test_locally_invalid_update_is_400_and_reaches_nothing(server, bad):
    cookie = server.login("google")
    before = dict(server.business(cookie))
    status, payload = server.put_json("/api/settings", cookie, bad)
    assert status == 400, bad
    assert "error" in payload
    assert server.worker.calls == []
    assert server.business(cookie) == before


def test_unknown_and_none_fields_are_ignored(server):
    cookie = server.login("google")
    status, payload = server.put_json(
        "/api/settings",
        cookie,
        {"morning_time": None, "something_new": "x", "quiet_end": "06:45"},
    )
    assert status == 200
    _, _, _, body = server.worker.calls[-1]
    assert body == {"quiet_end": "06:45"}



def test_a_voice_the_worker_did_not_store_is_not_mirrored(server):
    """WP85: an older worker (no voice_stored) or a same-choice resend
    leaves the record's voice alone."""
    server.worker.settings_post_result = (200, {"settings": WORKER_SETTINGS["settings"],
                                                "changed": ["morning_time"]})
    cookie = server.login("google")
    assert server.put_json("/api/settings", cookie, UPDATE)[0] == 200
    assert "voice" not in (server.business(cookie).get("wizard") or {})
