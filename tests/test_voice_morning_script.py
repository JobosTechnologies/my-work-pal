"""The morning-call target script (docs/morning-call-script.md), wired in.

The script's rules under test, in both conversation modes:

* the call opens with the greeting beat — "Good morning, <owner>. How
  are you doing?" — and exactly one short exchange follows it; a rushed
  owner is told it will be kept tight and hears the brief at once;
* the brief closes by naming the one item that needs the owner and
  asking "Want me to read it?" — never an unnamed "one thing", and the
  read-back is not spoken until the owner says yes to the reading;
* a no to the reading leaves the item queued, unsent, and offers the
  next waiting item by name;
* after the yes to the reading, the ordinary flow runs: read-back, a
  clear yes, and the PIN only because the item is critical (WP22);
* none of this touches a non-morning call: the engine's default
  opening is byte-for-byte the old one, and the free-mode prompt
  gains its morning section only for a morning call;
* the worker recognises the morning call from the dispatch reason the
  scheduler stamped in ("scheduled morning brief"), and from nothing
  else.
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
from mwp_voice.free_conversation import build_instructions  # noqa: E402
from mwp_voice.livekit_worker import is_morning_brief_call  # noqa: E402
from mwp_voice.mock_provider import MockCallDriver  # noqa: E402
from mwp_voice.pin_gate import PinGate, hash_pin  # noqa: E402

PIN_WORDS = "four eight one five"


@pytest.fixture()
def workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("CHIEF_OF_STAFF_HERMES_HOME", str(tmp_path / "standin-home"))
    with VoiceBridge.sample(tmp_path / "ws") as bridge:
        yield bridge


def _engine(bridge, **kwargs):
    return ConversationEngine(
        bridge,
        assistant_name="Pal",
        business_name="Sample Co",
        owner_name="Demo Owner",
        morning_call=True,
        **kwargs,
    )


def _call(bridge, script, **engine_kwargs):
    engine = _engine(bridge, **engine_kwargs)
    record = MockCallDriver(bridge, engine).run(script, owner_confirmed=True)
    return engine, record


# -- the greeting beat -------------------------------------------------------


def test_morning_call_opens_with_the_greeting_not_the_brief(workspace):
    workspace.seed_follow_up()
    engine = _engine(workspace)
    opening = engine.start(owner_confirmed=True)
    assert opening.say == ["Good morning, Demo Owner. How are you doing?"]
    assert engine.state == "await_greeting"


def test_morning_call_confirms_identity_before_the_greeting(workspace):
    workspace.seed_follow_up()
    engine = _engine(workspace)
    opening = engine.start(owner_confirmed=False)
    assert any("Am I speaking with Demo Owner?" in line for line in opening.say)
    reply = engine.hear("Yes")
    assert reply.say == ["Good morning, Demo Owner. How are you doing?"]
    assert engine.state == "await_greeting"


def test_rushed_owner_is_told_it_will_be_kept_tight(workspace):
    workspace.seed_follow_up()
    engine = _engine(workspace)
    engine.start(owner_confirmed=True)
    reply = engine.hear("Good, thanks. A bit rushed today.")
    assert reply.say[0] == "Then I'll keep it tight. Here's your morning."


def test_calm_owner_gets_one_short_acknowledgement(workspace):
    workspace.seed_follow_up()
    engine = _engine(workspace)
    engine.start(owner_confirmed=True)
    reply = engine.hear("Doing well, thanks.")
    assert reply.say[0] == "Glad to hear it. Here's your morning."


def test_rough_morning_gets_a_kind_acknowledgement(workspace):
    workspace.seed_follow_up()
    engine = _engine(workspace)
    engine.start(owner_confirmed=True)
    reply = engine.hear("Honestly, I'm tired.")
    assert reply.say[0] == "Sorry to hear that. Here's your morning."


def test_greeting_answer_is_never_a_decision(workspace):
    # "Yes" as a greeting answer ("yes, doing fine") must not approve
    # anything: the greeting state consumes it as the exchange.
    action = workspace.seed_follow_up()
    _engine_obj, record = _call(workspace, ["Yes, doing fine"])
    assert record.sent == []
    assert workspace.action_state(action["id"]) == "requested"
    assert "decision_made" not in [e.kind for e in record.events]


# -- the named one-thing close ------------------------------------------------


def test_brief_closes_by_naming_the_item_and_asking(workspace):
    action = workspace.seed_follow_up()
    engine = _engine(workspace)
    engine.start(owner_confirmed=True)
    reply = engine.hear("Good, thanks. A bit rushed today.")
    joined = " ".join(reply.say)
    assert "One thing needs you:" in joined
    assert "Want me to read it?" in joined
    assert engine.state == "await_read_offer"
    # The read-back has NOT been spoken yet: no recipient, no subject.
    assert action["payload"]["to"] not in joined
    assert action["payload"]["subject"] not in joined


def test_offer_yes_reads_back_then_yes_executes(workspace):
    action = workspace.seed_follow_up()
    _engine_obj, record = _call(
        workspace, ["Good, a bit rushed today", "Yes, read it", "Yes, go ahead"]
    )
    assert len(record.sent) == 1
    statuses = [e.get("status") for e in record.audit[action["id"]]]
    assert statuses == ["requested", "approved", "executing", "executed"]


def test_offer_no_leaves_item_queued_unsent_and_closes(workspace):
    action = workspace.seed_follow_up()
    _engine_obj, record = _call(workspace, ["Fine, thanks", "No"])
    assert record.sent == []
    assert workspace.action_state(action["id"]) == "requested"
    transcript = "\n".join(text for _who, text in record.transcript)
    assert "stays in your queue, unsent" in transcript
    assert "That is everything for now" in transcript


def test_offer_no_offers_the_next_item_by_name(workspace):
    workspace.seed_follow_up()
    second = state_db.create_pending_action(
        workspace._config,
        "gmail.send",
        "demo",
        "jane@beta.example",
        {"to": "jane@beta.example", "subject": "Following up: Beta Ltd proposal",
         "body": "Hi Jane, checking in on the proposal."},
        summary="Follow up with Jane (Beta Ltd)",
    )
    _engine_obj, record = _call(
        workspace,
        ["Good", "No", "Yes, read it", "Yes, go ahead"],
    )
    transcript = "\n".join(text for _who, text in record.transcript)
    assert "One more thing needs you: Follow up with Jane (Beta Ltd)." in transcript
    assert len(record.sent) == 1
    assert record.sent[0]["to"] == "jane@beta.example"
    assert list(record.audit) == [second["id"]]


def test_offer_unclear_twice_presents_the_item_anyway(workspace):
    workspace.seed_follow_up()
    engine = _engine(workspace)
    engine.start(owner_confirmed=True)
    engine.hear("Good, thanks")
    first = engine.hear("Hmm")
    assert "Want me to read it?" in " ".join(first.say)
    second = engine.hear("Whatever")
    assert engine.state == "await_decision"
    assert "Say yes to approve it" in " ".join(second.say)


def test_morning_call_with_nothing_waiting_ends_after_the_brief(workspace):
    engine = _engine(workspace)
    engine.start(owner_confirmed=True)
    reply = engine.hear("Good, thanks")
    assert "Nothing is waiting for your approval." in reply.say
    assert engine.state == "done"


# -- the PIN still guards only the critical approval ---------------------------


def test_morning_critical_item_asks_for_pin_after_the_yes(workspace):
    workspace.seed_follow_up()
    gate = PinGate(hash_pin("4815"), audit=workspace.note_pin_audit)
    engine = _engine(workspace, pin_gate=gate)
    engine.start(owner_confirmed=True)
    engine.hear("Good, a bit rushed today")
    engine.hear("Yes, read it")
    engine.note_readback_delivered()  # the read-back turn played out
    asked = engine.hear("Yes, go ahead")
    assert [e.kind for e in asked.events] == ["pin_requested"]
    assert engine.state == "await_pin"
    # WP40: the PIN must be typed on the keypad — the right words
    # spoken aloud approve nothing.
    spoken = engine.hear(PIN_WORDS)
    assert [e.kind for e in spoken.events] == []
    assert workspace.sent == []
    result = engine.hear_pin("4815")
    decisions = [e for e in result.events if e.kind == "decision_made"]
    # The decision was recorded as PIN-verified, not a bare yes.
    assert decisions and decisions[0].data.get("pin") == "verified"
    approved = workspace.gateway.confirm(
        decisions[0].data["action_id"],
        "clear_yes",
        decisions[0].data.get("approver", engine.owner_name),
    )
    engine.on_approved(approved["id"])
    assert len(workspace.sent) == 1


# -- non-morning calls are untouched -------------------------------------------


def test_default_engine_opening_is_the_old_one(workspace):
    workspace.seed_follow_up()
    engine = ConversationEngine(
        workspace, assistant_name="Pal", business_name="Sample Co", owner_name="Demo Owner"
    )
    opening = engine.start(owner_confirmed=True)
    assert opening.say[0] == "Hello, this is Pal, your assistant from Sample Co."
    assert "Here is your morning brief." in opening.say
    assert "Want me to read it?" not in " ".join(opening.say)


# -- free mode: the morning section is in the prompt only for a morning call ---


def test_free_instructions_carry_the_script_for_a_morning_call():
    prompt = build_instructions(
        assistant_name="Pal",
        business_name="Sample Co",
        owner_name="Demo Owner",
        morning_call=True,
    )
    assert "The morning call" in prompt
    assert "Good morning, Demo Owner. How are you doing?" in prompt
    assert "problems first, then today's meetings" in prompt
    assert "do not greet again" in prompt
    assert "Want me to read it?" in prompt
    assert "unnamed" in prompt


def test_free_instructions_have_no_morning_section_by_default():
    prompt = build_instructions(
        assistant_name="Pal", business_name="Sample Co", owner_name="Demo Owner"
    )
    assert "The morning call" not in prompt


# -- the worker's recognition of the morning call --------------------------------


@pytest.mark.parametrize(
    "metadata,expected",
    [
        ('{"direction": "outbound", "reason": "scheduled morning brief", "to": "+15550101010"}', True),
        ('{"direction": "outbound", "reason": "urgent: invoice overdue", "to": "+15550101010"}', False),
        ('{"direction": "outbound", "reason": "item waiting for the owner: a draft", "to": "+15550101010"}', False),
        ('{"direction": "inbound", "reason": "scheduled morning brief"}', False),
        ('{"direction": "outbound"}', False),
        ("not json", False),
        (None, False),
        ("", False),
    ],
)
def test_is_morning_brief_call(metadata, expected):
    assert is_morning_brief_call(metadata) is expected
