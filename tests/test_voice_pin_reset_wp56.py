"""WP56: the worker's PIN reset road (/internal/pin/reset).

Reached only after the web tier's re-sign-in and a spent grant. It
sets a new hash with no current PIN, clears the PIN lockouts (per-item
holds and the account lock) under the gate's own lock, records the
reset, and refuses honestly when an operator override would keep the
new PIN from ever being judged.
"""
# ruff: noqa: F811 — the shared `bridge` fixture is imported, then requested by name.
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "shared" / "scripts", ROOT / "voice", ROOT / "tests"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from mwp_voice.pin_gate import PIN_CHANGE_SUBJECT, hash_pin  # noqa: E402
from mwp_voice.voice_config import resolve_effective_pin_hash  # noqa: E402
from mwp_voice.workspace_api import WorkspaceApiService  # noqa: E402
from test_voice_pin_wp45 import call, serve  # noqa: E402
from test_voice_pin_wp51 import OK, PIN, PIN_HASH, WRONG, _statuses, bridge  # noqa: E402,F401

NEWER = "246810"
NEWER_HASH = hash_pin(NEWER)


def test_reset_sets_the_hash_without_the_current_pin(bridge):
    service = WorkspaceApiService(bridge, pin_hash=PIN_HASH, env={})
    status, payload = service.reset_pin({"pin_hash": NEWER_HASH})
    assert (status, payload) == (200, {"pin_configured": True})
    assert resolve_effective_pin_hash({}, bridge.config) == NEWER_HASH
    assert "pin_reset" in _statuses(bridge, PIN_CHANGE_SUBJECT)


def test_reset_clears_the_account_lock_but_not_item_holds(bridge):
    service = WorkspaceApiService(bridge, pin_hash=PIN_HASH, env={})
    held = bridge.seed_follow_up()
    for _ in range(3):
        service.approve(held["id"], {**OK, "pin": WRONG})
    other = bridge.seed_follow_up()
    for _ in range(2):
        service.approve(other["id"], {**OK, "pin": WRONG})
    assert bridge.make_pin_gate(PIN_HASH).account_locked() is True

    assert service.reset_pin({"pin_hash": NEWER_HASH})[0] == 200
    gate = bridge.make_pin_gate(NEWER_HASH)
    assert gate.account_locked() is False
    # An item someone guessed at stays held: the owner rejects it and
    # asks again, as the app says. The reset is not a way around that.
    status, payload = service.approve(held["id"], {**OK, "pin": NEWER})
    assert (payload["error"], payload["scope"]) == ("pin_locked", "item")
    # Everything else goes with the new PIN.
    fresh = bridge.seed_follow_up()
    status, payload = service.approve(fresh["id"], {**OK, "pin": NEWER})
    assert status == 200 and payload["state"] == "executed"


def test_reset_refuses_a_malformed_hash_and_clears_nothing(bridge):
    service = WorkspaceApiService(bridge, pin_hash=PIN_HASH, env={})
    item = bridge.seed_follow_up()
    service.approve(item["id"], {**OK, "pin": WRONG})
    status, payload = service.reset_pin({"pin_hash": NEWER})  # plaintext, not a hash
    assert (status, payload["error"]) == (400, "invalid_pin_hash")
    assert bridge.make_pin_gate(PIN_HASH).attempts_for(item["id"]) == 1


def test_reset_under_an_operator_override_says_so_and_clears_nothing(bridge):
    env = {"MWP_OWNER_PIN_HASH": PIN_HASH}
    service = WorkspaceApiService(
        bridge, pin_hash=resolve_effective_pin_hash(env, bridge.config), env=env
    )
    item = bridge.seed_follow_up()
    service.approve(item["id"], {**OK, "pin": WRONG})
    before = (bridge.root / "company.yaml").read_bytes()
    status, payload = service.reset_pin({"pin_hash": NEWER_HASH})
    assert (status, payload["error"]) == (409, "pin_overridden")
    # Refused before writing: the new PIN can't go live later, when
    # the override is removed.
    assert (bridge.root / "company.yaml").read_bytes() == before
    assert bridge.make_pin_gate(PIN_HASH).attempts_for(item["id"]) == 1
    assert "pin_reset" not in _statuses(bridge, PIN_CHANGE_SUBJECT)


def test_reset_route_over_http(bridge):
    service = WorkspaceApiService(bridge, pin_hash=PIN_HASH, env={})
    server, port = serve(service)
    try:
        status, payload = call(port, "POST", "/internal/pin/reset", body={"pin_hash": NEWER_HASH})
        assert (status, payload) == (200, {"pin_configured": True})
        status, _ = call(port, "POST", "/internal/pin/reset", token="wrong-token",
                         body={"pin_hash": NEWER_HASH})
        assert status == 401
    finally:
        server.shutdown()
        server.server_close()
