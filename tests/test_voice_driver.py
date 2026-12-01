"""WP21 scheduler driver: the planner decides, the driver dials.

Proven with a fake dial and a fake Review Queue bridge — no network,
no LiveKit, no carrier: a due follow-up fires and its outcome is
recorded through the planner; an item handled in the app is skipped
at fire time; holds place nothing; an unprovisioned driver idles
without touching the planner; a dial failure is logged and the tick
carries on. The morning brief and first calls are covered the same
way, from the call log the driver derives its state from.
"""
from __future__ import annotations

import asyncio
import sys
from datetime import datetime, time
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "shared" / "scripts", ROOT / "voice"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from mwp_voice.scheduler import CallLog, CallSettings, OutboundPlanner  # noqa: E402
from mwp_voice.scheduler_driver import SchedulerDriver  # noqa: E402
from mwp_voice.voice_config import OutboundConfig  # noqa: E402

ET = ZoneInfo("America/New_York")
ITEM = "action-123"
PHONE = "+15550101010"
PROVISIONED = OutboundConfig(trunk_id="ST_test")


def _at(hour: int, minute: int = 0, *, day: int = 1) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=ET)


def _settings(**kw) -> CallSettings:
    base = dict(owner_name="Demo Owner", business_name="Sample Co")
    base.update(kw)
    return CallSettings(**base)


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

    def __init__(self, items=(), states=None, objects=None) -> None:
        if objects is not None:
            self._items = list(objects)
        else:
            self._items = [
                SimpleNamespace(action_id=i, summary=f"Item {i}") for i in items
            ]
        self._states = dict(states or {})

    def queue_items(self):
        return list(self._items)

    def action_state(self, action_id: str):
        return self._states.get(action_id, "requested")


def _driver(tmp_path, *, dial=None, bridge=None, config=PROVISIONED, **settings_kw):
    planner = OutboundPlanner(_settings(**settings_kw), CallLog(tmp_path / "calls.jsonl"))
    driver = SchedulerDriver(
        planner,
        owner_phone=PHONE,
        bridge=bridge,
        dial=dial if dial is not None else FakeDial(),
        outbound_config=config,
    )
    return driver, planner


def _seed_missed_item_call(planner: OutboundPlanner) -> None:
    """A first item call at 10:00 that reached nobody: follow-up due 12:01."""
    assert planner.plan_item_call(_at(10, 0), ITEM).action == "place"
    planner.record_item_call_outcome(_at(10, 1), ITEM, outcome="no_answer")


def test_due_followup_fires_and_records_its_outcome(tmp_path):
    dial = FakeDial()
    driver, planner = _driver(tmp_path, dial=dial, bridge=FakeBridge(), morning_call_time=time(18, 0))
    _seed_missed_item_call(planner)
    summary = asyncio.run(driver.tick(_at(12, 1)))
    assert len(dial.calls) == 1 and dial.calls[0]["to"] == PHONE
    assert summary["followups"] == 1 and summary["placed"] == 1
    # The outcome went back through the planner: answered, in the log,
    # and the follow-up is consumed — nothing left pending.
    kinds = [(e["kind"], e["action"]) for e in planner.log.entries()]
    assert ("followup", "place") in kinds
    assert ("item_call", "answered") in kinds
    assert planner.pending_followup(ITEM) is None


def test_followup_not_yet_due_does_not_fire(tmp_path):
    dial = FakeDial()
    driver, planner = _driver(tmp_path, dial=dial, bridge=FakeBridge(), morning_call_time=time(18, 0))
    _seed_missed_item_call(planner)
    asyncio.run(driver.tick(_at(11, 0)))
    assert dial.calls == []
    assert planner.pending_followup(ITEM) == _at(12, 1)


def test_resolved_item_is_skipped_at_fire_time(tmp_path):
    dial = FakeDial()
    bridge = FakeBridge(states={ITEM: "approved"})  # handled in the app at 11:30
    driver, planner = _driver(tmp_path, dial=dial, bridge=bridge, morning_call_time=time(18, 0))
    _seed_missed_item_call(planner)
    summary = asyncio.run(driver.tick(_at(12, 1)))
    assert dial.calls == []
    assert summary["followups"] == 0
    kinds = [(e["kind"], e["action"]) for e in planner.log.entries()]
    assert ("followup", "cancel") in kinds
    assert planner.pending_followup(ITEM) is None


def test_quiet_hours_hold_places_nothing(tmp_path):
    # WP39: the item is urgent-scored (43, as in the first-call test),
    # so a call IS warranted — quiet hours are what holds it.
    dial = FakeDial()
    item = SimpleNamespace(
        action_id=ITEM,
        summary="Item action-123",
        risk_level="high",
        to="client@example.com",
        created_at="2026-11-28T10:00:00-05:00",
    )
    bridge = FakeBridge(objects=[item])
    driver, planner = _driver(tmp_path, dial=dial, bridge=bridge)
    summary = asyncio.run(driver.tick(_at(22, 30)))  # inside 21:00-07:00
    assert dial.calls == []
    assert summary["placed"] == 0
    # The planner's hold is the only trace: logged, never dialled.
    kinds = [(e["kind"], e["action"]) for e in planner.log.entries()]
    assert ("attention_batch", "hold") in kinds
    # And the driver does not re-plan (re-log) the same hold next tick.
    entries_after_first = len(planner.log.entries())
    asyncio.run(driver.tick(_at(22, 31)))
    assert len(planner.log.entries()) == entries_after_first


def test_unprovisioned_outbound_leaves_the_driver_idle(tmp_path):
    dial = FakeDial()
    driver, planner = _driver(tmp_path, dial=dial, config=OutboundConfig())
    summary = asyncio.run(driver.tick(_at(10, 0)))
    assert summary["status"] == "idle"
    assert "not provisioned" in summary["reason"]
    assert dial.calls == []
    assert planner.log.entries() == []  # the planner was never even asked


def test_no_owner_phone_leaves_the_driver_idle(tmp_path):
    planner = OutboundPlanner(_settings(), CallLog(tmp_path / "calls.jsonl"))
    driver = SchedulerDriver(
        planner, owner_phone="", dial=FakeDial(), outbound_config=PROVISIONED
    )
    summary = asyncio.run(driver.tick(_at(10, 0)))
    assert summary["status"] == "idle"
    assert planner.log.entries() == []


def test_dial_failure_is_logged_and_the_tick_survives(tmp_path):
    dial = FakeDial(fail=True)
    driver, planner = _driver(tmp_path, dial=dial, bridge=FakeBridge(), morning_call_time=time(18, 0))
    _seed_missed_item_call(planner)
    summary = asyncio.run(driver.tick(_at(12, 1)))  # must not raise
    assert summary["status"] == "ran"
    failures = [
        e
        for e in planner.log.entries()
        if e.get("kind") == "driver" and e.get("action") == "dial_failed"
    ]
    assert len(failures) == 1 and "carrier refused" in failures[0]["reason"]
    # The failure reads as no-answer to the planner's rules (bounded by
    # the daily cap): the attempt is recorded, no follow-up is invented.
    kinds = [(e["kind"], e["action"]) for e in planner.log.entries()]
    assert ("item_call", "no_answer") in kinds
    assert planner.pending_followup(ITEM) is None


def test_morning_brief_fires_at_the_set_time_and_only_once(tmp_path):
    dial = FakeDial()
    driver, planner = _driver(tmp_path, dial=dial)
    asyncio.run(driver.tick(_at(7, 59)))
    assert dial.calls == []
    summary = asyncio.run(driver.tick(_at(8, 0)))
    assert len(dial.calls) == 1
    assert summary["morning"] == "answered"
    asyncio.run(driver.tick(_at(8, 5)))
    assert len(dial.calls) == 1  # answered today: the log says so, no re-ring


def test_morning_retry_is_derived_from_the_log_across_a_restart(tmp_path):
    dial = FakeDial(fail=True)
    driver, planner = _driver(tmp_path, dial=dial)
    asyncio.run(driver.tick(_at(8, 0)))  # attempt 0 fails to dial: no answer
    asyncio.run(driver.tick(_at(8, 5)))
    assert len(dial.calls) == 1  # retry not due until 08:10
    # A fresh driver over the same log (a restart) picks the retry up.
    dial2 = FakeDial()
    driver2 = SchedulerDriver(
        planner,
        owner_phone=PHONE,
        dial=dial2,
        outbound_config=PROVISIONED,
    )
    asyncio.run(driver2.tick(_at(8, 10)))
    assert len(dial2.calls) == 1


def test_first_call_for_a_waiting_item_fires_once(tmp_path):
    # WP39: attention calls are batched and scored. A lone item dials
    # on its own only when it is urgent-scored — this one is: high
    # risk (25) + waiting three days (10) + a named person waiting
    # (8) = 43, at/above the urgent threshold of 40. A routine item
    # would wait for the morning call instead (see the WP39 tests).
    dial = FakeDial()
    item = SimpleNamespace(
        action_id=ITEM,
        summary="Item action-123",
        risk_level="high",
        to="client@example.com",
        created_at="2026-11-28T10:00:00-05:00",
    )
    bridge = FakeBridge(objects=[item])
    driver, planner = _driver(tmp_path, dial=dial, bridge=bridge, morning_call_time=time(18, 0))
    summary = asyncio.run(driver.tick(_at(10, 0)))
    assert len(dial.calls) == 1
    assert summary["first_calls"] == 1
    assert summary["batch_items"] == 1
    kinds = [(e["kind"], e["action"]) for e in planner.log.entries()]
    assert ("attention_batch", "place") in kinds
    assert ("item_call", "answered") in kinds
    # The same item is not called about twice in a day.
    asyncio.run(driver.tick(_at(11, 0)))
    assert len(dial.calls) == 1


def test_urgent_request_dials_on_place_and_respects_the_limit(tmp_path):
    dial = FakeDial()
    driver, planner = _driver(tmp_path, dial=dial, urgent_daily_limit=1)
    first = asyncio.run(driver.request_urgent("a client is waiting", now=_at(10, 0)))
    assert first.action == "place"
    assert len(dial.calls) == 1
    kinds = [(e["kind"], e["action"]) for e in planner.log.entries()]
    assert ("urgent", "answered") in kinds
    second = asyncio.run(driver.request_urgent("another one", now=_at(11, 0)))
    assert second.action == "hold"  # the planner's daily limit, never overridden
    assert len(dial.calls) == 1


def test_urgent_request_unprovisioned_never_reaches_the_planner(tmp_path):
    dial = FakeDial()
    driver, planner = _driver(tmp_path, dial=dial, config=OutboundConfig())
    decision = asyncio.run(driver.request_urgent("a client is waiting", now=_at(10, 0)))
    assert decision.action == "hold"
    assert dial.calls == []
    assert planner.log.entries() == []  # no phantom "place" against the daily limit


def test_driver_settings_resolution():
    from mwp_voice.voice_config import resolve_driver_settings

    default = resolve_driver_settings({})
    assert default.enabled is True
    assert default.tick_seconds == 60.0
    assert default.owner_phone == ""
    off = resolve_driver_settings({"MWP_SCHEDULER_DRIVER": "off"})
    assert off.enabled is False
    custom = resolve_driver_settings(
        {"MWP_OWNER_PHONE": " +15550101010 ", "MWP_SCHEDULER_TICK_SECONDS": "30"}
    )
    assert custom.owner_phone == PHONE
    assert custom.tick_seconds == 30.0
    bad = resolve_driver_settings({"MWP_SCHEDULER_TICK_SECONDS": "soon"})
    assert bad.tick_seconds == 60.0  # a typo falls back, never spins
    tiny = resolve_driver_settings({"MWP_SCHEDULER_TICK_SECONDS": "1"})
    assert tiny.tick_seconds == 5.0  # clamped to the floor
