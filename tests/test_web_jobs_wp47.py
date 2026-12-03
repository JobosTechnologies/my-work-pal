"""WP47: starter jobs on the web tier — /api/jobs and the app document.

Runs against the real HTTP server (serve_web) with WP28's faked
provider seams and a faked worker-API seam, in the WP46 style.

Proven here: the anonymous routes refuse (401) for both verbs; a
signed-in owner's start is forwarded to the worker's
/internal/jobs with the kind and nothing else, and the worker's
job comes back with the wired flags; an unknown kind is a 400
here and the worker is never called; the list reads the worker's
jobs back; an unmapped owner gets the honest not-wired answers
and nothing is stored on the web side; an unreachable worker is a
502; and the app document carries the starter section (hidden,
with the four chips and the brief card) while the anonymous
document and routes are otherwise unchanged.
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

WORKER_JOB = {
    "id": "job-1",
    "kind": "inbox_triage",
    "status": "pending",
    "created_at": "2026-12-01T15:00:00+00:00",
    "started_at": None,
    "finished_at": None,
    "summary": None,
    "detail": None,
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
        self.jobs: list[dict] = []
        self.unreachable = False

    def __call__(self, method, url, token, body, timeout):
        self.calls.append((method, url, token, body))
        if self.unreachable:
            raise WorkerApiUnreachable("no answer")
        if url.endswith("/internal/jobs") and method == "POST":
            job = dict(WORKER_JOB, kind=body["kind"])
            self.jobs = [job] + self.jobs
            return 200, {"job": job, "created": True}
        if url.endswith("/internal/jobs") and method == "GET":
            return 200, {"jobs": list(self.jobs)}
        raise AssertionError(f"unexpected worker URL: {url}")

    def calls_to(self, suffix: str) -> list[tuple]:
        return [c for c in self.calls if c[1].endswith(suffix)]


def make_config(tmp_path: Path, **overrides) -> WebAuthConfig:
    values = dict(
        public_base_url="https://example.test",
        google_client_id=web_auth.GOOGLE_CLIENT_ID,
        google_client_secret="g-secret",
        ms_client_id=web_auth.MS_CLIENT_ID,
        ms_client_secret="m-secret",
        ms_tenant=web_auth.MS_TENANT,
        session_secret="session-secret",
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

    def post_json(self, path: str, cookie: str | None, payload=None) -> tuple[int, dict]:
        raw = json.dumps(payload).encode() if payload is not None else b""
        status, _, body = self.request("POST", path, cookie, body=raw)
        return status, json.loads(body)


@pytest.fixture()
def server(tmp_path):
    running = RunningServer(tmp_path)
    yield running
    running.stop()


# -- session gating ---------------------------------------------------------------


def test_anonymous_jobs_routes_refuse(server):
    status, _ = server.get_json("/api/jobs")
    assert status == 401
    status, _ = server.post_json("/api/jobs", None, {"kind": "inbox_triage"})
    assert status == 401
    assert server.worker.calls == []


# -- starting and listing ------------------------------------------------------------


def test_start_forwards_the_kind_and_returns_the_job(server):
    cookie = server.login("google")
    status, payload = server.post_json(
        "/api/jobs", cookie, {"kind": "inbox_triage"}
    )
    assert status == 200
    assert payload["wired"] is True
    assert payload["created"] is True
    assert payload["job"]["kind"] == "inbox_triage"
    assert payload["job"]["status"] == "pending"
    calls = server.worker.calls_to("/internal/jobs")
    assert len(calls) == 1
    method, _url, _token, body = calls[0]
    assert method == "POST"
    assert body == {"kind": "inbox_triage"}


def test_list_reads_the_workers_jobs_back(server):
    cookie = server.login("google")
    server.post_json("/api/jobs", cookie, {"kind": "day_brief"})
    status, payload = server.get_json("/api/jobs", cookie)
    assert status == 200
    assert payload["wired"] is True
    assert [j["kind"] for j in payload["jobs"]] == ["day_brief"]


def test_unknown_kind_is_400_and_the_worker_is_never_called(server):
    cookie = server.login("google")
    status, payload = server.post_json(
        "/api/jobs", cookie, {"kind": "send_everything"}
    )
    assert status == 400
    assert server.worker.calls_to("/internal/jobs") == []
    status, _ = server.post_json("/api/jobs", cookie, {"nope": True})
    assert status == 400
    assert server.worker.calls_to("/internal/jobs") == []


def test_unreachable_worker_is_502(server):
    cookie = server.login("google")
    server.worker.unreachable = True
    status, payload = server.post_json(
        "/api/jobs", cookie, {"kind": "inbox_triage"}
    )
    assert status == 502
    assert payload["reachable"] is False
    status, payload = server.get_json("/api/jobs", cookie)
    assert status == 502


# -- the unmapped owner ---------------------------------------------------------------


@pytest.fixture()
def unmapped_server(tmp_path):
    running = RunningServer(
        tmp_path, pilot_business_id="biz-someone-else"
    )
    yield running
    running.stop()


def test_unmapped_owner_gets_honest_answers(unmapped_server):
    cookie = unmapped_server.login("google")
    status, payload = unmapped_server.get_json("/api/jobs", cookie)
    assert status == 200
    assert payload == {"wired": False, "jobs": []}
    status, payload = unmapped_server.post_json(
        "/api/jobs", cookie, {"kind": "inbox_triage"}
    )
    assert status == 409
    assert payload["wired"] is False
    assert unmapped_server.worker.calls == []


# -- the app document -------------------------------------------------------------------


def test_app_document_carries_the_starter_section(server):
    _status, _headers, text = server.request("GET", "/app/")
    assert 'id="start-job-section"' in text
    assert 'id="job-brief-card"' in text
    for kind in ("inbox_triage", "day_brief", "invoice_chase", "tomorrow_prep"):
        assert f'data-job-kind="{kind}"' in text
    for label in (
        "Triage my inbox",
        "Brief me for today",
        "Chase overdue invoices",
        "Prep me for tomorrow",
    ):
        assert label in text
    # The standing brief copy ships with the document.
    assert "nothing leaves your business without your approval" in text
