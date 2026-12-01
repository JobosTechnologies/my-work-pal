"""WP20 per-item follow-up calls: one spaced follow-up, cancelled by the app.

The owner's rules, proven against a fake clock with the call log as the
evidence: no answer (or a mailbox) schedules exactly one follow-up after
the gap; handling the item in the app cancels it silently; a follow-up
that lands in quiet hours waits until quiet hours end; two attempts per
item per day is the hard cap; an answered call schedules nothing.
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "shared" / "scripts", ROOT / "voice"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from mwp_voice.scheduler import (  # noqa: E402
    CallLog,
    CallSettings,
    OutboundPlanner,
    next_outside_quiet_hours,
)

ET = ZoneInfo("America/New_York")
ITEM = "action-123"


def _at(hour: int, minute: int = 0, *, day: int = 1) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=ET)


def _settings(**kw) -> CallSettings:
    base = dict(owner_name="Demo Owner", business_name="Sample Co")
    base.update(kw)
    return CallSettings(**base)


def _planner(tmp_path, **kw) -> OutboundPlanner:
    return OutboundPlanner(_settings(**kw), CallLog(tmp_path / "calls.jsonl"))


def _followup_entries(planner: OutboundPlanner, action: str) -> list[dict]:
    return [
        e
        for e in planner.log.entries()
        if e.get("kind") == "followup" and e.get("action") == action
    ]


def test_followup_defaults_are_the_owners_rules():
    settings = _settings()
    assert settings.followup_gap == timedelta(hours=2)
    assert settings.followup_daily_cap == 2


def test_no_answer_schedules_exactly_one_followup(tmp_path):
    planner = _planner(tmp_path)
    assert planner.plan_item_call(_at(10, 0), ITEM).action == "place"
    outcome = planner.record_item_call_outcome(_at(10, 1), ITEM, outcome="no_answer")
    assert outcome.action == "place"
    assert outcome.next_attempt_at == _at(12, 1)
    assert planner.pending_followup(ITEM) == _at(12, 1)
    assert len(_followup_entries(planner, "scheduled")) == 1


def test_voicemail_outcome_schedules_the_followup_and_is_logged(tmp_path):
    planner = _planner(tmp_path)
    planner.plan_item_call(_at(10, 0), ITEM)
    outcome = planner.record_item_call_outcome(_at(10, 2), ITEM, outcome="voicemail")
    assert outcome.next_attempt_at == _at(12, 2)
    kinds = [(e["kind"], e["action"]) for e in planner.log.entries()]
    assert ("item_call", "voicemail") in kinds
    # WP39: the voicemail text is fixed and generic — it never
    # carries the item's details (a mailbox is not a private channel).
    message = planner.voicemail_message()
    assert "Demo Owner" in message and "Sample Co" in message
    assert "A quote approval is waiting." not in message
    assert "open the app or call back" in message


def test_answered_call_schedules_nothing(tmp_path):
    planner = _planner(tmp_path)
    planner.plan_item_call(_at(10, 0), ITEM)
    outcome = planner.record_item_call_outcome(_at(10, 3), ITEM, outcome="answered")
    assert outcome.action == "stop" and outcome.reason == "answered"
    assert planner.pending_followup(ITEM) is None
    assert _followup_entries(planner, "scheduled") == []


def test_followup_cancelled_when_the_item_is_resolved_first(tmp_path):
    planner = _planner(tmp_path)
    planner.plan_item_call(_at(10, 0), ITEM)
    planner.record_item_call_outcome(_at(10, 1), ITEM, outcome="no_answer")
    # The owner opens the app and handles the item before 12:01.
    decision = planner.plan_followup(_at(12, 1), ITEM, item_pending=False)
    assert decision.action == "stop"
    assert "cancelled" in decision.reason
    assert len(_followup_entries(planner, "cancel")) == 1
    assert _followup_entries(planner, "place") == []
    assert planner.pending_followup(ITEM) is None


def test_followup_places_when_the_item_is_still_waiting(tmp_path):
    planner = _planner(tmp_path)
    planner.plan_item_call(_at(10, 0), ITEM)
    planner.record_item_call_outcome(_at(10, 1), ITEM, outcome="no_answer")
    early = planner.plan_followup(_at(11, 0), ITEM, item_pending=True)
    assert early.action == "hold" and early.next_attempt_at == _at(12, 1)
    due = planner.plan_followup(_at(12, 1), ITEM, item_pending=True)
    assert due.action == "place"
    assert planner.pending_followup(ITEM) is None  # consumed by the place


def test_followup_deferred_out_of_quiet_hours(tmp_path):
    planner = _planner(tmp_path)
    planner.plan_item_call(_at(20, 0), ITEM)
    outcome = planner.record_item_call_outcome(_at(20, 5), ITEM, outcome="no_answer")
    # 20:05 + 2h = 22:05, inside quiet hours (21:00-07:00): waits for 07:00.
    assert outcome.next_attempt_at == _at(7, 0, day=2)
    assert planner.pending_followup(ITEM) == _at(7, 0, day=2)
    placed = planner.plan_followup(_at(7, 0, day=2), ITEM, item_pending=True)
    assert placed.action == "place"


def test_followup_coming_due_in_quiet_hours_waits(tmp_path):
    planner = _planner(tmp_path, followup_gap=timedelta(minutes=30))
    planner.plan_item_call(_at(20, 20), ITEM)
    planner.record_item_call_outcome(_at(20, 25), ITEM, outcome="no_answer")
    assert planner.pending_followup(ITEM) == _at(20, 55)  # due before quiet hours
    # The driver only gets to it at 21:05, inside quiet hours: it waits.
    held = planner.plan_followup(_at(21, 5), ITEM, item_pending=True)
    assert held.action == "hold"
    assert held.next_attempt_at == _at(7, 0, day=2)
    placed = planner.plan_followup(_at(7, 0, day=2), ITEM, item_pending=True)
    assert placed.action == "place"


def test_daily_cap_stops_a_third_attempt(tmp_path):
    planner = _planner(tmp_path)
    planner.plan_item_call(_at(10, 0), ITEM)
    planner.record_item_call_outcome(_at(10, 1), ITEM, outcome="no_answer")
    assert planner.plan_followup(_at(12, 1), ITEM, item_pending=True).action == "place"
    second = planner.record_item_call_outcome(_at(12, 3), ITEM, outcome="no_answer")
    assert second.action == "stop"
    assert len(_followup_entries(planner, "scheduled")) == 1  # no second follow-up
    third = planner.plan_item_call(_at(14, 0), ITEM)
    assert third.action == "stop" and "cap" in third.reason
    attempts = planner.log.count_item_attempts(ITEM, _at(14, 0))
    assert attempts == 2


def test_followup_respects_the_daily_urgent_call_limit(tmp_path):
    planner = _planner(tmp_path, urgent_daily_limit=2)
    planner.plan_item_call(_at(10, 0), ITEM)  # attention call 1
    planner.record_item_call_outcome(_at(10, 1), ITEM, outcome="no_answer")
    planner.request_urgent_call(_at(11, 0), "a client is waiting")  # attention call 2
    held = planner.plan_followup(_at(12, 1), ITEM, item_pending=True)
    assert held.action == "hold" and "limit" in held.reason


def test_next_outside_quiet_hours_edges():
    settings = _settings()  # 21:00 - 07:00
    assert next_outside_quiet_hours(_at(12, 0), settings) == _at(12, 0)
    assert next_outside_quiet_hours(_at(22, 30), settings) == _at(7, 0, day=2)
    assert next_outside_quiet_hours(_at(6, 30), settings) == _at(7, 0)
    assert next_outside_quiet_hours(_at(7, 0), settings) == _at(7, 0)
