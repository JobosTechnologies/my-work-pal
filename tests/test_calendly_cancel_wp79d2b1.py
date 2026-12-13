"""WP79d-2b-1: cancelling one Calendly booking, after the owner's yes and PIN.

The booking is found in code by the guest's name or email and/or the day
and time, never an id the model typed. Calendly emails the guest and a
cancel can't be undone, so it is high risk (the PIN), destructive in the
guardrail, final on failure, and under its own switch (``calendly``).
Group and paid bookings are refused with nothing queued. Before the claim
the booking is read again: still active, still upcoming, at the same time
(a reschedule is a new booking), the same one guest, unpaid.
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "tests", ROOT / "shared" / "scripts", ROOT / "voice"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import composio_reads as cr  # noqa: E402
import composio_writes as cw  # noqa: E402
import state_db  # noqa: E402
from test_calendly_reads_wp79d2a import USER_URI, _event  # noqa: E402
from test_composio_writes_wp79b import (  # noqa: E402,F401 - shared fixtures
    ALL, _connect, _item, _ok, _yes, call, fake)
from test_composio_writes_wp79d1b2 import _route  # noqa: E402

SWITCHED = ALL + ",calendly"
TOOL = "CALENDLY_CANCEL_SCHEDULED_EVENT"
REASON = "I'm out sick that day. Sorry for the short notice."


def _at(zone, days, hour, minute=0):
    local = datetime.now(zone).replace(hour=hour, minute=minute, second=0, microsecond=0)
    return local + timedelta(days=days)


def _utc(moment):
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000000Z")


def _guest(name, email, status="active", payment=None):
    return {"name": name, "email": email, "status": status, "payment": payment,
            "uri": "https://api.calendly.com/scheduled_events/x/invitees/y"}


@pytest.fixture()
def cal(call, monkeypatch):
    """Four upcoming bookings: Dana's site walk, Rachel's consultation, a
    group workshop and a paid coaching session; one past booking."""
    bridge, state, fake = call
    monkeypatch.setenv("MWP_COMPOSIO_AUTH_CALENDLY", "ac_calendly01")
    monkeypatch.setenv(cw.FLAG, SWITCHED)
    monkeypatch.setattr(cr, "_USER_CACHE", {})
    _connect(bridge.root, fake, "calendly")
    zone = bridge.owner_timezone()
    when = {"walk": _at(zone, 3, 14), "consult": _at(zone, 4, 10),
            "workshop": _at(zone, 5, 11), "coaching": _at(zone, 6, 9),
            "past": _at(zone, -1, 9)}
    events = {
        "evt-walk-0001": _event("evt-walk-0001", "Site walk", _utc(when["walk"])),
        "evt-cons-0002": _event("evt-cons-0002", "Consultation", _utc(when["consult"])),
        "evt-work-0003": _event("evt-work-0003", "Workshop", _utc(when["workshop"]), guests=4),
        "evt-coac-0004": _event("evt-coac-0004", "Coaching", _utc(when["coaching"])),
        "evt-past-0005": _event("evt-past-0005", "Site walk", _utc(when["past"])),
    }
    guests = {
        "evt-walk-0001": [_guest("Dana Ruiz", "dana@example.com")],
        "evt-cons-0002": [_guest("Rachel Moss", "rachel@example.com")],
        "evt-work-0003": [_guest(f"Guest {n}", f"g{n}@example.com") for n in "ABCD"],
        "evt-coac-0004": [_guest("Paid Person", "paid@example.com",
                                 payment={"amount": 50.0, "currency": "USD"})],
        "evt-past-0005": [_guest("Dana Ruiz", "dana@example.com")],
    }
    fake.answers["CALENDLY_GET_USER"] = _ok({"resource": {"uri": USER_URI}})
    _route(fake, "CALENDLY_LIST_SCHEDULED_EVENTS",
           lambda args: _ok({"collection": list(events.values()),
                             "pagination": {"next_page_token": None}}))
    _route(fake, "CALENDLY_LIST_EVENT_INVITEES",
           lambda args: _ok({"collection": guests[args["uuid"]],
                             "pagination": {"next_page_token": None}}))
    _route(fake, "CALENDLY_GET_EVENT", lambda args: _ok({"resource": events[args["uuid"]]}))
    fake.answers[TOOL] = _ok({"resource": {"canceled_by": "Ada", "reason": REASON}})
    return bridge, state, fake, events, guests, when


def _queue(bridge, guest="Dana", day="", time="", reason=REASON):
    action = bridge.propose_booking_cancel(guest, day, time, reason)
    return action["id"], state_db.get_pending_action(bridge._config, action["id"])


def _run(bridge, state, action_id):
    state.read_back(action_id)
    _yes(bridge, state, action_id)
    return state.execute(action_id)


def _words(moment):
    return f"{moment.strftime('%A')}, {moment.strftime('%B')} {moment.day} at {cr.say_clock(moment)}"


# -- the switch -------------------------------------------------------------------------------


def test_dark_until_its_own_switch(cal, monkeypatch):
    bridge, state, fake, *_ = cal
    monkeypatch.setenv(cw.FLAG, ALL)
    assert not cw.type_on(cw.CANCEL)
    assert cw.CANCEL not in cw.offered(bridge._root)
    with pytest.raises(cw.WriteRefused, match="can't cancel Calendly bookings here yet"):
        bridge.propose_booking_cancel("Dana", "", "", "")
    monkeypatch.setenv(cw.FLAG, SWITCHED)
    assert cw.CANCEL in cw.offered(bridge._root)
    assert fake.executed(TOOL) == []


# -- proposing --------------------------------------------------------------------------------


def test_the_item_reads_back_who_when_the_email_and_no_undo_with_the_pin(cal):
    bridge, state, fake, events, guests, when = cal
    new, row = _queue(bridge)
    start = when["walk"]
    assert row["payload"] == {
        "account": "ca_calendly01", "uuid": "evt-walk-0001", "kind": "Site walk",
        "start": datetime.fromisoformat(row["payload"]["start"]).isoformat(),
        "guest": "Dana Ruiz", "guest_email": "dana@example.com", "reason": REASON}
    assert datetime.fromisoformat(row["payload"]["start"]) == start
    assert row["summary"] == f"Cancel Dana Ruiz's Site walk on {_words(start)} in Calendly"
    item = _item(bridge, new)
    assert item.risk_level == "high"
    assert item.readback() == (
        f"Cancel Dana Ruiz's Site walk on {_words(start)}? Calendly emails Dana Ruiz that it's "
        f"cancelled, with your reason: \"{REASON}\". Calendly also takes it off your linked "
        "calendar. It can't be undone; they'd have to book again. Cancel it?")
    assert item.card["rows"] == [
        ["Calendly booking", "Site walk"], ["When", _words(start)],
        ["Guest", "Dana Ruiz (dana@example.com)"], ["Reason sent to them", REASON],
        ["Calendly emails them", "Yes"]]
    assert "edit" not in item.card
    assert item.card["undo"].startswith("can't be undone.")
    assert fake.executed(TOOL) == []                      # nothing cancelled by proposing


def test_without_a_reason_it_says_so_plainly(cal):
    bridge, state, fake, *_ = cal
    new, row = _queue(bridge, reason="")
    text = _item(bridge, new).readback()
    assert "Calendly emails Dana Ruiz that it's cancelled. Calendly also takes it off" in text
    assert _item(bridge, new).card["rows"][3] == ["Reason sent to them", "None"]


def test_found_by_email_or_by_day_and_time(cal):
    bridge, state, fake, events, guests, when = cal
    _, row = _queue(bridge, guest="rachel@example.com")
    assert row["payload"]["uuid"] == "evt-cons-0002"
    walk = when["walk"]
    _, row = _queue(bridge, guest="", day=walk.date().isoformat(),
                    time=f"{walk.hour:02d}:{walk.minute:02d}")
    assert row["payload"]["uuid"] == "evt-walk-0001"


def test_two_matches_ask_which_and_queue_nothing(cal):
    bridge, state, fake, events, guests, when = cal
    later = when["walk"] + timedelta(days=7)
    events["evt-walk-0006"] = _event("evt-walk-0006", "Site walk", _utc(later))
    guests["evt-walk-0006"] = [_guest("Dana Ruiz", "dana@example.com")]
    with pytest.raises(cw.WriteRefused, match=r"2 bookings match: .*Which one\? Tell me the day "
                                               r"and time\."):
        bridge.propose_booking_cancel("Dana", "", "", "")
    assert state_db.list_pending_actions(bridge._config) == [] or all(
        a["type"] != cw.CANCEL for a in state_db.list_pending_actions(bridge._config))


@pytest.mark.parametrize("guest, words", [
    ("Guest A", "more than one guest. I can't cancel group bookings yet"),
    ("Paid Person", "paid for the Coaching. I can't cancel paid bookings yet"),
    ("Nobody Here", "I can't find an upcoming Calendly booking for Nobody Here in the next 30 "
                    "days, so nothing was cancelled."),
])
def test_group_paid_and_unknown_bookings_are_refused(cal, guest, words):
    bridge, *_ = cal
    with pytest.raises(cw.WriteRefused, match=words.replace(".", r"\.")):
        bridge.propose_booking_cancel(guest, "", "", "")


def test_a_named_day_reads_only_that_day(cal):
    bridge, state, fake, events, guests, when = cal
    walk = when["walk"]
    _queue(bridge, guest="Dana", day=walk.date().isoformat())
    sent = [c for c in fake.executed("CALENDLY_LIST_SCHEDULED_EVENTS")][-1]["arguments"]
    start = datetime.fromisoformat(sent["min_start_time"].replace("Z", "+00:00"))
    end = datetime.fromisoformat(sent["max_start_time"].replace("Z", "+00:00"))
    assert end - start == timedelta(days=1) and start <= walk < end
    # Without a day, the next 30 days.
    _queue(bridge, guest="Rachel")
    sent = [c for c in fake.executed("CALENDLY_LIST_SCHEDULED_EVENTS")][-1]["arguments"]
    span = (datetime.fromisoformat(sent["max_start_time"].replace("Z", "+00:00"))
            - datetime.fromisoformat(sent["min_start_time"].replace("Z", "+00:00")))
    assert span == timedelta(days=30)


def test_two_letters_never_pick_a_guest(cal):
    bridge, *_ = cal
    with pytest.raises(cw.WriteRefused, match="whose booking, or which day"):
        bridge.propose_booking_cancel("an", "", "", "")


def test_a_past_booking_is_never_offered(cal):
    bridge, state, fake, events, guests, when = cal
    past = when["past"]
    with pytest.raises(cw.WriteRefused, match="I can't find an upcoming Calendly booking"):
        bridge.propose_booking_cancel("Dana", past.date().isoformat(), "", "")


@pytest.mark.parametrize("args, words", [
    (("", "", "", ""), "whose booking, or which day"),
    (("Dana", "next friday", "", ""), "which day"),
    (("Dana", "", "2pm", ""), "what time"),
    (("Dana", "", "", "x" * 301), "keep it under 300"),
])
def test_unclear_words_are_asked_about(cal, args, words):
    bridge, *_ = cal
    with pytest.raises(cw.WriteRefused, match=words):
        bridge.propose_booking_cancel(*args)


# -- running ----------------------------------------------------------------------------------


def test_after_the_yes_only_that_booking_is_cancelled_with_the_reason(cal):
    bridge, state, fake, *_ = cal
    new, _ = _queue(bridge)
    said = _run(bridge, state, new)
    assert said.endswith("Cancelled. Calendly is emailing Dana Ruiz that the Site walk is off.")
    [sent] = fake.executed(TOOL)
    assert sent["arguments"] == {"event_uuid": "evt-walk-0001", "reason": REASON}
    assert sent["version"] == cr.CALENDLY_VERSION


def test_no_reason_sends_no_reason(cal):
    bridge, state, fake, *_ = cal
    new, _ = _queue(bridge, reason="")
    _run(bridge, state, new)
    assert fake.executed(TOOL)[0]["arguments"] == {"event_uuid": "evt-walk-0001"}


@pytest.mark.parametrize("change, said", [
    (lambda e, g, w: e["evt-walk-0001"].update(status="canceled"),
     "Dana Ruiz's Site walk is already cancelled in Calendly."),
    # A real reschedule: the old booking is cancelled and its guest row says so.
    (lambda e, g, w: (e["evt-walk-0001"].update(status="canceled"),
                      g["evt-walk-0001"][0].update(status="canceled", rescheduled=True)),
     "Dana Ruiz's Site walk was rescheduled in Calendly; it's a new booking now. Ask me again "
     "with the new time."),
    (lambda e, g, w: e["evt-walk-0001"].update(start_time=_utc(w["walk"] + timedelta(hours=1))),
     "Dana Ruiz's Site walk moved in Calendly since I read this back. Ask me again."),
    (lambda e, g, w: g["evt-walk-0001"].append(_guest("Plus One", "plus@example.com")),
     "The guests on Dana Ruiz's Site walk changed since I read this back. Ask me again."),
    (lambda e, g, w: g["evt-walk-0001"][0].update(payment={"amount": 10}),
     "Dana Ruiz's Site walk is paid, so cancel it in Calendly. Nothing was cancelled."),
])
def test_a_change_in_calendly_after_the_read_back_stops_it(cal, change, said):
    bridge, state, fake, events, guests, when = cal
    new, _ = _queue(bridge)
    change(events, guests, when)
    assert said in _run(bridge, state, new)
    assert fake.executed(TOOL) == []


def _check(bridge, payload):
    return cw.AppWriter(bridge._root, bridge._config).check({"type": cw.CANCEL,
                                                             "payload": payload})


def test_a_booking_that_already_started_is_left(cal):
    bridge, state, fake, events, guests, when = cal
    past = {"account": "ca_calendly01", "uuid": "evt-past-0005", "kind": "Site walk",
            "start": when["past"].isoformat(), "guest": "Dana Ruiz",
            "guest_email": "dana@example.com", "reason": ""}
    assert _check(bridge, past) == "Dana Ruiz's Site walk has already started, so I didn't cancel it."


@pytest.mark.parametrize("answer, said", [
    (lambda args: _ok({"weird": 1}), "Calendly answered in a way I can't read. Nothing was cancelled."),
    (lambda args: (500, {}), "I couldn't reach Calendly just now."),
])
def test_a_check_that_cannot_read_calendly_stops_it(cal, answer, said):
    bridge, state, fake, *_ = cal
    _, row = _queue(bridge)
    _route(fake, "CALENDLY_GET_EVENT", answer)
    assert _check(bridge, row["payload"]) == said
    assert fake.executed(TOOL) == []


def test_a_guest_list_that_cannot_be_read_stops_it(cal):
    bridge, state, fake, *_ = cal
    _, row = _queue(bridge)
    _route(fake, "CALENDLY_LIST_EVENT_INVITEES", lambda args: (500, {}))
    assert _check(bridge, row["payload"]) == "I couldn't reach Calendly just now."


def test_a_refused_key_is_nothing_happened_not_final(cal):
    bridge, state, fake, *_ = cal
    fake.answers[TOOL] = (401, {"error": {"message": "bad key"}})
    new, _ = _queue(bridge)
    said = _run(bridge, state, new)
    # Composio refused before running the tool: nothing happened, and it says so.
    assert said.endswith("It didn't go through. Nothing was cancelled.")
    assert "I couldn't confirm" not in said
    assert state_db.get_pending_action(bridge._config, new)["state"] != "executed"


def test_an_answer_that_never_came_is_checked_not_retried(cal):
    bridge, state, fake, *_ = cal
    fake.answers[TOOL] = TimeoutError("read timed out")
    new, _ = _queue(bridge)
    said = _run(bridge, state, new)
    assert "I couldn't confirm Dana Ruiz's Site walk was cancelled." in said
    assert state_db.get_pending_action(bridge._config, new)["state"] == "failed"
    assert state_db.final_on_failure(cw.CANCEL)


def test_switched_off_or_reconnected_after_the_yes_it_never_runs(cal, monkeypatch):
    bridge, state, fake, *_ = cal
    new, row = _queue(bridge)
    writer = cw.AppWriter(bridge._root, bridge._config)
    action = {"type": cw.CANCEL, "payload": row["payload"]}
    monkeypatch.setenv(cw.FLAG, ALL)
    assert writer.check(action) == "Changes in Calendly are switched off right now."
    monkeypatch.setenv(cw.FLAG, SWITCHED)
    moved = {**row["payload"], "account": "ca_calendly99"}
    assert writer.check({"type": cw.CANCEL, "payload": moved}) == (
        "Calendly was reconnected since you approved this. Ask me again.")
    assert fake.executed(TOOL) == []


GOOD = {"account": "ca_calendly01", "uuid": "evt-walk-0001", "kind": "Site walk",
        "start": "2026-12-18T14:00:00-05:00", "guest": "Dana Ruiz",
        "guest_email": "dana@example.com", "reason": ""}


@pytest.mark.parametrize("change", [
    {"uuid": "../x"}, {"uuid": "ab"}, {"start": "2026-12-18T14:00:00"}, {"start": "soon"},
    {"guest_email": "not-an-email"}, {"kind": ""}, {"kind": "x" * 61},
    {"reason": "x" * 301}, {"reason": "bell\a"}, {"guest": 5}, {"extra": "1"},
])
def test_a_cancel_in_another_shape_never_runs(change):
    assert cw.payload_problem(cw.CANCEL, GOOD) is None
    assert cw.payload_problem(cw.CANCEL, {**GOOD, **change}) is not None


# -- registration -----------------------------------------------------------------------------


def test_registered_with_the_pin_the_guardrail_and_its_own_switch():
    import action_risk
    import app_switches
    import web_auth
    import workspace_guardrails

    assert cw.CANCEL in action_risk.HIGH_RISK_TYPES
    assert cw.CANCEL in workspace_guardrails.WRITE_ACTIONS
    assert cw.CANCEL in workspace_guardrails.DESTRUCTIVE_ACTIONS
    assert cw.kind_of(cw.CANCEL) == "calendly"
    assert app_switches.KINDS["calendly"] == "calendly"
    assert app_switches.NOT_READY_UNTIL["calendly"] == "2026-12-28"
    assert "calendly" in web_auth.AuthService.SWITCH_KINDS
    assert cw.TOOLS[cw.CANCEL] == (TOOL, "20261210_00")


def test_the_call_slack_and_app_carry_it():
    from mwp_voice.free_conversation import FreeCallState
    from mwp_voice.slack_chat import SLACK_TOOLS, _PROPOSALS

    spec = SLACK_TOOLS["propose_booking_cancel"]["parameters"]
    assert set(spec["properties"]) == {"guest", "day", "time", "reason"}
    assert "propose_booking_cancel" in _PROPOSALS
    assert hasattr(FreeCallState, "propose_booking_cancel")
    worker = (ROOT / "voice" / "mwp_voice" / "livekit_worker.py").read_text(encoding="utf-8")
    assert "async def propose_booking_cancel(self, guest: str = \"\", day: str = \"\"" in worker
    html = (ROOT / "ui" / "app" / "index.html").read_text(encoding="utf-8")
    assert "'calendly.cancel': { approve: 'Approve and cancel booking', yes: 'Yes, cancel the booking'" in html
    assert "calendly: ['Booking cancellations'," in html


# -- the probe --------------------------------------------------------------------------------


def test_the_probe_cancels_only_with_both_flags(capsys):
    import probe_calendly_wp79d2 as probe

    assert probe.main(["--account", "ca_calendly01", "--user", "biz-test-1",
                       "--cancel-test-booking", "evt-walk-0001"]) == 2
    assert "Nothing was run" in capsys.readouterr().out
    assert probe.main(["--account", "ca_calendly01", "--user", "biz-test-1",
                       "--cancel-test-booking", "../x", "--this-is-a-test-account"]) == 2
