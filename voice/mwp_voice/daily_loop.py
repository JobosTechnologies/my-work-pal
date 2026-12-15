#!/usr/bin/env python3
"""The foundation's daily loop, on a schedule inside the worker (WP26).

The Chief of Staff foundation has a daily operating loop —
``chief_of_staff daily``: it collects the day's briefing sources (the
inbox scan among them), the review queue, the pipeline, the bookkeeper
and knowledge panels, and records the whole thing as a run under the
workspace's ``.runs`` directory. Until now a human had to start it (the
pilot's first real run, 2026-11-28, was started by hand). This driver
gives it a schedule: once per day, inside the worker, over the same
real workspace the calls use.

How it runs the engine — the engine's own composition, not a rewrite:

* The run is composed exactly the way ``chief_of_staff.main`` composes
  a ``daily`` invocation: ``config_loader.load_config`` for the
  workspace's ``company.yaml``, ``runtime_log.init_run`` /
  ``runtime_log.finish_run`` around ``chief_of_staff.build_daily_payload``,
  with the outcome degraded when the run emitted warnings. Nothing is
  printed: ``cmd_daily``'s rendering is for a terminal, and its text
  (which can quote inbox content) must never reach the worker's logs.
  The driver logs one content-free summary line per run instead —
  date, run id and counts only.
* The run context lives in a ``contextvars`` ContextVar in
  ``runtime_log``, so a run on this driver's thread never becomes the
  context of a live call on another thread. (The run id is also
  published in the process environment for the run's duration, as the
  engine's own CLI does, so anything the foundation starts mid-run
  joins the same run record instead of starting a rival one.)
* ``runtime_log`` never raises from ``init_run``/``finish_run``, and
  every other failure is caught here and reported by exception class
  only: a failed run cannot crash the worker, and no provider error
  text (which can carry message content) reaches the log.

Due-ness — the workspace's own records are the source of truth:

* A day counts as done when ``.runs`` holds a run folder dated today
  (run ids are UTC-timestamped, so "today" is the UTC date) whose
  ``summary.json`` records a ``chief_of_staff daily`` run with outcome
  ``success`` or ``degraded``. A restart therefore never produces a
  second run for the same day.
* A failed run (outcome ``failed``), an interrupted run (a folder with
  no ``summary.json``) and another command's run (a ``doctor`` run is
  not a daily run) do NOT settle the day: the loop retries on its next
  tick, as a schedule should.
* The first tick happens at start, so a worker that boots after a
  missed day runs the loop shortly after boot.

WP34 adds one step to the same cadence: after a successful daily
run, the meeting transcript intake (``meeting_notes.run_intake``)
processes any new transcripts over the same workspace — Meet
transcripts in Drive, files in the workspace ``meetings/`` drop
folder — into meeting notes plus review-queue items. It is
best-effort in the same way the run is: a failure is reported by
exception class only, never crashes the loop, and never blocks the
day's run from settling (the intake retries on the next day's run;
its own state file makes a retry a no-op for anything already
processed). The intake is injectable exactly like the engine, and
only the production composition passes it — a run composed by hand
or by tests settles the day without touching transcripts.

WP38 adds two more steps on the same terms, both injectable, both
production-only, both contained exactly like the intake:

* The core-five deadlines step (``core_five.collect_deadlines_detail``,
  the template's deadline engine over the workspace config) runs
  after the payload is built. Its overdue deadlines COUNT toward the
  run's urgency tally — the live briefing's own deadlines source
  drops overdue dates (its ``--within`` window starts at today), so
  without this step an overdue deadline never made the day urgent.
  The detail is also stamped into the payload's ``deadlines``
  section for the brief renderers. A failure leaves the payload's
  counts exactly as they were.
* The knowledge maintenance step (``core_five.run_knowledge_maintenance``,
  the note-taker's silent run) runs after the intake, folding the
  intake's new meeting notes and the day's Drive changes into the
  workspace wiki with a change-log entry. The result records only
  whether anything changed — the brief surfaces it as one line,
  "Notes updated", and nothing more.

WP39 adds the last step on the same terms — injectable,
production-only, contained:

* The urgent step scores the run's candidates with the call brain
  (``call_brain.score_candidate``): the review queue's waiting items
  (WP38's ``collect_queue_candidates``) and the deadlines detail's
  overdue entries. Every candidate at or above the workspace's
  ``urgent_threshold`` is passed to the urgent trigger — in
  production the scheduler driver's ``request_urgent``, reached
  through its thread-safe registry — whose planner then decides
  place / hold under the usual limits, quiet hours and spacing.
  With the trigger wired, the result's ``urgent`` count is the
  number of items actually passed to it (before WP39 the tally was
  the briefing's own count and nothing was ever passed anywhere);
  a hand-composed run with no trigger keeps the WP38 tally.

WP47 adds one more step, on different terms from the run steps:
the starter-jobs step runs on EVERY tick, due day or not — a job
the owner started from the app (jobs.py: inbox triage, a brief, an
invoice chase, tomorrow's prep) must not wait for tomorrow's daily
run. It processes the workspace's pending jobs under the same
single-flight lock, before the due check, contained exactly like
the rest: a failure settles its own job inside the store and is
logged by class here; the tick's own outcome is the daily run's,
unchanged. With no jobs store file the step is a no-op that never
even loads the workspace config.

WP49 puts the owner's switches over the standing work: the
``daily_jobs`` section of company.yaml (voice_config's
DailyJobs), written from the app's Settings through the WP31
settings road. The driver resolves the switches fresh from the
workspace file on every tick — a write lands on the next tick,
no restart — and with ``daily_run`` off the tick settles without
running and reports ``disabled``, which is not a failure: the
day stays due, and switching the job back on runs it on a later
tick. The production runner passes the same resolved switches
into the run, which skips the intake step when ``meeting_notes``
is off, the knowledge step when ``notes_upkeep`` is off, and the
urgent step when ``urgent_calls`` is off. Hand-composed runs (no
switches passed) run every step exactly as before, and the WP47
starter jobs are never gated: they are work the owner asked for,
not standing work.

Cadence and coexistence:

* The driver ticks every ``MWP_DAILY_LOOP_TICK_SECONDS`` (default
  300s) and runs at most one run per tick, on its own daemon thread,
  under a single-flight lock: a tick that arrives while a run is in
  progress starts nothing. It is a different cadence from the WP21
  scheduler driver (which asks its planner every minute and dials);
  the two share nothing but the workspace they both serve, and neither
  waits on the other.
* Real-workspace mode only. In sample mode (no ``MWP_WORKSPACE_DIR``)
  and when the switch is off (``MWP_DAILY_LOOP=off``), the starter
  returns None and nothing runs. Registry mode (WP23) is not served
  yet: the loop serves the one workspace ``MWP_WORKSPACE_DIR`` names.
"""
from __future__ import annotations

import json
import logging
import os
import re
import sys
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Mapping

from .voice_config import (
    DailyJobs,
    resolve_daily_jobs_for_workspace,
    resolve_daily_loop_settings,
    resolve_workspace_dir,
)

logger = logging.getLogger("mwp_voice.daily_loop")

_VOICE_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _VOICE_DIR.parents[1]
_SCRIPTS = _REPO_ROOT / "shared" / "scripts"
_BRIEFING_SCRIPTS = _REPO_ROOT / "skills" / "daily-briefing" / "scripts"
for _p in (_SCRIPTS, _BRIEFING_SCRIPTS):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

# The command line the engine records for a daily run (runtime_log's
# summary.json carries it verbatim; the pilot's first run reads
# "chief_of_staff daily"). Due-ness only trusts summaries from this
# command — a doctor run must not settle the day.
DAILY_COMMAND = "chief_of_staff daily"

# The engine's run-id shape (runtime_log._new_run_id): a UTC timestamp
# and six hex characters, e.g. 20261128T190833Z-d83ef8.
_RUN_DIR_RE = re.compile(r"^(\d{8})T\d{6}Z-[0-9a-f]{6}$")

# Outcomes that settle the day. "failed" is deliberately absent: a
# failed run retries on the next tick instead of settling.
_DONE_OUTCOMES = frozenset({"success", "degraded"})

STATUS_RAN = "ran"
STATUS_FAILED = "failed"
STATUS_NOT_DUE = "not_due"
STATUS_BUSY = "busy"
# WP49: the owner switched the daily run off; the tick settled
# without running. Distinct from a failure — nothing is wrong,
# and the day stays due for when the switch comes back on.
STATUS_DISABLED = "disabled"


class ConfigLoadError(RuntimeError):
    """The workspace config did not load; the run is recorded failed."""


@dataclass(frozen=True)
class DailyRunResult:
    """One daily run's outcome, as counts only — safe to log whole."""

    status: str  # STATUS_RAN or STATUS_FAILED
    date: str  # the UTC date the run was for, YYYY-MM-DD
    run_id: str | None = None
    scanned: int | None = None  # messages the inbox source returned
    findings: int | None = None  # suggestions the scan produced
    urgent: int | None = None  # urgent items in the live briefing; with the
    # WP39 urgent trigger wired, the items actually passed to request_urgent
    queue_total: int | None = None  # review queue size after the run
    queue_new: int | None = None  # growth over the pre-run snapshot
    failure: str | None = None  # exception class when status is failed
    notes_new: int | None = None  # WP34: meeting notes the intake wrote
    intake_failure: str | None = None  # WP34: intake exception class, if it failed
    deadlines_overdue: int | None = None  # WP38: overdue deadlines in the run
    deadlines_due_soon: int | None = None  # WP38: deadlines due within 30 days
    knowledge_updated: bool | None = None  # WP38: the silent knowledge run changed notes
    knowledge_failure: str | None = None  # WP38: knowledge exception class, if it failed


# -- due-ness -------------------------------------------------------------------


def run_recorded_today(root: str | Path, *, now: datetime) -> bool:
    """True when the workspace already holds a settled daily run for today.

    Reads only the engine's own run records: a ``.runs`` folder dated
    today (UTC, matching the run-id timestamps) whose ``summary.json``
    names the daily command and a settled outcome. Anything unreadable
    is treated as "not a record" rather than an error — a corrupt
    folder must not block the day's run, and must not crash the check.
    """
    runs_dir = Path(root) / ".runs"
    if not runs_dir.is_dir():
        return False
    today = now.strftime("%Y%m%d")
    try:
        entries = list(runs_dir.iterdir())
    except OSError:
        return False
    for entry in entries:
        if not entry.is_dir():
            continue
        match = _RUN_DIR_RE.match(entry.name)
        if match is None or match.group(1) != today:
            continue
        try:
            summary = json.loads((entry / "summary.json").read_text())
        except Exception:
            continue  # an interrupted or unreadable run settles nothing
        if not isinstance(summary, Mapping):
            continue
        command = str(summary.get("command") or "")
        if not command.startswith(DAILY_COMMAND):
            continue
        if summary.get("outcome") in _DONE_OUTCOMES:
            return True
    return False


# -- the run --------------------------------------------------------------------


def _load_engine() -> SimpleNamespace:
    """The foundation modules the run composes, imported lazily.

    Importing the engine is heavy and only this driver needs it, so the
    worker's import path stays as light as it was; tests inject a fake
    engine instead of importing the real one.
    """
    import chief_of_staff
    import config_loader
    import runtime_log

    return SimpleNamespace(
        chief_of_staff=chief_of_staff,
        config_loader=config_loader,
        runtime_log=runtime_log,
    )


def _as_count(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _queue_total(engine: SimpleNamespace, config: Any) -> int | None:
    """The review queue's size right now, or None when it cannot be read."""
    try:
        panel = engine.chief_of_staff.collect_review_queue_panel(config)
    except Exception:
        return None
    if isinstance(panel, Mapping):
        return _as_count(panel.get("total"))
    return None


def _payload_counts(payload: Any) -> dict[str, int | None]:
    """The summary counts from a daily payload — numbers, never content."""
    counts: dict[str, int | None] = {
        "scanned": None,
        "findings": None,
        "urgent": None,
        "queue_total": None,
    }
    if not isinstance(payload, Mapping):
        return counts
    sections = payload.get("sections")
    if not isinstance(sections, Mapping):
        return counts
    briefing = sections.get("briefing")
    if isinstance(briefing, Mapping):
        counts["findings"] = _as_count(briefing.get("suggestions_count"))
        live = briefing.get("live")
        if isinstance(live, Mapping):
            counts["urgent"] = _as_count(live.get("urgent_count"))
            sources = live.get("sources")
            if isinstance(sources, Mapping) and sources:
                per_source = {
                    name: _as_count(src.get("count"))
                    for name, src in sources.items()
                    if isinstance(src, Mapping)
                }
                if per_source.get("gmail") is not None:
                    # The inbox scan: the messages the mail source read.
                    counts["scanned"] = per_source["gmail"]
                else:
                    known = [c for c in per_source.values() if c is not None]
                    counts["scanned"] = sum(known) if known else None
    queue = sections.get("review_queue")
    if isinstance(queue, Mapping):
        counts["queue_total"] = _as_count(queue.get("total"))
    return counts


def _run_had_warnings(engine: SimpleNamespace) -> bool:
    """Mirror chief_of_staff.main's degraded check, guarded like it is."""
    helper = getattr(engine.chief_of_staff, "_run_had_warnings", None)
    if helper is None:
        return False
    try:
        return bool(helper())
    except Exception:
        return False


def _record_connection_health(
    core: SimpleNamespace | None,
    root: Path,
    payload: Any,
    now: datetime,
    config: Any = None,
) -> bool:
    """True when a mail or calendar read failed; records it for the app.

    The outcome is judged from the payload itself, so a failed write
    never hides a failed read. WP58: a connection that newly needs
    reconnecting is reported to support once (when alerts are
    configured); the record remembers it until the connection reads
    again. Every step is contained and logged.
    """
    if core is None or not hasattr(core, "connection_problems"):
        return False
    try:
        problems = dict(core.connection_problems(payload) or {})
    except Exception:
        problems = {}
    stamp_of = getattr(core, "connection_health_stamp", None)
    before = _contained_stamp(stamp_of, root)
    alerted: list[str] = []
    reader = getattr(core, "recorded_support_alerts", None)
    if reader is not None:
        try:
            alerted = list(reader(root))
        except Exception:
            alerted = []
    # WP84e: a Google grant that never allowed the read needs support's
    # reconnect too, so it alerts the same way.
    reconnect = [k for k in ("email", "calendar")
                 if problems.get(k) in ("reconnect", "no_access")]
    alerted = [k for k in alerted if k in reconnect]
    new = [k for k in reconnect if k not in alerted]
    alert = getattr(core, "send_reconnect_alert", None)
    if new and alert is not None:
        try:
            if alert(
                business=_business_name(config),
                workspace=root.name,
                broken=new,
                checked_at=now.isoformat(),
            ):
                alerted.extend(new)
        except Exception:
            logger.exception("daily loop: support alert failed")
    if stamp_of is not None and _contained_stamp(stamp_of, root) != before:
        # The record changed while this run was reading or sending —
        # a token import renewed the connection. That record is newer
        # than this run's view; keep it.
        logger.info("daily loop: connection record changed mid-run; kept")
        return bool(problems)
    try:
        core.write_connection_health(
            root, payload, now=now, support_alerted=alerted
        )
    except Exception:
        logger.exception("daily loop: connection health write failed")
    return bool(problems)


def _contained_stamp(stamp_of: Any, root: Path) -> Any:
    if stamp_of is None:
        return None
    try:
        return stamp_of(root)
    except Exception:
        return None


def _business_name(config: Any) -> str:
    """The business's name for support's eyes: config, then env."""
    company = config.get("company") if isinstance(config, Mapping) else None
    name = company.get("name") if isinstance(company, Mapping) else None
    if isinstance(name, str) and name.strip():
        return name.strip()
    return (os.environ.get("MWP_BUSINESS_NAME") or "").strip() or "unnamed business"


# An intake takes the workspace root and the loaded config and returns
# the intake's result mapping (meeting_notes.run_intake's shape). Tests
# inject fakes; production composes the real intake.
Intake = Callable[[Path, Any], Mapping[str, Any]]


def _production_intake(root: Path, config: Any) -> Mapping[str, Any]:
    """The WP34 transcript intake over the real workspace."""
    import meeting_notes

    return meeting_notes.run_intake(config, project_root=root)


# A core step (WP38) is the core-five module's surface the loop uses:
# the deadlines detail, and (WP39) the queue candidates the urgent
# step scores. Tests inject fakes; production composes the real
# module.
def _load_core() -> SimpleNamespace:
    from . import core_five, support_alert

    return SimpleNamespace(
        collect_deadlines_detail=core_five.collect_deadlines_detail,
        collect_queue_candidates=core_five.collect_queue_candidates,
        connection_problems=core_five.connection_problems,
        write_connection_health=core_five.write_connection_health,
        recorded_support_alerts=core_five.recorded_support_alerts,
        connection_health_stamp=core_five.connection_health_stamp,
        send_reconnect_alert=support_alert.send_reconnect_alert,
    )


# An urgent trigger (WP39) takes one scored candidate dict (the
# call brain's ScoredCandidate.as_dict shape) and returns True when
# the item was actually handed to the scheduler's urgent road.
# Tests inject fakes; production fires into the registered driver.
UrgentTrigger = Callable[[Mapping[str, Any]], bool]


def _production_urgent_trigger(candidate: Mapping[str, Any]) -> bool:
    """Fire one urgent candidate into the scheduler driver (WP39).

    The driver registers itself when it starts (scheduler_driver's
    urgent registry); with no driver running — outbound
    unprovisioned, or the driver off — nothing is passed anywhere
    and this returns False, which is what the run's urgent count
    then honestly reports.
    """
    from .scheduler_driver import fire_urgent

    summary = str(candidate.get("summary") or candidate.get("item_id") or "")
    return fire_urgent(
        f"urgent (score {candidate.get('score')}): {summary}",
        item_id=str(candidate.get("item_id") or "") or None,
        score=int(candidate.get("score") or 0),
        parts=dict(candidate.get("parts") or {}),
    )


def _urgent_candidates(
    core: SimpleNamespace,
    config: Any,
    deadlines_detail: Mapping[str, Any] | None,
) -> list[dict[str, Any]]:
    """The urgent step's candidates: queue items + overdue deadlines.

    Queue candidates come from WP38's collector (id, type, risk,
    summary, created_at). Overdue deadlines become candidates of
    their own — an overdue date is an urgent trigger even when no
    queue item exists for it (the task's own example). A collector
    that fails yields its empty half, never a crashed step.
    """
    candidates: list[dict[str, Any]] = []
    try:
        for row in core.collect_queue_candidates(config) or []:
            if isinstance(row, Mapping):
                candidates.append({**dict(row), "kind": "queue"})
    except Exception:
        pass
    if isinstance(deadlines_detail, Mapping):
        for entry in deadlines_detail.get("overdue") or []:
            if not isinstance(entry, Mapping):
                continue
            name = str(entry.get("name") or "")
            candidates.append(
                {
                    "id": f"deadline:{name}",
                    "kind": "deadline",
                    "name": name,
                    "summary": (
                        f"Overdue deadline: {name} "
                        f"(due {entry.get('due_date')})"
                    ),
                    "days_until": entry.get("days_until"),
                    "due_date": entry.get("due_date"),
                }
            )
    return candidates


def _run_urgent_step(
    core: SimpleNamespace,
    config: Any,
    *,
    deadlines_detail: Mapping[str, Any] | None,
    now: datetime,
    trigger: UrgentTrigger,
) -> int:
    """Score the candidates; pass the urgent ones to the trigger.

    Returns how many items the trigger actually accepted. Scoring
    uses the workspace's own call rules (thresholds and type lists
    from its ``call_rules`` section) and its known people, resolved
    here from the loaded config; anything unreadable falls back to
    the default rules rather than failing the run.
    """
    from .call_brain import known_people_from_config, score_candidates
    from .voice_config import resolve_call_rules

    section: Any = None
    briefing: Any = None
    try:
        section = config.get("call_rules")
        delivery = config.get("delivery")
        if isinstance(delivery, Mapping):
            briefing = delivery.get("briefing_time")
    except Exception:
        section = None
    rules = resolve_call_rules(
        section if isinstance(section, Mapping) else None,
        briefing_time=briefing,
    )
    try:
        people = known_people_from_config(config)
    except Exception:
        people = []
    scored = score_candidates(
        _urgent_candidates(core, config, deadlines_detail),
        now=now,
        rules=rules,
        known_people=people,
    )
    passed = 0
    for candidate in scored:
        if candidate.score < rules.urgent_threshold:
            continue
        try:
            accepted = trigger(candidate.as_dict())
        except Exception:
            accepted = False
        if accepted:
            passed += 1
    return passed


# A knowledge step (WP38) takes the workspace root, the loaded config
# and the intake's result (or None) and returns the maintenance
# result mapping. Tests inject fakes; production composes the real
# silent run.
Knowledge = Callable[[Path, Any, Mapping[str, Any] | None], Mapping[str, Any]]


def _production_knowledge(
    root: Path, config: Any, intake_result: Mapping[str, Any] | None
) -> Mapping[str, Any]:
    """The WP38 silent knowledge run over the real workspace.

    Folds the intake's new meeting notes and the day's Drive changes
    (one best-effort read through the briefing's own Drive source;
    a Drive failure simply means no files are noted today).
    """
    from . import core_five

    notes: list[Any] = []
    if isinstance(intake_result, Mapping):
        notes = list(intake_result.get("notes") or [])
    drive_items: list[str] = []
    try:
        import daily_briefing

        env = daily_briefing.collect_drive(config, root)
        items = env.get("items") if isinstance(env, Mapping) else env
        for item in items or []:
            if isinstance(item, Mapping) and item.get("name"):
                drive_items.append(str(item["name"]))
    except Exception:
        drive_items = []
    return core_five.run_knowledge_maintenance(
        config, root, meeting_notes=notes, drive_items=drive_items
    )


def run_daily_once(
    root: str | Path,
    *,
    engine: SimpleNamespace | None = None,
    now: datetime | None = None,
    intake: Intake | None = None,
    core: SimpleNamespace | None = None,
    knowledge: Knowledge | None = None,
    urgent: UrgentTrigger | None = None,
    daily_jobs: DailyJobs | None = None,
) -> DailyRunResult:
    """Run the foundation's daily loop once over the workspace at ``root``.

    The composition is ``chief_of_staff.main``'s own: load the config,
    open a runtime-log run, build the daily payload, finish the run
    with the outcome (degraded when the run warned, failed when it
    raised). The payload's rendered text is never printed or logged —
    only the counts in the returned result leave this function.

    Never raises: any failure comes back as a failed result carrying
    the exception's class, and the run record (when one could be
    opened) is finished as failed so due-ness retries on the next tick.

    ``daily_jobs`` (WP49) carries the owner's everyday-jobs switches
    for this run: a step whose switch is off is skipped outright.
    The production runner resolves and passes them; a hand-composed
    run passes none and every step runs, exactly as before WP49.
    """
    now = now or datetime.now(timezone.utc)
    date = now.strftime("%Y-%m-%d")
    root = Path(root)
    config_path = root / "company.yaml"
    engine = engine if engine is not None else _load_engine()
    run_id: str | None = None
    started = False
    outcome = "success"
    payload: Any = None
    queue_before: int | None = None
    failure: str | None = None
    try:
        config = engine.config_loader.load_config(config_path)
        run_id = engine.runtime_log.init_run(DAILY_COMMAND, config, quiet=True)
        started = True
        if config is None:
            raise ConfigLoadError("workspace config did not load")
        queue_before = _queue_total(engine, config)
        payload = engine.chief_of_staff.build_daily_payload(
            config, str(config_path)
        )
        if _run_had_warnings(engine):
            outcome = "degraded"
        # WP53: a mail or calendar read that failed makes the run
        # degraded, and its status is recorded for the app.
        if _record_connection_health(core, root, payload, now, config):
            outcome = "degraded"
    except Exception as exc:
        outcome = "failed"
        failure = type(exc).__name__
    finally:
        if started:
            try:
                engine.runtime_log.finish_run(outcome)
            except Exception:
                pass  # finish_run is documented never to raise; belt and braces
    counts = _payload_counts(payload)
    queue_total = counts["queue_total"]
    queue_new: int | None = None
    if queue_before is not None and queue_total is not None:
        growth = queue_total - queue_before
        queue_new = growth if growth >= 0 else None
    # WP38: the deadlines step rides the same run, right after the
    # payload. Overdue deadlines join the urgency tally (the live
    # briefing's window excludes them — see the module docstring) and
    # the detail is stamped into the payload for the brief renderers.
    # Contained like everything else here: a failure leaves the
    # payload's counts exactly as they were.
    deadlines_overdue: int | None = None
    deadlines_due_soon: int | None = None
    deadlines_detail: Mapping[str, Any] | None = None
    if failure is None and core is not None:
        try:
            detail = core.collect_deadlines_detail(config)
            if isinstance(detail, Mapping) and detail.get("available"):
                deadlines_detail = detail
                overdue_list = detail.get("overdue") or []
                soon_list = detail.get("due_soon") or []
                deadlines_overdue = len(overdue_list)
                deadlines_due_soon = len(soon_list)
                if counts["urgent"] is not None:
                    counts["urgent"] += deadlines_overdue
                else:
                    counts["urgent"] = deadlines_overdue
                if isinstance(payload, dict):
                    sections = payload.get("sections")
                    if isinstance(sections, dict):
                        sections["deadlines"] = {
                            "available": True,
                            "overdue": list(overdue_list),
                            "due_soon": list(soon_list),
                        }
        except Exception:
            deadlines_overdue = deadlines_due_soon = None
    # WP34: the transcript intake rides the same run, after the payload
    # is built. Its failure is recorded by class and never turns a good
    # run failed — the day still settles, and the intake's own state
    # file makes tomorrow's retry skip whatever did get processed.
    # WP49: the owner's meeting_notes switch gates the step — off,
    # no transcripts are read at all.
    notes_new: int | None = None
    intake_failure: str | None = None
    intake_result: Mapping[str, Any] | None = None
    if (
        failure is None
        and intake is not None
        and (daily_jobs is None or daily_jobs.meeting_notes)
    ):
        try:
            intake_result = intake(root, config)
            if isinstance(intake_result, Mapping):
                notes_new = _as_count(intake_result.get("processed"))
        except Exception as exc:
            intake_failure = type(exc).__name__
    # WP38: the silent knowledge run comes last — it folds the
    # intake's new meeting notes into the workspace wiki. Same
    # containment: a failure is recorded by class, the day settles.
    # WP49: the owner's notes_upkeep switch gates the step.
    knowledge_updated: bool | None = None
    knowledge_failure: str | None = None
    if (
        failure is None
        and knowledge is not None
        and (daily_jobs is None or daily_jobs.notes_upkeep)
    ):
        try:
            knowledge_result = knowledge(root, config, intake_result)
            if isinstance(knowledge_result, Mapping):
                knowledge_updated = bool(knowledge_result.get("changed"))
        except Exception as exc:
            knowledge_failure = type(exc).__name__
    # WP39: the urgent step runs last, over the freshest queue (the
    # intake may have added items). With a trigger wired, the run's
    # urgent count becomes the number of items actually passed to
    # request_urgent — the tally the step can stand behind. Without
    # one, the WP38 tally (the briefing's count plus overdue
    # deadlines) stands as it was. Contained like the other steps:
    # a failure leaves the counts exactly as they were.
    # WP49: the owner's urgent_calls switch gates the step — off,
    # nothing is scored and nothing is passed to the urgent road;
    # the WP38 tally stands, as it does with no trigger wired.
    if (
        failure is None
        and core is not None
        and urgent is not None
        and (daily_jobs is None or daily_jobs.urgent_calls)
    ):
        try:
            counts["urgent"] = _run_urgent_step(
                core,
                config,
                deadlines_detail=deadlines_detail,
                now=now,
                trigger=urgent,
            )
        except Exception:
            pass
    return DailyRunResult(
        status=STATUS_FAILED if failure is not None else STATUS_RAN,
        date=date,
        run_id=run_id,
        scanned=counts["scanned"],
        findings=counts["findings"],
        urgent=counts["urgent"],
        queue_total=queue_total,
        queue_new=queue_new,
        failure=failure,
        notes_new=notes_new,
        intake_failure=intake_failure,
        deadlines_overdue=deadlines_overdue,
        deadlines_due_soon=deadlines_due_soon,
        knowledge_updated=knowledge_updated,
        knowledge_failure=knowledge_failure,
    )


# -- the driver -----------------------------------------------------------------

# A runner takes the workspace root and the moment the tick fired, and
# returns the run's result. Tests inject fakes; production composes
# run_daily_once with the real engine.
Runner = Callable[[Path, datetime], DailyRunResult]


# An everyday-jobs resolver (WP49) takes the workspace root and
# returns the owner's switches as persisted in its company.yaml.
# Tests inject fakes; production resolves from the file, fresh on
# every call, so a settings write is honoured on the next tick.
JobsResolver = Callable[[Path], DailyJobs]


def _production_daily_jobs(root: Path) -> DailyJobs:
    return resolve_daily_jobs_for_workspace(root)


def _production_runner(root: Path, now: datetime) -> DailyRunResult:
    return run_daily_once(
        root,
        now=now,
        intake=_production_intake,
        core=_load_core(),
        knowledge=_production_knowledge,
        urgent=_production_urgent_trigger,
        daily_jobs=_production_daily_jobs(root),
    )


# A job step (WP47) takes the workspace root and the tick's moment
# and returns how many starter jobs it processed. Tests inject
# fakes; production composes jobs.process_pending_jobs.
JobStep = Callable[[Path, datetime], int]


def _production_job_step(root: Path, now: datetime) -> int:
    from . import jobs

    return jobs.process_pending_jobs(root, now=now)


class DailyLoopDriver:
    """Ticks on an interval; runs the daily loop when the day is unsettled."""

    def __init__(
        self,
        workspace_root: str | Path,
        *,
        tick_seconds: float = 300.0,
        runner: Runner | None = None,
        job_step: JobStep | None = None,
        jobs_resolver: JobsResolver | None = None,
        now_fn: Callable[[], datetime] | None = None,
        pin_watch: Any = None,
    ) -> None:
        self.workspace_root = Path(workspace_root)
        self.tick_seconds = tick_seconds
        # WP79e-1b-2c: one heads-up when PIN approvals pause. Built
        # lazily so a broken import can never stop the driver.
        self._pin_watch = pin_watch
        self._runner = runner if runner is not None else _production_runner
        self._job_step = job_step if job_step is not None else _production_job_step
        self._jobs_resolver = (
            jobs_resolver if jobs_resolver is not None else _production_daily_jobs
        )
        self._now_fn = now_fn or (lambda: datetime.now(timezone.utc))
        self._lock = threading.Lock()
        self._stop = threading.Event()

    def due(self, *, now: datetime | None = None) -> bool:
        """Whether today still needs its daily run."""
        return not run_recorded_today(
            self.workspace_root, now=now or self._now_fn()
        )

    def tick(self) -> str:
        """One check: run the loop if due. Returns what happened.

        Single-flight: the lock is taken without waiting, so a tick
        that lands while a run is in progress starts nothing and
        reports ``busy``. A run's failure is contained here — the
        result is logged by class and the driver ticks on.
        """
        if not self._lock.acquire(blocking=False):
            return STATUS_BUSY
        try:
            now = self._now_fn()
            # WP47: starter jobs run on every tick, due day or not.
            # Contained like everything else here: a failing step is
            # logged by class and the tick carries on to the run.
            try:
                processed = self._job_step(self.workspace_root, now)
                if processed:
                    logger.info(
                        "daily loop: %d starter job(s) processed", processed
                    )
            except Exception as exc:
                logger.warning(
                    "daily loop: starter job step failed (%s); "
                    "the worker is unaffected",
                    type(exc).__name__,
                )
            # WP79e-1b-2c: watch for paused PIN approvals on every
            # tick, before the daily_run switch and due-ness, so a
            # switched-off or already-run day still watches. It reads
            # the PIN files only, under their lock; Slack and email
            # sends are bounded by their own timeouts. Contained: a
            # failure is logged by class and the tick carries on.
            try:
                if self._pin_watch is None:
                    from .pin_pause_notice import PauseWatcher

                    self._pin_watch = PauseWatcher(self.workspace_root)
                self._pin_watch.watch(now)
            except Exception as exc:
                logger.warning(
                    "daily loop: PIN pause watch failed (%s); "
                    "the worker is unaffected",
                    type(exc).__name__,
                )
            # WP49: the owner's daily_run switch, resolved fresh
            # from the workspace file on this tick. Off, the tick
            # settles without running and reports disabled — not a
            # failure, and the day stays due. Contained like the
            # rest: a resolver failure resolves to the defaults
            # (all on), never to off.
            try:
                toggles = self._jobs_resolver(self.workspace_root)
            except Exception as exc:
                logger.warning(
                    "daily loop: everyday-jobs resolution failed (%s); "
                    "the defaults (all on) apply",
                    type(exc).__name__,
                )
                toggles = DailyJobs()
            if not toggles.daily_run:
                logger.info(
                    "daily loop: the daily run is switched off for "
                    "this workspace; the tick settles without running"
                )
                return STATUS_DISABLED
            if not self.due(now=now):
                return STATUS_NOT_DUE
            result = self._runner(self.workspace_root, now)
            if result.status == STATUS_RAN:
                logger.info(
                    "daily loop: %s run %s ok "
                    "(scanned %s, findings %s, urgent %s, queue %s, new %s)",
                    result.date,
                    result.run_id or "unknown",
                    _count_text(result.scanned),
                    _count_text(result.findings),
                    _count_text(result.urgent),
                    _count_text(result.queue_total),
                    _count_text(result.queue_new),
                )
                if result.notes_new:
                    logger.info(
                        "daily loop: meeting intake wrote %s new note(s)",
                        result.notes_new,
                    )
                if result.intake_failure:
                    logger.warning(
                        "daily loop: meeting intake failed (%s); "
                        "it retries on the next run",
                        result.intake_failure,
                    )
                if result.deadlines_overdue:
                    logger.info(
                        "daily loop: %s overdue deadline(s) counted "
                        "toward urgency",
                        result.deadlines_overdue,
                    )
                if result.knowledge_updated:
                    logger.info("daily loop: knowledge notes updated")
                if result.knowledge_failure:
                    logger.warning(
                        "daily loop: knowledge maintenance failed (%s); "
                        "it retries on the next run",
                        result.knowledge_failure,
                    )
                return STATUS_RAN
            logger.warning(
                "daily loop: run for %s failed (%s); "
                "it stays due and retries on the next tick",
                result.date,
                result.failure or "unknown",
            )
            return STATUS_FAILED
        except Exception as exc:
            # The runner contract is never to raise; if an injected or
            # future runner breaks it, the driver still must not.
            logger.warning(
                "daily loop: tick failed (%s); the worker is unaffected",
                type(exc).__name__,
            )
            return STATUS_FAILED
        finally:
            self._lock.release()

    def run(self) -> None:
        """Tick, wait, repeat, until stopped. The first tick is immediate."""
        while not self._stop.is_set():
            self.tick()
            self._stop.wait(self.tick_seconds)

    def stop(self) -> None:
        self._stop.set()


def _count_text(value: int | None) -> str:
    return str(value) if value is not None else "unknown"


def build_daily_loop_driver(
    env: Mapping[str, str] | None = None,
) -> DailyLoopDriver | None:
    """The driver for this environment, or None when the loop stays off.

    Off means: the switch says off, or there is no real workspace
    (sample mode) — the daily loop serves the configured workspace
    only, and a sample deployment has nothing to refresh.
    """
    settings = resolve_daily_loop_settings(env)
    if not settings.enabled:
        return None
    workspace = resolve_workspace_dir(env)
    if not workspace:
        return None
    return DailyLoopDriver(workspace, tick_seconds=settings.tick_seconds)


def start_daily_loop_in_background(
    env: Mapping[str, str] | None = None,
) -> threading.Thread | None:
    """Start the daily loop on its own daemon thread; None when it is off.

    The worker's live calls own the main loop; the daily loop gets a
    thread of its own so nothing it does — a slow provider read, a
    foundation hiccup, an outright bug — can reach a call in progress.
    Any failure here is logged and swallowed for the same reason: the
    worker carries on without the schedule.
    """
    try:
        driver = build_daily_loop_driver(env=env)
        if driver is None:
            return None

        def _run() -> None:
            try:
                driver.run()
            except Exception:
                logger.exception("daily loop stopped unexpectedly")

        thread = threading.Thread(
            target=_run, name="mwp-daily-loop", daemon=True
        )
        thread.start()
        return thread
    except Exception:
        logger.exception("daily loop failed to start; worker continues without it")
        return None
