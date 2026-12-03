"""WP39: the call brain — scoring, batching, spacing, urgent triggers, AMD.

Unit-level versions of the agreed acceptance, all offline:

* the same email arriving 5 times produces at most one open call
  reason (dedup);
* two urgent items 4 minutes apart produce ONE batched call
  covering both;
* a top-priority item arising at 22:30 (quiet hours) is held and
  becomes the first item on the next morning's batch plan;
* voicemail detection → the generic message with no task details,
  the attempt recorded unanswered, exactly one follow-up scheduled;
* an item handled in the app cancels its follow-up (regression);
* spacing: a second warranted call inside the min gap is deferred,
  the deferral is in the decision log, and a restart still holds;
* scoring: an overdue deadline outscores a routine low-risk item,
  and the score parts are recorded on the decision entries;
* a failed dial cleans up the dispatched agent.
"""
from __future__ import annotations

import asyncio
import importlib.util
import sys
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "shared" / "scripts", ROOT / "voice"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from mwp_voice import amd  # noqa: E402
from mwp_voice.call_brain import (  # noqa: E402
    known_people_from_config,
    score_candidate,
    score_candidates,
)
from mwp_voice.scheduler import CallLog, CallSettings, OutboundPlanner  # noqa: E402
from mwp_voice.scheduler_driver import SchedulerDriver  # noqa: E402
from mwp_voice.voice_config import (  # noqa: E402
    OutboundConfig,
    call_rules_errors,
    resolve_call_rules,
)

ET = ZoneInfo("America/New_York")
PHONE = "+15550101010"
PROVISIONED = OutboundConfig(trunk_id="ST_test")


def _at(hour: int, minute: int = 0, *, day: int = 1) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=ET)


def _settings(**kw) -> CallSettings:
    base = dict(owner_name="Demo Owner", business_name="Sample Co")
    base.update(kw)
    return CallSettings(**base)


def _planner(tmp_path, **kw) -> OutboundPlanner:
    return OutboundPlanner(_settings(**kw), CallLog(tmp_path / "calls.jsonl"))


def _rules(**section):
    return resolve_call_rules(section or None)


def _score(candidate, *, now, rules=None, known_people=()):
    return score_candidate(
        candidate, now=now, rules=rules or _rules(), known_people=known_people
    )


# -- scoring ---------------------------------------------------------------------


def test_overdue_deadline_outscores_a_routine_low_risk_item():
    now = _at(10, 0)
    overdue = _score(
        {"id": "d1", "kind": "deadline", "name": "VAT return", "days_until": -3},
        now=now,
    )
    routine = _score(
        {
            "id": "q1",
            "kind": "queue",
            "type": "mail.send",
            "risk": "low",
            "created_at": "2026-12-01T09:30:00-05:00",
        },
        now=now,
    )
    assert overdue.score > routine.score
    # The parts explain the gap: the deadline part dominates, the
    # routine item earns only its small risk part.
    assert overdue.parts["deadline"] == 37  # 34 + 1 per day overdue
    assert routine.parts == {
        "deadline": 0,
        "risk": 4,
        "waiting": 0,
        "age": 0,
        "rules": 0,
    }
    assert routine.score < 20  # below the default batch threshold
    # A week-plus overdue deadline maxes the part at 40 and so
    # crosses the default urgent threshold on this part alone.
    week_late = _score(
        {"id": "d2", "kind": "deadline", "name": "Tax filing", "days_until": -10},
        now=now,
    )
    assert week_late.parts["deadline"] == 40
    assert week_late.score >= 40


def test_scoring_parts_risk_waiting_age_and_rules():
    now = _at(10, 0)
    rules = _rules(urgent_types=["mail.send"], muted_types=["docs.create"])
    known = ["Priya Nair"]
    urgent = _score(
        {
            "id": "q1",
            "type": "mail.send",
            "risk": "high",
            "who": "Priya Nair",
            "created_at": "2026-11-29T10:00:00-05:00",  # 2 days old
        },
        now=now,
        rules=rules,
        known_people=known,
    )
    assert urgent.parts["risk"] == 25
    assert urgent.parts["waiting"] == 15  # a known person is waiting
    assert urgent.parts["age"] == 8  # 48 hours, 1 point per 6 hours
    assert urgent.parts["rules"] == 10  # the owner's urgent type list
    assert urgent.score == 25 + 15 + 8 + 10

    muted = _score(
        {"id": "q2", "type": "docs.create", "risk": "low"},
        now=now,
        rules=rules,
    )
    assert muted.parts["rules"] == -10
    assert muted.score == 0  # clamped at 0, never negative

    stranger = _score(
        {"id": "q3", "type": "mail.send", "risk": "medium", "who": "Sam"},
        now=now,
        rules=rules,
        known_people=known,
    )
    assert stranger.parts["waiting"] == 8  # a named person, not a known one


def test_llm_nudge_seam_is_clamped_recorded_and_unused_by_default():
    now = _at(10, 0)
    base = {"id": "q1", "type": "mail.send", "risk": "low"}
    plain = _score(base, now=now)
    assert "llm_nudge" not in plain.parts
    nudged = score_candidate(base, now=now, rules=_rules(), llm_nudge=50)
    assert nudged.parts["llm_nudge"] == 10  # clamped to the ±10 seam
    assert nudged.score == plain.score + 10


def test_known_people_come_from_the_workspace_config():
    config = {
        "people": [
            {"name": "Priya Nair", "email": "priya@example.com"},
            "Sam Ortiz",
        ]
    }
    people = known_people_from_config(config)
    assert "Priya Nair" in people and "priya@example.com" in people
    assert "Sam Ortiz" in people
    # A contacts section serves the same purpose when people is absent.
    assert known_people_from_config(
        {"contacts": [{"address": "lee@example.com"}]}
    ) == ["lee@example.com"]
    assert known_people_from_config(None) == []
    assert known_people_from_config({}) == []


# -- config ----------------------------------------------------------------------


def test_call_rules_new_fields_defaults_and_validation():
    rules = resolve_call_rules(None)
    assert rules.min_call_gap == timedelta(minutes=20)
    assert rules.batch_threshold == 20
    assert rules.urgent_threshold == 40
    assert rules.urgent_types == () and rules.muted_types == ()

    custom = resolve_call_rules(
        {
            "min_gap_minutes": 45,
            "batch_threshold": 30,
            "urgent_threshold": 55,
            "urgent_types": "mail.send",
            "muted_types": ["docs.create", 7, "sheets.append"],
        }
    )
    assert custom.min_call_gap == timedelta(minutes=45)
    assert custom.batch_threshold == 30 and custom.urgent_threshold == 55
    assert custom.urgent_types == ("mail.send",)  # a bare string is one type
    assert custom.muted_types == ("docs.create", "sheets.append")  # non-text dropped

    kwargs = custom.settings_kwargs()
    assert kwargs["min_call_gap"] == timedelta(minutes=45)
    assert kwargs["batch_threshold"] == 30 and kwargs["urgent_threshold"] == 55

    bad = resolve_call_rules({"batch_threshold": 500, "min_gap_minutes": "soon"})
    assert bad.batch_threshold == 20  # out-of-range falls back, never sticks
    assert bad.min_call_gap == timedelta(minutes=20)
    errors = call_rules_errors({"urgent_threshold": 500})
    assert "urgent_threshold" in errors
    assert call_rules_errors({"urgent_threshold": 60}) == {}


# -- dedup -----------------------------------------------------------------------


def test_the_same_email_five_times_is_one_call_reason(tmp_path):
    planner = _planner(tmp_path)
    now = _at(10, 0)
    copies = [
        {
            "id": f"copy-{i}",
            "kind": "queue",
            "type": "mail.send",
            "risk": "high",
            "who": "client@example.com",
            "thread_key": "thread-42",
            "created_at": "2026-11-28T10:00:00-05:00",
        }
        for i in range(5)
    ]
    scored = [c.as_dict() for c in score_candidates(copies, now=now, rules=_rules())]
    decision = planner.plan_attention_batch(now, scored)
    assert decision.action == "place"
    assert len(decision.items) == 1  # one call reason, not five
    decisions = [e for e in planner.log.entries() if e["kind"] == "call_decision"]
    deduped = [e for e in decisions if "dedup" in e["reason"]]
    called = [e for e in decisions if e["action"] == "call"]
    assert len(deduped) == 4 and len(called) == 1
    # Every decision entry carries the score and its parts.
    assert all("score" in e and "score_parts" in e for e in decisions)
    assert called[0]["score_parts"]["risk"] == 25


# -- batching --------------------------------------------------------------------


class FakeDial:
    """Stands in for place_outbound_call_async: records, returns, or raises."""

    def __init__(self, *, fail: bool = False) -> None:
        self.calls: list[dict] = []
        self.fail = fail

    async def __call__(self, to: str, *, reason: str = "") -> dict[str, str]:
        self.calls.append({"to": to, "reason": reason})
        if self.fail:
            raise RuntimeError("carrier refused the call")
        return {"room": "room-1", "to": to, "participant_id": "p1", "sip_call_id": "s1"}


class FakeBridge:
    """The driver's slice of the bridge: queue reads and item states."""

    def __init__(self, objects=(), states=None) -> None:
        self._items = list(objects)
        self._states = dict(states or {})

    def queue_items(self):
        return list(self._items)

    def action_state(self, action_id: str):
        return self._states.get(action_id, "requested")


def _urgent_item(action_id: str, created_at: str) -> SimpleNamespace:
    # high risk (25) + named person waiting (8) + age (up to 10):
    # at/above the urgent threshold of 40 once a few days old.
    return SimpleNamespace(
        action_id=action_id,
        summary=f"Urgent item {action_id}",
        risk_level="high",
        to="client@example.com",
        created_at=created_at,
    )


def _driver(tmp_path, *, dial, bridge, **settings_kw):
    planner = _planner(tmp_path, **settings_kw)
    driver = SchedulerDriver(
        planner,
        owner_phone=PHONE,
        bridge=bridge,
        dial=dial,
        outbound_config=PROVISIONED,
    )
    return driver, planner


def test_two_urgent_items_four_minutes_apart_make_one_batched_call(tmp_path):
    dial = FakeDial()
    bridge = FakeBridge(
        objects=[
            _urgent_item("item-a", "2026-11-28T10:00:00-05:00"),
            _urgent_item("item-b", "2026-11-28T10:04:00-05:00"),  # 4 minutes later
        ]
    )
    driver, planner = _driver(
        tmp_path, dial=dial, bridge=bridge, morning_call_time=_at(18, 0).time()
    )
    summary = asyncio.run(driver.tick(_at(10, 5)))
    assert len(dial.calls) == 1  # ONE call covers both items
    assert summary["batch_items"] == 2
    batches = [
        e for e in planner.log.entries() if e["kind"] == "attention_batch"
    ]
    assert len(batches) == 1 and batches[0]["action"] == "place"
    assert set(batches[0]["item_ids"]) == {"item-a", "item-b"}
    outcomes = [
        (e["item_id"], e["action"])
        for e in planner.log.entries()
        if e["kind"] == "item_call"
    ]
    assert ("item-a", "answered") in outcomes
    assert ("item-b", "answered") in outcomes
    # The call's reason names the top items in detail.
    assert "item-a" in dial.calls[0]["reason"] or "Urgent item" in dial.calls[0]["reason"]


def test_batch_decision_detail_is_top_three_and_the_rest_a_count(tmp_path):
    planner = _planner(tmp_path)
    now = _at(10, 0)
    items = [
        {
            "item_id": f"i{n}",
            "kind": "queue",
            "summary": f"Item {n}",
            "action_type": "mail.send",
            "score": 30 + n,
            "parts": {"risk": 12},
            "dedup_key": f"type:mail.send:{n}",
            "created_at": "2026-12-01T09:00:00-05:00",
        }
        for n in range(5)
    ]
    decision = planner.plan_attention_batch(now, items)
    assert decision.action == "place"
    assert len(decision.items) == 5
    assert [i["item_id"] for i in decision.detail_items] == ["i4", "i3", "i2"]
    assert decision.more_count == 2  # "and 2 more in the app"


def test_a_single_item_below_urgent_waits_for_the_morning_call(tmp_path):
    planner = _planner(tmp_path)
    now = _at(10, 0)
    item = {
        "item_id": "solo",
        "kind": "queue",
        "summary": "A routine approval",
        "action_type": "mail.send",
        "score": 25,  # above batch (20), below urgent (40)
        "parts": {"risk": 12},
        "dedup_key": "type:mail.send",
        "created_at": "2026-12-01T09:00:00-05:00",
    }
    decision = planner.plan_attention_batch(now, [item])
    assert decision.action == "stop"
    entries = [e for e in planner.log.entries() if e["kind"] == "call_decision"]
    assert len(entries) == 1
    assert entries[0]["action"] == "no_call"
    assert "waits for the morning call" in entries[0]["reason"]
    assert entries[0]["score"] == 25 and entries[0]["score_parts"] == {"risk": 12}


# -- quiet hours -----------------------------------------------------------------


def test_top_priority_item_at_2230_is_held_and_first_next_morning(tmp_path):
    planner = _planner(tmp_path)
    item = _score(
        {
            "id": "late-1",
            "kind": "queue",
            "type": "mail.send",
            "risk": "high",
            "who": "client@example.com",
            "created_at": "2026-11-28T10:00:00-05:00",
        },
        now=_at(22, 30),
    ).as_dict()
    held = planner.plan_attention_batch(_at(22, 30), [item])
    assert held.action == "hold"
    assert held.next_attempt_at == _at(7, 0, day=2)
    entries = [e for e in planner.log.entries() if e["kind"] == "call_decision"]
    assert any("quiet hours" in e["reason"] for e in entries)

    morning = planner.plan_attention_batch(_at(7, 0, day=2), [item])
    assert morning.action == "place"
    assert morning.items[0]["item_id"] == "late-1"  # first on the morning call


# -- spacing ---------------------------------------------------------------------


def _place_one_urgent(planner: OutboundPlanner, now: datetime, item_id: str) -> None:
    item = {
        "item_id": item_id,
        "kind": "queue",
        "summary": "Urgent",
        "action_type": "mail.send",
        "score": 60,
        "parts": {"risk": 25},
        "dedup_key": f"item:{item_id}",
        "created_at": "2026-12-01T08:00:00-05:00",
    }
    decision = planner.plan_attention_batch(now, [item])
    assert decision.action == "place"
    planner.record_item_call_outcome(now, item_id, outcome="answered")


def test_second_warranted_call_inside_the_gap_is_deferred_and_logged(tmp_path):
    planner = _planner(tmp_path)
    _place_one_urgent(planner, _at(10, 0), "first")
    second = {
        "item_id": "second",
        "kind": "queue",
        "summary": "Also urgent",
        "action_type": "mail.send",
        "score": 55,
        "parts": {"risk": 25},
        "dedup_key": "item:second",
        "created_at": "2026-12-01T08:00:00-05:00",
    }
    decision = planner.plan_attention_batch(_at(10, 10), [second])  # 10 < 20 min
    assert decision.action == "hold"
    assert decision.next_attempt_at == _at(10, 20)
    entries = [
        e
        for e in planner.log.entries()
        if e["kind"] == "call_decision" and e.get("item_id") == "second"
    ]
    assert entries and "spacing" in entries[0]["reason"]
    assert entries[0]["action"] == "no_call"

    # A restart respects the gap: a fresh planner over the same log
    # file still holds, because the spacing reads the persisted log.
    planner2 = _planner(tmp_path)
    assert planner2 is not planner
    decision2 = planner2.plan_attention_batch(_at(10, 15), [second])
    assert decision2.action == "hold"
    # And after the gap, the call goes through.
    decision3 = planner2.plan_attention_batch(_at(10, 21), [second])
    assert decision3.action == "place"


# -- voicemail -------------------------------------------------------------------


class _FakeDetector:
    def __init__(self, category: str) -> None:
        self.available = True
        self._category = category

    async def detect(self, session, *, participant_identity=None):
        return amd.AmdVerdict(
            available=True, category=self._category, raw_category="machine-vm"
            if self._category == "machine"
            else "human"
        )


def test_voicemail_gets_the_generic_message_and_no_task_details(tmp_path):
    planner = _planner(tmp_path)
    said: list[str] = []
    recorded: list[bool] = []

    async def _say(text: str) -> None:
        said.append(text)

    outcome = asyncio.run(
        amd.screen_outbound_call(
            SimpleNamespace(),
            participant_identity="sip-+15550101010",
            voicemail_text=planner.voicemail_message(),
            say=_say,
            record_voicemail=lambda: recorded.append(True),
            detector=_FakeDetector("machine"),
        )
    )
    assert outcome == "voicemail"
    assert len(said) == 1 and recorded == [True]
    message = said[0]
    assert "Demo Owner" in message and "Sample Co" in message
    assert "open the app or call back" in message
    # No task details: nothing about any item, amount, or sender.
    for leak in ("invoice", "approval", "quote", "priya", "$", "deadline"):
        assert leak not in message.lower()


def test_human_and_unavailable_detectors_leave_the_call_alone():
    said: list[str] = []
    recorded: list[bool] = []

    async def _say(text: str) -> None:
        said.append(text)

    human = asyncio.run(
        amd.screen_outbound_call(
            SimpleNamespace(),
            participant_identity="sip-+15550101010",
            voicemail_text="generic",
            say=_say,
            record_voicemail=lambda: recorded.append(True),
            detector=_FakeDetector("human"),
        )
    )
    assert human == "human" and said == [] and recorded == []

    unavailable = amd.UnavailableAmdDetector()
    assert unavailable.available is False
    unknown = asyncio.run(
        amd.screen_outbound_call(
            SimpleNamespace(),
            participant_identity="sip-+15550101010",
            voicemail_text="generic",
            say=_say,
            record_voicemail=lambda: recorded.append(True),
            detector=unavailable,
        )
    )
    assert unknown == "unknown" and said == [] and recorded == []


@pytest.mark.skipif(
    importlib.util.find_spec("livekit") is None,
    reason="livekit-agents is not installed in this environment",
)
def test_livekit_detector_maps_categories_and_never_composes_a_message(monkeypatch):
    import livekit.agents

    seen_kwargs: dict = {}

    class FakeAMD:
        def __init__(self, session, **kwargs):
            seen_kwargs.update(kwargs)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def execute(self):
            return SimpleNamespace(category=SimpleNamespace(value="machine-vm"))

    monkeypatch.setattr(livekit.agents, "AMD", FakeAMD)
    verdict = asyncio.run(
        amd.LiveKitAmdDetector().detect(
            SimpleNamespace(), participant_identity="sip-+15550101010"
        )
    )
    assert verdict.is_machine and verdict.raw_category == "machine-vm"
    # The generic text is spoken by our own code, so the SDK is told
    # to compose nothing: every instruction slot stays None.
    assert seen_kwargs["voicemail_instructions"] is None
    assert seen_kwargs["participant_identity"] == "sip-+15550101010"


def test_voicemail_attempt_counts_once_and_schedules_exactly_one_followup(tmp_path):
    planner = _planner(tmp_path)
    now = _at(10, 0)
    # The driver's SIP layer saw the mailbox pick up and recorded an
    # "answered" outcome under the call's room ref...
    planner.record_item_call_outcome(now, "item-1", outcome="answered", call_ref="room-9")
    # ...then the worker's AMD screen recorded the truth under the
    # SAME ref: one attempt, not two, and the follow-up fires once.
    outcome = planner.record_item_call_outcome(
        now, "item-1", outcome="voicemail", call_ref="room-9"
    )
    assert planner.log.count_item_attempts("item-1", now) == 1
    assert outcome.action == "place"  # the follow-up is scheduled
    assert planner.pending_followup("item-1") == _at(12, 0)
    scheduled = [
        e
        for e in planner.log.entries()
        if e["kind"] == "followup" and e["action"] == "scheduled"
    ]
    assert len(scheduled) == 1


# -- the handled-in-app regression, on the batch path ----------------------------


def test_item_handled_in_the_app_cancels_its_batch_followup(tmp_path):
    planner = _planner(tmp_path)
    item = {
        "item_id": "item-1",
        "kind": "queue",
        "summary": "Urgent",
        "action_type": "mail.send",
        "score": 60,
        "parts": {"risk": 25},
        "dedup_key": "item:item-1",
        "created_at": "2026-12-01T08:00:00-05:00",
    }
    decision = planner.plan_attention_batch(_at(10, 0), [item])
    assert decision.action == "place"
    planner.record_item_call_outcome(_at(10, 1), "item-1", outcome="no_answer")
    assert planner.pending_followup("item-1") == _at(12, 1)
    # The owner handles it in the app before the follow-up is due.
    followup = planner.plan_followup(_at(12, 1), "item-1", item_pending=False)
    assert followup.action == "stop" and "cancelled" in followup.reason
    assert planner.pending_followup("item-1") is None


# -- urgent triggers ---------------------------------------------------------------


def test_request_urgent_records_the_score_and_its_parts(tmp_path):
    dial = FakeDial()
    driver, planner = _driver(tmp_path, dial=dial, bridge=FakeBridge())
    decision = asyncio.run(
        driver.request_urgent(
            "urgent (score 57): Overdue deadline: VAT return",
            now=_at(10, 0),
            item_id="deadline:VAT return",
            score=57,
            parts={"deadline": 40, "risk": 12, "age": 5},
        )
    )
    assert decision.action == "place" and len(dial.calls) == 1
    entries = [e for e in planner.log.entries() if e["kind"] == "call_decision"]
    assert len(entries) == 1
    assert entries[0]["action"] == "call" and entries[0]["score"] == 57
    assert entries[0]["score_parts"]["deadline"] == 40

    # Quiet hours hold an urgent trigger too, and the hold is logged
    # with the score as well.
    held = asyncio.run(
        driver.request_urgent(
            "urgent (score 57): Overdue deadline: VAT return",
            now=_at(22, 30),
            item_id="deadline:VAT return",
            score=57,
            parts={"deadline": 40},
        )
    )
    assert held.action == "hold" and len(dial.calls) == 1
    entries = [e for e in planner.log.entries() if e["kind"] == "call_decision"]
    assert entries[-1]["action"] == "no_call"
    assert "quiet hours" in entries[-1]["reason"]


def test_fire_urgent_without_a_driver_passes_nothing():
    from mwp_voice import scheduler_driver

    scheduler_driver.set_active_urgent_driver(None)
    assert scheduler_driver.fire_urgent("urgent: nothing", item_id="x") is False


# -- the daily loop's urgent step --------------------------------------------------


def _loop_fakes():
    from types import SimpleNamespace as NS

    from test_voice_daily_loop import FakeEngine, PAYLOAD

    engine = FakeEngine(config={"company": {}}, payload=PAYLOAD)
    core = NS(
        collect_deadlines_detail=lambda config: {
            "available": True,
            "overdue": [
                {"name": "VAT return", "due_date": "2026-11-20", "days_until": -10}
            ],
            "due_soon": [],
        },
        collect_queue_candidates=lambda config: [
            {
                "id": "q-routine",
                "type": "mail.send",
                "risk": "low",
                "summary": "A routine reply",
                "created_at": "2026-11-30T14:00:00+00:00",
            }
        ],
    )
    return engine, core


def test_daily_loop_passes_only_threshold_crossers_to_the_trigger(tmp_path):
    from mwp_voice.daily_loop import run_daily_once
    from test_voice_daily_loop import NOW

    passed: list[dict] = []

    def trigger(candidate) -> bool:
        passed.append(candidate)
        return True

    engine, core = _loop_fakes()
    result = run_daily_once(tmp_path, engine=engine, now=NOW, core=core, urgent=trigger)
    # Only the overdue deadline crosses 40 (score 40); the routine
    # queue item scores 4 and is never passed.
    assert [c["item_id"] for c in passed] == ["deadline:VAT return"]
    assert passed[0]["score"] == 40 and passed[0]["parts"]["deadline"] == 40
    # The result's urgent count is what was actually passed on.
    assert result.urgent == 1


def test_daily_loop_urgent_count_is_zero_when_the_trigger_refuses(tmp_path):
    from mwp_voice.daily_loop import run_daily_once
    from test_voice_daily_loop import NOW

    engine, core = _loop_fakes()
    result = run_daily_once(
        tmp_path, engine=engine, now=NOW, core=core, urgent=lambda c: False
    )
    assert result.urgent == 0


def test_daily_loop_without_a_trigger_keeps_the_wp38_tally(tmp_path):
    from mwp_voice.daily_loop import run_daily_once
    from test_voice_daily_loop import NOW

    engine, core = _loop_fakes()
    result = run_daily_once(tmp_path, engine=engine, now=NOW, core=core)
    # WP38: the briefing's urgent count (1) plus overdue deadlines (1).
    assert result.urgent == 2


# -- failed dials ------------------------------------------------------------------


class _FakeSipFailing:
    async def create_sip_participant(self, request):
        raise RuntimeError("carrier: 486 Busy Here")


class _FakeDispatchService:
    def __init__(self) -> None:
        self.created: list = []
        self.deleted: list = []

    async def create_dispatch(self, request):
        self.created.append(request)
        return SimpleNamespace(id="AD_123")

    async def delete_dispatch(self, dispatch_id, room_name):
        self.deleted.append((dispatch_id, room_name))


@pytest.mark.skipif(
    importlib.util.find_spec("livekit") is None,
    reason="livekit-agents is not installed in this environment",
)
def test_failed_dial_deletes_the_dispatch_and_carries_the_call_context():
    import json

    from mwp_voice import livekit_worker
    from mwp_voice.voice_config import resolve_outbound_config

    dispatch = _FakeDispatchService()
    lk = SimpleNamespace(sip=_FakeSipFailing(), agent_dispatch=dispatch)
    config = resolve_outbound_config({"MWP_OUTBOUND_TRUNK_ID": "ST_given"})
    with pytest.raises(RuntimeError, match="Busy"):
        asyncio.run(
            livekit_worker.place_outbound_call_async(
                "+15550101010",
                config=config,
                lk=lk,
                metadata={"call_kind": "attention_batch", "item_ids": "a,b"},
            )
        )
    # The waiting agent was cleaned up: the dispatch is deleted for
    # the very room it was created in, so no agent hangs.
    assert len(dispatch.created) == 1
    room = dispatch.created[0].room
    assert dispatch.deleted == [("AD_123", room)]
    # The call context rode in the dispatch metadata for the worker.
    metadata = json.loads(dispatch.created[0].metadata)
    assert metadata["call_kind"] == "attention_batch"
    assert metadata["item_ids"] == "a,b"
    assert metadata["direction"] == "outbound"
