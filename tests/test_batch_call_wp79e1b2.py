"""WP79e-1b-2: one routine run's reminders sent on a call with one yes and a
keypad PIN.

Real paths throughout: the real approval queue, the routines store, the
gateway's signed approval, the PIN gate with its counts, and the guarded
execute. The only stand-in is the bookkeeper's overdue list.
"""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "tests", ROOT / "shared" / "scripts", ROOT / "voice"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import state_db  # noqa: E402

from mwp_voice import batch_call as bc  # noqa: E402
from mwp_voice import routines as rt  # noqa: E402
from mwp_voice.pin_gate import PinGate, hash_pin  # noqa: E402

PIN = "135790"
UTC = timezone.utc
MADE = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
NOW = datetime(2026, 12, 21, 14, 5, tzinfo=UTC)
NY = rt.business_tz({"delivery": {"timezone": "America/New_York"}})
DRAFTS = (("9101", "Acme", 1200, "dana@acme.test"), ("9102", "Bloom", 450, "lee@bloom.test"),
          ("9103", "Cole", 300, "sam@cole.test"))


def inv(i, who, amount):
    return {"id": i, "counterparty": who, "amount": amount, "currency": "USD",
            "direction": "sent", "due_date": "2026-12-01", "days_overdue": 20}


@pytest.fixture()
def world(tmp_path, monkeypatch):
    """A routine whose last run drafted three reminders, and a phone call."""
    from mwp_voice import core_five
    from mwp_voice.foundation_bridge import VoiceBridge
    from mwp_voice.free_conversation import FreeCallState

    monkeypatch.setenv("CHIEF_OF_STAFF_HERMES_HOME", str(tmp_path / "standin-home"))
    for flag in ("MWP_ROUTINES", "MWP_ROUTINES_VOICE", bc.FLAG):
        monkeypatch.setenv(flag, "1")
    overdue = {d[0] for d in DRAFTS}
    monkeypatch.setattr(core_five, "collect_bookkeeper_detail",
                        lambda *a, **k: {"overdue": [{"id": i, "due_date": "2026-12-01"}
                                                     for i in sorted(overdue)]})
    with VoiceBridge.sample(tmp_path / "ws") as bridge:
        q = rt.StateDbChaseQueue(bridge.config, bridge.root, NOW.date())
        store = rt.RoutinesStore(bridge.root)
        made = store.create("chase_invoices", {"cadence": "weekly", "days": [0], "time": "09:00"},
                            now=MADE)
        _t, _p, run_id = store.claim(made["id"], NOW, NY)
        ids = [q.queue(inv(n, w, a), to, run_id) for n, w, a, to in DRAFTS]
        store.finish(made["id"], run_id, rt.RunResult("done", "", items=[
            {"id": i, "who": w, "amount": f"${a:,}"} for i, (_n, w, a, _to) in zip(ids, DRAFTS)]),
            now=NOW)
        gate = PinGate(hash_pin(PIN), audit=bridge.note_pin_audit)

        def call(**kw):
            kw.setdefault("pin_gate", gate)
            return FreeCallState(bridge, owner_name="Demo Owner", **kw)

        yield {"bridge": bridge, "ids": ids, "call": call, "gate": gate, "overdue": overdue,
               "run_id": run_id, "store": store, "routine_id": made["id"]}


def _text(out: str) -> str:
    assert out.startswith("Read this to the owner word for word"), out
    return out.split("\n", 1)[1]


def _states(w):
    return [w["bridge"].action_state(i) for i in w["ids"]]


def _heard_yes(state):
    text = _text(state.read_back_run())
    state.note_spoken(text)
    state.note_owner_utterance("send all three")
    return text


READBACK = ("Your Monday invoice chase drafted three reminders. "
            "First, Acme: $1,200.00, to dana@acme.test, subject Invoice 9101 payment reminder. "
            "Second, Bloom: $450.00, to lee@bloom.test, subject Invoice 9102 payment reminder. "
            "Third, Cole: $300.00, to sam@cole.test, subject Invoice 9103 payment reminder. "
            "Send all three?")


# -- the whole road ---------------------------------------------------------------------


def test_read_back_yes_pin_then_the_worker_sends_each(world):
    state = world["call"]()
    text = _text(state.read_back_run())
    assert text == READBACK
    assert _states(world) == ["requested"] * 3
    state.note_spoken(text)
    state.note_owner_utterance("send all three")
    assert state.take_announcements() == [
        "Type your PIN on your keypad, then press # to send all three. Don't say anything until "
        "you press #. Anything you say counts as a wrong try."]
    assert state.pin_pending_id.startswith("run:" + world["run_id"] + ":")
    assert _states(world) == ["requested"] * 3                    # nothing before the PIN
    state.note_pin_entry(PIN)
    assert _states(world) == ["approved"] * 3 and state.batch_ready()
    line = state.send_batch()
    assert line.startswith("Sent all three. Your invoice chase runs again Monday the ")
    assert _states(world) == ["executed"] * 3
    assert state.send_batch() == "" and not state.batch_ready()   # once


def test_audit_names_the_batch_on_each_draft(world):
    state = world["call"]()
    _heard_yes(state)
    state.note_pin_entry(PIN)
    for action_id in world["ids"]:
        action = state_db.get_pending_action(world["bridge"].config, action_id)
        assert "batch of 3" in str(action) and "keypad PIN verified" in str(action)


def test_one_and_two_drafts_read_their_own_words(world):
    world["overdue"].discard("9103")
    state = world["call"]()
    text = _text(state.read_back_run())
    assert "sam@cole.test" not in text                              # not overdue: left out
    assert text.endswith("Cole's invoice isn't overdue anymore, so I left that reminder out. "
                         "Send both?")
    world["overdue"].discard("9102")
    text = _text(state.read_back_run())
    assert text == ("Your Monday invoice chase drafted one reminder. Acme: $1,200.00, to "
                    "dana@acme.test, subject Invoice 9101 payment reminder. Bloom's and Cole's "
                    "invoices aren't overdue anymore, so I left those reminders out. Send it?")
    world["overdue"].discard("9101")
    assert state.read_back_run() == (
        "Say: \"Acme's, Bloom's and Cole's invoices aren't overdue anymore, so I left those "
        "reminders out.\"")
    world["overdue"].add("9101")
    state.note_spoken(text)
    state.note_owner_utterance("send it")
    assert "press # to send it." in state.take_announcements()[0]


# -- heard, and the exact yes -----------------------------------------------------------


def test_a_yes_over_the_list_or_a_paraphrase_does_nothing(world):
    state = world["call"]()
    text = _text(state.read_back_run())
    state.note_owner_utterance("yes")                              # before it played
    assert state.pin_pending_id is None and state.take_announcements() == []
    state.note_spoken(text, interrupted=True)                      # cut off
    state.note_owner_utterance("yes")
    assert state.pin_pending_id is None
    state.note_spoken(text.replace("dana@acme.test", "Dana"))      # paraphrased
    state.note_owner_utterance("yes")
    assert state.pin_pending_id is None
    state.note_spoken(text)
    state.note_owner_utterance("yes")
    assert state.pin_pending_id is not None


@pytest.mark.parametrize("words", ["yes but skip Cole", "yes, all except Bloom",
                                   "yes only Acme", "send both", "yes please send"])
def test_only_an_exact_yes_counts(world, words):
    state = world["call"]()
    text = _text(state.read_back_run())
    state.note_spoken(text)
    state.note_owner_utterance(words)
    assert state.pin_pending_id is None
    said = state.take_announcements()
    if "yes" in words.lower().split() or words.lower().startswith("yes"):
        assert said == ["I can send all three, or go one by one. Which?"]
    state.note_owner_utterance("yes")                              # still open: no re-read needed
    assert state.pin_pending_id is not None


def test_a_no_closes_the_list(world):
    state = world["call"]()
    text = _text(state.read_back_run())
    state.note_spoken(text)
    state.note_owner_utterance("no")
    state.note_owner_utterance("yes")
    assert state.pin_pending_id is None and _states(world) == ["requested"] * 3


def test_are_you_still_there_makes_the_list_unheard(world):
    state = world["call"]()
    text = _text(state.read_back_run())
    state.note_spoken(text)
    state.forget_readback_delivery()
    state.note_owner_utterance("yes")
    assert state.pin_pending_id is None


# -- the PIN ----------------------------------------------------------------------------


def test_a_spoken_pin_never_counts_and_burns_a_try_on_every_draft(world):
    state = world["call"]()
    _heard_yes(state)
    state.take_announcements()
    state.note_owner_utterance("one three five seven nine zero")
    assert _states(world) == ["requested"] * 3
    assert [world["gate"].attempts_for(i) for i in world["ids"]] == [1, 1, 1]
    state.note_pin_entry(PIN)
    assert _states(world) == ["approved"] * 3
    assert [world["gate"].attempts_for(i) for i in world["ids"]] == [0, 0, 0]


def test_three_wrong_pins_hold_every_draft_and_the_next_call_refuses(world):
    state = world["call"]()
    _heard_yes(state)
    state.take_announcements()
    state.note_pin_entry("0000")
    assert state.take_announcements() == [
        "That PIN didn't match. Type it again, then press #. You have 2 tries left."]
    state.note_pin_entry("1111")
    state.note_pin_entry("2222")
    assert state.take_announcements()[-1] == (
        "That PIN didn't match three times, so I've held all three. Nothing has gone out. "
        "You can clear the hold in the app.")
    assert state.pin_pending_id is None and _states(world) == ["requested"] * 3
    assert [world["gate"].attempts_for(i) for i in world["ids"]] == [3, 3, 3]
    again = state.read_back_run()
    assert "on hold after wrong PIN tries" in again                 # same call: never reopens
    fresh = world["call"](pin_gate=PinGate(hash_pin(PIN), audit=world["bridge"].note_pin_audit,
                                           store=None))
    fresh._pin_gate._attempts = dict(world["gate"]._attempts)      # counts persist across calls
    assert bc.held_line("Acme") in fresh.read_back_run()


def test_a_single_draft_already_held_refuses_the_batch(world):
    world["gate"]._attempts[world["ids"][2]] = 3
    out = world["call"]().read_back_run()
    assert out == f"Say: \"{bc.held_line('Cole')}\""


# -- refusals before any read-back ---------------------------------------------------------


def test_refusals_say_nothing_has_gone_out(world, monkeypatch):
    call = world["call"]
    assert call(pin_gate=PinGate(None)).read_back_run() == f"Say: \"{bc.NO_PIN}\""
    no_gate = world["call"]()
    no_gate._pin_gate = None
    assert no_gate.read_back_run() == f"Say: \"{bc.NO_GATE}\""
    assert call(keypad_available=False, in_app=True).read_back_run() == (
        "Say: \"Sending all three needs your PIN, and this call has no keypad. Tap Send all "
        "three in the app. Nothing goes out until you do.\"")
    monkeypatch.setattr(PinGate, "account_locked", lambda self: True)
    assert call().read_back_run() == f"Say: \"{bc.LOCKED}\""


def test_flag_off_and_unverified(world, monkeypatch):
    monkeypatch.delenv(bc.FLAG)
    assert world["call"]().read_back_run() == f"Say: \"{bc.FLAG_OFF}\""
    monkeypatch.setenv(bc.FLAG, "1")
    stranger = world["call"](caller_verified=False)
    assert not stranger.read_back_run().startswith("Read this")
    stranger.note_owner_utterance("yes")
    stranger.note_pin_entry(PIN)
    assert _states(world) == ["requested"] * 3


def test_more_than_five_on_a_call(world, monkeypatch):
    monkeypatch.setattr(bc, "CALL_MAX", 2)
    assert world["call"]().read_back_run() == (
        "Say: \"Your invoice chase drafted three reminders. That's too many to read out on a "
        "call. Tap Send all three in the app, or we can go one by one.\"")


def test_an_edited_draft_is_left_out_and_said(world):
    action = state_db.get_pending_action(world["bridge"].config, world["ids"][2])
    payload = dict(action["payload"], body="Hi Cole, pay up.")
    _set_payload(world, world["ids"][2], payload)
    text = _text(world["call"]().read_back_run())
    assert "sam@cole.test" not in text
    assert text.endswith("Cole's reminder was changed, so it isn't in this batch. I'll ask about "
                         "it on its own. Send both?")


def _set_payload(world, action_id, payload):
    """Change a queued draft behind the call's back."""
    import json

    with state_db._open_db(world["bridge"].config) as db:
        db.conn.execute("UPDATE pending_actions SET payload=? WHERE id=?",
                        (json.dumps(payload), action_id))
        db.conn.commit()


def test_nothing_waiting(world):
    for action_id in world["ids"]:
        world["bridge"].cancel(action_id)
    assert world["call"]().read_back_run() == f"Say: \"{bc.NOTHING}\""


# -- the list must not change between the read-back and the PIN ------------------------


def test_a_draft_approved_in_the_app_meanwhile_means_nothing_is_approved(world):
    state = world["call"]()
    _heard_yes(state)
    world["bridge"].gateway.confirm(world["ids"][0], "clear_yes", "app")
    state.note_pin_entry(PIN)
    assert bc.CHANGED in state.take_announcements()
    assert _states(world) == ["approved", "requested", "requested"]
    assert not state.batch_ready()


def test_a_draft_whose_address_changed_meanwhile_means_nothing_is_approved(world):
    state = world["call"]()
    _heard_yes(state)
    action = state_db.get_pending_action(world["bridge"].config, world["ids"][1])
    _set_payload(world, world["ids"][1], dict(action["payload"], to="lee@bloom-billing.test"))
    state.note_pin_entry(PIN)
    assert bc.CHANGED in state.take_announcements()
    assert _states(world) == ["requested"] * 3


def test_a_drop_after_the_pin_leaves_them_approved_and_unsent(world):
    state = world["call"]()
    _heard_yes(state)
    state.note_pin_entry(PIN)
    del state                                                      # the call ends here
    assert _states(world) == ["approved"] * 3


# -- one step at a time ---------------------------------------------------------------


def test_a_new_read_back_closes_the_batch_pin_step(world):
    state = world["call"]()
    _heard_yes(state)
    assert state.pin_pending_id is not None
    state.read_back(world["ids"][0])                               # the model reads one item
    assert state.pin_pending_id is None
    state.note_pin_entry(PIN)
    assert _states(world) == ["requested"] * 3 and not state.batch_ready()


def test_no_batch_while_a_single_items_pin_is_open(world):
    state = world["call"]()
    state._pin_pending_id = world["ids"][0]
    assert state.read_back_run() == f"Say: \"{bc.FINISH_FIRST}\""


def test_cancel_closes_the_batch(world):
    state = world["call"]()
    _heard_yes(state)
    state.cancel(world["ids"][1])
    state.note_pin_entry(PIN)
    assert world["bridge"].action_state(world["ids"][0]) == "requested"


# -- sends and what the owner hears ---------------------------------------------------


def test_partial_failure_line(world, monkeypatch):
    state = world["call"]()
    _heard_yes(state)
    state.note_pin_entry(PIN)
    real = world["bridge"].execute

    def flaky(action_id):
        out = real(action_id)
        if action_id == world["ids"][2]:
            from mwp_voice.foundation_bridge import ExecutionOutcome
            return ExecutionOutcome(False, "failed", "boom: stack trace")
        return out

    monkeypatch.setattr(world["bridge"], "execute", flaky)
    assert state.send_batch() == (
        "Sent two of three. Cole's may not have gone: the email service didn't confirm it. "
        "Check your Sent mail before trying again.")


def test_sent_lines():
    items = [{"id": str(k), "who": w} for k, w in enumerate(("Acme", "Bloom", "Cole"))]
    none = {str(k): (False, "") for k in range(3)}
    assert bc.sent_line(items, none) == (
        "I can't confirm any of the three went out: the email service didn't confirm it. Check "
        "your Sent mail before trying again.")
    mixed = {"0": (True, ""), "1": (False, bc.NOT_APPROVED), "2": (False, "")}
    assert bc.sent_line(items, mixed) == (
        "Sent one of three. Bloom's didn't go out: I couldn't approve it. Check it in the app. "
        "Cole's may not have gone: the email service didn't confirm it. Check your Sent mail "
        "before trying again.")
    unapproved = {str(k): (False, bc.NOT_APPROVED) for k in range(3)}
    assert bc.sent_line(items, unapproved) == (
        "Nothing went out. I couldn't approve them, so they're still in the app.")
    one = {"0": (True, ""), "1": (False, ""), "2": (False, "")}
    assert bc.sent_line(items, one).startswith("Sent one of three. Bloom's and Cole's may not "
                                               "have gone:")
    assert bc.sent_line(items[:1], {"0": (True, "")}, "Monday the 28th") == (
        "Sent it. Your invoice chase runs again Monday the 28th.")


def test_money_words():
    assert bc.money("USD 1,200.00") == ("$1,200.00", "1,200.00", "$")
    assert bc.money("EUR 50.00") == ("50.00 euros", "50.00", "euros")
    assert bc.money("JPY 900.00")[0] == "900.00 JPY"


# -- doors -------------------------------------------------------------------------------


def test_the_call_has_the_tool_and_slack_never_does():
    from mwp_voice.free_conversation import FreeCallState
    from mwp_voice.slack_chat import SLACK_TOOLS

    worker = (ROOT / "voice" / "mwp_voice" / "livekit_worker.py").read_text(encoding="utf-8")
    assert hasattr(FreeCallState, "read_back_run") and "async def read_back_run(self" in worker
    assert "read_back_run" not in SLACK_TOOLS
    assert "batch_ready()" in worker and "dtmf_buffer.reset()" in worker


def test_the_prompt_line_is_dark_until_the_flag(monkeypatch):
    for flag in ("MWP_ROUTINES", "MWP_ROUTINES_VOICE"):
        monkeypatch.setenv(flag, "1")
    monkeypatch.delenv(bc.FLAG, raising=False)
    assert bc.prompt_line() == ""
    monkeypatch.setenv(bc.FLAG, "1")
    assert "read_back_run" in bc.prompt_line() and "never read any digits" in bc.prompt_line()
    monkeypatch.delenv("MWP_ROUTINES_VOICE")
    assert bc.prompt_line() == ""


# -- review follow-ups -------------------------------------------------------------------


def test_heard_needs_the_whole_list_word_for_word(world):
    """A $200.00 inside $1,200.00, or swapped amounts, never pass as heard."""
    state = world["call"]()
    text = _text(state.read_back_run())
    swapped = text.replace("$1,200.00", "$X").replace("$450.00", "$1,200.00").replace(
        "$X", "$450.00")
    state.note_spoken(swapped)
    state.note_owner_utterance("send all three")
    assert state.pin_pending_id is None
    state.note_spoken("Before I start: " + text + " Take your time.")    # around it is fine
    state.note_owner_utterance("send all three")
    assert state.pin_pending_id is not None


def test_no_new_list_while_its_pin_step_is_open(world):
    state = world["call"]()
    _heard_yes(state)
    step = state.pin_pending_id
    assert state.read_back_run() == f"Say: \"{bc.FINISH_FIRST}\""
    assert state.pin_pending_id == step
    state.note_pin_entry(PIN)
    assert _states(world) == ["approved"] * 3


def test_each_pin_step_has_its_own_key(world):
    state = world["call"]()
    _heard_yes(state)
    first = state.pin_pending_id
    state.note_owner_utterance("no")
    _heard_yes(state)
    assert state.pin_pending_id != first


def test_speaking_during_the_pin_step_is_said_to_count(world):
    state = world["call"]()
    _heard_yes(state)
    state.take_announcements()
    state.note_owner_utterance("hang on")
    assert state.take_announcements() == [
        "That counts as a try, because I heard you speak. Type your PIN, then press #. You "
        "have 2 tries left."]
    state.note_owner_utterance("no")
    assert state.take_announcements() == ["Okay. Nothing has gone out."]


def test_a_refusal_partway_stops_and_the_rest_are_said_not_approved(world, monkeypatch):
    from mwp_voice.foundation_bridge import ApprovalRefused

    state = world["call"]()
    _heard_yes(state)
    real = world["bridge"].gateway.confirm

    def picky(action_id, *a, **k):
        if action_id == world["ids"][1]:
            raise ApprovalRefused("changed")
        return real(action_id, *a, **k)

    monkeypatch.setattr(world["bridge"].gateway, "confirm", picky)
    state.note_pin_entry(PIN)
    assert _states(world) == ["approved", "requested", "requested"]
    assert state.send_batch() == (
        "Sent one of three. Bloom's and Cole's didn't go out: I couldn't approve them. Check "
        "them in the app.")


def test_an_error_while_approving_is_never_silent(world, monkeypatch):
    state = world["call"]()
    _heard_yes(state)
    state.take_announcements()

    def broken(*a, **k):
        raise RuntimeError("database is locked")

    monkeypatch.setattr(world["bridge"].gateway, "confirm", broken)
    state.note_pin_entry(PIN)
    assert state.take_announcements() == [
        "Nothing went out. I couldn't approve them, so they're still in the app."]
    assert not state.batch_ready() and _states(world) == ["requested"] * 3


def test_an_error_after_some_approvals_still_sends_those(world, monkeypatch):
    state = world["call"]()
    _heard_yes(state)
    real = world["bridge"].gateway.confirm

    def dies(action_id, *a, **k):
        if action_id == world["ids"][2]:
            raise RuntimeError("database is locked")
        return real(action_id, *a, **k)

    monkeypatch.setattr(world["bridge"].gateway, "confirm", dies)
    state.note_pin_entry(PIN)
    assert state.batch_ready()
    assert state.send_batch() == (
        "Sent two of three. Cole's didn't go out: I couldn't approve it. Check it in the app.")


def test_an_edited_due_date_or_greeting_is_left_out(world):
    for k, change in ((0, ("2026-12-01", "2026-11-01")), (1, ("Hi Bloom,", "Hi there,"))):
        action = state_db.get_pending_action(world["bridge"].config, world["ids"][k])
        _set_payload(world, world["ids"][k],
                     dict(action["payload"], body=action["payload"]["body"].replace(*change)))
    text = _text(world["call"]().read_back_run())
    assert "dana@acme.test" not in text and "lee@bloom.test" not in text
    assert "Acme's and Bloom's reminders were changed" in text and text.endswith("Send it?")


def test_the_worker_runs_the_batch_off_the_audio_thread():
    worker = (ROOT / "voice" / "mwp_voice" / "livekit_worker.py").read_text(encoding="utf-8")
    assert "asyncio.to_thread(delivery_sink.note_pin_entry, digits)" in worker
    assert "batch_tasks.add(task)" in worker and 'startswith("run:")' in worker
