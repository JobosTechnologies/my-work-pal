"""WP51: the app approval door judges exactly as the phone does.

Before WP51 the app door had three gaps the call door did not:

* no PIN set meant a critical item was approved on the read-back
  attestation alone (a signed-in session, one factor);
* an app PIN was checked with a bare ``verify_pin_hash`` — no
  per-item limit, no account-wide lock, so the app was an unlimited
  PIN oracle beside a keypad that locks after five;
* a set PIN could be replaced without knowing it.

Now the app PIN goes through the workspace's own PinGate
(``bridge.make_pin_gate``), so app and keypad failures share the same
counters and the same lock files; no PIN set is 409 ``pin_not_set``;
and changing a set PIN needs the current one, judged by the same gate
so the change road is rate-limited too. A first-time set needs none.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "shared" / "scripts", ROOT / "skills" / "daily-briefing" / "scripts", ROOT / "voice"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from mwp_voice.foundation_bridge import VoiceBridge  # noqa: E402
from mwp_voice.pin_gate import (  # noqa: E402
    PIN_CHANGE_SUBJECT,
    JsonFilePinAccountStore,
    JsonFilePinAttemptStore,
    PinGate,
    hash_pin,
)
from mwp_voice.voice_config import resolve_effective_pin_hash  # noqa: E402
from mwp_voice.workspace_api import WorkspaceApiService  # noqa: E402
from _pin_assertions import pin_appears  # noqa: E402

PIN = "135790"
PIN_HASH = hash_pin(PIN)
WRONG = "000000"
OK = {"readback_confirmed": True}


@pytest.fixture()
def bridge(tmp_path, monkeypatch):
    """A sample bridge whose PIN gate persists, like a real workspace's.

    The sample workspace keeps its gate in memory (each app request
    builds a fresh one), so the persistence the real workspace gets
    from ``pin_attempts.json`` / ``pin_account.json`` is supplied here
    with the same file stores. The real wiring is covered at the end.
    """
    monkeypatch.setenv("CHIEF_OF_STAFF_HERMES_HOME", str(tmp_path / "standin-home"))
    with VoiceBridge.sample(tmp_path / "ws") as br:
        def make(stored_hash):
            return PinGate(
                stored_hash,
                audit=br.note_pin_audit,
                store=JsonFilePinAttemptStore(tmp_path / "pin_attempts.json"),
                account_store=JsonFilePinAccountStore(tmp_path / "pin_account.json"),
            )

        monkeypatch.setattr(br, "make_pin_gate", make)
        yield br


def _statuses(bridge, action_id):
    return [entry.get("status") for entry in bridge.audit_trail(action_id)]


def _with_pin(bridge):
    return WorkspaceApiService(bridge, pin_hash=PIN_HASH, env={})


# -- no PIN set ---------------------------------------------------------------------


def test_no_pin_set_refuses_a_critical_approval(bridge):
    service = WorkspaceApiService(bridge, pin_configured=False, env={})
    item = bridge.seed_follow_up()
    status, payload = service.approve(item["id"], OK)
    assert status == 409
    assert payload["error"] == "pin_not_set"
    assert bridge.sent == []
    assert bridge.action_state(item["id"]) == "requested"
    assert "pin_not_configured_refused" in _statuses(bridge, item["id"])


def test_no_pin_set_is_refused_even_with_a_pin_in_the_body(bridge):
    service = WorkspaceApiService(bridge, pin_configured=False, env={})
    item = bridge.seed_follow_up()
    status, payload = service.approve(item["id"], {**OK, "pin": PIN})
    assert (status, payload["error"]) == (409, "pin_not_set")
    assert bridge.sent == []


# -- the app PIN goes through the gate ------------------------------------------------


def test_right_pin_approves_and_is_on_the_record(bridge):
    service = _with_pin(bridge)
    item = bridge.seed_follow_up()
    assert service.approve(item["id"], OK)[1]["error"] == "pin_required"
    status, payload = service.approve(item["id"], {**OK, "pin": PIN})
    assert status == 200
    assert payload["state"] == "executed"
    assert len(bridge.sent) == 1
    trail = _statuses(bridge, item["id"])
    assert "pin_requested" in trail and "pin_verified" in trail


def test_wrong_pins_count_down_then_hold_the_item(bridge):
    service = _with_pin(bridge)
    item = bridge.seed_follow_up()
    lefts = []
    for _ in range(2):
        status, payload = service.approve(item["id"], {**OK, "pin": WRONG})
        assert (status, payload["error"]) == (409, "pin_incorrect")
        lefts.append(payload["attempts_left"])
    assert lefts == [2, 1]
    status, payload = service.approve(item["id"], {**OK, "pin": WRONG})
    assert (status, payload["error"], payload["scope"]) == (409, "pin_locked", "item")
    # Held: even the right PIN is not judged now, and nothing went out.
    status, payload = service.approve(item["id"], {**OK, "pin": PIN})
    assert (status, payload["error"], payload["scope"]) == (409, "pin_locked", "item")
    assert bridge.sent == []
    assert bridge.action_state(item["id"]) == "requested"
    assert "pin_hold" in _statuses(bridge, item["id"])


def test_held_item_is_locked_before_the_pin_is_even_asked(bridge):
    service = _with_pin(bridge)
    item = bridge.seed_follow_up()
    for _ in range(3):
        service.approve(item["id"], {**OK, "pin": WRONG})
    status, payload = service.approve(item["id"], OK)
    assert (status, payload["error"], payload["scope"]) == (409, "pin_locked", "item")


def test_app_failures_share_counts_with_the_call_gate(bridge):
    # The point of routing through make_pin_gate: a guess in the app
    # and a guess on the keypad burn the same attempts.
    service = _with_pin(bridge)
    item = bridge.seed_follow_up()
    service.approve(item["id"], {**OK, "pin": WRONG})
    service.approve(item["id"], {**OK, "pin": WRONG})
    call_gate = bridge.make_pin_gate(PIN_HASH)
    assert call_gate.attempts_for(item["id"]) == 2
    call_gate.check_digits(item["id"], WRONG)
    status, payload = service.approve(item["id"], {**OK, "pin": PIN})
    assert (payload["error"], payload["scope"]) == ("pin_locked", "item")


def test_account_lock_spans_items_and_blocks_the_right_pin(bridge):
    service = _with_pin(bridge)
    items = [bridge.seed_follow_up() for _ in range(3)]
    # Five failures across items (two, two, one) trip the account lock.
    for item, tries in zip(items, (2, 2, 1)):
        for _ in range(tries):
            service.approve(item["id"], {**OK, "pin": WRONG})
    fresh = bridge.seed_follow_up()
    status, payload = service.approve(fresh["id"], {**OK, "pin": PIN})
    assert (status, payload["error"], payload["scope"]) == (409, "pin_locked", "account")
    assert bridge.sent == []
    assert bridge.make_pin_gate(PIN_HASH).account_locked() is True


def test_a_verified_pin_clears_the_account_failures(bridge):
    service = _with_pin(bridge)
    first, second = bridge.seed_follow_up(), bridge.seed_follow_up()
    for _ in range(2):
        service.approve(first["id"], {**OK, "pin": WRONG})
    assert service.approve(second["id"], {**OK, "pin": PIN})[0] == 200
    third = bridge.seed_follow_up()
    for _ in range(2):
        service.approve(third["id"], {**OK, "pin": WRONG})
    # Four failures in all, but the success between them reset the
    # history, so the account is not locked.
    assert bridge.make_pin_gate(PIN_HASH).account_locked() is False


def test_pin_digits_never_reach_the_stores(bridge, tmp_path):
    service = _with_pin(bridge)
    item = bridge.seed_follow_up()
    service.approve(item["id"], {**OK, "pin": WRONG})
    service.approve(item["id"], {**OK, "pin": PIN})
    for name in ("pin_attempts.json", "pin_account.json"):
        path = tmp_path / name
        if path.exists():
            text = path.read_text(encoding="utf-8")
            assert not pin_appears(PIN, text) and not pin_appears(WRONG, text)


# -- changing the PIN ---------------------------------------------------------------


def test_first_time_set_needs_no_current_pin(bridge):
    service = WorkspaceApiService(bridge, pin_configured=False, env={})
    status, payload = service.update_pin({"pin_hash": PIN_HASH})
    assert (status, payload) == (200, {"pin_configured": True})
    assert resolve_effective_pin_hash({}, bridge.config) == PIN_HASH


def test_change_needs_the_current_pin(bridge):
    service = WorkspaceApiService(bridge, pin_configured=False, env={})
    assert service.update_pin({"pin_hash": PIN_HASH})[0] == 200
    path = bridge.root / "company.yaml"
    before = path.read_bytes()
    newer = hash_pin("246810")

    status, payload = service.update_pin({"pin_hash": newer})
    assert (status, payload["error"]) == (409, "current_pin_required")
    status, payload = service.update_pin({"pin_hash": newer, "current_pin": WRONG})
    assert (status, payload["error"]) == (409, "current_pin_incorrect")
    assert path.read_bytes() == before
    assert resolve_effective_pin_hash({}, bridge.config) == PIN_HASH

    status, payload = service.update_pin({"pin_hash": newer, "current_pin": PIN})
    assert (status, payload) == (200, {"pin_configured": True})
    assert resolve_effective_pin_hash({}, bridge.config) == newer
    assert "pin_change_failed" in _statuses(bridge, PIN_CHANGE_SUBJECT)


def test_a_malformed_new_hash_costs_no_attempt(bridge):
    service = _with_pin(bridge)
    status, payload = service.update_pin({"pin_hash": "nope", "current_pin": WRONG})
    assert (status, payload["error"]) == (400, "invalid_pin_hash")
    assert bridge.make_pin_gate(PIN_HASH).account_locked() is False
    assert "pin_change_failed" not in _statuses(bridge, PIN_CHANGE_SUBJECT)


def test_change_guessing_trips_the_same_account_lock(bridge):
    # Without this the change road would be a free PIN oracle.
    service = _with_pin(bridge)
    newer = hash_pin("246810")
    for _ in range(4):
        status, payload = service.update_pin({"pin_hash": newer, "current_pin": WRONG})
        assert payload["error"] == "current_pin_incorrect"
    status, payload = service.update_pin({"pin_hash": newer, "current_pin": WRONG})
    assert (status, payload["error"]) == (409, "pin_locked")
    # Locked: the right PIN does not change it either...
    status, payload = service.update_pin({"pin_hash": newer, "current_pin": PIN})
    assert payload["error"] == "pin_locked"
    # ...and approvals by PIN are paused too — one lock, every door.
    item = bridge.seed_follow_up()
    status, payload = service.approve(item["id"], {**OK, "pin": PIN})
    assert (payload["error"], payload["scope"]) == ("pin_locked", "account")
    assert bridge.sent == []


# -- the real workspace wiring --------------------------------------------------------


def test_real_workspace_persists_app_failures_across_service_restarts(tmp_path, monkeypatch):
    """The unpatched make_pin_gate on a real workspace (Linux CI)."""
    from test_voice_safety import write_real_workspace

    monkeypatch.setenv("CHIEF_OF_STAFF_HERMES_HOME", str(tmp_path / "standin-home"))
    root = write_real_workspace(tmp_path / "ws")
    bridge = VoiceBridge.open(root)
    action = bridge.propose_email("a@b.example", "S", "B")
    service = WorkspaceApiService(bridge, pin_hash=PIN_HASH, env={})
    for _ in range(2):
        status, payload = service.approve(action["id"], {**OK, "pin": WRONG})
        assert payload["error"] == "pin_incorrect"
    assert (root / "pin_attempts.json").exists()
    assert (root / "pin_account.json").exists()
    # A new service on a new bridge (a worker restart) sees the counts.
    again = WorkspaceApiService(VoiceBridge.open(root), pin_hash=PIN_HASH, env={})
    status, payload = again.approve(action["id"], {**OK, "pin": WRONG})
    assert (payload["error"], payload["scope"]) == ("pin_locked", "item")


def test_a_call_gate_built_earlier_does_not_wipe_app_failures(bridge):
    # Code review (WP51): the phone gate is built once per call. If it
    # saved its stale copy, an owner's one keypad slip would erase a
    # thief's app guesses and hand them a fresh budget.
    service = _with_pin(bridge)
    call_gate = bridge.make_pin_gate(PIN_HASH)  # call starts first
    items = [bridge.seed_follow_up() for _ in range(2)]
    for item in items:
        for _ in range(2):
            service.approve(item["id"], {**OK, "pin": WRONG})  # 4 app failures
    other = bridge.seed_follow_up()
    call_gate.check_digits(other["id"], WRONG)  # the 5th, on the keypad
    assert bridge.make_pin_gate(PIN_HASH).account_locked() is True
