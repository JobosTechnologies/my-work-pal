"""WP79g-3a: the owner switches a kind of change on or off on a call or in Slack.

Turning on is done at once: it only widens what WorkPal may suggest, and every
change still waits for the owner's yes. Turning off with nothing waiting is
done at once too. Turning off with items waiting asks once, because those
cancellations can't be undone, and acts only on the owner's own clear yes
heard after the question. The question is kept on disk, one per channel,
because Slack builds fresh state for every message. Dark until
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


def _audit(root):
    return [json.loads(line) for line in
            (Path(root) / sw.AUDIT).read_text(encoding="utf-8").splitlines()]


def test_dark_until_its_own_flag(qb, monkeypatch):
    bridge, state, *_ = qb
    monkeypatch.setenv(sw.FLAG, "1")
    monkeypatch.delenv(sw.VOICE_FLAG, raising=False)
    assert _said(state.switch_app_change("quickbooks", "quickbooks_messages", False)) == (
        "I can't switch that here yet. You can switch it in the app: Settings, then "
        "Connected apps.")
    assert not sw.path(bridge.root).exists()
    from mwp_voice.app_reads import switches_line
    assert switches_line() == ""
    monkeypatch.setenv(sw.VOICE_FLAG, "1")
    assert "switch_app_change" in switches_line()
    assert "typed yes is enough" in switches_line(slack=True)


def test_off_with_nothing_waiting_is_done_at_once(voice):
    bridge, state = voice
    assert _said(state.switch_app_change("quickbooks", "quickbooks_messages", False)) == (
        "Done. Your message on an invoice is off. Nothing was waiting.")
    assert sw.read(bridge.root)["quickbooks_messages"]["on"] is False
    last = _audit(bridge.root)[-1]
    assert last["actor"] == "call" and last["via"] == "call"   # never a number or an id


def test_on_is_done_at_once_and_still_needs_a_yes_per_change(voice):
    bridge, state = voice
    sw.set_choice(bridge.root, "quickbooks_messages", False, "own_x")
    assert _said(state.switch_app_change("quickbooks", "quickbooks_messages", True)) == (
        "Done. Your message on an invoice is on. Each one still waits for your yes.")
    _, row = _queue(bridge)
    assert row["state"] == "requested"


def test_off_with_items_waiting_asks_once_then_needs_the_owners_own_yes(voice):
    bridge, state = voice
    waiting, _ = _queue(bridge)
    asked = state.switch_app_change("quickbooks", "quickbooks_messages", False)
    assert asked.startswith(
        "Ask: \"That cancels 1 waiting. Turn off Your message on an invoice?\"")
    assert sw.read(bridge.root) == {}                               # nothing switched yet
    assert "needs the owner's own clear yes" in state.apply_app_switch()   # no yes heard
    state.heard_owner("hmm, maybe")
    assert "needs the owner's own clear yes" in state.apply_app_switch()
    state.heard_owner("yes")
    assert _said(state.apply_app_switch()) == (
        "Done. Your message on an invoice is off. I cancelled the one waiting.")
    assert state_db.get_pending_action(bridge._config, waiting)["state"] == "cancelled"
    assert "nothing waiting to turn off" in state.apply_app_switch()   # taken once


def test_a_yes_heard_before_the_question_does_not_count(voice):
    bridge, state = voice
    _queue(bridge)
    state.heard_owner("yes")
    state.switch_app_change("quickbooks", "quickbooks_messages", False)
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
    assert _said(second.apply_app_switch()).startswith("Done. Your message on an invoice is off.")
    assert _audit(bridge.root)[-1]["via"] == "slack"


def test_the_replies_for_each_state(voice, monkeypatch):
    bridge, state = voice
    assert _said(state.switch_app_change("quickbooks", "quickbooks_customers", True)) == (
        "Customer email addresses isn't ready yet. It's due the week of January 4.")
    assert _said(state.switch_app_change("hubspot", "hubspot_records", True)) == (
        "WorkPal has paused New notes, tasks, contacts and deals for now. Your choice is kept.")
    assert _said(state.switch_app_change("quickbooks", "quickbooks", True)) == (
        "Email invoices to customers is already on.")
    assert _said(state.switch_app_change("quickbooks", "", False)) == (
        "Which one? For QuickBooks I can switch Email invoices to customers, New invoices "
        "and payments or Your message on an invoice.")


def test_an_unverified_caller_can_switch_nothing(voice):
    from mwp_voice.free_conversation import FreeCallState

    bridge, _ = voice
    stranger = FreeCallState(bridge, owner_name="Demo Owner", caller_verified=False)
    assert not stranger.switch_app_change("quickbooks", "quickbooks_messages", False).startswith(
        "Say: \"Done")
    assert not stranger.apply_app_switch().startswith("Say: \"Done")
    assert not sw.path(bridge.root).exists()
