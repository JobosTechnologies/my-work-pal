"""WP45: the call PIN write road — the worker side.

Settings' Call PIN card ends here: POST /internal/pin takes a hash
(never a PIN — the web tier hashes), validates its pin_gate shape,
and writes it to the served workspace's company.yaml
``owner.pin_hash`` through the settings writer, so every other line
of the owner's file survives. Proven here: the write lands in the
file, the live config and the effective resolution at once; the
settings GET reports pin_configured from that resolution; the app
door, built with no PIN, judges a critical approval against the
new hash (right PIN proceeds, wrong PIN is pin_incorrect, no PIN
is pin_required); a malformed value is a 400 with the file
byte-identical; and the answer never echoes the hash.
"""
from __future__ import annotations

import json
import sys
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "shared" / "scripts", ROOT / "skills" / "daily-briefing" / "scripts", ROOT / "voice"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from mwp_voice.foundation_bridge import VoiceBridge  # noqa: E402
from mwp_voice.pin_gate import hash_pin, verify_pin_hash  # noqa: E402
from mwp_voice.voice_config import resolve_effective_pin_hash  # noqa: E402
from mwp_voice.workspace_api import (  # noqa: E402
    WorkspaceApiService,
    is_pin_hash,
    make_handler,
)

TOKEN = "token"
WRONG_TOKEN = "wrong" + "-token"
PIN = "135790"
PIN_HASH = hash_pin(PIN)


def call(port, method, path, token=TOKEN, body=None):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method)
    if token is not None:
        req.add_header("Authorization", f"Bearer {token}")
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, data=data, timeout=5) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


def serve(service):
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(service, TOKEN))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, server.server_address[1]


@pytest.fixture()
def bridge(tmp_path, monkeypatch):
    monkeypatch.setenv("CHIEF_OF_STAFF_HERMES_HOME", str(tmp_path / "standin-home"))
    with VoiceBridge.sample(tmp_path / "ws") as br:
        yield br


@pytest.fixture()
def api(bridge):
    # The WP44-era shape: no PIN anywhere when the service is built.
    service = WorkspaceApiService(bridge, pin_configured=False, env={})
    server, port = serve(service)
    yield port
    server.shutdown()
    server.server_close()


# -- the hash shape -----------------------------------------------------------------


def test_is_pin_hash_accepts_only_the_stored_format():
    assert is_pin_hash(PIN_HASH)
    assert is_pin_hash(hash_pin("999999"))
    for bad in (
        PIN,  # the plaintext PIN itself
        "pbkdf2_sha256$200000$zz$" + "ab" * 32,  # salt not hex
        "pbkdf2_sha256$0$" + "ab" * 16 + "$" + "cd" * 32,  # no iterations
        "pbkdf2_sha256$200000$" + "ab" * 8 + "$" + "cd" * 32,  # short salt
        "pbkdf2_sha256$200000$" + "ab" * 16 + "$" + "cd" * 16,  # short digest
        "bcrypt$200000$" + "ab" * 16 + "$" + "cd" * 32,  # wrong scheme
        "",
        None,
        135790,
        {"pin_hash": PIN_HASH},
    ):
        assert not is_pin_hash(bad), bad


# -- the route ------------------------------------------------------------------------


def test_pin_route_requires_auth(api):
    status, payload = call(api, "POST", "/internal/pin", None, {})
    assert status == 401
    assert payload["error"] == "unauthorized"
    status, _ = call(api, "POST", "/internal/pin", WRONG_TOKEN, {})
    assert status == 401


def test_pin_post_writes_the_hash_everywhere_at_once(api, bridge):
    path = bridge.root / "company.yaml"
    before = path.read_text(encoding="utf-8")
    status, payload = call(api, "POST", "/internal/pin", body={"pin_hash": PIN_HASH})
    assert status == 200
    # The answer is the flag only — the hash is never echoed.
    assert payload == {"pin_configured": True}
    assert PIN_HASH not in json.dumps(payload)
    text = path.read_text(encoding="utf-8")
    assert f'  pin_hash: "{PIN_HASH}"' in text.split("\n")
    # The owner's other lines are preserved.
    assert "Sample Co (DEMO)" in text
    for line in before.split("\n"):
        if line.strip():
            assert line in text.split("\n"), line
    # The live config and the effective resolution carry it too.
    assert bridge.config["owner"]["pin_hash"] == PIN_HASH
    assert resolve_effective_pin_hash({}, bridge.config) == PIN_HASH
    assert verify_pin_hash(resolve_effective_pin_hash({}, bridge.config), PIN)
    # And the settings GET reports it from the same resolution.
    status, payload = call(api, "GET", "/internal/settings")
    assert status == 200
    assert payload["settings"]["pin_configured"] is True


def test_settings_get_reports_no_pin_before_one_is_set(api):
    status, payload = call(api, "GET", "/internal/settings")
    assert status == 200
    assert payload["settings"]["pin_configured"] is False


def test_pin_post_replaces_an_existing_hash(api, bridge):
    status, _ = call(api, "POST", "/internal/pin", body={"pin_hash": PIN_HASH})
    assert status == 200
    newer = hash_pin("246810")
    # WP51: replacing a set PIN needs the current one, through the route.
    status, payload = call(api, "POST", "/internal/pin", body={"pin_hash": newer})
    assert (status, payload["error"]) == (409, "current_pin_required")
    status, payload = call(
        api, "POST", "/internal/pin", body={"pin_hash": newer, "current_pin": PIN}
    )
    assert status == 200
    assert payload == {"pin_configured": True}
    text = (bridge.root / "company.yaml").read_text(encoding="utf-8")
    assert text.count("pin_hash:") == 1
    assert newer in text and PIN_HASH not in text
    assert resolve_effective_pin_hash({}, bridge.config) == newer


@pytest.mark.parametrize(
    "body",
    [
        {"pin_hash": PIN},
        {"pin_hash": "not-a-hash"},
        {"pin_hash": ""},
        {"pin_hash": None},
        {"pin_hash": 135790},
        {},
        {"pin": PIN_HASH},
    ],
)
def test_pin_post_refuses_a_malformed_hash_and_writes_nothing(api, bridge, body):
    path = bridge.root / "company.yaml"
    before = path.read_bytes()
    status, payload = call(api, "POST", "/internal/pin", body=body)
    assert status == 400
    assert payload["error"] == "invalid_pin_hash"
    assert path.read_bytes() == before
    assert resolve_effective_pin_hash({}, bridge.config) is None


# -- the app door judges the new hash ---------------------------------------------------


def test_app_door_judges_against_the_pin_set_through_the_route(bridge):
    # Built with no PIN (the pilot's shape before WP45): since WP51 a
    # critical approval is refused as pin_not_set. After the route
    # sets a PIN the SAME service judges it — no restart, no rebuild.
    service = WorkspaceApiService(bridge, pin_configured=False, env={})
    server, port = serve(service)
    try:
        follow_up = bridge.seed_follow_up()
        status, payload = call(
            port,
            "POST",
            f"/internal/queue/{follow_up['id']}/approve",
            body={"readback_confirmed": True},
        )
        assert status == 409
        assert payload["error"] == "pin_not_set"

        status, _ = call(port, "POST", "/internal/pin", body={"pin_hash": PIN_HASH})
        assert status == 200

        held = bridge.seed_follow_up()
        status, payload = call(
            port,
            "POST",
            f"/internal/queue/{held['id']}/approve",
            body={"readback_confirmed": True},
        )
        assert status == 409
        assert payload["error"] == "pin_required"
        status, payload = call(
            port,
            "POST",
            f"/internal/queue/{held['id']}/approve",
            body={"readback_confirmed": True, "pin": "000000"},
        )
        assert status == 409
        assert payload["error"] == "pin_incorrect"
        status, payload = call(
            port,
            "POST",
            f"/internal/queue/{held['id']}/approve",
            body={"readback_confirmed": True, "pin": PIN},
        )
        assert status == 200
        assert payload["state"] == "executed"
    finally:
        server.shutdown()
        server.server_close()
