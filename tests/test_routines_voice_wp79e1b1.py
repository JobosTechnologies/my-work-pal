"""WP79e-1b-1: routines on a call and in Slack.

Setting up, changing and removing a routine are asked back first and done
only on the owner's own clear yes heard after the question (on a call,
after it finished playing; in Slack, in a later message), within ten
minutes, with their own hold file per channel. Pause and resume are done
at once. Every change goes through the store the app uses. A routine only
drafts: nothing here approves or sends, and a typed yes in Slack confirms a
routine, never a send. Dark until MWP_ROUTINES_VOICE=1 with MWP_ROUTINES=1.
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

import state_db  # noqa: E402

from mwp_voice import routine_voice as rv  # noqa: E402
from mwp_voice import routines as rt  # noqa: E402

READBACK = ("Every Monday at 9 in the morning, I'll find unpaid invoices and draft a reminder "
            "for each. Nothing goes out until you say yes. Set that up?")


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
def call(tmp_path, monkeypatch):
    """The sample workspace and a verified owner's call. Routines need no
    connected app."""
    from mwp_voice.foundation_bridge import VoiceBridge
    from mwp_voice.free_conversation import FreeCallState

    monkeypatch.setenv("CHIEF_OF_STAFF_HERMES_HOME", str(tmp_path / "standin-home"))
    with VoiceBridge.sample(tmp_path / "ws") as bridge:
        yield bridge, FreeCallState(bridge, owner_name="Demo Owner"), None


@pytest.fixture()
def voice(call, monkeypatch, clock):
    bridge, state, fake = call
    monkeypatch.setenv(rt.FLAG, "1")
    monkeypatch.setenv(rv.VOICE_FLAG, "1")
    return bridge, state


def _said(out):
    assert out.startswith("Say: \""), out
    return out[len("Say: \""):-1]


def _asked(out):
    assert out.startswith("Ask exactly: \""), out
    return out[len("Ask exactly: \""):].split("\" Only after", 1)[0]


def _store(bridge):
    return rt.RoutinesStore(bridge.root)


def _set_up(state, cadence="weekly", time_="09:00", days="Monday", spoken=True, yes=True):
    asked = _asked(state.set_up_routine(cadence, time_, days))
    if spoken:
        state.note_spoken(asked)
    if yes:
        state.heard_owner("yes")
        return state.apply_routine()
    return asked


def _slack(bridge):
    from mwp_voice.free_conversation import FreeCallState

    one = FreeCallState(bridge, owner_name="Demo Owner", caller_verified=True,
                        keypad_available=False, in_app=False)
    one.brief_via = "slack"
    return one


# -- the flag ---------------------------------------------------------------------------------


def test_dark_until_its_own_flag(call, monkeypatch):
    bridge, state, _ = call
    monkeypatch.setenv(rt.FLAG, "1")
    monkeypatch.delenv(rv.VOICE_FLAG, raising=False)
    assert _said(state.set_up_routine("weekly", "09:00", "Monday")) == (
        "I can't change routines here yet. In the WorkPal app, go to Everyday jobs.")
    assert _said(state.pause_routine("")).startswith("I can't change routines here yet")
    assert rv.prompt_line() == ""
    monkeypatch.setenv(rv.VOICE_FLAG, "1")
    monkeypatch.delenv(rt.FLAG)                          # the routines flag is needed too
    assert not rv.on() and rv.prompt_line() == ""
    monkeypatch.setenv(rt.FLAG, "1")
    assert rv.on() and "set_up_routine" in rv.prompt_line()
    assert _store(bridge).all() == []


# -- setting up -------------------------------------------------------------------------------


def test_set_up_reads_back_then_needs_the_owners_own_yes_after_it_played(voice):
    bridge, state = voice
    asked = _asked(state.set_up_routine("weekly", "09:00", "Monday"))
    assert asked == READBACK
    assert _store(bridge).all() == []                                  # nothing yet
    state.heard_owner("yes")                     # said over the question, before it finished
    assert "hadn't finished playing" in state.apply_routine()
    state.note_spoken(asked)
    assert "needs the owner's own clear yes" in state.apply_routine()  # no yes since
    state.heard_owner("hmm, maybe")
    assert "needs the owner's own clear yes" in state.apply_routine()
    state.heard_owner("yes")
    said = _said(state.apply_routine())
    assert said.startswith("Done. First run Monday the ")
    [made] = _store(bridge).all()
    assert (made["cadence"], made["time"], made["days"], made["paused"]) == (
        "weekly", "09:00", [0], False)
    assert "no routine question" in state.apply_routine()              # taken once


def test_an_interrupted_question_is_not_heard(voice):
    bridge, state = voice
    asked = _asked(state.set_up_routine("weekly", "09:00", "Monday"))
    state.note_spoken(asked, interrupted=True)
    state.heard_owner("yes")
    assert "hadn't finished playing" in state.apply_routine()
    assert _store(bridge).all() == []


def test_a_yes_before_the_question_and_a_no_do_nothing(voice):
    bridge, state = voice
    state.heard_owner("yes")
    asked = _asked(state.set_up_routine("weekly", "09:00", "Monday"))
    state.note_spoken(asked)
    assert "needs the owner's own clear yes" in state.apply_routine()
    state.heard_owner("no")                                            # drops the question
    state.heard_owner("yes")
    assert "no routine question" in state.apply_routine()
    assert _store(bridge).all() == []


def test_the_question_lapses_after_ten_minutes(voice, clock):
    bridge, state = voice
    asked = _asked(state.set_up_routine("weekly", "09:00", "Monday"))
    state.note_spoken(asked)
    clock[0] += rv.HOLD_SECONDS + 5
    state.heard_owner("yes")
    assert "no routine question" in state.apply_routine()
    assert _store(bridge).all() == []


@pytest.mark.parametrize("args, words", [
    (("", "", ""), "How often: every day, weekdays, one day a week, or once a month?"),
    (("weekly", "09:00", ""), "Which day of the week?"),
    (("weekly", "", "Monday"), "What time on Mondays?"),
    (("weekly", "09:10", "Monday"), "I can do 9 or 9:15. Which one?"),
    (("every other week", "09:00", "Monday"),
     "I can't do every other week yet. Every Monday at 9 instead?"),
    (("weekly", "25:00", "Monday"), "What time? For example 9 in the morning."),
    (("weekly", "09:00", "Moonday"), "Which day of the week?"),
])
def test_unclear_schedules_are_asked_about_never_guessed(voice, args, words):
    bridge, state = voice
    out = state.set_up_routine(*args)
    assert out == f"Nothing changed. Ask or say: \"{words}\""
    assert not rv.hold_path(bridge.root, "call").exists()


@pytest.mark.parametrize("day, words", [
    ("31", "Not every month has a 31st. The 28th instead?"),
    ("29", "Not every month has a 29th. The 28th instead?"),
    ("0", "Which day of the month, from 1 to 28?"),
    ("", "Which day of the month, from 1 to 28?"),
])
def test_monthly_days_past_the_28th(voice, day, words):
    bridge, state = voice
    assert state.set_up_routine("monthly", "09:00", "", day) == (
        f"Nothing changed. Ask or say: \"{words}\"")


def test_other_cadences_read_back_in_the_apps_words(voice):
    bridge, state = voice
    assert _asked(state.set_up_routine("monthly", "13:30", "", "1")).startswith(
        "On the 1st of each month at 1:30 in the afternoon, I'll find unpaid invoices")
    assert _asked(state.set_up_routine("weekdays", "08:00")).startswith(
        "Every weekday at 8 in the morning,")
    assert _asked(state.set_up_routine("weekly", "09:00", "Mondays and Thursdays")).startswith(
        "Every Monday and Thursday at 9 in the morning,")


def test_the_same_schedule_twice_and_the_limit(voice, monkeypatch):
    bridge, state = voice
    assert _said(_set_up(state)).startswith("Done.")
    assert state.set_up_routine("weekly", "09:00", "Monday") == (
        "Nothing changed. Ask or say: \"I already chase your invoices on Mondays at 9.\"")
    monkeypatch.setattr(rt, "MAX_ROUTINES", 1)
    assert state.set_up_routine("weekly", "10:00", "Monday") == (
        "Nothing changed. Ask or say: \"You have one routines, the most I can keep. Remove one "
        "first, then ask me again.\"")


# -- pause, resume, remove, change ------------------------------------------------------------


def test_pause_and_resume_are_done_at_once(voice):
    bridge, state = voice
    _set_up(state)
    assert _said(state.pause_routine("")) == (
        "Paused. I won't chase invoices on Mondays until you resume it.")
    assert _store(bridge).all()[0]["paused"] is True
    assert _said(state.pause_routine("")) == "It's already paused."
    assert _said(state.resume_routine("")).startswith("Resumed. Next run Monday the ")
    assert _said(state.resume_routine("")) == "It's already running."


def test_remove_asks_first_and_keeps_the_drafts(voice):
    bridge, state = voice
    _set_up(state)
    asked = _asked(state.remove_routine(""))
    assert asked == ("Remove your Monday 9 AM invoice chase? Reminders it already drafted stay "
                     "in your approvals.")
    assert len(_store(bridge).all()) == 1
    state.note_spoken(asked)
    state.heard_owner("yes")
    assert _said(state.apply_routine()) == "Removed. I won't chase invoices on Mondays any more."
    assert _store(bridge).all() == []


def test_change_moves_it_in_place_same_id(voice):
    bridge, state = voice
    _set_up(state)
    [before] = _store(bridge).all()
    _store(bridge).set_paused(before["id"], True)
    asked = _asked(state.change_routine("Mondays at 9", "weekly", "10:00", "Tuesday"))
    assert asked == ("Move your invoice chase from Mondays at 9 to Tuesdays at 10 in the "
                     "morning?")
    state.note_spoken(asked)
    state.heard_owner("yes")
    assert _said(state.apply_routine()) == (
        "Done. It's still paused, so it won't run until you resume it.")
    [after] = _store(bridge).all()
    assert after["id"] == before["id"] and after["paused"] is True
    assert (after["cadence"], after["time"], after["days"]) == ("weekly", "10:00", [1])
    assert after["created_at"] == before["created_at"]
    assert (after["last_period"], after["last_run"]) == (before["last_period"],
                                                         before["last_run"])
    assert state.change_routine("", "weekly", "10:00", "Tuesday") == (
        "Nothing changed. Ask or say: \"It already runs Tuesdays at 10.\"")


def test_a_change_to_monthly_drops_the_weekly_days(voice):
    bridge, state = voice
    _set_up(state)
    asked = _asked(state.change_routine("", "monthly", "09:00", "", "1"))
    state.note_spoken(asked)
    state.heard_owner("yes")
    assert _said(state.apply_routine()).startswith("Done. Next run ")
    [after] = _store(bridge).all()
    assert "days" not in after and after["day_of_month"] == 1


def test_the_store_refuses_a_move_onto_another_routines_slot(voice):
    bridge, state = voice
    store = _store(bridge)
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc)
    a = store.create("chase_invoices", {"cadence": "weekly", "time": "09:00", "days": [0]}, now=now)
    store.create("chase_invoices", {"cadence": "weekly", "time": "10:00", "days": [1]}, now=now)
    with pytest.raises(rt.RoutineError) as exc:
        store.reschedule(a["id"], {"cadence": "weekly", "time": "10:00", "days": [1]}, now=now)
    assert exc.value.code == "same_schedule"
    assert state.change_routine("Mondays", "weekly", "10:00", "Tuesday") == (
        "Nothing changed. Ask or say: \"Another routine already chases your invoices on "
        "Tuesdays at 10.\"")


def test_which_one_when_there_are_several(voice):
    bridge, state = voice
    store = _store(bridge)
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc)
    store.create("chase_invoices", {"cadence": "weekly", "time": "09:00", "days": [0]}, now=now)
    store.create("chase_invoices", {"cadence": "monthly", "time": "09:00", "day_of_month": 1},
                 now=now)
    assert state.pause_routine("") == (
        "Nothing changed. Ask or say: \"Which one: Mondays at 9 or the 1st of each month at "
        "9?\"")
    assert _said(state.pause_routine("the monthly one")).startswith("Paused.")
    assert _said(state.pause_routine("Mondays at 9am")).startswith("Paused. I won't chase "
                                                                   "invoices on Mondays")
    for n in range(3):
        store.create("chase_invoices", {"cadence": "weekly", "time": f"1{n}:00", "days": [2]},
                     now=now)
    assert state.resume_routine("") == (
        "Nothing changed. Ask or say: \"You have five invoice chases. Which one? Tell me when "
        "it runs, like Mondays at 9.\"")
    assert state.resume_routine("Wednesdays") == (
        "Nothing changed. Ask or say: \"Which one: Wednesdays at 10, Wednesdays at 11, or "
        "Wednesdays at 12?\"")
    assert state.resume_routine("Fridays") == (
        "Nothing changed. Ask or say: \"I don't see that one. You have five invoice chases. "
        "Which one? Tell me when it runs, like Mondays at 9.\"")
    assert _said(state.resume_routine("the 1st")).startswith("Resumed.")


def test_a_morning_and_an_evening_chase_are_told_apart(voice):
    bridge, state = voice
    store = _store(bridge)
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc)
    store.create("chase_invoices", {"cadence": "weekly", "time": "09:00", "days": [0]}, now=now)
    store.create("chase_invoices", {"cadence": "weekly", "time": "21:00", "days": [0]}, now=now)
    assert state.pause_routine("Mondays at 9") == (
        "Nothing changed. Ask or say: \"Which one: Mondays at 9 in the morning or Mondays at "
        "9 in the evening?\"")
    assert _said(state.pause_routine("Mondays at 9pm")).startswith("Paused.")


def test_pause_says_drafts_are_still_waiting(voice, monkeypatch):
    bridge, state = voice
    _set_up(state)
    monkeypatch.setattr(rt, "waiting_items", lambda *a, **k: [{"id": "x"}, {"id": "y"}])
    assert _said(state.pause_routine("")).endswith("Its two reminders are still waiting for you.")


# -- Slack ------------------------------------------------------------------------------------


def test_slack_keeps_the_question_between_messages_and_a_call_yes_never_answers_it(voice):
    bridge, call_state = voice
    first = _slack(bridge)
    first.heard_owner("chase my invoices every Monday at 9")
    out = first.set_up_routine("weekly", "09:00", "Monday")
    assert _asked(out) == READBACK + " Reply yes to confirm."
    assert "yes" in first.apply_routine() and _store(bridge).all() == []   # same message
    call_state.heard_owner("yes")
    assert "no routine question" in call_state.apply_routine()
    second = _slack(bridge)                    # the next Slack message: fresh state
    second.heard_owner("yes")
    assert _said(second.apply_routine()).startswith("Done. First run Monday the ")
    assert len(_store(bridge).all()) == 1


def test_slack_and_a_call_each_keep_their_own_question_and_a_switch_question_survives(voice):
    import app_switches as sw

    bridge, call_state = voice
    sw.hold(bridge.root, "quickbooks_messages", "slack", time.time())
    _asked(call_state.set_up_routine("weekly", "09:00", "Monday"))
    _slack(bridge).set_up_routine("daily", "08:00")
    assert rv.held(bridge.root, "call", time.time())["schedule"]["cadence"] == "weekly"
    assert rv.held(bridge.root, "slack", time.time())["schedule"]["cadence"] == "daily"
    assert sw.held(bridge.root, "slack", time.time())[0] == "quickbooks_messages"


def test_a_yes_in_slack_never_approves_or_sends_anything(voice):
    """A draft waits in the queue. The typed yes sets up the routine; the
    draft stays waiting, and nothing is sent."""
    bridge, _ = voice
    action = state_db.create_pending_action(
        bridge._config, "gmail.send", "slack-test", "dana@example.com",
        {"to": "dana@example.com", "subject": "Invoice 1042", "body": "A reminder."},
        summary="Reminder to Dana")
    sent_before = list(getattr(bridge._mailbox, "sent", []))
    first = _slack(bridge)
    first.heard_owner("set up a Monday chase")
    first.set_up_routine("weekly", "09:00", "Monday")
    second = _slack(bridge)
    second.heard_owner("yes")
    assert _said(second.apply_routine()).startswith("Done.")
    assert state_db.get_pending_action(bridge._config, action["id"])["state"] == "requested"
    assert list(getattr(bridge._mailbox, "sent", [])) == sent_before


def test_slack_cannot_set_up_and_say_yes_in_the_same_message(voice):
    """The real Slack path: one message whose model calls set up then apply."""
    import asyncio

    from test_slack_wp70a import ScriptedModel

    from mwp_voice.slack_chat import SlackOwnerChat

    bridge, _ = voice
    both = {"text": "", "calls": [
        {"id": "a", "name": "set_up_routine",
         "arguments": json.dumps({"cadence": "weekly", "time": "09:00", "days": "Monday"})},
        {"id": "b", "name": "apply_routine", "arguments": "{}"}]}
    chat = SlackOwnerChat(bridge, assistant_name="Pal", business_name="B", owner_name="Ada")
    model = ScriptedModel(both, {"text": "Asked.", "calls": []})
    asyncio.run(chat.answer("yes, chase my invoices every Monday at 9", model))
    tool_out = [m["content"] for m in model.seen[-1] if m.get("role") == "tool"]
    assert tool_out[0].startswith("Ask exactly:") and "needs the owner's own clear yes" in tool_out[1]
    assert _store(bridge).all() == []
    nxt = SlackOwnerChat(bridge, assistant_name="Pal", business_name="B", owner_name="Ada")
    model2 = ScriptedModel({"text": "", "calls": [
        {"id": "c", "name": "apply_routine", "arguments": "{}"}]}, {"text": "Done.", "calls": []})
    asyncio.run(nxt.answer("yes", model2))
    assert len(_store(bridge).all()) == 1


def test_the_slack_prompt_says_slack_never_sends(voice):
    line = rv.prompt_line(slack=True)
    assert "I can't send from Slack. Open Approvals in the WorkPal app, or say yes on your " \
           "next call." in line
    assert "never approves or sends" in line


# -- doors and safety -------------------------------------------------------------------------


def test_an_unverified_caller_can_change_nothing(voice):
    from mwp_voice.free_conversation import FreeCallState

    bridge, state = voice
    _set_up(state)
    stranger = FreeCallState(bridge, owner_name="Demo Owner", caller_verified=False)
    for out in (stranger.set_up_routine("daily", "08:00"), stranger.pause_routine(""),
                stranger.remove_routine(""), stranger.apply_routine()):
        assert not out.startswith(("Say: \"Done", "Say: \"Paused", "Ask exactly"))
    assert _store(bridge).all()[0]["paused"] is False


def test_a_new_question_replaces_the_old_and_the_yes_acts_only_on_the_last(voice):
    bridge, state = voice
    _asked(state.set_up_routine("weekly", "09:00", "Monday"))
    asked = _asked(state.set_up_routine("daily", "08:00"))
    state.note_spoken(asked)
    state.heard_owner("yes")
    state.apply_routine()
    [made] = _store(bridge).all()
    assert made["cadence"] == "daily"


def test_a_bad_channel_or_a_tampered_hold_is_refused(voice):
    bridge, state = voice
    with pytest.raises(rv.Ask):
        rv.hold_path(bridge.root, "../x")
    rv.hold_path(bridge.root, "call").write_text(json.dumps(
        {"action": "send_all", "via": "call", "at": time.time(), "heard": True}), encoding="utf-8")
    state.heard_owner("yes")
    assert "no routine question" in state.apply_routine()


def test_the_call_slack_and_worker_carry_the_tools():
    from mwp_voice.free_conversation import FreeCallState
    from mwp_voice.slack_chat import SLACK_TOOLS

    names = ("set_up_routine", "change_routine", "remove_routine", "pause_routine",
             "resume_routine", "apply_routine")
    worker = (ROOT / "voice" / "mwp_voice" / "livekit_worker.py").read_text(encoding="utf-8")
    for name in names:
        assert hasattr(FreeCallState, name) and name in SLACK_TOOLS
        assert f"async def {name}(self" in worker
    assert set(SLACK_TOOLS["set_up_routine"]["parameters"]["properties"]) == {
        "cadence", "time", "days", "day_of_month"}


# -- code review follow-ups -------------------------------------------------------------------


def test_a_move_keeps_the_last_run_and_never_runs_twice_today(voice):
    from datetime import datetime, timezone

    bridge, _ = voice
    store = _store(bridge)
    tz = timezone.utc
    # Monday 2026-12-14. Made last week at 11; ran at 11 today.
    made = store.create("chase_invoices", {"cadence": "weekly", "time": "11:00", "days": [0]},
                        now=datetime(2026, 12, 7, 8, 0, tzinfo=tz))
    assert store.claim(made["id"], datetime(2026, 12, 14, 11, 0, tzinfo=tz), tz)
    noon = datetime(2026, 12, 14, 12, 0, tzinfo=tz)
    moved = store.reschedule(made["id"], {"cadence": "weekly", "time": "13:00", "days": [0]},
                             now=noon)
    assert moved["last_period"] == "2026-12-14"
    assert rt.due_period(moved, datetime(2026, 12, 14, 13, 30, tzinfo=tz), tz) is None


def test_a_move_to_a_slot_already_past_today_waits_for_next_week(voice):
    from datetime import date, datetime, timezone

    bridge, _ = voice
    store = _store(bridge)
    tz = timezone.utc
    made = store.create("chase_invoices", {"cadence": "weekly", "time": "11:00", "days": [0]},
                        now=datetime(2026, 12, 7, 8, 0, tzinfo=tz))
    ten = datetime(2026, 12, 14, 10, 0, tzinfo=tz)       # Monday, before the 11:00 run
    moved = store.reschedule(made["id"], {"cadence": "weekly", "time": "09:00", "days": [0]},
                             now=ten)
    assert rt.due_period(moved, ten, tz) is None
    assert rt.next_run(moved, ten, tz) == date(2026, 12, 21)
    later = store.reschedule(made["id"], {"cadence": "weekly", "time": "10:30", "days": [0]},
                             now=ten)                   # later today still runs today
    assert rt.next_run(later, ten, tz) == date(2026, 12, 14)
    assert rt.due_period(later, datetime(2026, 12, 14, 10, 45, tzinfo=tz), tz) == "2026-12-14"


def test_the_store_cleans_a_move_and_a_tampered_hold_cannot_inject_fields(voice):
    from datetime import datetime, timezone

    bridge, state = voice
    _set_up(state)
    [r] = _store(bridge).all()
    with pytest.raises(rt.RoutineError) as exc:
        _store(bridge).reschedule(r["id"], {"cadence": "weekly", "time": "nine", "days": [1]},
                                  now=datetime.now(timezone.utc))
    assert exc.value.code == "bad_schedule"
    asked = _asked(state.change_routine("", "weekly", "10:00", "Tuesday"))
    held = json.loads(rv.hold_path(bridge.root, "call").read_text(encoding="utf-8"))
    held["schedule"].update({"paused": True, "id": "r-evil", "last_period": "2099-01-01"})
    rv.hold_path(bridge.root, "call").write_text(json.dumps(held), encoding="utf-8")
    state.note_spoken(asked)
    state.heard_owner("yes")
    assert _said(state.apply_routine()).startswith("Done. Next run Tuesday")
    [after] = _store(bridge).all()
    assert (after["id"], after["paused"], after["last_period"]) == (r["id"], False, None)


def test_only_one_of_two_takers_gets_the_question(voice):
    import threading

    bridge, _ = voice
    now = time.time()
    rv.hold(bridge.root, "slack", {"action": "remove", "routine_id": "r-1", "text": "x"}, now,
            heard=True)
    at = rv.held(bridge.root, "slack", now)["at"]
    got, go = [], threading.Barrier(2)

    def taker():
        go.wait()
        got.append(rv.take(bridge.root, "slack", now, at))

    threads = [threading.Thread(target=taker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    # Never two winners. (On Windows a rename can lose to the other
    # thread's open handle, so both may come back empty: the safe side.)
    assert sum(x is not None for x in got) <= 1
    rv.hold(bridge.root, "slack", {"action": "remove", "routine_id": "r-1", "text": "x"}, now,
            heard=True)
    at = rv.held(bridge.root, "slack", now)["at"]
    assert rv.take(bridge.root, "slack", now, at) is not None      # one taker alone wins
    assert rv.take(bridge.root, "slack", now, at) is None          # and only once


def test_are_you_still_there_makes_the_question_unheard_again(voice):
    bridge, state = voice
    asked = _asked(state.set_up_routine("weekly", "09:00", "Monday"))
    state.note_spoken(asked)
    state.forget_readback_delivery()                    # "Are you still there?"
    state.heard_owner("yes")
    assert "hadn't finished playing" in state.apply_routine()
    state.note_spoken(asked)
    state.heard_owner("yes")
    assert _said(state.apply_routine()).startswith("Done.")


def test_one_routine_and_a_name_that_does_not_match_is_asked_about(voice):
    bridge, state = voice
    _set_up(state)
    assert state.pause_routine("my Tuesday one") == (
        "Nothing changed. Ask or say: \"I don't see that one. Your only invoice chase runs "
        "Mondays at 9.\"")
    assert _store(bridge).all()[0]["paused"] is False
    assert _said(state.pause_routine("the Monday one")).startswith("Paused.")
