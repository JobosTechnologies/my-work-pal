"""WP45: the call PIN write road — the web side of the bridge.

Runs against the real HTTP server (serve_web) with WP28's faked
provider seams and a faked worker-API seam. Proven here: the route
refuses anonymous callers; a mapped owner's PUT validates the PIN,
hashes it with the wizard's scheme, and forwards ONLY the hash to
the worker's POST /internal/pin (the hash verifies against the PIN
with web_auth.verify_pin_hash; the raw PIN appears nowhere in what
the worker receives); the accepted hash is mirrored onto the
business record; mismatched, short, long and non-digit PINs are
400s that never reach the worker or the record; an unreachable
worker is a 502 with nothing mirrored; an unmapped owner stores
the hash on the record only and reads ``wired: false``; and the
app document carries the Call PIN card and its wiring.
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
from _pin_assertions import pin_appears  # noqa: E402

GOOGLE_PROFILE = {"sub": "google-sub-1", "email": "ada@example.com", "name": "Ada Lovelace"}
MS_PROFILE = {"id": "ms-id-1", "mail": "grace@example.com", "displayName": "Grace Hopper"}

PIN = "135790"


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
        self.pin_result: tuple[int, dict] = (200, {"pin_configured": True})
        self.unreachable = False

    def __call__(self, method, url, token, body, timeout):
        self.calls.append((method, url, token, body))
        if self.unreachable:
            raise WorkerApiUnreachable("no answer")
        if url.endswith("/internal/pin"):
            return self.pin_result
        raise AssertionError(f"unexpected worker URL: {url}")

    def pin_calls(self) -> list[tuple]:
        return [c for c in self.calls if c[1].endswith("/internal/pin")]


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

    def put_json(self, path: str, cookie: str, payload=None) -> tuple[int, dict]:
        raw = json.dumps(payload).encode() if payload is not None else b""
        status, _, body = self.request("PUT", path, cookie, body=raw)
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


# ---------------------------------------------------------------------------
# Sign-in is required


def test_pin_route_requires_signin(server):
    status, _, _ = server.request("PUT", "/api/settings/pin", body=b"{}")
    assert status == 401


# ---------------------------------------------------------------------------
# Mapped: hash-only forwarding


def test_mapped_put_forwards_only_the_hash(server):
    cookie = server.login("google")
    status, payload = server.put_json(
        "/api/settings/pin", cookie, {"pin": PIN, "confirm": PIN}
    )
    assert status == 200
    assert payload["pin_configured"] is True
    assert payload["wired"] is True
    # The worker received exactly one call, carrying a hash and
    # nothing else: the hash verifies against the PIN, and the raw
    # PIN is no part of what crossed.
    calls = server.worker.pin_calls()
    assert len(calls) == 1
    method, url, token, body = calls[0]
    assert (method, token) == ("POST", "shared-secret")
    assert set(body) == {"pin_hash"}
    assert body["pin_hash"] != PIN
    assert body["pin_hash"].startswith("pbkdf2_sha256$")
    assert web_auth.verify_pin_hash(body["pin_hash"], PIN)
    # The accepted hash is mirrored onto the record, so a later
    # provisioning writes this PIN, not an older one.
    assert server.business(cookie)["pin_hash"] == body["pin_hash"]
    # The answer never carries the PIN or the hash.
    assert PIN not in json.dumps(payload)
    assert body["pin_hash"] not in json.dumps(payload)


@pytest.mark.parametrize(
    "payload, message",
    [
        ({"pin": PIN, "confirm": "999999"}, "do not match"),
        ({"pin": "12345", "confirm": "12345"}, "6 to 12 digits"),
        ({"pin": "1234567890123", "confirm": "1234567890123"}, "6 to 12 digits"),
        ({"pin": "12a456", "confirm": "12a456"}, "only be digits"),
        ({"pin": "", "confirm": ""}, "Enter a new PIN"),
        ({"confirm": PIN}, "Enter a new PIN"),
        ({"pin": PIN}, "do not match"),
    ],
)
def test_mapped_put_refuses_an_unusable_pin(server, payload, message):
    cookie = server.login("google")
    status, body = server.put_json("/api/settings/pin", cookie, payload)
    assert status == 400
    assert message in body["error"]
    # Nothing reached the worker and nothing was stored.
    assert server.worker.calls == []
    assert not server.business(cookie).get("pin_hash")


def test_mapped_put_with_an_unreachable_worker_mirrors_nothing(server):
    cookie = server.login("google")
    server.worker.unreachable = True
    status, payload = server.put_json(
        "/api/settings/pin", cookie, {"pin": PIN, "confirm": PIN}
    )
    assert status == 502
    assert payload["reachable"] is False
    assert not server.business(cookie).get("pin_hash")


# ---------------------------------------------------------------------------
# Unmapped: the record is the only store


def test_unmapped_stores_the_hash_on_the_record_only(tmp_path):
    running = RunningServer(tmp_path, worker_api_base="", worker_api_token="")
    try:
        cookie = running.login("google")
        status, payload = running.put_json(
            "/api/settings/pin", cookie, {"pin": PIN, "confirm": PIN}
        )
        assert status == 200
        assert payload == {"wired": False, "pin_configured": True}
        stored = running.business(cookie)["pin_hash"]
        assert stored.startswith("pbkdf2_sha256$")
        assert web_auth.verify_pin_hash(stored, PIN)
        # And the settings read now reports the PIN as configured.
        owner_id = web_auth.read_session_value(
            cookie.split("=", 1)[1], running.config.session_secret
        )
        status, settings = running.service.settings_for(owner_id)
        assert status == 200
        assert settings["settings"]["pin_configured"] is True
    finally:
        running.stop()


# ---------------------------------------------------------------------------
# WP51: changing a set PIN needs the current one


NEWER = "246810"


def test_mapped_change_forwards_the_current_pin_for_the_worker_to_judge(server):
    cookie = server.login("google")
    status, _ = server.put_json(
        "/api/settings/pin", cookie,
        {"pin": NEWER, "confirm": NEWER, "current_pin": PIN},
    )
    assert status == 200
    body = server.worker.pin_calls()[0][3]
    # The worker's PinGate judges the current PIN (so failures count
    # against its account lock); the new PIN still rides as a hash.
    assert set(body) == {"pin_hash", "current_pin"}
    assert body["current_pin"] == PIN
    assert web_auth.verify_pin_hash(body["pin_hash"], NEWER)
    # Neither PIN is kept on the record.
    record = json.dumps(server.business(cookie))
    assert not pin_appears(PIN, record) and not pin_appears(NEWER, record)


@pytest.mark.parametrize(
    "code, words",
    [
        ("current_pin_required", "Enter your current PIN"),
        ("current_pin_incorrect", "not your current PIN"),
        ("pin_locked", "Too many wrong PINs"),
    ],
)
def test_mapped_change_refusal_passes_through_in_owner_words(server, code, words):
    cookie = server.login("google")
    server.worker.pin_result = (409, {"error": code})
    status, payload = server.put_json(
        "/api/settings/pin", cookie,
        {"pin": NEWER, "confirm": NEWER, "current_pin": "000000"},
    )
    assert status == 409
    assert payload["code"] == code
    assert words in payload["error"]
    # Refused: the record keeps no new hash.
    assert not server.business(cookie).get("pin_hash")


@pytest.fixture()
def unmapped(tmp_path):
    running = RunningServer(tmp_path, worker_api_base="", worker_api_token="")
    yield running
    running.stop()


def _put(running, cookie, **extra):
    return running.put_json(
        "/api/settings/pin", cookie, {"pin": NEWER, "confirm": NEWER, **extra}
    )


def test_unmapped_change_needs_the_current_pin(unmapped):
    cookie = unmapped.login("google")
    assert unmapped.put_json(
        "/api/settings/pin", cookie, {"pin": PIN, "confirm": PIN}
    )[0] == 200  # first-time set: nothing to prove
    first = unmapped.business(cookie)["pin_hash"]

    status, payload = _put(unmapped, cookie)
    assert (status, payload["code"]) == (409, "current_pin_required")
    status, payload = _put(unmapped, cookie, current_pin="000000")
    assert (status, payload["code"]) == (409, "current_pin_incorrect")
    assert unmapped.business(cookie)["pin_hash"] == first

    status, payload = _put(unmapped, cookie, current_pin=PIN)
    assert status == 200
    stored = unmapped.business(cookie)["pin_hash"]
    assert web_auth.verify_pin_hash(stored, NEWER)
    # A success clears the failure history.
    assert "pin_change_failures" not in unmapped.business(cookie)


def test_unmapped_change_guessing_locks(unmapped):
    cookie = unmapped.login("google")
    unmapped.put_json("/api/settings/pin", cookie, {"pin": PIN, "confirm": PIN})
    for _ in range(4):
        assert _put(unmapped, cookie, current_pin="000000")[1]["code"] == "current_pin_incorrect"
    status, payload = _put(unmapped, cookie, current_pin="000000")
    assert (status, payload["code"]) == (409, "pin_locked")
    # Locked: the right PIN does not change it either.
    status, payload = _put(unmapped, cookie, current_pin=PIN)
    assert payload["code"] == "pin_locked"
    record = unmapped.business(cookie)
    assert web_auth.verify_pin_hash(record["pin_hash"], PIN)
    # Timestamps only: no digits on the record.
    assert "000000" not in json.dumps(record)


def test_unmapped_parallel_guesses_each_count(unmapped):
    # Code review (WP51): without one lock around load-judge-save, a
    # burst of parallel guesses counted as a single failure.
    import concurrent.futures

    cookie = unmapped.login("google")
    unmapped.put_json("/api/settings/pin", cookie, {"pin": PIN, "confirm": PIN})
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        codes = list(pool.map(
            lambda _: _put(unmapped, cookie, current_pin="000000")[1]["code"],
            range(8),
        ))
    assert codes.count("pin_locked") >= 3  # guesses 5..8 all hit the lock
    assert _put(unmapped, cookie, current_pin=PIN)[1]["code"] == "pin_locked"


def test_record_lock_expires_and_starts_clean():
    business = {"pin_hash": web_auth.hash_pin(PIN)}
    for i in range(5):
        refusal = web_auth._record_pin_change_refusal(business, "000000", now=1000.0 + i)
    assert refusal["code"] == "pin_locked"
    locked_until = business["pin_change_locked_until"]
    assert web_auth._record_pin_change_refusal(
        business, PIN, now=locked_until - 1
    )["code"] == "pin_locked"
    # After the cooldown the history is gone: one miss is a miss, not a re-lock.
    later = locked_until + 1
    assert web_auth._record_pin_change_refusal(
        business, "000000", now=later
    )["code"] == "current_pin_incorrect"
    assert web_auth._record_pin_change_refusal(business, PIN, now=later + 1) is None


# ---------------------------------------------------------------------------
# The app document carries the card


def test_app_document_has_the_call_pin_card():
    html = (ROOT / "ui" / "app" / "index.html").read_text(encoding="utf-8")
    assert 'id="pin-section"' in html
    assert "Call PIN" in html
    assert 'id="pin-status"' in html
    assert 'id="pin-new"' in html
    assert 'id="pin-confirm"' in html
    assert 'id="pin-save"' in html
    # The card's wiring: the settings read for the current state and
    # the PIN write road, keypad copy included.
    assert "pin_configured" in html
    assert "'/api/settings/pin'" in html
    assert "keypad" in html
