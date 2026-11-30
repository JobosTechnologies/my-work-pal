"""WP19: the call PIN gate for critical approvals.

The rule under test: a critical approval (foundation risk ``high`` —
its execution sends or changes something outside the business) needs
the owner's spoken PIN after the clear yes, in both conversation modes.
The gateway still signs; the gate can only delay or hold. Everything
runs against the real engine, bridge, gateway, and guarded execution
path on sample data, in the shape of tests/test_voice_conversation.py.

The PIN used throughout is 4815. It appears in this file the way an
owner's words appear in a call script; the assertions include that it
never reaches the audit log, in either its correct or a guessed form.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "shared" / "scripts", ROOT / "skills" / "daily-briefing" / "scripts", ROOT / "voice"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import state_db  # noqa: E402
from mwp_voice.conversation import ConversationEngine  # noqa: E402
from mwp_voice.foundation_bridge import VoiceBridge  # noqa: E402
from mwp_voice.free_conversation import FreeCallState  # noqa: E402
from mwp_voice.mock_provider import MockCallDriver  # noqa: E402
from mwp_voice.pin_gate import (  # noqa: E402
    PinGate,
    hash_pin,
    is_critical_risk,
    normalise_spoken_pin,
    verify_pin_hash,
)
from mwp_voice.voice_config import resolve_owner_pin_hash  # noqa: E402

PIN = "4815"
PIN_WORDS = "four eight one five"


@pytest.fixture()
def workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("CHIEF_OF_STAFF_HERMES_HOME", str(tmp_path / "standin-home"))
    with VoiceBridge.sample(tmp_path / "ws") as bridge:
        yield bridge


def _gate(bridge, pin: str | None = PIN) -> PinGate:
    """A gate wired the way the worker wires it: hash in, bridge audit."""
    return PinGate(
        hash_pin(pin) if pin is not None else None,
        audit=bridge.note_pin_audit,
    )


def _call(bridge, script, gate):
    engine = ConversationEngine(
        bridge,
        assistant_name="Pal",
        business_name="Sample Co",
        owner_name="Demo Owner",
        pin_gate=gate,
    )
    record = MockCallDriver(bridge, engine).run(script, owner_confirmed=True)
    return engine, record


def _statuses(bridge, action_id):
    return [e.get("status") for e in bridge.audit_trail(action_id)]


def _details(bridge, action_id):
    return [
        str((e.get("extra") or {}).get("detail", ""))
        for e in bridge.audit_trail(action_id)
    ]


# -- the hash and the spoken form -------------------------------------------


def test_hash_round_trip_and_wrong_pin_fails():
    stored = hash_pin(PIN)
    assert verify_pin_hash(stored, PIN)
    assert not verify_pin_hash(stored, "4816")
    assert not verify_pin_hash(stored, "")


def test_hash_is_salted_and_never_the_pin():
    first, second = hash_pin(PIN), hash_pin(PIN)
    assert first != second  # fresh salt per hash
    assert PIN not in first and PIN not in second


def test_verify_fails_closed_on_a_malformed_stored_hash():
    for stored in (None, "", "not-a-hash", "pbkdf2_sha256$x$y$z", "other$1$aa$bb"):
        assert not verify_pin_hash(stored, PIN)


@pytest.mark.parametrize(
    "spoken,expected",
    [
        ("4815", PIN),
        ("4 8 1 5", PIN),
        ("4, 8, 1, 5", PIN),
        ("four eight one five", PIN),
        ("Four eight one five.", PIN),
        ("4 eight 1 five", PIN),
        ("oh seven", "07"),
    ],
)
def test_normalise_spoken_pin_accepts_digits_and_words(spoken, expected):
    assert normalise_spoken_pin(spoken) == expected


@pytest.mark.parametrize(
    "spoken",
    ["", "banana", "my pin is 4815", "yes", "four bananas one five"],
)
def test_normalise_spoken_pin_rejects_non_pin_words(spoken):
    # One stray word makes the whole utterance not-a-PIN: the gate must
    # never guess which words were meant to be the PIN.
    assert normalise_spoken_pin(spoken) is None


def test_pin_hash_resolution():
    assert resolve_owner_pin_hash({}) is None
    assert resolve_owner_pin_hash({"MWP_OWNER_PIN_HASH": "  "}) is None
    assert resolve_owner_pin_hash({"MWP_OWNER_PIN_HASH": " hash "}) == "hash"


def test_critical_is_the_foundation_high_risk_level():
    assert is_critical_risk("high")
    assert not is_critical_risk("medium")
    assert not is_critical_risk("low")
    assert not is_critical_risk(None)


def test_gate_counts_attempts_and_holds_at_three():
    records = []
    gate = PinGate(hash_pin(PIN), audit=lambda a, s, d: records.append((a, s)))
    gate.begin("act-1")
    first = gate.check("act-1", "9999")
    assert not first.verified and not first.held and first.attempts_left == 2
    second = gate.check("act-1", "not a pin")
    assert not second.heard_digits and second.attempts_left == 1
    third = gate.check("act-1", "9999")
    assert third.held and third.attempts_left == 0
    statuses = [s for _a, s in records]
    assert statuses == [
        "pin_requested", "pin_failed", "pin_failed", "pin_failed", "pin_hold",
    ]


def test_gate_attempts_are_per_action_and_survive_a_fresh_begin():
    gate = PinGate(hash_pin(PIN))
    gate.check("act-1", "9999")
    gate.check("act-1", "9999")
    # A new begin (a second clear yes) does not buy fresh guesses.
    gate.begin("act-1")
    assert gate.check("act-1", "9999").held
    # A different action has its own counter, and the right PIN verifies.
    assert gate.check("act-2", PIN).verified


# -- the scripted engine ------------------------------------------------------


def test_correct_pin_after_yes_executes_once(workspace):
    action = workspace.seed_follow_up()
    _engine, record = _call(workspace, ["Yes, go ahead", PIN], _gate(workspace))
    assert len(record.sent) == 1
    kinds = [e.kind for e in record.events]
    assert "pin_requested" in kinds and "decision_made" in kinds
    assert "executed" in kinds
    statuses = _statuses(workspace, action["id"])
    assert statuses.index("pin_requested") < statuses.index("pin_verified")
    assert statuses.index("pin_verified") < statuses.index("approved")
    assert statuses[-1] == "executed"
    # The PIN itself never reaches the audit record: the gate's entries
    # carry counts and outcomes in their detail, nothing digit-shaped.
    details = _details(workspace, action["id"])
    assert details and all(PIN not in d for d in details)


def test_pin_spoken_as_words_executes(workspace):
    workspace.seed_follow_up()
    _engine, record = _call(workspace, ["Yes, go ahead", PIN_WORDS], _gate(workspace))
    assert len(record.sent) == 1


def test_wrong_pin_then_correct_pin_executes(workspace):
    action = workspace.seed_follow_up()
    _engine, record = _call(workspace, ["Yes, go ahead", "9999", PIN], _gate(workspace))
    assert len(record.sent) == 1
    transcript = "\n".join(text for _who, text in record.transcript)
    assert "did not match" in transcript
    statuses = _statuses(workspace, action["id"])
    assert statuses.index("pin_failed") < statuses.index("pin_verified")
    # A guessed PIN is still a PIN: it is not written down either.
    assert all("9999" not in d for d in _details(workspace, action["id"]))


def test_three_wrong_pins_hold_the_item_unsent(workspace):
    action = workspace.seed_follow_up()
    script = ["Yes, go ahead", "1111", "2222", "3333", "Yes, go ahead"]
    _engine, record = _call(workspace, script, _gate(workspace))
    assert record.sent == []
    assert workspace.action_state(action["id"]) == "requested"
    held = [e for e in record.events if e.kind == "held_open"]
    assert held and held[0].data["reason"] == "pin_attempts_exceeded"
    assert "decision_made" not in [e.kind for e in record.events]
    assert "pin_hold" in _statuses(workspace, action["id"])
    transcript = "\n".join(text for _who, text in record.transcript)
    assert "holding this one" in transcript


def test_words_without_digits_burn_attempts_too(workspace):
    action = workspace.seed_follow_up()
    script = ["Yes, go ahead", "banana", "whatever", "dunno"]
    _engine, record = _call(workspace, script, _gate(workspace))
    assert record.sent == []
    assert workspace.action_state(action["id"]) == "requested"
    transcript = "\n".join(text for _who, text in record.transcript)
    assert "did not hear PIN digits" in transcript
    assert "pin_hold" in _statuses(workspace, action["id"])


def test_no_at_the_pin_step_declines_the_item(workspace):
    action = workspace.seed_follow_up()
    _engine, record = _call(workspace, ["Yes, go ahead", "No"], _gate(workspace))
    assert record.sent == []
    assert workspace.action_state(action["id"]) == "requested"
    decisions = [e for e in record.events if e.kind == "decision_made"]
    assert decisions and decisions[0].data["decision"] == "clear_no"


def test_yes_alone_never_reaches_the_gateway_for_a_critical_item(workspace):
    workspace.seed_follow_up()
    engine = ConversationEngine(workspace, pin_gate=_gate(workspace))
    # Even with the gate, the engine holds no approval power of its own.
    assert not hasattr(engine, "gateway")
    assert not hasattr(engine, "signer")
    engine.start(owner_confirmed=True)
    engine.note_readback_delivered()  # the read-back turn played out (WP22)
    result = engine.hear("Yes, go ahead")
    assert [e.kind for e in result.events] == ["pin_requested"]
    item = workspace.queue_items()[0]
    assert workspace.action_state(item.action_id) == "requested"
    assert workspace.sent == []


def test_no_pin_configured_proceeds_on_the_yes_with_the_gap_on_record(workspace):
    action = workspace.seed_follow_up()
    gate = _gate(workspace, pin=None)
    assert not gate.configured
    _engine, record = _call(workspace, ["Yes, go ahead"], gate)
    assert len(record.sent) == 1
    assert "pin_requested" not in [e.kind for e in record.events]
    decisions = [e for e in record.events if e.kind == "decision_made"]
    assert decisions[0].data.get("pin") == "not_configured"
    assert "pin_not_configured" in _statuses(workspace, action["id"])


def test_no_gate_at_all_keeps_the_plain_yes_path(workspace):
    workspace.seed_follow_up()
    engine = ConversationEngine(workspace)
    engine.start(owner_confirmed=True)
    engine.note_readback_delivered()  # the read-back turn played out (WP22)
    result = engine.hear("Yes, go ahead")
    assert [e.kind for e in result.events] == ["decision_made"]


@pytest.mark.parametrize("action_type", ["gmail.label", "contacts.create"])
def test_non_critical_items_never_ask_for_a_pin(workspace, action_type):
    # Low and medium risk: the clear yes is the whole decision, PIN or not.
    # (calendar.create/update were medium until WP22 rated them high:
    # they notify attendees, so they ask for a PIN like other sends.)
    action = state_db.create_pending_action(
        workspace._config,
        action_type,
        "demo",
        "jane@beta.example",
        {"to": "jane@beta.example", "subject": "Hello", "body": "Hi Jane."},
        summary=f"A {action_type} item",
    )
    engine = ConversationEngine(workspace, pin_gate=_gate(workspace))
    engine.start(owner_confirmed=True)
    engine.note_readback_delivered()  # the read-back turn played out (WP22)
    item = workspace.queue_items()[0]
    assert item.action_id == action["id"] and item.risk_level != "high"
    result = engine.hear("Yes, go ahead")
    assert [e.kind for e in result.events] == ["decision_made"]
    assert "PIN" not in " ".join(result.say)


# -- free mode ------------------------------------------------------------------


@pytest.fixture()
def free_call(tmp_path, monkeypatch):
    monkeypatch.setenv("CHIEF_OF_STAFF_HERMES_HOME", str(tmp_path / "standin-home"))
    with VoiceBridge.sample(tmp_path / "ws") as bridge:
        gate = _gate(bridge)
        yield bridge, FreeCallState(bridge, owner_name="Demo Owner", pin_gate=gate)


def _propose(state):
    state.propose_email("john@acme.example", "Following up", "Hi John.")
    # The assistant speaks the read-back and the turn completes before
    # the owner answers (WP22's delivery gate).
    state.note_readback_delivered()
    return state.pending_readback_id


def test_free_mode_yes_opens_the_pin_step_and_the_pin_approves(free_call):
    bridge, state = free_call
    action_id = _propose(state)
    assert state.note_owner_utterance("Yes, go ahead") is None
    assert state.pin_pending_id == action_id
    assert bridge.action_state(action_id) == "requested"
    # The execute tool still refuses: nothing is approved yet.
    assert "not approved" in state.execute(action_id)
    assert state.note_owner_utterance("9999") is None
    assert bridge.action_state(action_id) == "requested"
    assert state.note_owner_utterance(PIN_WORDS) == action_id
    assert bridge.action_state(action_id) == "approved"
    assert state.execute(action_id).startswith("Done")
    assert len(bridge.sent) == 1
    statuses = _statuses(bridge, action_id)
    assert statuses.index("pin_verified") < statuses.index("approved")


def test_free_mode_three_wrong_pins_hold_the_approval(free_call):
    bridge, state = free_call
    action_id = _propose(state)
    state.note_owner_utterance("Yes, go ahead")
    for wrong in ("1111", "2222", "3333"):
        assert state.note_owner_utterance(wrong) is None
    assert state.pin_pending_id is None
    assert bridge.action_state(action_id) == "requested"
    assert bridge.sent == []
    assert "pin_hold" in _statuses(bridge, action_id)
    # The hold is not a brick: read it back, say yes, and the correct
    # PIN still approves — but the attempt counter was not reset.
    state.read_back(action_id)
    state.note_readback_delivered()
    assert state.note_owner_utterance("Yes, go ahead") is None
    assert state.note_owner_utterance("4444") is None  # one guess: held again
    assert bridge.action_state(action_id) == "requested"
    state.read_back(action_id)
    state.note_readback_delivered()
    state.note_owner_utterance("Yes, go ahead")
    assert state.note_owner_utterance(PIN) == action_id
    assert bridge.action_state(action_id) == "approved"


def test_free_mode_no_at_the_pin_step_declines(free_call):
    bridge, state = free_call
    action_id = _propose(state)
    state.note_owner_utterance("Yes, go ahead")
    assert state.note_owner_utterance("No, leave it") is None
    assert state.pin_pending_id is None and state.pending_readback_id is None
    assert bridge.action_state(action_id) == "requested"
    assert bridge.sent == []


def test_free_mode_no_pin_configured_approves_on_the_yes_alone(tmp_path, monkeypatch):
    monkeypatch.setenv("CHIEF_OF_STAFF_HERMES_HOME", str(tmp_path / "standin-home"))
    with VoiceBridge.sample(tmp_path / "ws") as bridge:
        gate = _gate(bridge, pin=None)
        state = FreeCallState(bridge, owner_name="Demo Owner", pin_gate=gate)
        action_id = _propose(state)
        assert state.note_owner_utterance("Yes, go ahead") == action_id
        assert bridge.action_state(action_id) == "approved"
        assert "pin_not_configured" in _statuses(bridge, action_id)


def test_free_mode_non_critical_item_skips_the_pin(free_call):
    bridge, state = free_call
    action = state_db.create_pending_action(
        bridge._config,
        "gmail.label",
        "demo",
        "jane@beta.example",
        {"to": "jane@beta.example", "subject": "Hello", "body": "Hi Jane."},
        summary="A low-risk item",
    )
    state.read_back(action["id"])
    state.note_readback_delivered()
    assert state.note_owner_utterance("Yes, go ahead") == action["id"]
    assert state.pin_pending_id is None
    assert bridge.action_state(action["id"]) == "approved"
