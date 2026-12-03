"""WP44: the web half of the onboarding bridge.

Proven here, against the real HTTP server with the worker seam
faked: completing the wizard hands the record to the worker's
provisioning endpoint and the record's provisioning flag tells the
truth about it; a failed provisioning stays "pending" and the next
sign-in retries it; the worker mapping resolves by business id
before name; an approval from the app forwards the owner's PIN to
the worker; the wizard's plan choice is interest only; and the
one-delivery token relay is shut (503) until MWP_IMPORT_KEY exists,
then key-gated, then a pure forward.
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
PIN = "481516"
IMPORT_KEY = "imp" + "ort-key-1"

TOKEN_RECORD = {
    "refresh_token": "1//fake-refresh",
    "scope": "openid https://www.googleapis.com/auth/gmail.readonly",
}


def fake_post_form(url: str, form: dict) -> dict:
    return {"access_token": "tok" + "-abc", "token_type": "Bearer"}


def fake_get_json(url: str, access_token: str) -> dict:
    if "openidconnect.googleapis.com" in url:
        return dict(GOOGLE_PROFILE)
    raise AssertionError(f"unexpected profile URL: {url}")


class WorkerFake:
    """The worker-API seam: canned answers, recorded calls."""

    def __init__(self):
        self.calls: list[tuple] = []
        self.queue_result: tuple[int, dict] = (200, {"items": [], "counts": {}})
        self.scan_result: tuple[int, dict] = (200, {"scan": None})
        self.approve_result: tuple[int, dict] = (
            200,
            {"id": "act-1", "state": "executed", "execution": {"ok": True}},
        )
        self.provision_result: tuple[int, dict] = (
            200,
            {"ok": True, "workspace": "created", "registry": "created"},
        )
        self.google_token_result: tuple[int, dict] = (
            200,
            {
                "written": True,
                "business_id": None,
                "scopes": ["openid", "https://www.googleapis.com/auth/gmail.readonly"],
            },
        )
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
        if url.endswith("/internal/provision"):
            return self.provision_result
        if url.endswith("/internal/google-token"):
            return self.google_token_result
        raise AssertionError(f"unexpected worker URL: {url}")

    def calls_to(self, suffix: str) -> list[tuple]:
        return [c for c in self.calls if c[1].endswith(suffix)]


def make_config(tmp_path: Path, **overrides) -> WebAuthConfig:
    values = dict(
        public_base_url="https://example.test",
        google_client_id=web_auth.GOOGLE_CLIENT_ID,
        google_client_secret="g" + "secret",
        ms_client_id=web_auth.MS_CLIENT_ID,
        ms_client_secret="m" + "secret",
        ms_tenant=web_auth.MS_TENANT,
        session_secret="s" + "secret",
        accounts_db=tmp_path / "accounts.db",
        workspaces_dir=tmp_path / "workspaces",
        company_template=ROOT / "examples" / "company.yaml",
        worker_api_base="http://my-work-pal.railway.internal:8765",
        worker_api_token="w" + "token",
        pilot_business_name="",
        pilot_business_id="",
        import_key="",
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
                body: bytes | None = None, headers: dict | None = None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        hdrs = dict(headers or {})
        if cookie:
            hdrs["Cookie"] = cookie
        if body is not None:
            hdrs["Content-Type"] = "application/json"
        conn.request(method, path, body=body, headers=hdrs)
        resp = conn.getresponse()
        text = resp.read().decode("utf-8")
        result = (resp.status, dict(resp.getheaders()), text)
        conn.close()
        return result

    def login(self, provider: str = "google") -> str:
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

    def put_wizard(self, cookie: str, payload) -> tuple[int, dict]:
        raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        status, _, body = self.request("PUT", "/api/wizard", cookie=cookie, body=raw)
        return status, json.loads(body) if body else {}

    def get_wizard(self, cookie: str) -> tuple[int, dict]:
        status, _, body = self.request("GET", "/api/wizard", cookie=cookie)
        return status, json.loads(body)

    def post_json(self, path: str, cookie: str | None, payload=None,
                  headers: dict | None = None) -> tuple[int, dict]:
        raw = json.dumps(payload).encode() if payload is not None else b""
        status, _, body = self.request(
            "POST", path, cookie=cookie, body=raw, headers=headers
        )
        return status, json.loads(body) if body else {}

    def business(self) -> dict:
        owner = self.service.store.get_owner("google", "google-sub-1")
        return self.service.store.get_business(owner["id"])


@pytest.fixture()
def server(tmp_path):
    running = RunningServer(tmp_path)
    yield running
    running.stop()


def complete_wizard(server: RunningServer, cookie: str) -> dict:
    server.put_wizard(cookie, {"business_does": "Sourdough and wedding cakes."})
    server.put_wizard(cookie, {"plan_interest": "workpal", "voice": "Female · American"})
    status, state = server.put_wizard(
        cookie,
        {"owner_mobile": "+1 555 123 4567", "call_permission": True, "pin": PIN},
    )
    assert status == 200
    assert state["wizard_complete"] is True
    return state


# ---------------------------------------------------------------------------
# Provisioning on completion (item 4)


def test_completion_provisions_the_business_on_the_worker(server):
    cookie = server.login()
    state = complete_wizard(server, cookie)
    assert state["provisioning"] == "done"

    calls = server.worker.calls_to("/internal/provision")
    assert len(calls) == 1
    _, _, _, body = calls[0]
    business = server.business()
    assert body["business_id"] == business["business_id"]
    assert body["business_name"] == business["business_name"]
    assert body["business_does"] == "Sourdough and wedding cakes."
    assert body["owner_mobile"] == "+1 555 123 4567"
    assert body["call_permission"] is True
    assert body["plan_interest"] == "workpal"
    # The wizard's PIN reaches the worker as its hash, never in clear.
    assert body["pin_hash"].startswith("pbkdf2_sha256$")
    assert PIN not in json.dumps(body)
    # And the flag is persisted on the record, not just reported.
    assert business["provisioning"]["status"] == "done"


def test_failed_provisioning_stays_pending_and_retries_on_signin(server):
    server.worker.provision_result = (500, {"error": "worker_busy"})
    cookie = server.login()
    state = complete_wizard(server, cookie)
    # Completion itself succeeded, but the state refuses to claim
    # the worker side landed.
    assert state["provisioning"] == "pending"
    assert server.business()["provisioning"]["status"] == "pending"
    assert len(server.worker.calls_to("/internal/provision")) == 1

    # The worker recovers; the next sign-in retries and lands it.
    server.worker.provision_result = (200, {"ok": True})
    server.login()
    assert server.business()["provisioning"]["status"] == "done"
    assert len(server.worker.calls_to("/internal/provision")) == 2


def test_unreachable_worker_never_blocks_signin_or_the_wizard(server):
    server.worker.unreachable = True
    cookie = server.login()
    state = complete_wizard(server, cookie)
    assert state["provisioning"] == "pending"


# ---------------------------------------------------------------------------
# Mapping by identity (item 5)


def test_worker_mapping_resolves_by_business_id_first(tmp_path):
    running = RunningServer(tmp_path)
    try:
        cookie = running.login()
        business = running.business()
        # Rewire the deployment mapping: the id matches, the name
        # deliberately does not.
        running.config = make_config(
            tmp_path,
            pilot_business_id=business["business_id"],
            pilot_business_name="Not The Business Name",  # ignored since WP50
        )
        running.service = AuthService(
            running.config,
            http_post=fake_post_form,
            http_get=fake_get_json,
            worker_http=running.worker,
        )
        status, payload = running.service.queue_for(
            running.service.store.get_owner("google", "google-sub-1")["id"]
        )
        assert payload["wired"] is True
    finally:
        running.stop()


def test_worker_mapping_id_set_but_different_business_is_not_wired(tmp_path):
    running = RunningServer(tmp_path, pilot_business_id="biz-someone-else")
    try:
        cookie = running.login()
        owner = running.service.store.get_owner("google", "google-sub-1")
        _, payload = running.service.queue_for(owner["id"])
        assert payload["wired"] is False
    finally:
        running.stop()


# ---------------------------------------------------------------------------
# The app PIN resubmit contract (item 6)


def test_approve_forwards_the_pin_to_the_worker(tmp_path):
    running = RunningServer(tmp_path)
    try:
        cookie = running.login()
        business = running.business()
        # Pin the pilot mapping to this business by its id (WP50).
        running.config = make_config(
            tmp_path, pilot_business_id=business["business_id"]
        )
        running.service = AuthService(
            running.config,
            http_post=fake_post_form,
            http_get=fake_get_json,
            worker_http=running.worker,
        )
        owner = running.service.store.get_owner("google", "google-sub-1")
        status, _ = running.service.approve_for(
            owner["id"], "act-1", {"readback_confirmed": True, "pin": PIN}
        )
        assert status == 200
        calls = running.worker.calls_to("/approve")
        assert calls[0][3]["pin"] == PIN
        # Without a PIN in the app payload, none is invented.
        running.service.approve_for(owner["id"], "act-1", {"readback_confirmed": True})
        assert "pin" not in running.worker.calls_to("/approve")[1][3]
    finally:
        running.stop()


# ---------------------------------------------------------------------------
# Plan honesty (item 7)


def test_wizard_plan_choice_is_interest_only(server):
    cookie = server.login()
    complete_wizard(server, cookie)
    business = server.business()
    assert business["plan"] == "free"
    assert business["wizard"]["plan_interest"] == "workpal"


# ---------------------------------------------------------------------------
# The pages themselves (items 6, 8, 10)


def test_landing_has_no_dead_apple_path(server):
    status, _, body = server.request("GET", "/")
    assert status == 200
    assert "Start with Apple" not in body
    assert "Continue with Apple" not in body
    assert "coming soon" in body
    # Step 3 no longer claims a connection happens in the wizard.
    assert "Connected Apps after setup" in body
    # Step 4 carries the honest not-yet state for a signed-in owner.
    assert 'id="wz-scan-honest"' in body
    assert "Your first scan runs after your email is connected" in body


def test_app_carries_the_pin_prompt(server):
    status, _, body = server.request("GET", "/app/")
    assert status == 200
    assert "Approve with PIN" in body
    assert "pin_incorrect" in body


# ---------------------------------------------------------------------------
# The token relay (item 11)


def test_relay_is_503_until_the_key_is_configured(server):
    status, payload = server.post_json(
        "/api/admin/import-google-token", None, TOKEN_RECORD,
        headers={"X-Import-Key": "anything"},
    )
    assert status == 503
    assert payload["error"] == "import_not_configured"
    assert server.worker.calls_to("/internal/google-token") == []


def test_relay_demands_the_key_and_forwards_with_it(tmp_path):
    running = RunningServer(tmp_path, import_key=IMPORT_KEY)
    try:
        # No key: refused before anything is forwarded.
        status, payload = running.post_json(
            "/api/admin/import-google-token", None, TOKEN_RECORD
        )
        assert status == 401
        # Wrong key: same.
        status, payload = running.post_json(
            "/api/admin/import-google-token", None, TOKEN_RECORD,
            headers={"X-Import-Key": "imp" + "ort-key-2"},
        )
        assert status == 401
        assert running.worker.calls_to("/internal/google-token") == []
        # The key: the record is forwarded and the worker's
        # scope-names answer comes back untouched.
        status, payload = running.post_json(
            "/api/admin/import-google-token", None, TOKEN_RECORD,
            headers={"X-Import-Key": IMPORT_KEY},
        )
        assert status == 200
        assert payload["written"] is True
        assert payload["scopes"] == [
            "openid",
            "https://www.googleapis.com/auth/gmail.readonly",
        ]
        calls = running.worker.calls_to("/internal/google-token")
        assert len(calls) == 1
        assert calls[0][3]["refresh_token"] == TOKEN_RECORD["refresh_token"]
    finally:
        running.stop()
