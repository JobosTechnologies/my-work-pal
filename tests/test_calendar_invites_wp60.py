"""WP60: calendar invites as approved actions.

Covers the pure invite rules (times in the owner's zone, limits, the
spelled-out read-back), the guest lookup from mail, the Google OAuth
insert (Google sends the invites, Meet only for a remote meeting), the
M365 time conversion, and the whole road on the sample workspace:
propose -> read back -> yes -> execute, with the refusals that must
happen before anything is claimed.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "shared" / "scripts", ROOT / "skills" / "daily-briefing" / "scripts", ROOT / "voice"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from mwp_voice import calendar_invite as ci  # noqa: E402
from mwp_voice.foundation_bridge import VoiceBridge  # noqa: E402
from mwp_voice.free_conversation import FreeCallState, build_instructions  # noqa: E402

NY = ZoneInfo("America/New_York")
# Thursday, December 3, 2026, 7:31 AM in New York.
NOW = datetime(2026, 12, 3, 12, 31, tzinfo=timezone.utc)


def _plan(**kw):
    args = {"title": "Q1 quote review", "start": "2026-12-04T14:00", "tz": NY, "now": NOW}
    args.update(kw)
    return ci.plan_invite(**args)


# -- the invite rules ---------------------------------------------------------


def test_naive_time_is_the_owner_local_time_and_defaults_to_30_minutes():
    plan = _plan(guests=[{"name": "Dana Ruiz", "address": "Dana@RuizBuilders.example"}])
    payload = plan.payload()
    assert payload["start"] == "2026-12-04T14:00:00-05:00"
    assert payload["end"] == "2026-12-04T14:30:00-05:00"
    assert payload["timezone"] == "America/New_York"
    assert payload["attendees"] == ["dana@ruizbuilders.example"]
    assert payload["meet"] is True
    assert plan.summary() == "Invite Dana Ruiz: Q1 quote review"


def test_no_guests_is_a_calendar_entry_with_no_meet_link():
    plan = _plan()
    assert plan.payload()["meet"] is False
    assert plan.summary() == "Add to calendar: Q1 quote review"


def test_a_named_place_means_no_meet_link():
    plan = _plan(guests=["dana@ruizbuilders.example"], location="the Elm St site")
    assert plan.payload()["meet"] is False


@pytest.mark.parametrize(
    "kw, words",
    [
        ({"start": "2026-12-02T14:00"}, "already passed"),
        ({"start": "2027-06-01T14:00"}, "three months"),
        ({"minutes": 9 * 60}, "eight hours"),
        ({"end": "2026-12-04T13:00"}, "end after it starts"),
        ({"start": "2026-12-04"}, "day and a time"),
        ({"start": "next-ish"}, "day and a time"),
        ({"title": "  "}, "call the meeting"),
        ({"guests": ["not-an-address"]}, "doesn't look right"),
        ({"guests": [f"p{i}@x.example" for i in range(11)]}, "at most 10"),
    ],
)
def test_refusals_are_spoken_sentences(kw, words):
    with pytest.raises(ci.InviteRefused) as exc:
        _plan(**kw)
    assert words in str(exc.value)


def test_duplicate_guests_collapse_and_addresses_never_become_names():
    plan = _plan(guests=[
        {"name": "dana@x.example", "address": "dana@x.example"},
        "DANA@x.example",
    ])
    assert [g.as_dict() for g in plan.guests] == [{"address": "dana@x.example", "name": ""}]


def test_spell_address_spells_the_local_part_and_reads_the_domain():
    assert ci.spell_address("dana.r@ruizbuilders.com") == "d a n a dot r, at ruizbuilders dot com"


def test_readback_golden():
    payload = _plan(guests=[{"name": "Dana Ruiz", "address": "dana@ruizbuilders.com"}]).payload()
    assert ci.readback(payload, NOW) == (
        "To confirm: I'll put 'Q1 quote review' on your calendar tomorrow, "
        "Friday, December 4, from 2 to 2:30 PM, with a Google Meet link. "
        "Google will email an invite to Dana Ruiz: d a n a, at ruizbuilders dot com. "
        "Say yes to go ahead."
    )


def test_readback_without_guests_and_across_noon():
    payload = _plan(start="2026-12-08T11:30", minutes=60, location="the shop").payload()
    assert ci.readback(payload, NOW) == (
        "To confirm: I'll put 'Q1 quote review' on your calendar Tuesday, December 8, "
        "from 11:30 AM to 12:30 PM, at the shop. No one else is invited. "
        "Say yes to go ahead."
    )


def test_when_label_for_the_card():
    payload = _plan().payload()
    assert ci.when_label(payload) == "Fri, Dec 4 · 2:00–2:30 PM ET"
    sg = _plan(tz=ZoneInfo("Asia/Singapore"), start="2026-12-04T09:00", minutes=180).payload()
    assert ci.when_label(sg) == "Fri, Dec 4 · 9:00 AM–12:00 PM UTC+8"


def test_meeting_notes_item_with_no_time_cannot_run_or_be_read_back_as_valid():
    legacy = {"title": "Follow-up", "start": "", "end": "", "attendees": []}
    assert ci.payload_problem(legacy) == "it has no time set"
    assert ci.readback_marks(legacy) == []
    assert "can't be booked" in ci.readback(legacy, NOW)
    assert ci.card_fields(legacy)["problem"] == "it has no time set"
    assert ci.card_fields(legacy)["video"] == ""


def test_marks_need_title_time_and_every_spelled_address():
    payload = _plan(guests=["dana@ruizbuilders.com"]).payload()
    full = ci.readback(payload, NOW)
    marks = ci.readback_marks(payload)
    assert ci.marks_spoken(marks, full)
    assert ci.marks_spoken(marks, full.upper())
    assert not ci.marks_spoken(marks, full.replace("d a n a", "dana"))
    assert not ci.marks_spoken(marks, "I'll book your meeting with Dana tomorrow at 2.")


# -- the guest lookup ---------------------------------------------------------


MAIL = [
    {"from": "Dana Ruiz <dana@ruizbuilders.example>", "to": "Owner <owner@biz.example>"},
    {"from": "Owner <owner@biz.example>", "to": "Dana Ruiz <dana@ruizbuilders.example>"},
    {"from": "Dana Lee <dlee@other.example>", "to": "owner@biz.example"},
    {"from": "Dana's Alerts <no-reply@dana.example>", "to": "owner@biz.example"},
    {"from": "billing@danaco.example", "to": "owner@biz.example"},
    {"from": "dana.ruiz@personal.example", "to": "owner@biz.example"},
]


def test_find_guests_matches_names_and_local_parts_skips_robots_and_owner():
    matches = ci.find_guests("Dana Ruiz", MAIL, exclude=["owner@biz.example"])
    assert [(m.name, m.address, m.seen) for m in matches] == [
        ("Dana Ruiz", "dana@ruizbuilders.example", 2),
        ("", "dana.ruiz@personal.example", 1),
    ]
    assert [m.address for m in ci.find_guests("dana", MAIL)][:1] == ["dana@ruizbuilders.example"]
    assert ci.find_guests("owner", MAIL, exclude=["owner@biz.example"]) == []
    assert ci.find_guests("", MAIL) == []


def test_query_name_strips_search_operators():
    assert ci.safe_query_name('Dana" OR from:*@x.com') == "Dana OR from x com"


# -- Google: the owner's own sign-in -------------------------------------------


class _FakeApi:
    def __init__(self):
        self.calls = []

    def request(self, method, url, *, params=None, json_body=None, data=None, timeout=45):
        self.calls.append({"method": method, "url": url, "params": params, "body": json_body})
        return {"id": "evt1", "summary": json_body.get("summary"),
                "start": json_body.get("start"), "end": json_body.get("end"),
                "hangoutLink": "https://meet.google.com/abc-defg-hij"}


def test_google_cli_asks_google_to_send_invites_and_add_meet():
    import google_api

    api = _FakeApi()
    args = argparse.Namespace(
        summary="Q1", start="2026-12-04T14:00:00-05:00", end="2026-12-04T14:30:00-05:00",
        location=None, description=None, attendees="dana@x.example",
        send_updates="all", meet=True, timezone="America/New_York",
    )
    out = google_api.cmd_calendar_create(api, args)
    call = api.calls[0]
    assert call["method"] == "POST"
    assert call["params"] == {"sendUpdates": "all", "conferenceDataVersion": 1}
    assert call["body"]["attendees"] == [{"email": "dana@x.example"}]
    assert call["body"]["start"] == {"dateTime": "2026-12-04T14:00:00-05:00", "timeZone": "America/New_York"}
    assert call["body"]["conferenceData"]["createRequest"]["conferenceSolutionKey"] == {"type": "hangoutsMeet"}
    assert out["id"] == "evt1" and out["hangoutLink"]


def test_google_cli_old_callers_keep_the_silent_insert():
    import google_api

    api = _FakeApi()
    args = argparse.Namespace(
        summary="Q1", start="2026-12-04T14:00:00Z", end="2026-12-04T15:00:00Z",
        location=None, description=None, attendees=None,
    )
    google_api.cmd_calendar_create(api, args)
    assert api.calls[0]["params"] is None
    assert "conferenceData" not in api.calls[0]["body"]


def test_google_cli_parser_takes_the_new_flags():
    import google_api

    parser = google_api.build_parser() if hasattr(google_api, "build_parser") else None
    if parser is None:
        pytest.skip("google_api exposes no parser builder")
    args = parser.parse_args([
        "calendar", "create", "--summary", "S", "--start", "a", "--end", "b",
        "--send-updates", "all", "--meet", "--timezone", "America/New_York",
    ])
    assert (args.send_updates, args.meet, args.timezone) == ("all", True, "America/New_York")


@pytest.fixture()
def oauth_client(monkeypatch):
    from providers.google_workspace import GoogleWorkspaceClient

    monkeypatch.delenv("GOOGLE_SERVICE_ACCOUNT_PATH", raising=False)
    monkeypatch.setenv("CHIEF_OF_STAFF_AUTO_APPROVE", "1")  # test-only: the guard is not under test here
    with patch("providers.google_workspace._find_google_api_script", return_value=Path("/fake/google_api.py")):
        yield GoogleWorkspaceClient({
            "google": {"account_alias": "pilot"},
            "integrations": {"workspace": {"provider": "google_api"}},
            "paths": {"project_root": "/tmp/test-google"},
        })


def _event_json():
    return json.dumps({"id": "evt1", "htmlLink": "https://calendar.example/evt1",
                       "hangoutLink": "https://meet.google.com/abc", "start": "s", "end": "e"})


def test_oauth_path_without_service_account_sends_invites_with_meet(oauth_client):
    with patch.object(oauth_client, "_run", return_value=(0, _event_json(), "")) as run:
        result = oauth_client.calendar_create(
            "Q1", "2026-12-04T14:00:00-05:00", "2026-12-04T14:30:00-05:00",
            attendees=["dana@x.example"], timezone="America/New_York",
        )
    cmd = run.call_args.args[0]
    assert "--send-updates=all" in cmd
    assert "--meet" in cmd
    assert "--attendees=dana@x.example" in cmd
    assert "--timezone=America/New_York" in cmd
    assert result["success"] is True
    assert result["data"]["id"] == "evt1"
    assert result["data"]["invite_sent_to"] == ["dana@x.example"]


def test_oauth_path_with_a_place_has_no_meet_and_no_guests_sends_nothing(oauth_client):
    with patch.object(oauth_client, "_run", return_value=(0, _event_json(), "")) as run:
        oauth_client.calendar_create(
            "Site visit", "2026-12-04T14:00:00-05:00", "2026-12-04T15:00:00-05:00",
            location="Elm St",
        )
    cmd = run.call_args.args[0]
    assert "--meet" not in cmd
    assert "--location=Elm St" in cmd
    assert "--send-updates=none" in cmd


def test_oauth_insert_failure_raises_with_the_reason(oauth_client):
    with patch.object(oauth_client, "_run", return_value=(1, "", "NOT_AUTHENTICATED: token revoked")):
        with pytest.raises(RuntimeError) as exc:
            oauth_client.calendar_create("Q1", "2026-12-04T14:00:00-05:00", "2026-12-04T14:30:00-05:00")
    assert "Calendar events.insert failed" in str(exc.value)
    assert "NOT_AUTHENTICATED" in str(exc.value)


# -- M365: an offset time goes over as real UTC -------------------------------


def test_graph_datetime_converts_offsets_to_utc():
    from providers.m365_graph import _graph_datetime

    assert _graph_datetime("2026-12-04T14:00:00-05:00") == "2026-12-04T19:00:00"
    assert _graph_datetime("2026-12-04T14:00:00Z") == "2026-12-04T14:00:00"
    assert _graph_datetime("2026-12-04") == "2026-12-04T10:00:00"


# -- the prompt knows what day it is -----------------------------------------


def test_prompt_carries_the_owner_local_date_and_the_lookup_rule():
    text = build_instructions(
        assistant_name="WorkPal", business_name="Biz", owner_name="Sam", now=NOW, tz=NY,
    )
    assert "It is Thursday, December 3, 2026, 7:31 AM (America/New_York)." in text
    assert "find_contact" in text and "Never make up or guess an" in text


# -- the whole road on the sample workspace -----------------------------------


@pytest.fixture()
def call(tmp_path, monkeypatch):
    monkeypatch.setenv("CHIEF_OF_STAFF_HERMES_HOME", str(tmp_path / "standin-home"))
    with VoiceBridge.sample(tmp_path / "ws") as bridge:
        yield bridge, FreeCallState(bridge, owner_name="Demo Owner")


def _tomorrow_2pm(bridge) -> str:
    tz = bridge.owner_timezone()
    day = (datetime.now(tz) + timedelta(days=1)).date()
    return f"{day.isoformat()}T14:00"


def test_propose_reads_back_then_yes_books_through_the_guarded_path(call):
    bridge, state = call
    reply = state.propose_calendar_invite(
        "Quote review", _tomorrow_2pm(bridge), 30, "Dana Ruiz <dana@ruizbuilders.example>",
    )
    assert "Proposed, not booked" in reply
    assert "d a n a, at ruizbuilders dot example" in reply
    action_id = state.pending_readback_id
    assert bridge.action_state(action_id) == "requested"
    item = next(i for i in bridge.queue_items() if i.action_id == action_id)
    assert item.kind == "calendar" and item.risk_level == "high"
    assert item.to is None  # never read as an email

    # A paraphrase does not deliver the read-back; the exact one does.
    assert not state.note_spoken("Booking Dana for tomorrow at two.")
    assert state.note_spoken(item.readback())
    assert state.note_owner_utterance("Yes, go ahead") == action_id
    done = state.execute(action_id)
    assert "It's on your calendar, and Google sent Dana Ruiz the invite." in done
    assert bridge.action_state(action_id) == "executed"
    event = bridge._mailbox.events[-1]
    assert event["attendees"] == ["dana@ruizbuilders.example"]
    # Booked in the workspace's own zone (the sample business is in Singapore).
    offset = datetime.now(bridge.owner_timezone()).strftime("%z")
    assert event["start"].endswith(f"T14:00:00{offset[:3]}:{offset[3:]}")


def test_refused_proposal_queues_nothing(call):
    bridge, state = call
    before = len(bridge.queue_items())
    reply = state.propose_calendar_invite("Q", "2020-01-01T14:00")
    assert reply.startswith("Nothing was queued.") and "already passed" in reply
    assert len(bridge.queue_items()) == before


def test_legacy_item_with_no_time_is_refused_before_claim(call):
    import state_db

    bridge, state = call
    action = state_db.create_pending_action(
        bridge._config, "calendar.create", "demo", "Follow-up",
        {"title": "Follow-up", "start": "", "end": "", "attendees": []},
        summary="Follow-up meeting",
    )
    assert bridge.action_problem(action["id"]) == "it has no time set"
    item = next(i for i in bridge.queue_items() if i.action_id == action["id"])
    assert "can't be booked" in item.readback()
    assert not item.readback_spoken_in(item.readback())  # so never approvable on a call
    bridge.gateway.confirm(action["id"], "clear_yes", "owner")
    outcome = bridge.execute(action["id"])
    assert (outcome.ok, outcome.stage) == (False, "invalid")
    assert bridge.action_state(action["id"]) == "approved"  # nothing claimed
    assert bridge._mailbox.events == []


def test_unknown_action_type_is_refused_before_claim(call):
    import state_db

    bridge, _ = call
    action = state_db.create_pending_action(
        bridge._config, "calendar.update", "demo", "evt1", {"event_id": "evt1"}, summary="Move it",
    )
    bridge.gateway.confirm(action["id"], "clear_yes", "owner")
    outcome = bridge.execute(action["id"])
    assert (outcome.ok, outcome.stage) == (False, "unsupported")
    assert bridge.action_state(action["id"]) == "approved"


def test_failure_after_the_provider_was_called_is_final_and_says_check(call):
    bridge, state = call
    state.propose_calendar_invite("Q", _tomorrow_2pm(bridge), 30, "dana@x.example")
    action_id = state.pending_readback_id
    bridge.gateway.confirm(action_id, "clear_yes", "owner")

    def boom(*a, **k):
        raise TimeoutError("read timed out")

    with patch.object(bridge._mailbox, "calendar_create", side_effect=boom):
        outcome = bridge.execute(action_id)
    assert outcome.ok is False
    assert outcome.message.startswith("I couldn't confirm that went through.")
    assert bridge.action_state(action_id) == "failed"
    again = bridge.execute(action_id)  # never re-run
    assert again.stage == "not_approved"


def test_find_contact_tool_never_picks_between_two_people(call, monkeypatch):
    bridge, state = call
    two = [ci.GuestMatch("Dana Ruiz", "dana@ruizbuilders.example", 3),
           ci.GuestMatch("Dana Lee", "dlee@other.example", 1)]
    monkeypatch.setattr(bridge, "find_guests", lambda name: two)
    reply = state.find_contact("Dana")
    assert "Ask the owner which one" in reply and "ruizbuilders.example" in reply
    monkeypatch.setattr(bridge, "find_guests", lambda name: [])
    assert "Do not guess one" in state.find_contact("Dana")
    monkeypatch.setattr(bridge, "find_guests", lambda name: two[:1])
    assert "Dana Ruiz <dana@ruizbuilders.example>" in state.find_contact("Dana")


def test_app_queue_carries_the_calendar_fields(call):
    from mwp_voice.workspace_api import WorkspaceApiService

    bridge, state = call
    state.propose_calendar_invite("Q", _tomorrow_2pm(bridge), 30, "Dana Ruiz <dana@x.example>")
    api = WorkspaceApiService(bridge)
    status, data = api.queue()
    assert status == 200
    item = next(i for i in data["items"] if i["kind"] == "calendar")
    assert item["when"].endswith("2:00–2:30 PM UTC+8")
    assert item["guests"] == [{"address": "dana@x.example", "name": "Dana Ruiz"}]
    assert item["video"] == "Google Meet" and item["problem"] == ""


def test_app_refuses_to_approve_an_invite_that_can_never_run(call):
    import state_db
    from mwp_voice.workspace_api import WorkspaceApiService

    bridge, _ = call
    action = state_db.create_pending_action(
        bridge._config, "calendar.create", "demo", "Follow-up",
        {"title": "Follow-up", "start": "", "end": "", "attendees": []},
        summary="Follow-up meeting",
    )
    api = WorkspaceApiService(bridge)
    status, data = api.approve(action["id"], {"readback_confirmed": True, "pin": "123456"})
    assert status == 409 and data["error"] == "not_runnable"
    assert data["detail"] == "it has no time set"
    assert bridge.action_state(action["id"]) == "requested"  # never approved, never claimed
    status, data = api.queue()
    legacy = next(i for i in data["items"] if i["id"] == action["id"])
    assert legacy["kind"] == "calendar" and legacy["problem"] == "it has no time set"


# -- code review fixes --------------------------------------------------------


def test_the_note_is_read_back_in_full_and_must_be_spoken():
    payload = _plan(
        guests=["dana@ruizbuilders.com"],
        description="Agenda: confirm the price and the Friday start",
    ).payload()
    text = ci.readback(payload, NOW)
    assert "The note on the invite says: Agenda: confirm the price and the Friday start." in text
    marks = ci.readback_marks(payload)
    assert ci.marks_spoken(marks, text)
    assert not ci.marks_spoken(marks, text.replace("confirm the price and ", ""))


def test_a_long_note_is_refused_on_the_call():
    with pytest.raises(ci.InviteRefused) as exc:
        _plan(description="x " * 200)
    assert "too long to read back" in str(exc.value)


def test_the_day_and_the_place_must_be_spoken():
    payload = _plan(location="the Elm St site").payload()
    text = ci.readback(payload, NOW)
    marks = ci.readback_marks(payload)
    assert ci.marks_spoken(marks, text)
    assert not ci.marks_spoken(marks, text.replace("December 4", "December 5"))
    assert not ci.marks_spoken(marks, text.replace(", at the Elm St site", ""))


def test_a_payload_without_a_zone_reads_in_the_owner_zone_not_the_server_zone():
    payload = _plan().payload()
    payload.pop("timezone")
    assert "from 2 to 2:30 PM" in ci.readback(payload, NOW, tz=NY)
    assert ci.when_label(payload, NY).endswith("PM ET")
    assert ci.when_label(payload).endswith("PM UTC")  # never the server's local zone


def test_outlook_has_no_meet_and_names_outlook():
    plan = _plan(guests=["dana@x.example"], vendor="Outlook", video=False)
    payload = plan.payload()
    assert payload["meet"] is False and payload["vendor"] == "Outlook"
    text = ci.readback(payload, NOW)
    assert "Google" not in text and "Outlook will email an invite" in text


def test_a_time_skipped_by_the_clock_change_is_refused():
    with pytest.raises(ci.InviteRefused) as exc:
        ci.plan_invite(title="Q", start="2027-03-14T02:30", tz=NY,
                       now=datetime(2027, 3, 1, tzinfo=timezone.utc))
    assert "clocks change" in str(exc.value)


def test_leading_dash_cannot_become_a_search_exclusion():
    assert ci.safe_query_name("-Dana") == "Dana"


def test_a_title_starting_with_a_dash_is_not_read_as_a_flag(oauth_client):
    with patch.object(oauth_client, "_run", return_value=(0, _event_json(), "")) as run:
        oauth_client.calendar_create("-urgent", "2026-12-04T14:00:00-05:00", "2026-12-04T14:30:00-05:00")
    assert "--summary=-urgent" in run.call_args.args[0]


def test_google_cli_parses_equals_form_with_a_dash_value():
    import google_api

    args = google_api.build_parser().parse_args([
        "calendar", "create", "--summary=-urgent", "--start=a", "--end=b",
        "--send-updates=all", "--description=-x",
    ])
    assert (args.summary, args.description, args.send_updates) == ("-urgent", "-x", "all")


def test_owner_addresses_are_never_offered_as_guests(call):
    bridge, _ = call
    bridge._config.setdefault("user", {})["email"] = "Owner@Biz.example"
    mail = [{"from": "Owner Name <owner@biz.example>", "to": "Dana <dana@x.example>"}]
    with patch.object(bridge._mailbox, "mail_search", create=True, return_value=mail):
        assert bridge.find_guests("Owner") == []
        assert [m.address for m in bridge.find_guests("Dana")] == ["dana@x.example"]


def test_scripted_engine_does_not_call_an_invite_an_email(call):
    from mwp_voice.conversation import ConversationEngine

    bridge, state = call
    state.propose_calendar_invite("Q", _tomorrow_2pm(bridge), 30, "Dana <dana@x.example>")
    action_id = state.pending_readback_id
    engine = ConversationEngine(bridge, owner_name="Demo Owner")
    item = next(i for i in bridge.queue_items() if i.action_id == action_id)
    bridge.gateway.confirm(action_id, "clear_yes", "owner")
    engine._current = lambda: item
    said = " ".join(engine.on_approved(action_id).say)
    assert "email" not in said.lower() and "on your calendar" in said
