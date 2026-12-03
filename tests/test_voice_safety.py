"""WP22: the safety pack — real workspace, read-back gate, PIN hardening,
caller check, calendar risk, and the number scrub.

Every test runs offline: temp workspaces, fake participants, the
stand-in mailbox. The assertions are the review's five findings, turned
into proofs.
"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "shared" / "scripts", ROOT / "skills" / "daily-briefing" / "scripts", ROOT / "voice"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import state_db  # noqa: E402
from mwp_voice import livekit_worker  # noqa: E402
from mwp_voice.conversation import ConversationEngine  # noqa: E402
from mwp_voice.foundation_bridge import VoiceBridge  # noqa: E402
from mwp_voice.free_conversation import FreeCallState  # noqa: E402
from mwp_voice.pin_gate import (  # noqa: E402
    DtmfPinBuffer,
    JsonFilePinAttemptStore,
    PinGate,
    hash_pin,
)
from mwp_voice.voice_config import resolve_workspace_dir  # noqa: E402

PIN = "481516"
PIN_WORDS = "four eight one five one six"
OWNER_PHONE = "+15550101010"


@pytest.fixture()
def sample(tmp_path, monkeypatch):
    monkeypatch.setenv("CHIEF_OF_STAFF_HERMES_HOME", str(tmp_path / "standin-home"))
    with VoiceBridge.sample(tmp_path / "ws") as bridge:
        yield bridge


def write_real_workspace(root: Path) -> Path:
    """The pilot layout in miniature: company.yaml + connections.yaml."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "company.yaml").write_text(
        f"""
company:
  name: "Probe Co"
  jurisdiction: US
  currency: USD
  incorporation_date: "2026-07-01"
  financial_year_end: "31 Dec"
  business_type: technology
paths:
  project_root: "{root}"
  wiki_path: "./wiki"
  templates: "./templates"
google:
  account_email: "owner@example.com"
  delegate_email: "owner@example.com"
  auth:
    mode: oauth_user
    oauth:
      client_id_env: "MWP_GOOGLE_OAUTH_CLIENT_ID"
      client_secret_env: "MWP_GOOGLE_OAUTH_CLIENT_SECRET"
      redirect_uri: "https://labs.jobos.us/oauth/google/callback"
      token_path: "{root}/google-token.json"
      scopes:
        - "https://www.googleapis.com/auth/gmail.readonly"
"""
    )
    (root / "connections.yaml").write_text(
        "integrations:\n  workspace:\n    provider: google_api\n    mode: direct\n"
    )
    return root


# -- fix 1: the real workspace ------------------------------------------------


def test_open_loads_the_real_workspace_and_state_survives_across_bridges(tmp_path):
    root = write_real_workspace(tmp_path / "ws")
    first = VoiceBridge.open(root)
    assert first.workspace_provider == "google_api"
    action = first.propose_email("client@example.com", "Hello", "Body text")
    # A later call is a new bridge over the same root: the queue, the
    # approval and the audit log are all still there.
    second = VoiceBridge.open(root)
    assert [i.action_id for i in second.queue_items()] == [action["id"]]
    approved = second.gateway.confirm(action["id"], "clear_yes", "Probe Owner")
    assert approved["state"] == "approved"
    third = VoiceBridge.open(root)
    assert third.action_state(action["id"]) == "approved"
    statuses = [e.get("status") for e in third.audit_trail(action["id"])]
    assert "approved" in statuses
    assert (root / "state.db").exists()


def test_open_uses_the_google_provider_client(tmp_path):
    root = write_real_workspace(tmp_path / "ws")
    bridge = VoiceBridge.open(root)
    from providers.google_workspace import GoogleWorkspaceClient

    assert isinstance(bridge._mailbox, GoogleWorkspaceClient)
    assert bridge.sent == []  # a real client keeps no simulated outbox


def test_open_without_company_yaml_fails_loudly(tmp_path):
    with pytest.raises(RuntimeError, match="no company.yaml"):
        VoiceBridge.open(tmp_path / "nowhere")


def test_worker_builds_one_real_bridge_and_reuses_it(tmp_path, monkeypatch):
    root = write_real_workspace(tmp_path / "ws")
    monkeypatch.setenv("MWP_WORKSPACE_DIR", str(root))
    monkeypatch.setattr(livekit_worker, "_REAL_BRIDGE", None)
    try:
        one = livekit_worker._build_bridge()
        two = livekit_worker._build_bridge()
        assert one is two
        assert one.workspace_provider == "google_api"
    finally:
        monkeypatch.setattr(livekit_worker, "_REAL_BRIDGE", None)


def test_worker_without_workspace_dir_keeps_sample_behaviour(tmp_path, monkeypatch):
    monkeypatch.setenv("CHIEF_OF_STAFF_HERMES_HOME", str(tmp_path / "standin-home"))
    monkeypatch.delenv("MWP_WORKSPACE_DIR", raising=False)
    assert resolve_workspace_dir() is None
    one = livekit_worker._build_bridge()
    two = livekit_worker._build_bridge()
    assert one is not two  # a fresh sample workspace per call, as before
    one.close()
    two.close()


# -- fix 2: the read-back completion gate --------------------------------------


def test_free_mode_yes_before_delivery_does_not_execute_or_consume(sample):
    state = FreeCallState(sample, owner_name="Demo Owner")
    state.propose_email("john@acme.example", "Following up", "Hi John.")
    action_id = state.pending_readback_id
    # The barged-in yes: no delivery yet.
    assert state.note_owner_utterance("Yes, go ahead") is None
    assert sample.action_state(action_id) == "requested"
    assert state.pending_readback_id == action_id  # not consumed
    # Delivery, then the same yes completes through the gateway.
    state.note_readback_delivered()
    assert state.note_owner_utterance("Yes, go ahead") == action_id
    assert sample.action_state(action_id) == "approved"


def test_free_mode_delivery_comes_from_what_was_spoken(sample):
    state = FreeCallState(sample, owner_name="Demo Owner")
    state.propose_email("john@acme.example", "Following up", "Hi John.")
    readback = state.pending_readback_text()
    assert readback is not None
    # An interrupted turn proves nothing was heard: no delivery.
    assert state.note_spoken(readback, interrupted=True) is False
    assert state.readback_delivered is False
    # An unrelated turn does not deliver the read-back either.
    assert state.note_spoken("Good morning, here is your brief.") is False
    # The turn that carried the read-back, uninterrupted, delivers it.
    assert state.note_spoken(readback) is True
    assert state.readback_delivered is True


def test_scripted_yes_before_delivery_is_dropped_not_consumed(sample):
    action = sample.seed_follow_up()
    engine = ConversationEngine(sample, owner_name="Demo Owner")
    engine.start(owner_confirmed=True)
    early = engine.hear("Yes, go ahead")
    assert [e.kind for e in early.events] == []  # no decision event
    assert "finish reading that back" in " ".join(early.say)
    assert sample.action_state(action["id"]) == "requested"
    engine.note_readback_delivered()
    late = engine.hear("Yes, go ahead")
    assert [e.kind for e in late.events] == ["decision_made"]


def test_scripted_delivery_comes_from_what_was_spoken(sample):
    sample.seed_follow_up()
    engine = ConversationEngine(sample, owner_name="Demo Owner")
    engine.start(owner_confirmed=True)
    readback = engine.pending_readback_text()
    assert readback is not None
    assert engine.note_spoken(readback, interrupted=True) is False
    assert engine.readback_delivered is False
    assert engine.note_spoken(readback) is True
    assert engine.readback_delivered is True


# -- fix 3: PIN hardening --------------------------------------------------------


def _burn_attempts(gate: PinGate, action_id: str, count: int = 3) -> None:
    for _ in range(count):
        gate.check(action_id, "000000")


def test_pin_attempts_persist_across_calls_and_lock(tmp_path):
    store = JsonFilePinAttemptStore(tmp_path / "pin_attempts.json")
    action_id = "action-1"
    first = PinGate(hash_pin(PIN), store=store)
    _burn_attempts(first, action_id, count=2)
    # A new call: a new gate over the same store. The tries did not reset.
    second = PinGate(hash_pin(PIN), store=store)
    assert second.attempts_for(action_id) == 2
    assert second.check(action_id, "000000").held is True
    # A third call: the item arrived held, so it is locked — even the
    # correct PIN is not judged until the hold is cleared.
    third = PinGate(hash_pin(PIN), store=store)
    assert third.is_locked(action_id) is True
    assert third.check(action_id, PIN).held is True
    assert third.check(action_id, PIN).verified is False
    # Clearing (the owner handled the item in the queue) reopens it.
    third.clear(action_id)
    assert third.is_locked(action_id) is False
    # WP40: the reopening entry is the keypad — the same digits
    # spoken aloud would be refused.
    assert third.check_digits(action_id, PIN).verified is True
    assert third.attempts_for(action_id) == 0


def test_pin_attempts_persist_through_the_bridge_on_a_real_workspace(tmp_path):
    root = write_real_workspace(tmp_path / "ws")
    bridge_one = VoiceBridge.open(root)
    gate_one = bridge_one.make_pin_gate(hash_pin(PIN))
    action = bridge_one.propose_email("a@b.example", "S", "B")
    _burn_attempts(gate_one, action["id"])
    assert (root / "pin_attempts.json").exists()
    bridge_two = VoiceBridge.open(root)
    gate_two = bridge_two.make_pin_gate(hash_pin(PIN))
    assert gate_two.attempts_for(action["id"]) == 3
    assert gate_two.is_locked(action["id"]) is True
    # The store holds counts only: the PIN itself is nowhere in it.
    assert PIN not in (root / "pin_attempts.json").read_text()


def test_locked_item_holds_on_the_call(sample, tmp_path):
    action = sample.seed_follow_up()
    store = JsonFilePinAttemptStore(tmp_path / "pin_attempts.json")
    _burn_attempts(PinGate(hash_pin(PIN), store=store), action["id"])
    gate = PinGate(hash_pin(PIN), audit=sample.note_pin_audit, store=store)
    engine = ConversationEngine(sample, owner_name="Demo Owner", pin_gate=gate)
    engine.start(owner_confirmed=True)
    engine.note_readback_delivered()
    held = engine.hear("Yes, go ahead")
    assert [e.kind for e in held.events] == ["held_open"]
    assert held.events[0].data["reason"] == "pin_hold_locked"
    assert "held from PIN attempts" in " ".join(held.say)
    assert sample.action_state(action["id"]) == "requested"
    assert "pin_hold" in [e.get("status") for e in sample.audit_trail(action["id"])]


def test_locked_item_clears_when_the_queue_state_moves(sample, tmp_path):
    action = sample.seed_follow_up()
    store = JsonFilePinAttemptStore(tmp_path / "pin_attempts.json")
    _burn_attempts(PinGate(hash_pin(PIN), store=store), action["id"])
    gate = PinGate(hash_pin(PIN), audit=sample.note_pin_audit, store=store)
    engine = ConversationEngine(sample, owner_name="Demo Owner", pin_gate=gate)
    engine.start(owner_confirmed=True)
    engine.note_readback_delivered()
    # The owner handles the item in the app after it was presented but
    # before answering: at the yes, the lock sees the moved state,
    # clears, and nothing is approved.
    sample.cancel(action["id"])
    cleared = engine.hear("Yes, go ahead")
    assert [e.kind for e in cleared.events] == []
    assert "no longer waiting" in " ".join(cleared.say)
    assert gate.attempts_for(action["id"]) == 0
    assert gate.is_locked(action["id"]) is False
    assert sample.action_state(action["id"]) == "cancelled"


def test_pin_cli_rejects_short_pins(monkeypatch, capsys):
    import getpass

    from mwp_voice import pin_gate as pin_gate_module

    answers = iter(["1234", "1234"])
    monkeypatch.setattr(getpass, "getpass", lambda _prompt: next(answers))
    assert pin_gate_module._main() == 2
    assert "at least 6 digits" in capsys.readouterr().out


def test_pin_cli_accepts_six_digits(monkeypatch, capsys):
    import getpass

    from mwp_voice import pin_gate as pin_gate_module

    answers = iter([PIN, PIN])
    monkeypatch.setattr(getpass, "getpass", lambda _prompt: next(answers))
    assert pin_gate_module._main() == 0
    out = capsys.readouterr().out
    assert "MWP_OWNER_PIN_HASH=pbkdf2_sha256$" in out


def test_dtmf_buffer_submits_on_hash_and_clears_on_star():
    buffer = DtmfPinBuffer()
    for digit in "4815":
        assert buffer.feed(digit) is None
    assert buffer.feed("*") is None
    assert buffer.pending == ""
    for digit in PIN:
        assert buffer.feed(digit) is None
    assert buffer.feed("#") == PIN
    assert buffer.pending == ""
    assert buffer.feed("A") is None  # not a digit: ignored


def test_keypad_pin_approves_in_free_mode_and_never_enters_the_record(sample):
    gate = PinGate(hash_pin(PIN), audit=sample.note_pin_audit)
    state = FreeCallState(sample, owner_name="Demo Owner", pin_gate=gate)
    state.propose_email("john@acme.example", "Following up", "Hi John.")
    action_id = state.pending_readback_id
    state.note_readback_delivered()
    assert state.note_owner_utterance("Yes, go ahead") is None
    assert state.pin_pending_id == action_id
    assert state.note_pin_entry("000000") is None
    assert state.note_pin_entry(PIN) == action_id
    assert sample.action_state(action_id) == "approved"
    # Counts and outcomes only: the PIN digits are in no audit entry.
    for entry in sample.audit_trail(action_id):
        assert PIN not in str(entry)


def test_keypad_pin_approves_in_scripted_mode_without_a_transcript(sample):
    action = sample.seed_follow_up()
    gate = PinGate(hash_pin(PIN), audit=sample.note_pin_audit)
    engine = ConversationEngine(sample, owner_name="Demo Owner", pin_gate=gate)
    engine.start(owner_confirmed=True)
    engine.note_readback_delivered()
    engine.hear("Yes, go ahead")
    assert engine.state == "await_pin"
    result = engine.hear_pin(PIN)
    assert [e.kind for e in result.events] == ["decision_made"]
    assert result.events[0].data.get("pin") == "verified"
    transcript = "\n".join(text for _who, text in engine.transcript)
    assert "(PIN entered on the keypad)" in transcript
    assert PIN not in transcript
    assert sample.action_state(action["id"]) == "requested"  # gateway still signs


# -- fix 4: the inbound caller check ---------------------------------------------


def _sip_participant(number: str):
    return SimpleNamespace(
        identity=number, attributes={"sip.phoneNumber": number}
    )


def test_caller_check_matches_the_owner_number():
    participants = [_sip_participant(OWNER_PHONE)]
    number = livekit_worker.inbound_caller_number(participants)
    assert number == OWNER_PHONE
    assert livekit_worker.caller_is_verified(
        outbound=False, caller_number=number, owner_phone=OWNER_PHONE
    )


def test_caller_check_matches_without_the_country_code():
    assert livekit_worker.phone_numbers_match("5550101010", OWNER_PHONE)
    assert livekit_worker.phone_numbers_match(OWNER_PHONE, OWNER_PHONE)
    assert not livekit_worker.phone_numbers_match("+15550109999", OWNER_PHONE)


def test_caller_check_limits_a_stranger():
    participants = [_sip_participant("+15550109999")]
    number = livekit_worker.inbound_caller_number(participants)
    assert number == "+15550109999"
    assert not livekit_worker.caller_is_verified(
        outbound=False, caller_number=number, owner_phone=OWNER_PHONE
    )


def test_caller_check_limits_a_missing_number():
    webrtc = SimpleNamespace(identity="browser-user-7", attributes={})
    assert livekit_worker.inbound_caller_number([webrtc]) is None
    assert not livekit_worker.caller_is_verified(
        outbound=False, caller_number=None, owner_phone=OWNER_PHONE
    )
    assert not livekit_worker.caller_is_verified(
        outbound=False, caller_number=OWNER_PHONE, owner_phone=""
    )


def test_caller_check_outbound_is_verified_by_construction():
    assert livekit_worker.caller_is_verified(
        outbound=True, caller_number=None, owner_phone=""
    )


def test_free_mode_limited_caller_can_only_leave_a_message(sample):
    sample.seed_follow_up()
    state = FreeCallState(
        sample,
        owner_name="Demo Owner",
        caller_verified=False,
        caller_number="+15550109999",
    )
    for reply in (
        state.morning_brief(),
        state.review_queue(),
        state.propose_email("a@b.example", "S", "B"),
        state.execute("anything"),
        state.cancel("anything"),
        state.audit_lookup("anything"),
    ):
        assert "can't share business details" in reply
    # Even a staged read-back cannot be approved by this caller.
    action_id = sample.queue_items()[0].action_id
    state.pending_readback_id = action_id
    state.note_readback_delivered()
    assert state.note_owner_utterance("Yes, go ahead") is None
    assert sample.action_state(action_id) == "requested"
    # The one capability: a message, recorded in the workspace.
    reply = state.leave_message("Please call me about the invoice.")
    assert "noted" in reply
    notes = sample.caller_notes()
    assert len(notes) == 1
    assert notes[0]["message"] == "Please call me about the invoice."
    assert notes[0]["caller"] == "+15550109999"


def test_scripted_limited_caller_gets_no_brief_and_leaves_a_message(sample):
    action = sample.seed_follow_up()
    engine = ConversationEngine(
        sample,
        owner_name="Demo Owner",
        caller_verified=False,
        caller_number="+15550109999",
    )
    opening = engine.start(owner_confirmed=True)
    opening_text = " ".join(opening.say)
    assert "take a message" in opening_text
    assert action["payload"]["to"] not in opening_text  # nothing about the queue
    # Even a queue-shaped question is treated as the message itself —
    # nothing about the business is confirmed on the way.
    result = engine.hear("How many items are waiting for the owner?")
    assert "noted that for the owner" in " ".join(result.say)
    notes = sample.caller_notes()
    assert len(notes) == 1
    assert notes[0]["message"] == "How many items are waiting for the owner?"
    # The call has ended: further words do nothing.
    assert engine.hear("Yes, go ahead").say == []
    assert sample.action_state(action["id"]) == "requested"


# -- fix 5: calendar actions are critical ----------------------------------------


def test_calendar_actions_rate_high_and_ask_for_the_pin(sample):
    from action_risk import get_action_risk

    assert get_action_risk("calendar.create") == "high"
    assert get_action_risk("calendar.update") == "high"
    action = state_db.create_pending_action(
        sample._config,
        "calendar.create",
        "demo",
        "cal-1",
        {"summary": "Meeting", "start": "2026-12-01T10:00", "end": "2026-12-01T11:00"},
        summary="Create a meeting",
    )
    item = next(i for i in sample.queue_items() if i.action_id == action["id"])
    assert item.risk_level == "high"


# -- fix 6: the real number is gone from the working tree -------------------------


def test_real_number_scrubbed_from_the_working_tree():
    needle = "173231" + "89987"  # split so this test does not flag itself
    offenders = []
    for path in ROOT.rglob("*"):
        if path.is_dir() or path.is_symlink() or ".venv" in path.parts or ".git" in path.parts:
            continue
        # CI points TMPDIR at <checkout>/tmp; other tests' scratch trees
        # live there and come and go mid-walk. They are not the working
        # tree this guard protects (WP54).
        if path.relative_to(ROOT).parts[0] == "tmp":
            continue
        if "__pycache__" in path.parts or path.suffix not in {".py", ".md", ".txt", ".yaml", ".yml"}:
            continue
        if needle in path.read_text(encoding="utf-8", errors="ignore"):
            offenders.append(str(path.relative_to(ROOT)))
    assert offenders == []
    dial_source = (ROOT / "voice" / "mwp_voice" / "dial.py").read_text()
    assert "+15550101010" in dial_source  # the reserved-range stand-in
