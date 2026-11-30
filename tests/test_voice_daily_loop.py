"""WP26: the foundation's daily loop, on a schedule inside the worker.

The driver runs the engine's own ``daily`` pipeline once per day over
the real workspace. Every test runs offline: due-ness is exercised
against hand-written ``.runs`` records in a temp workspace, the run
itself against a fake engine that records the composition (load,
init, build, finish), and the driver against stub runners.
"""
from __future__ import annotations

import json
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "shared" / "scripts", ROOT / "voice"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from mwp_voice.daily_loop import (  # noqa: E402
    STATUS_BUSY,
    STATUS_FAILED,
    STATUS_NOT_DUE,
    STATUS_RAN,
    DailyLoopDriver,
    DailyRunResult,
    build_daily_loop_driver,
    run_daily_once,
    run_recorded_today,
    start_daily_loop_in_background,
)

NOW = datetime(2026, 11, 30, 15, 0, tzinfo=timezone.utc)
TODAY_RUN_ID = "20261130T080000Z-abc123"
YESTERDAY_RUN_ID = "20261129T080000Z-def456"


def write_run(root: Path, run_id: str, summary: dict | None) -> Path:
    run_dir = root / ".runs" / run_id
    run_dir.mkdir(parents=True)
    (run_dir / "events.jsonl").write_text("")
    if summary is not None:
        (run_dir / "summary.json").write_text(json.dumps(summary))
    return run_dir


def daily_summary(outcome: str = "success", command: str = "chief_of_staff daily"):
    return {"command": command, "outcome": outcome, "run_id": TODAY_RUN_ID}


def ok_result(root: Path, now: datetime) -> DailyRunResult:
    return DailyRunResult(status=STATUS_RAN, date="2026-11-30", run_id="r1")


class RecordingRunner:
    def __init__(self, result: DailyRunResult | None = None, error: Exception | None = None):
        self.calls: list[tuple[Path, datetime]] = []
        self.result = result
        self.error = error

    def __call__(self, root: Path, now: datetime) -> DailyRunResult:
        self.calls.append((root, now))
        if self.error is not None:
            raise self.error
        assert self.result is not None
        return self.result


def make_driver(root: Path, runner) -> DailyLoopDriver:
    return DailyLoopDriver(root, tick_seconds=60.0, runner=runner, now_fn=lambda: NOW)


# -- due-ness: the workspace's own run records decide ---------------------------


def test_due_when_no_runs_exist(tmp_path):
    runner = RecordingRunner(result=DailyRunResult(status=STATUS_RAN, date="2026-11-30"))
    driver = make_driver(tmp_path, runner)
    assert driver.due() is True
    assert driver.tick() == STATUS_RAN
    assert runner.calls == [(tmp_path, NOW)]


def test_not_due_when_todays_daily_run_succeeded(tmp_path):
    write_run(tmp_path, TODAY_RUN_ID, daily_summary("success"))
    runner = RecordingRunner(result=DailyRunResult(status=STATUS_RAN, date="2026-11-30"))
    driver = make_driver(tmp_path, runner)
    assert run_recorded_today(tmp_path, now=NOW) is True
    assert driver.tick() == STATUS_NOT_DUE
    assert runner.calls == []


def test_degraded_run_also_settles_the_day(tmp_path):
    write_run(tmp_path, TODAY_RUN_ID, daily_summary("degraded"))
    assert run_recorded_today(tmp_path, now=NOW) is True


def test_failed_run_does_not_settle_the_day(tmp_path):
    write_run(tmp_path, TODAY_RUN_ID, daily_summary("failed"))
    runner = RecordingRunner(result=DailyRunResult(status=STATUS_RAN, date="2026-11-30"))
    driver = make_driver(tmp_path, runner)
    assert driver.due() is True
    assert driver.tick() == STATUS_RAN
    assert len(runner.calls) == 1


def test_interrupted_run_without_summary_does_not_settle(tmp_path):
    write_run(tmp_path, TODAY_RUN_ID, None)
    assert run_recorded_today(tmp_path, now=NOW) is False


def test_another_commands_run_does_not_settle(tmp_path):
    write_run(tmp_path, TODAY_RUN_ID, daily_summary(command="chief_of_staff doctor"))
    assert run_recorded_today(tmp_path, now=NOW) is False


def test_yesterdays_run_does_not_settle_today(tmp_path):
    write_run(tmp_path, YESTERDAY_RUN_ID, daily_summary("success"))
    assert run_recorded_today(tmp_path, now=NOW) is False


# -- single-flight and failure containment --------------------------------------


def test_single_flight_second_tick_starts_nothing(tmp_path):
    started = threading.Event()
    release = threading.Event()
    calls: list[Path] = []

    def blocking_runner(root: Path, now: datetime) -> DailyRunResult:
        calls.append(root)
        started.set()
        release.wait(timeout=10)
        return DailyRunResult(status=STATUS_RAN, date="2026-11-30")

    driver = make_driver(tmp_path, blocking_runner)
    first = threading.Thread(target=driver.tick)
    first.start()
    assert started.wait(timeout=10)
    try:
        assert driver.tick() == STATUS_BUSY
        assert calls == [tmp_path]
    finally:
        release.set()
        first.join(timeout=10)
    assert calls == [tmp_path]


def test_failed_result_is_contained_and_retried_next_tick(tmp_path):
    runner = RecordingRunner(
        result=DailyRunResult(status=STATUS_FAILED, date="2026-11-30", failure="Boom")
    )
    driver = make_driver(tmp_path, runner)
    assert driver.tick() == STATUS_FAILED
    # Nothing was recorded by the stub, so the day is still due and the
    # next tick tries again — the failure changed nothing else.
    assert driver.tick() == STATUS_FAILED
    assert len(runner.calls) == 2


def test_raising_runner_is_contained(tmp_path):
    runner = RecordingRunner(error=RuntimeError("stand-in failure"))
    driver = make_driver(tmp_path, runner)
    assert driver.tick() == STATUS_FAILED
    assert driver.tick() == STATUS_FAILED
    assert len(runner.calls) == 2


# -- the run itself: the engine's composition, counts only ----------------------

PAYLOAD = {
    "sections": {
        "briefing": {
            "suggestions_count": 3,
            "live": {
                "urgent_count": 1,
                "sources": {
                    "gmail": {"status": "ok", "count": 25},
                    "calendar": {"status": "ok", "count": 2},
                },
            },
        },
        "review_queue": {"total": 5},
    }
}


class FakeEngine:
    """Records the composition main() performs; serves canned pieces."""

    def __init__(self, *, config: dict | None, payload=None, build_error=None, warnings=False):
        self.calls: list[tuple] = []
        self._config = config
        self._payload = payload
        self._build_error = build_error
        self._warnings = warnings
        self.config_loader = SimpleNamespace(load_config=self._load_config)
        self.runtime_log = SimpleNamespace(
            init_run=self._init_run, finish_run=self._finish_run
        )
        self.chief_of_staff = SimpleNamespace(
            build_daily_payload=self._build,
            collect_review_queue_panel=self._queue_panel,
            _run_had_warnings=lambda: self._warnings,
        )

    def _load_config(self, path):
        self.calls.append(("load_config", Path(path).name))
        return self._config

    def _init_run(self, command, config, quiet=False):
        self.calls.append(("init_run", command, quiet))
        return TODAY_RUN_ID

    def _finish_run(self, outcome):
        self.calls.append(("finish_run", outcome))

    def _build(self, config, config_path):
        self.calls.append(("build_daily_payload", config_path))
        if self._build_error is not None:
            raise self._build_error
        return self._payload

    def _queue_panel(self, config):
        self.calls.append(("queue_panel",))
        return {"total": 4}


def test_run_composes_engine_and_extracts_counts(tmp_path):
    engine = FakeEngine(config={"company": {}}, payload=PAYLOAD)
    result = run_daily_once(tmp_path, engine=engine, now=NOW)
    assert result.status == STATUS_RAN
    assert result.run_id == TODAY_RUN_ID
    assert result.date == "2026-11-30"
    assert result.scanned == 25  # the gmail source, not the all-source sum
    assert result.findings == 3
    assert result.urgent == 1
    assert result.queue_total == 5
    assert result.queue_new == 1  # 5 after, 4 in the pre-run snapshot
    assert engine.calls[0] == ("load_config", "company.yaml")
    assert ("init_run", "chief_of_staff daily", True) in engine.calls
    assert engine.calls[-1] == ("finish_run", "success")


def test_run_with_warnings_finishes_degraded(tmp_path):
    engine = FakeEngine(config={"company": {}}, payload=PAYLOAD, warnings=True)
    result = run_daily_once(tmp_path, engine=engine, now=NOW)
    assert result.status == STATUS_RAN
    assert engine.calls[-1] == ("finish_run", "degraded")


def test_run_failure_is_recorded_and_contained(tmp_path):
    engine = FakeEngine(
        config={"company": {}}, build_error=ValueError("stand-in build failure")
    )
    result = run_daily_once(tmp_path, engine=engine, now=NOW)
    assert result.status == STATUS_FAILED
    assert result.failure == "ValueError"
    assert engine.calls[-1] == ("finish_run", "failed")


def test_run_without_config_fails_as_config_error(tmp_path):
    engine = FakeEngine(config=None, payload=PAYLOAD)
    result = run_daily_once(tmp_path, engine=engine, now=NOW)
    assert result.status == STATUS_FAILED
    assert result.failure == "ConfigLoadError"
    assert engine.calls[-1] == ("finish_run", "failed")


# -- enablement: sample mode and the switch keep the loop off -------------------


def test_sample_mode_disables_the_driver():
    assert build_daily_loop_driver(env={}) is None
    assert start_daily_loop_in_background(env={}) is None


def test_switch_off_disables_even_with_a_workspace(tmp_path):
    env = {"MWP_WORKSPACE_DIR": str(tmp_path), "MWP_DAILY_LOOP": "off"}
    assert build_daily_loop_driver(env=env) is None


def test_driver_builds_for_a_real_workspace(tmp_path):
    env = {"MWP_WORKSPACE_DIR": str(tmp_path), "MWP_DAILY_LOOP_TICK_SECONDS": "120"}
    driver = build_daily_loop_driver(env=env)
    assert driver is not None
    assert driver.workspace_root == tmp_path
    assert driver.tick_seconds == 120.0
