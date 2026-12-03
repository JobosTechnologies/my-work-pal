#!/usr/bin/env python3
"""WP57a — the owner's brief says real things, in the owner's timezone.

The call used to read the engine's 8-section report. These tests pin
the owner brief: a golden brief from made-up records, the owner's
timezone, the spoken cap, what is left out (answered, automated and
own mail; the queue, which the call offers next), privacy (no error
text, no addresses read aloud) and the fallbacks.
"""
from __future__ import annotations

import sys
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
for sub in ("shared/scripts", "skills/daily-briefing/scripts", "voice"):
    if str(PLUGIN_ROOT / sub) not in sys.path:
        sys.path.insert(0, str(PLUGIN_ROOT / sub))

from mwp_voice import owner_brief as ob  # noqa: E402

NY = ZoneInfo("America/New_York")
NOW = datetime(2026, 12, 3, 12, 30, tzinfo=timezone.utc)  # 7:30 AM New York
OPERATOR = "sam@samplebakery.example"

def briefing():
    return {
        "sources": {
            "calendar": {"status": "ok", "items": [
                {"id": "ev1", "title": "Q1 quote review", "start": "2026-12-03T19:00:00Z",
                 "attendees": [OPERATOR, "dana.ruiz@clientco.example"], "organizer": OPERATOR},
                {"id": "ev2", "title": "Supplier call", "start": "2026-12-03T16:30:00-05:00",
                 "attendees": ["lee@supplier.example"]},
                {"id": "ev3", "title": "Tomorrow thing", "start": "2026-12-04T15:00:00Z"},
                {"id": "ev4", "title": "Cancelled sync", "start": "2026-12-03T15:00:00Z", "status": "cancelled"},
            ]},
            "meetings": {"status": "ok", "items": [
                {"id": "ev1", "prep": {"threads": [
                    {"attendee": "dana.ruiz@clientco.example", "subject": "RE: FW: Quote for Q1 order #4471", "date": "2026-12-02T10:00:00Z"},
                ]}},
            ]},
            "gmail": {"status": "ok", "items": [
                {"name": "unread_priority", "query": "is:unread", "result": [
                    {"sender": "Dana Ruiz <dana.ruiz@clientco.example>", "subject": "Re: Quote for Q1 order", "threadId": "t1", "date": "2026-12-03T09:00:00Z"},
                    {"sender": "Dana Ruiz <dana.ruiz@clientco.example>", "subject": "Re: Quote for Q1 order", "threadId": "t1", "date": "2026-12-03T08:00:00Z"},
                    {"sender": "Lee Park <lee@supplier.example>", "subject": "Lease renewal terms", "threadId": "t2", "date": "2026-12-02T09:00:00Z"},
                    {"sender": "no-reply@shop.example", "subject": "Your receipt", "threadId": "t3", "date": "2026-12-03T07:00:00Z"},
                    {"sender": f"Sam <{OPERATOR}>", "subject": "note to self", "threadId": "t4", "date": "2026-12-03T06:00:00Z"},
                ]},
                {"name": "sent_followup", "query": f"from:{OPERATOR}", "result": [
                    {"sender": "Someone <x@y.example>", "subject": "should not appear", "threadId": "t9"},
                ]},
            ]},
        }
    }

def details():
    return {
        "bookkeeper": {"overdue": [
            {"id": "INV-7", "counterparty": "Patel Gems", "direction": "sent", "amount": 1200.0, "currency": "USD", "due_date": "2026-11-18", "days_overdue": 15},
            {"id": "BILL-2", "counterparty": "Flour Co", "direction": "received", "amount": 340.0, "currency": "USD", "due_date": "2026-11-30", "days_overdue": 3},
        ]},
        "deadlines": {"overdue": [], "due_soon": [{"name": "Sales tax filing", "due_date": "2026-12-04", "days_until": 1}]},
        "pipeline": {"stale": [{"id": "d1", "client_name": "Northwind", "stale_days": 9}]},
        "todos": {"open": []},
        "queue": [{"id": "a1", "summary": "Reply to Dana", "risk": "medium", "created_at": "2026-12-03"}],
    }


def _build(b=None, d=None, **kw):
    args = dict(
        briefing=briefing() if b is None else b,
        details=details() if d is None else d,
        now=NOW,
        tz=NY,
        first_name="Sam",
        operator=OPERATOR,
        sent_side=lambda name, query, op: "sent" in name,
    )
    args.update(kw)
    return ob.build(**args)


GOLDEN_SPOKEN = [
    "Good morning, Sam. Here's your Thursday.",
    "At 2 PM, Q1 quote review with Dana Ruiz. You still owe Dana a reply about quote for Q1 order.",
    "At 4:30 PM, supplier call with Lee Park. You still owe Lee a reply about lease renewal terms.",
    "Patel Gems owes you $1,200, 15 days late.",
    "You owe Flour Co $340, 3 days late.",
    "Northwind hasn't heard from you in 9 days.",
    "Your sales tax filing is due tomorrow.",
    "If you do one thing today: chase Patel Gems for $1,200.",
]


def test_golden_brief():
    brief = _build()
    assert brief["spoken"] == GOLDEN_SPOKEN
    assert brief["sentences"] == GOLDEN_SPOKEN[:-1] + [
        "One thing is waiting for your OK.",
        GOLDEN_SPOKEN[-1],
    ]
    assert brief["date"] == "2026-12-03"
    assert brief["timezone"] == "America/New_York"
    assert len(ob.text(brief).split()) <= ob.SPOKEN_WORD_CAP


def test_no_engine_telemetry_in_the_brief():
    said = ob.text(_build())
    for word in ("System health", "State safety", "classified", "0 mail", "urgent", "Notes up to date"):
        assert word not in said


def test_left_out_answered_automated_own_and_sent_side_mail():
    said = ob.text(_build())
    assert "receipt" not in said and "note to self" not in said
    assert "should not appear" not in said
    assert said.count("owe Dana a reply") == 1  # one per thread
    assert "need a reply" not in said  # both owed replies rode their meetings


def test_timezone_decides_today():
    # 03:00 UTC on Dec 4 is 10 PM Dec 3 in New York: still Thursday,
    # and a 9 PM New York event (02:00 UTC Dec 4) is today's.
    late = datetime(2026, 12, 4, 1, 0, tzinfo=timezone.utc)
    b = {"sources": {"calendar": {"status": "ok", "items": [
        {"id": "x", "title": "Late call", "start": "2026-12-04T02:00:00Z", "attendees": ["kim.lo@x.example"]},
    ]}}}
    brief = _build(b, {}, now=late)
    assert brief["spoken"][0] == "Good evening, Sam. Here's your Thursday."
    assert "At 9 PM, late call with Kim Lo." in brief["spoken"]
    # The same instant in Tokyo is Friday morning: the call is at 11 AM.
    tokyo = _build(b, {}, now=late, tz=ZoneInfo("Asia/Tokyo"))
    assert tokyo["spoken"][0].endswith("Friday.")
    assert "At 11 AM, late call with Kim Lo." in tokyo["spoken"]
    # And seen from New York a day earlier, it is tomorrow's, not today's.
    earlier = _build(b, {}, now=datetime(2026, 12, 2, 15, 0, tzinfo=timezone.utc))
    assert not any("Late call" in s for s in earlier["spoken"])


def test_graph_times_without_offset_are_utc():
    b = {"sources": {"calendar": {"status": "ok", "items": [
        {"id": "x", "title": "Standup", "start": "2026-12-03T14:00:00.0000000"},
    ]}}}
    assert "At 9 AM, standup." in _build(b, {})["spoken"]


def test_all_day_events():
    b = {"sources": {"calendar": {"status": "ok", "items": [
        {"id": "x", "title": "Trade show", "start": "2026-12-03"},
    ]}}}
    assert "All day today: trade show." in _build(b, {})["spoken"]


def test_nothing_at_all():
    brief = _build({"sources": {}}, {})
    assert brief["spoken"] == ["Good morning, Sam. Here's your Thursday.", ob.NOTHING]


def test_only_the_queue_leaves_the_offer_to_the_call():
    d = {"queue": [{"id": "a1", "summary": "Reply to Dana", "risk": "high", "created_at": "x"}]}
    brief = _build({"sources": {}}, d)
    assert brief["spoken"] == ["Good morning, Sam. Here's your Thursday."]
    assert "One thing is waiting for your OK." in brief["sentences"]
    assert any(s.startswith("If you do one thing today: give your OK") for s in brief["sentences"])


def test_collect_failure_is_one_plain_sentence():
    brief = _build(None, {}, briefing=None)
    assert brief["spoken"] == ["Good morning, Sam. Here's your Thursday.", ob.UNAVAILABLE]


def test_connection_problem_comes_right_after_the_greeting():
    line = "I couldn't read your email today, so I've left it out."
    brief = _build(connection_line=line, minor_lines=["PIN note."])
    assert brief["spoken"][1] == line
    assert brief["spoken"][-1] == "PIN note."


def test_spoken_cap_sends_the_rest_to_the_app():
    many = {"sources": {"calendar": {"status": "ok", "items": [
        {"id": f"e{i}", "title": f"Client meeting number {i}", "start": f"2026-12-03T{14 + i}:00:00Z",
         "attendees": [f"person.{chr(97 + i)}@x.example"]}
        for i in range(6)
    ]}}}
    brief = _build(many)
    assert "And three more meetings." in brief["spoken"]
    assert "The rest is in your app." in brief["spoken"]
    assert len(ob.text(brief).split()) <= ob.SPOKEN_WORD_CAP + 15
    assert sum(s.startswith("At ") for s in brief["sentences"]) == 6


def test_no_error_text_or_addresses_are_spoken():
    b = briefing()
    b["sources"]["drive"] = {"status": "unavailable", "items": [], "error": "NOT_AUTHENTICATED: /data/jobos/token.json"}
    b["sources"]["calendar"]["items"].append(
        {"id": "z", "title": "Call", "start": "2026-12-03T20:00:00Z", "attendees": ["info@vendor.example"]}
    )
    said = ob.text(_build(b)) + " ".join(_build(b)["sentences"])
    assert "NOT_AUTHENTICATED" not in said and "/data" not in said
    assert "@" not in said


@pytest.mark.parametrize("day,expected", [
    (date(2026, 12, 3), "today"),
    (date(2026, 12, 4), "tomorrow"),
    (date(2026, 12, 2), "yesterday"),
    (date(2026, 12, 7), "Monday"),
    (date(2026, 11, 30), "last Monday"),
    (date(2026, 12, 12), "December 12"),
])
def test_relative_day(day, expected):
    assert ob.relative_day(day, date(2026, 12, 3)) == expected


@pytest.mark.parametrize("amount,currency,expected", [
    (1200, "USD", "$1,200"),
    (1200.49, "USD", "$1,200"),
    (42.5, "USD", "$42.50"),
    (900, "EUR", "900 EUR"),
    ("x", "USD", ""),
])
def test_spoken_money(amount, currency, expected):
    assert ob.spoken_money(amount, currency) == expected


def test_helpers():
    assert ob.clean_topic("RE: FW: [EXT] Inv#4471 payment for the big order today") == "Inv payment for the big order"  # bare ticket numbers dropped
    assert ob.clean_topic("Re:") == ""
    assert ob.count_word(3) == "three" and ob.count_word(12) == "12"
    assert ob.spoken_time(datetime(2026, 1, 1, 0, 5)) == "12:05 AM"
    assert ob.person_name("info@x.example", {}) == ""
    assert ob.person_name("dana.ruiz@x.example", {}) == "Dana Ruiz"
    assert ob.person_name("dana@x.example", {"dana@x.example": "Dana R"}) == "Dana R"


def test_timezone_and_name_resolution():
    assert ob.owner_timezone({}, {"MWP_TIMEZONE": "America/Chicago"}).key == "America/Chicago"
    assert ob.owner_timezone({"delivery": {"timezone": "Europe/London"}}, {}).key == "Europe/London"
    assert ob.owner_timezone({}, {"MWP_TIMEZONE": "Not/AZone"}).key == ob.DEFAULT_TZ
    assert ob.owner_first_name({}, {"MWP_OWNER_NAME": "Sam Rivera"}) == "Sam"
    assert ob.owner_first_name({}, {}) == ""
    assert _build(first_name="")["spoken"][0] == "Good morning. Here's your Thursday."


def test_flag():
    assert ob.enabled({}) is True
    assert ob.enabled({"MWP_OWNER_BRIEF": "off"}) is False


def test_store_round_trip(tmp_path):
    brief = _build()
    ob.write_today(tmp_path, brief)
    assert ob.read_today(tmp_path) == brief
    assert ob.read_today(tmp_path / "missing") is None


def test_build_for_workspace_survives_a_failed_collect(tmp_path, monkeypatch):
    import daily_briefing

    def boom(path):
        raise RuntimeError("provider down")

    monkeypatch.setattr(daily_briefing, "collect", boom)
    brief = ob.build_for_workspace({}, tmp_path / "company.yaml", tmp_path, now=NOW, env={})
    assert brief["spoken"] == ["Good morning. Here's your Thursday.", ob.UNAVAILABLE]


# -- the call ----------------------------------------------------------------------


def _bridge(tmp_path):
    from mwp_voice.foundation_bridge import VoiceBridge

    fake = SimpleNamespace(_real=True, _config={}, _cfg_path=tmp_path / "company.yaml", _root=tmp_path)
    fake._owner_brief = lambda: VoiceBridge._owner_brief(fake)
    return lambda: VoiceBridge.morning_brief(fake)


def test_call_speaks_the_owner_brief_and_stores_it(tmp_path, monkeypatch):
    monkeypatch.delenv("MWP_OWNER_BRIEF", raising=False)
    brief = _build()
    monkeypatch.setattr(ob, "build_for_workspace", lambda *a, **k: brief)
    assert _bridge(tmp_path)() == ob.text(brief)
    assert ob.read_today(tmp_path) == brief


def test_call_fallback_is_plain_never_the_engine_report(tmp_path, monkeypatch):
    monkeypatch.delenv("MWP_OWNER_BRIEF", raising=False)

    def boom(*a, **k):
        raise RuntimeError("/data/jobos path and NOT_AUTHENTICATED")

    monkeypatch.setattr(ob, "build_for_workspace", boom)
    assert _bridge(tmp_path)() == ob.UNAVAILABLE


def test_replies_list_keeps_people_you_are_not_meeting():
    b = briefing()
    b["sources"]["calendar"]["items"] = []
    said = ob.text(_build(b))
    assert "Two emails need a reply: Dana Ruiz about quote for Q1 order, and Lee Park about lease renewal terms." in said


def test_known_names_keep_their_capitals():
    proper = {"patel", "northwind"}
    assert ob.soft_topic("Patel invoice", proper) == "Patel invoice"
    assert ob.soft_topic("Supplier call", proper) == "supplier call"
    assert ob.soft_topic("Q1 review", proper) == "Q1 review"
    assert ob.soft_topic("IRS letter", proper) == "IRS letter"
    assert ob._deadline_subject("Northwind renewal", proper) == "Northwind renewal"
    assert ob._deadline_subject("IRS payment", proper) == "IRS payment"
    assert ob._deadline_subject("Sales tax filing", proper) == "Your sales tax filing"


def test_spoken_connection_line_has_nothing_to_tap():
    told = ob.spoken_connection_line({"email": "reconnect"}, ["email"])
    assert told == ("I couldn't read your email this morning, so this may be missing "
                    "things. Our support team has been told.")
    untold = ob.spoken_connection_line({"email": "reconnect"}, [])
    assert untold.endswith("You can email support from the app.")
    assert "tap" not in told + untold and "@" not in told + untold
    assert "try again tomorrow" in ob.spoken_connection_line({"calendar": "retry"})
    assert ob.spoken_connection_line({}) is None
    brief = _build(connection_line="APP LINE", connection_spoken="CALL LINE")
    assert brief["spoken"][1] == "CALL LINE" and brief["sentences"][1] == "APP LINE"


# -- review fixes ------------------------------------------------------------------


def test_free_mode_model_gets_the_queue_and_one_thing_without_a_greeting():
    brief = _build()
    said = ob.model_text(brief)
    assert not said.startswith("Good")
    assert "One thing is waiting for your OK." in said
    assert said.endswith("If you do one thing today: chase Patel Gems for $1,200.")


def test_free_call_state_uses_the_model_text():
    from mwp_voice.free_conversation import FreeCallState

    class _Bridge:
        def morning_brief(self):
            return "SCRIPTED"

        def morning_brief_for_model(self):
            return "FOR MODEL"

    state = FreeCallState.__new__(FreeCallState)
    state._bridge = _Bridge()
    state._refused = lambda: None
    assert state.morning_brief() == "FOR MODEL"


def test_bridge_model_text_and_fallback(tmp_path, monkeypatch):
    from mwp_voice.foundation_bridge import VoiceBridge

    monkeypatch.delenv("MWP_OWNER_BRIEF", raising=False)
    brief = _build()
    monkeypatch.setattr(ob, "build_for_workspace", lambda *a, **k: brief)
    fake = SimpleNamespace(_real=True, _config={}, _cfg_path=tmp_path / "c.yaml", _root=tmp_path)
    fake._owner_brief = lambda: VoiceBridge._owner_brief(fake)
    assert VoiceBridge.morning_brief_for_model(fake) == ob.model_text(brief)

    def boom(*a, **k):
        raise RuntimeError("secret /data path")

    monkeypatch.setattr(ob, "build_for_workspace", boom)
    assert VoiceBridge.morning_brief_for_model(fake) == ob.UNAVAILABLE


def test_no_part_of_an_address_is_spoken():
    b = {"sources": {"gmail": {"status": "ok", "items": [{"name": "inbox", "query": "q", "result": [
        {"sender": "unknown", "subject": "(no subject)", "threadId": "a", "date": "3"},
        {"sender": "jsmith@acme.example", "subject": "Invoice", "threadId": "b", "date": "2"},
    ]}]}}}
    said = ob.text(_build(b, {}))
    assert "jsmith" not in said and "unknown" not in said and "no subject" not in said
    assert "Two emails need a reply: someone, and someone about invoice." in said


def test_promotions_and_newsletters_never_need_a_reply():
    b = {"sources": {"gmail": {"status": "ok", "items": [{"name": "inbox", "query": "q", "result": [
        {"sender": "Shop <hello@shop.example>", "subject": "20% off everything", "threadId": "a"},
        {"sender": "Brand <brand@shop.example>", "subject": "Sale", "threadId": "b",
         "labelIds": ["INBOX", "CATEGORY_PROMOTIONS"]},
        {"sender": "News <news@paper.example>", "subject": "Today", "threadId": "c"},
    ]}]}}}
    assert ob.text(_build(b, {})) == "Good morning, Sam. Here's your Thursday. " + ob.NOTHING
    assert ob.clean_topic("20% off everything") == "20% off everything"


def test_one_day_is_singular_and_capped_lists_point_to_the_app():
    d = {"bookkeeper": {"overdue": [
        {"id": f"I{i}", "counterparty": f"Client {chr(65 + i)}", "direction": "sent",
         "amount": 100 + i, "currency": "USD", "days_overdue": 1}
        for i in range(4)
    ]}}
    brief = _build({"sources": {}}, d)
    assert any("1 day late" in s for s in brief["spoken"])
    assert not any("1 days" in s for s in brief["sentences"])
    assert "The rest is in your app." in brief["spoken"]


def test_reply_owed_beyond_the_meeting_cap_stays_in_the_replies_list():
    b = {"sources": {
        "calendar": {"status": "ok", "items": [
            {"id": f"e{i}", "title": f"Meet {i}", "start": f"2026-12-03T{14 + i}:00:00Z",
             "attendees": [f"p.{chr(97 + i)}@x.example"]}
            for i in range(4)
        ]},
        "gmail": {"status": "ok", "items": [{"name": "inbox", "query": "q", "result": [
            {"sender": "P D <p.d@x.example>", "subject": "Question", "threadId": "t"},
        ]}]},
    }}
    said = ob.text(_build(b, {}))
    assert "P D is waiting on a reply about question." in said


def test_greeting_follows_the_time_of_day():
    afternoon = datetime(2026, 12, 3, 20, 0, tzinfo=timezone.utc)  # 3 PM New York
    assert _build({"sources": {}}, {}, now=afternoon)["spoken"][0] == "Good afternoon, Sam. Here's your Thursday."


def test_outlook_all_day_events_keep_their_date():
    from providers.m365_graph import M365GraphClient

    event = M365GraphClient._normalize_event({
        "id": "x", "subject": "Holiday", "isAllDay": True,
        "start": {"dateTime": "2026-12-03T00:00:00.0000000"},
        "end": {"dateTime": "2026-12-04T00:00:00.0000000"},
    })
    assert event["start"] == "2026-12-03"
    b = {"sources": {"calendar": {"status": "ok", "items": [event]}}}
    assert "All day today: holiday." in _build(b, {})["spoken"]


def test_store_is_owner_only_and_leaves_no_temp(tmp_path):
    import os
    import stat

    ob.write_today(tmp_path, _build())
    assert [p.name for p in tmp_path.iterdir()] == [ob.BRIEF_FILE]
    if os.name == "posix":
        assert stat.S_IMODE((tmp_path / ob.BRIEF_FILE).stat().st_mode) == 0o600


def test_build_for_workspace_on_a_real_sample_workspace(tmp_path, monkeypatch):
    # The real collect and the real core-five readers on the sample
    # workspace: no hand-built dicts.
    from mwp_voice.foundation_bridge import VoiceBridge

    monkeypatch.setenv("CHIEF_OF_STAFF_HERMES_HOME", str(tmp_path / "home"))
    with VoiceBridge.sample(tmp_path / "ws") as bridge:
        brief = ob.build_for_workspace(
            bridge.config, bridge.root / "company.yaml", bridge.root, now=NOW, env={}
        )
    assert brief["spoken"][0].startswith("Good ")
    assert brief["spoken"][1:] != [ob.UNAVAILABLE]
    said = " ".join(brief["sentences"])
    for bad in ("System health", "Traceback", "Error", "/", "\\\\", "@"):
        assert bad not in said, bad
