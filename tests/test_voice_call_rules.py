"""WP27: the call rules come from the business's configuration.

Until WP27 the scheduler's rules (morning call time, quiet hours,
the urgent-call limit, the follow-up gap and cap) were constants on
CallSettings: changing them meant editing code. They now resolve in
voice_config.resolve_call_rules from the workspace company.yaml's
call_rules section (single-business mode, with delivery.briefing_time
as the morning time's fallback) or from the optional call-rule fields
on the business's registry record (registry mode).

Proven here: no configuration anywhere reproduces the old constants
exactly; each field is overridable from each source; an unusable
value falls back to its default with a logged warning naming the
field, never a crash; and the planner's decisions (quiet-hours hold,
urgent limit, follow-up scheduling, the registered morning cron)
actually follow an overridden value.
"""
from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, time, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "shared" / "scripts", ROOT / "voice"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import config_loader  # noqa: E402
import cron_store  # noqa: E402
from mwp_voice.business_registry import BusinessRecord, FileBusinessRegistry  # noqa: E402
from mwp_voice.scheduler import CallLog, CallSettings, OutboundPlanner  # noqa: E402
from mwp_voice.scheduler import register_morning_call  # noqa: E402
from mwp_voice.scheduler_driver import (  # noqa: E402
    build_driver_from_env,
    build_drivers_from_registry,
)
from mwp_voice.voice_config import CallRules, OutboundConfig, resolve_call_rules  # noqa: E402

ET = ZoneInfo("America/New_York")
PHONE = "+15550101010"
PROVISIONED = OutboundConfig(trunk_id="ST_test")

FULL_SECTION = {
    "morning_time": "06:30",
    "quiet_start": "20:00",
    "quiet_end": "06:00",
    "urgent_limit": 5,
    "followup_gap_hours": 4,
    "followup_cap": 3,
}


def _at(hour: int, minute: int = 0, *, day: int = 1) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=ET)


def _settings_from(section, **kw) -> CallSettings:
    base = dict(owner_name="Demo Owner", business_name="Sample Co")
    base.update(resolve_call_rules(section).settings_kwargs())
    base.update(kw)
    return CallSettings(**base)


def _driver_env(tmp_path: Path, **extra: str) -> dict[str, str]:
    env = {
        "MWP_OWNER_PHONE": PHONE,
        "MWP_OUTBOUND_TRUNK_ID": "ST_test",
        "MWP_CALL_LOG_PATH": str(tmp_path / "call-log.jsonl"),
    }
    env.update(extra)
    return env


# -- resolution: defaults -------------------------------------------------------


def test_no_config_anywhere_gives_the_old_constants():
    for rules in (resolve_call_rules(None), resolve_call_rules({})):
        assert rules == CallRules()
        assert rules.morning_call_time == time(8, 0)
        assert rules.quiet_start == time(21, 0)
        assert rules.quiet_end == time(7, 0)
        assert rules.urgent_daily_limit == 3
        assert rules.followup_gap == timedelta(hours=2)
        assert rules.followup_daily_cap == 2
    # And they land on CallSettings as exactly its own defaults.
    defaulted = CallSettings(owner_name="O", business_name="B")
    built = _settings_from(None)
    for field in CallRules().settings_kwargs():
        assert getattr(built, field) == getattr(defaulted, field)


def test_non_mapping_section_counts_as_empty():
    assert resolve_call_rules("call_rules: [oops") == CallRules()
    assert resolve_call_rules([("morning_time", "06:30")]) == CallRules()


# -- resolution: overrides --------------------------------------------------------


def test_every_field_overridable_from_a_section():
    rules = resolve_call_rules(FULL_SECTION)
    assert rules.morning_call_time == time(6, 30)
    assert rules.quiet_start == time(20, 0)
    assert rules.quiet_end == time(6, 0)
    assert rules.urgent_daily_limit == 5
    assert rules.followup_gap == timedelta(hours=4)
    assert rules.followup_daily_cap == 3


def test_partial_section_keeps_the_other_defaults():
    rules = resolve_call_rules({"quiet_start": "22:30"})
    assert rules.quiet_start == time(22, 30)
    assert rules.quiet_end == time(7, 0)
    assert rules.morning_call_time == time(8, 0)
    assert rules.urgent_daily_limit == 3


def test_fractional_gap_and_string_counts_are_usable():
    rules = resolve_call_rules({"followup_gap_hours": 1.5, "urgent_limit": "4"})
    assert rules.followup_gap == timedelta(hours=1, minutes=30)
    assert rules.urgent_daily_limit == 4


def test_zero_counts_are_owner_choices_not_errors(caplog):
    with caplog.at_level(logging.WARNING, logger="mwp_voice.voice_config"):
        rules = resolve_call_rules({"urgent_limit": 0, "followup_cap": 0})
    assert rules.urgent_daily_limit == 0
    assert rules.followup_daily_cap == 0
    assert not caplog.records


def test_briefing_time_is_the_morning_fallback():
    rules = resolve_call_rules(None, briefing_time="06:45")
    assert rules.morning_call_time == time(6, 45)
    # An explicit call_rules morning time wins over the briefing time.
    rules = resolve_call_rules({"morning_time": "07:15"}, briefing_time="06:45")
    assert rules.morning_call_time == time(7, 15)


# -- resolution: invalid values ---------------------------------------------------


@pytest.mark.parametrize(
    "section,field",
    [
        ({"morning_time": "25:99"}, "call_rules.morning_time"),
        ({"morning_time": "morning!"}, "call_rules.morning_time"),
        ({"quiet_start": "9pm"}, "call_rules.quiet_start"),
        ({"quiet_end": 7}, "call_rules.quiet_end"),
        ({"urgent_limit": -1}, "call_rules.urgent_limit"),
        ({"urgent_limit": "lots"}, "call_rules.urgent_limit"),
        ({"followup_gap_hours": -2}, "call_rules.followup_gap_hours"),
        ({"followup_cap": -3}, "call_rules.followup_cap"),
        ({"followup_cap": True}, "call_rules.followup_cap"),
    ],
)
def test_invalid_values_fall_back_with_a_warning_naming_the_field(
    section, field, caplog
):
    with caplog.at_level(logging.WARNING, logger="mwp_voice.voice_config"):
        rules = resolve_call_rules(section)
    assert rules == CallRules()
    assert any(field in record.getMessage() for record in caplog.records), (
        f"no warning named {field}: {[r.getMessage() for r in caplog.records]}"
    )


def test_invalid_briefing_time_falls_back_too(caplog):
    with caplog.at_level(logging.WARNING, logger="mwp_voice.voice_config"):
        rules = resolve_call_rules(None, briefing_time="tea time")
    assert rules.morning_call_time == time(8, 0)
    assert any(
        "delivery.briefing_time" in r.getMessage() for r in caplog.records
    )


# -- the driver, single-business (workspace) mode ---------------------------------


def test_driver_reads_call_rules_from_the_bridge_config(tmp_path):
    config = {
        "delivery": {"briefing_time": "06:45"},
        "call_rules": {"quiet_start": "20:00", "urgent_limit": 5},
    }
    driver = build_driver_from_env(
        bridge=SimpleNamespace(config=config), env=_driver_env(tmp_path)
    )
    assert driver is not None
    settings = driver.settings
    assert settings.quiet_start == time(20, 0)
    assert settings.urgent_daily_limit == 5
    # The morning time came from delivery.briefing_time, the fallback.
    assert settings.morning_call_time == time(6, 45)
    # Untouched fields keep the defaults.
    assert settings.quiet_end == time(7, 0)
    assert settings.followup_daily_cap == 2


def test_driver_without_any_config_keeps_the_defaults(tmp_path):
    driver = build_driver_from_env(bridge=None, env=_driver_env(tmp_path))
    assert driver is not None
    assert driver.settings == _settings_from(
        None,
        owner_name="the owner",
        business_name="Sample Co",
        assistant_name="Pal",
        timezone="America/New_York",
    )


def test_driver_loads_the_workspace_config_when_bridgeless(tmp_path, monkeypatch):
    config = {"call_rules": dict(FULL_SECTION)}
    monkeypatch.setattr(
        config_loader, "load_config", lambda path, quiet=False: config
    )
    env = _driver_env(tmp_path, MWP_WORKSPACE_DIR=str(tmp_path / "ws"))
    driver = build_driver_from_env(bridge=None, env=env)
    assert driver is not None
    assert driver.settings.morning_call_time == time(6, 30)
    assert driver.settings.followup_gap == timedelta(hours=4)
    assert driver.settings.followup_daily_cap == 3


def test_driver_survives_an_unloadable_workspace_config(tmp_path, monkeypatch):
    def _boom(path, quiet=False):
        raise RuntimeError("config is broken")

    monkeypatch.setattr(config_loader, "load_config", _boom)
    env = _driver_env(tmp_path, MWP_WORKSPACE_DIR=str(tmp_path / "ws"))
    driver = build_driver_from_env(bridge=None, env=env)
    assert driver is not None
    assert driver.settings.morning_call_time == time(8, 0)


# -- the driver, registry mode ------------------------------------------------------


def _record(tmp_path: Path, **rules) -> BusinessRecord:
    return BusinessRecord(
        business_id="biz-a",
        business_name="Alpha Bakery",
        workspace_root=str(tmp_path / "a-ws"),
        owner_phone=PHONE,
        number="+15550102020",
        **rules,
    )


def test_registry_record_fields_flow_into_the_driver(tmp_path):
    registry = FileBusinessRegistry(tmp_path / "central" / "businesses.json")
    registry.register(_record(tmp_path, **FULL_SECTION))
    drivers = build_drivers_from_registry(
        registry, outbound_config=PROVISIONED, env={}
    )
    assert len(drivers) == 1
    settings = drivers[0].settings
    assert settings.morning_call_time == time(6, 30)
    assert settings.quiet_start == time(20, 0)
    assert settings.quiet_end == time(6, 0)
    assert settings.urgent_daily_limit == 5
    assert settings.followup_gap == timedelta(hours=4)
    assert settings.followup_daily_cap == 3


def test_registry_record_round_trips_its_call_rules(tmp_path):
    path = tmp_path / "central" / "businesses.json"
    FileBusinessRegistry(path).register(
        _record(tmp_path, quiet_start="22:00", urgent_limit=1)
    )
    (record,) = FileBusinessRegistry(path).all()
    assert record.call_rules_section() == {
        "quiet_start": "22:00",
        "urgent_limit": 1,
    }


def test_registry_file_without_rule_fields_loads_as_defaults(tmp_path):
    path = tmp_path / "central" / "businesses.json"
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps(
            {
                "businesses": [
                    {
                        "business_id": "biz-old",
                        "business_name": "Old Co",
                        "workspace_root": str(tmp_path / "old-ws"),
                        "owner_phone": PHONE,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    registry = FileBusinessRegistry(path)
    (record,) = registry.all()
    assert record.call_rules_section() == {}
    drivers = build_drivers_from_registry(
        registry, outbound_config=PROVISIONED, env={}
    )
    assert drivers[0].settings.morning_call_time == time(8, 0)
    assert drivers[0].settings.urgent_daily_limit == 3


# -- decisions follow an overridden value -------------------------------------------


def test_quiet_hours_override_holds_a_call_the_defaults_would_place(tmp_path):
    log = CallLog(tmp_path / "call-log.jsonl")
    overridden = OutboundPlanner(
        _settings_from({"quiet_start": "18:00", "quiet_end": "06:00"}), log
    )
    defaulted = OutboundPlanner(_settings_from(None), log)
    evening = _at(19)  # 19:00: inside the overridden quiet hours only
    assert overridden.plan_morning_call(evening).action == "hold"
    assert defaulted.plan_morning_call(evening).action == "place"


def test_urgent_limit_override_stops_at_the_new_limit(tmp_path):
    log = CallLog(tmp_path / "call-log.jsonl")
    planner = OutboundPlanner(_settings_from({"urgent_limit": 1}), log)
    morning = _at(10)
    assert planner.request_urgent_call(morning, "first").action == "place"
    assert planner.request_urgent_call(morning, "second").action == "hold"


def test_followup_gap_override_moves_the_scheduled_followup(tmp_path):
    log = CallLog(tmp_path / "call-log.jsonl")
    planner = OutboundPlanner(_settings_from({"followup_gap_hours": 1}), log)
    decision = planner.record_item_call_outcome(
        _at(10), "item-1", outcome="no_answer"
    )
    assert decision.action == "place"
    assert decision.next_attempt_at == _at(11)
    # The same miss under the default 2-hour gap lands an hour later.
    log2 = CallLog(tmp_path / "call-log-2.jsonl")
    defaulted = OutboundPlanner(_settings_from(None), log2)
    decision2 = defaulted.record_item_call_outcome(
        _at(10), "item-1", outcome="no_answer"
    )
    assert decision2.next_attempt_at == _at(12)


def test_morning_time_override_reaches_the_registered_cron(tmp_path):
    path = tmp_path / "cron" / "jobs.json"
    register_morning_call(_settings_from({"morning_time": "06:30"}), path)
    jobs = cron_store.load_jobs(path)
    (job,) = [j for j in jobs if j.get("kind") == "morning_brief_call"]
    assert job["schedule"] == "30 6 * * *"
