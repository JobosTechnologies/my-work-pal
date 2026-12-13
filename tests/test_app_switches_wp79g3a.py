"""WP79g-3a: the owner switches a kind of change on or off on a call or in Slack.

Turning on is done at once: it only widens what WorkPal may suggest, and every
change still waits for the owner's yes. Turning off with nothing waiting is
done at once too. Turning off with items waiting asks once, because those
cancellations can't be undone, and acts only on the owner's own clear yes
heard after the question (on a call, after it finished playing). The question
is kept on disk, one per channel, because Slack builds fresh state for every
message. A clear no drops it. Dark until
MWP_SWITCH_BY_VOICE=1 (with the owner layer on).
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "tests", ROOT / "shared" / "scripts", ROOT / "voice"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import app_switches as sw  # noqa: E402
import composio_writes as cw  # noqa: E402
import state_db  # noqa: E402
from test_composio_writes_wp79b import ALL, call, fake  # noqa: E402,F401
from test_composio_writes_wp79d1c3a import SWITCHED, _queue, qb  # noqa: E402,F401


@pytest.fixture()
def clock(monkeypatch):
    """A clock that moves on every read, so "after the question" is exact."""
    now = [1_800_000_000.0]

    def tick():
        now[0] += 1.0
        return now[0]

    monkeypatch.setattr(time, "time", tick)
    return now


@pytest.fixture()
def voice(qb, monkeypatch, clock):
    monkeypatch.setenv(sw.FLAG, "1")
    monkeypatch.setenv(sw.VOICE_FLAG, "1")
    bridge, state, fake, rows = qb
    return bridge, state


def _said(out):
    assert out.startswith("Say: \""), out
    return out[len("Say: \""):-1]


def _spoken(state, text="Turning off your note on QuickBooks invoices cancels 1 waiting change. "
            "Turn it off?"):
    """The call finished saying the question (the session's own record)."""
    state.note_spoken(text)


def _audit(root):
    return [json.loads(line) for line in
            (Path(root) / sw.AUDIT).read_text(encoding="utf-8").splitlines()]


def test_dark_until_its_own_flag(qb, monkeypatch):
    bridge, state, *_ = qb
    monkeypatch.setenv(sw.FLAG, "1")
    monkeypatch.delenv(sw.VOICE_FLAG, raising=False)
    assert _said(state.switch_app_change("quickbooks", "quickbooks_messages", False)) == (
        "I can't switch that here yet. You can do it in the WorkPal app: Settings, then "
        "Connected apps.")
    assert not sw.path(bridge.root).exists()
    from mwp_voice.app_reads import switches_line
    assert switches_line() == ""
    monkeypatch.setenv(sw.VOICE_FLAG, "1")
    assert "switch_app_change" in switches_line()
    assert "typed yes to that question is enough" in switches_line(slack=True)


def test_off_with_nothing_waiting_is_done_at_once(voice):
    bridge, state = voice
    assert _said(state.switch_app_change("quickbooks", "quickbooks_messages", False)) == (
        "Done. I've turned off your note on QuickBooks invoices. Nothing was waiting.")
    assert sw.read(bridge.root)["quickbooks_messages"]["on"] is False
    last = _audit(bridge.root)[-1]
    assert last["actor"] == "call" and last["via"] == "call"   # never a number or an id


def test_on_is_done_at_once_and_still_needs_a_yes_per_change(voice):
    bridge, state = voice
    sw.set_choice(bridge.root, "quickbooks_messages", False, "own_x")
    assert _said(state.switch_app_change("quickbooks", "quickbooks_messages", True)) == (
        "Done. I've turned on your note on QuickBooks invoices. I'll still ask before each "
        "one.")
    _, row = _queue(bridge)
    assert row["state"] == "requested"


def test_off_with_items_waiting_asks_once_then_needs_the_owners_own_yes(voice):
    bridge, state = voice
    waiting, _ = _queue(bridge)
    asked = state.switch_app_change("quickbooks", "quickbooks_messages", False)
    assert asked.startswith(
        "Ask: \"Turning off your note on QuickBooks invoices cancels 1 waiting change. "
        "Turn it off?\"")
    assert sw.read(bridge.root) == {}                               # nothing switched yet
    state.heard_owner("yes")                  # said over the question, before it finished
    assert "hadn't finished playing" in state.apply_app_switch()
    _spoken(state)
    assert "needs the owner's own clear yes" in state.apply_app_switch()   # no yes since
    state.heard_owner("hmm, maybe")
    assert "needs the owner's own clear yes" in state.apply_app_switch()
    state.heard_owner("yes")
    assert _said(state.apply_app_switch()) == (
        "Done. I've turned off your note on QuickBooks invoices. I cancelled the one "
        "waiting change.")
    row = state_db.get_pending_action(bridge._config, waiting)
    assert row["state"] == "cancelled"
    assert "nothing waiting to turn off" in state.apply_app_switch()   # taken once


def test_a_yes_heard_before_the_question_does_not_count(voice):
    bridge, state = voice
    _queue(bridge)
    state.heard_owner("yes")
    state.switch_app_change("quickbooks", "quickbooks_messages", False)
    _spoken(state)
    assert "needs the owner's own clear yes" in state.apply_app_switch()
    assert sw.read(bridge.root) == {}


def test_the_question_lapses_after_ten_minutes(voice, clock):
    bridge, state = voice
    _queue(bridge)
    state.switch_app_change("quickbooks", "quickbooks_messages", False)
    clock[0] += sw.HOLD_SECONDS + 5
    state.heard_owner("yes")
    assert "nothing waiting to turn off" in state.apply_app_switch()
    assert sw.read(bridge.root) == {}


def test_slack_keeps_the_question_between_messages(voice):
    from mwp_voice.free_conversation import FreeCallState

    bridge, call_state = voice
    _queue(bridge)

    def slack():
        one = FreeCallState(bridge, owner_name="Demo Owner", caller_verified=True,
                            keypad_available=False, in_app=False)
        one.brief_via = "slack"
        return one

    first = slack()
    first.heard_owner("turn off quickbooks messages")
    assert first.switch_app_change("quickbooks", "quickbooks_messages", False).startswith("Ask:")
    # A yes on a call never answers a question asked in Slack.
    call_state.heard_owner("yes")
    assert "nothing waiting to turn off" in call_state.apply_app_switch()
    second = slack()                       # the next Slack message: fresh state
    second.heard_owner("yes")
    assert _said(second.apply_app_switch()).startswith(
        "Done. I've turned off your note on QuickBooks invoices.")
    assert _audit(bridge.root)[-1]["via"] == "slack"


def test_the_replies_for_each_state(voice, monkeypatch):
    bridge, state = voice
    assert _said(state.switch_app_change("quickbooks", "quickbooks_customers", True)) == (
        "I can't turn on QuickBooks customer email updates yet. It's due the week of "
        "January 4.")
    assert _said(state.switch_app_change("hubspot", "hubspot_records", True)) == (
        "WorkPal has paused new HubSpot notes, tasks, contacts and deals for now. I've kept "
        "your setting for when it's back.")
    assert _said(state.switch_app_change("quickbooks", "quickbooks", True)) == (
        "That's already on.")
    assert _said(state.switch_app_change("quickbooks", "", False)) == (
        "Which one? I can switch QuickBooks invoice emails, new QuickBooks invoices and "
        "payments or your note on QuickBooks invoices.")
    # on must be a real true or false: never a guess.
    for bad in (None, "nope", 1):
        assert state.switch_app_change("quickbooks", "quickbooks_messages", bad) == (
            "Nothing was switched. Ask: \"Do you want it on or off?\"")
    assert sw.read(bridge.root) == {}


def test_an_unverified_caller_can_switch_nothing(voice):
    from mwp_voice.free_conversation import FreeCallState

    bridge, _ = voice
    stranger = FreeCallState(bridge, owner_name="Demo Owner", caller_verified=False)
    assert not stranger.switch_app_change("quickbooks", "quickbooks_messages", False).startswith(
        "Say: \"Done")
    assert not stranger.apply_app_switch().startswith("Say: \"Done")
    assert not sw.path(bridge.root).exists()


def test_the_cancelled_item_says_where_it_was_switched_off(voice):
    bridge, state = voice
    waiting, _ = _queue(bridge)
    state.switch_app_change("quickbooks", "quickbooks_messages", False)
    _spoken(state)
    state.heard_owner("yes")
    state.apply_app_switch()
    row = state_db.get_pending_action(bridge._config, waiting)
    assert cw.CANCEL_REASONS["call"] in json.dumps(row)
    assert "Settings" not in cw.CANCEL_REASONS["call"]


def test_an_interrupted_question_is_not_heard(voice):
    bridge, state = voice
    _queue(bridge)
    state.switch_app_change("quickbooks", "quickbooks_messages", False)
    state.note_spoken("Turning off your note on QuickBooks invoices cancels 1 waiting change. "
                      "Turn it off?", interrupted=True)
    state.heard_owner("yes")
    assert "hadn't finished playing" in state.apply_app_switch()
    assert sw.read(bridge.root) == {}


def test_a_no_drops_the_question(voice):
    bridge, state = voice
    _queue(bridge)
    state.switch_app_change("quickbooks", "quickbooks_messages", False)
    _spoken(state)
    state.heard_owner("no, leave it on")
    state.heard_owner("yes, send that invoice")        # a yes to something else
    assert "nothing waiting to turn off" in state.apply_app_switch()
    assert sw.read(bridge.root) == {}


def test_a_new_question_replaces_the_old_one_and_the_yes_acts_only_on_what_was_asked(voice):
    bridge, state = voice
    _queue(bridge)
    state.switch_app_change("quickbooks", "quickbooks_messages", False)
    _spoken(state)
    asked = sw.held(bridge.root, "call", time.time())
    # Another question arrives on this channel after the yes was checked.
    sw.hold(bridge.root, "quickbooks", "call", time.time(), heard=True)
    assert sw.take_hold(bridge.root, "call", time.time(), asked[1]) is None
    assert sw.read(bridge.root) == {}


def test_slack_and_a_call_each_keep_their_own_question(voice):
    bridge, state = voice
    sw.hold(bridge.root, "quickbooks_messages", "slack", time.time())
    sw.hold(bridge.root, "quickbooks", "call", time.time(), heard=False)
    assert sw.held(bridge.root, "slack", time.time())[0] == "quickbooks_messages"
    assert sw.held(bridge.root, "call", time.time())[0] == "quickbooks"
    with pytest.raises(sw.SwitchRefused):
        sw.hold_path(bridge.root, "../x")


def test_slack_cannot_switch_off_and_say_yes_in_the_same_message(voice):
    """The real Slack path: one message whose model calls switch then apply."""
    import asyncio

    from test_slack_wp70a import ScriptedModel

    from mwp_voice.slack_chat import SlackOwnerChat

    bridge, _ = voice
    waiting, _ = _queue(bridge)
    both = {"text": "", "calls": [
        {"id": "a", "name": "switch_app_change",
         "arguments": json.dumps({"app": "quickbooks", "change": "quickbooks_messages",
                                  "on": "false"})},          # a string "false" is off
        {"id": "b", "name": "apply_app_switch", "arguments": "{}"}]}
    chat = SlackOwnerChat(bridge, assistant_name="Pal", business_name="B", owner_name="Ada")
    model = ScriptedModel(both, {"text": "Asked.", "calls": []})
    asyncio.run(chat.answer("yes, turn off my note on QuickBooks invoices", model))
    tool_out = [m["content"] for m in model.seen[-1] if m.get("role") == "tool"]
    assert tool_out[0].startswith("Ask:") and "needs the owner's own clear yes" in tool_out[1]
    assert sw.read(bridge.root) == {}
    assert state_db.get_pending_action(bridge._config, waiting)["state"] == "requested"
    # The next message, a typed yes, answers it.
    nxt = SlackOwnerChat(bridge, assistant_name="Pal", business_name="B", owner_name="Ada")
    model2 = ScriptedModel({"text": "", "calls": [
        {"id": "c", "name": "apply_app_switch", "arguments": "{}"}]}, {"text": "Done.", "calls": []})
    asyncio.run(nxt.answer("yes", model2))
    assert sw.read(bridge.root)["quickbooks_messages"]["on"] is False
    row = state_db.get_pending_action(bridge._config, waiting)
    assert row["state"] == "cancelled" and cw.CANCEL_REASONS["slack"] in json.dumps(row)
