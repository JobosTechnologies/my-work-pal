#!/usr/bin/env python3
"""WP48: usage — what the worker has recorded, counted plainly.

The owner-facing Usage view is built from this summary, and every
number in it traces to a record the worker already keeps:

* scans — the daily loop's own run records, ``.runs/*/summary.json``
  whose command is the daily command (the same records
  ``GET /internal/scan`` reads its latest from), dated by
  ``started_at``.
* calls — the scheduler's call log, ``call-log.jsonl`` in the
  workspace root. Only outcome entries count as calls placed: a
  ``morning_brief`` or ``urgent`` entry with action ``answered`` or
  ``no_answer``, and an ``item_call`` entry with one of the WP39
  outcomes (``answered``, ``no_answer``, ``voicemail``). Entries
  sharing a ``call_ref`` are one physical call (the SIP layer's
  "answered" and the answering-machine verdict for the same room),
  and a voicemail verdict in the group settles the call as
  voicemail, not answered. Decisions, holds and scheduled
  follow-ups are not calls and never count. No call duration is
  recorded anywhere in the workspace, so this summary carries no
  call minutes — none are estimated.
* jobs — the WP47 starter-job store, ``jobs.json``: jobs that ran
  to a finish (status ``done`` or ``failed``), dated by
  ``finished_at`` and counted by kind. A job still pending or
  running has not run and does not count.
* approvals — the workspace ``state.db`` ``pending_actions`` table,
  whose transitions are the same ones the audit log records:
  actions in state ``executed``, dated by ``executed_at``, count
  as approvals carried out; actions in state ``cancelled`` or
  ``dismissed``, dated by ``cancelled_at`` / ``dismissed_at``,
  count as turned down. Spend envelopes (type
  ``data.spend_envelope``) are budget approvals, not queue work,
  and are excluded from both counts.
* paid data calls and recorded cost — the spend ledger (the
  ``spend_ledger`` kv store in ``state.db``): reservations in
  status ``recorded``, dated by ``recorded_at``. The cost is the
  reservation's recorded ``actual``, summed per currency, the
  currency named by the reservation's spend envelope. A
  reservation whose envelope names no currency still counts as a
  call; its cost joins no total rather than a guessed one.

Windows are calendar dates as the records themselves carry them:
the current calendar month, the last 30 days (today and the 29
days before it), and a per-day breakdown of the last 7 days.
Records dated after today (a clock set wrong somewhere) fall
outside every window but still count toward ``any_records``.

Each source is read under its own guard: a damaged or missing
store contributes zeros for its categories, never an error, so
one bad file cannot blank the whole page. Nothing here writes.
"""
from __future__ import annotations

import json
import logging
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Mapping

from .daily_loop import DAILY_COMMAND
from .jobs import JobsStore

logger = logging.getLogger("mwp_voice.usage")

_SPEND_ENVELOPE_TYPE = "data.spend_envelope"
_CALL_OUTCOME_KINDS = {
    "morning_brief": ("answered", "no_answer"),
    "urgent": ("answered", "no_answer"),
    "item_call": ("answered", "no_answer", "voicemail"),
}


def _record_date(value: Any) -> date | None:
    """The calendar date a record's own timestamp carries, or None."""
    if not isinstance(value, str) or len(value) < 10:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def _empty_counts() -> dict[str, Any]:
    return {
        "calls_placed": 0,
        "calls_answered": 0,
        "scans_run": 0,
        "jobs_run": 0,
        "jobs_by_kind": {},
        "approvals_executed": 0,
        "approvals_rejected": 0,
        "paid_data_calls": 0,
        "recorded_cost": {},
    }


class _Windows:
    """The three windows, and a counts bucket for each day in range."""

    def __init__(self, today: date) -> None:
        self.today = today
        self.month_start = today.replace(day=1)
        self.window_start = today - timedelta(days=29)
        self.week_start = today - timedelta(days=6)
        self.month = _empty_counts()
        self.last_30_days = _empty_counts()
        self.days: dict[date, dict[str, Any]] = {
            self.week_start + timedelta(days=i): _empty_counts()
            for i in range(7)
        }
        self.any_records = False

    def buckets_for(self, day: date | None) -> list[dict[str, Any]]:
        """Every window bucket a record dated ``day`` belongs to."""
        if day is None:
            return []
        # A dated record of countable work exists, in whichever
        # window (or none of them): the workspace is not empty.
        self.any_records = True
        out: list[dict[str, Any]] = []
        if self.window_start <= day <= self.today:
            out.append(self.last_30_days)
            if day >= self.month_start:
                out.append(self.month)
            if day in self.days:
                out.append(self.days[day])
        elif day.year == self.today.year and day.month == self.today.month:
            # Dated later this month than today: still this month's
            # record, in no other window.
            out.append(self.month)
        return out


def _add_cost(counts: dict[str, Any], currency: str, amount: Decimal) -> None:
    totals: dict[str, Decimal] = counts.setdefault("_cost_totals", {})
    totals[currency] = totals.get(currency, Decimal(0)) + amount


def _finish(counts: dict[str, Any]) -> dict[str, Any]:
    """A counts bucket in its wire shape (cost totals rendered)."""
    out = dict(counts)
    totals: dict[str, Decimal] = out.pop("_cost_totals", {})
    rendered: dict[str, Any] = {}
    for currency in sorted(totals):
        total = totals[currency]
        rendered[currency] = (
            int(total) if total == total.to_integral_value() else float(total)
        )
    if rendered:
        out["recorded_cost"] = rendered
    else:
        out.pop("recorded_cost", None)
    if not out["jobs_by_kind"]:
        out.pop("jobs_by_kind", None)
    return out


# -- the sources ---------------------------------------------------------------


def _daily_run_dates(root: Path) -> list[date]:
    """The dates of every recorded daily run, oldest records included.

    Mirrors workspace_api.latest_daily_run's tolerance: a folder
    whose summary.json names the daily command, dated by its
    started_at and falling back to the run id's date prefix.
    Anything unreadable is skipped, never an error.
    """
    runs_dir = root / ".runs"
    if not runs_dir.is_dir():
        return []
    try:
        entries = list(runs_dir.iterdir())
    except OSError:
        return []
    dates: list[date] = []
    for entry in entries:
        if not entry.is_dir():
            continue
        try:
            summary = json.loads((entry / "summary.json").read_text())
        except Exception:
            continue
        if not isinstance(summary, Mapping):
            continue
        if not str(summary.get("command") or "").startswith(DAILY_COMMAND):
            continue
        day = _record_date(summary.get("started_at"))
        if day is None:
            run_id = str(summary.get("run_id") or entry.name)
            if len(run_id) >= 8 and run_id[:8].isdigit():
                day = _record_date(f"{run_id[:4]}-{run_id[4:6]}-{run_id[6:8]}")
        if day is not None:
            dates.append(day)
    return dates


def _call_outcomes(root: Path) -> list[tuple[date, str]]:
    """(date, outcome) per physical call the call log records.

    Outcome entries only — see the module docstring. Entries that
    share a call_ref collapse to one call, settled as voicemail
    when any entry in the group is the answering-machine verdict.
    """
    path = root / "call-log.jsonl"
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    groups: dict[str, tuple[date, str]] = {}
    singles: list[tuple[date, str]] = []
    for line in lines:
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
        except Exception:
            continue  # a damaged line is not a record
        if not isinstance(entry, Mapping):
            continue
        outcomes = _CALL_OUTCOME_KINDS.get(str(entry.get("kind") or ""))
        if outcomes is None or entry.get("action") not in outcomes:
            continue
        day = _record_date(entry.get("ts"))
        if day is None:
            continue
        outcome = str(entry.get("action"))
        ref = entry.get("call_ref")
        if isinstance(ref, str) and ref:
            previous = groups.get(ref)
            if previous is None:
                groups[ref] = (day, outcome)
            elif outcome == "voicemail" or previous[1] == "voicemail":
                groups[ref] = (previous[0], "voicemail")
        else:
            singles.append((day, outcome))
    return singles + list(groups.values())


def _settled_jobs(root: Path) -> list[tuple[date, str]]:
    """(finished date, kind) per starter job that ran to a finish."""
    out: list[tuple[date, str]] = []
    for job in JobsStore(root).history():
        if job.get("status") not in ("done", "failed"):
            continue
        day = _record_date(job.get("finished_at")) or _record_date(
            job.get("created_at")
        )
        if day is not None:
            out.append((day, str(job.get("kind") or "")))
    return out


def _action_records(config: Any) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """(pending actions, envelope id -> currency) from state.db.

    The actions are the audit-logged queue records; the currency
    map names each spend envelope's currency from its own payload,
    for the spend ledger's cost totals.
    """
    import state_db

    actions = state_db.list_pending_actions(config) or []
    currencies: dict[str, str] = {}
    for action in actions:
        if not isinstance(action, Mapping):
            continue
        if action.get("type") != _SPEND_ENVELOPE_TYPE:
            continue
        payload = action.get("payload")
        currency = payload.get("currency") if isinstance(payload, Mapping) else None
        if currency:
            currencies[str(action.get("id"))] = str(currency).upper()
    return [a for a in actions if isinstance(a, Mapping)], currencies


def _recorded_spend(config: Any) -> list[Mapping[str, Any]]:
    """The spend ledger's recorded reservations (paid data calls)."""
    import spend

    ledger = spend._load_ledger(config)
    reservations = ledger.get("reservations") if isinstance(ledger, Mapping) else None
    if not isinstance(reservations, Mapping):
        return []
    return [
        r
        for r in reservations.values()
        if isinstance(r, Mapping) and r.get("status") == "recorded"
    ]


def _decimal(value: Any) -> Decimal | None:
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


# -- the summary -----------------------------------------------------------------


def build_usage(
    config: Any, root: str | Path, *, now: datetime | None = None
) -> dict[str, Any]:
    """The usage summary for one workspace, from its own records.

    ``config`` is the workspace's loaded config (the state.db
    readers resolve the database from it, exactly as the bridge's
    own reads do); ``root`` is the workspace root the file stores
    live under. Every source is guarded: a source that fails to
    read contributes zeros and a log line, never an exception.
    """
    now = now or datetime.now(timezone.utc)
    windows = _Windows(now.date())
    root = Path(root)

    try:
        for day in _daily_run_dates(root):
            for bucket in windows.buckets_for(day):
                bucket["scans_run"] += 1
    except Exception:
        logger.warning("usage: daily run records unreadable", exc_info=True)

    try:
        for day, outcome in _call_outcomes(root):
            for bucket in windows.buckets_for(day):
                bucket["calls_placed"] += 1
                if outcome == "answered":
                    bucket["calls_answered"] += 1
    except Exception:
        logger.warning("usage: call log unreadable", exc_info=True)

    try:
        for day, kind in _settled_jobs(root):
            for bucket in windows.buckets_for(day):
                bucket["jobs_run"] += 1
                if kind:
                    by_kind = bucket["jobs_by_kind"]
                    by_kind[kind] = by_kind.get(kind, 0) + 1
    except Exception:
        logger.warning("usage: jobs store unreadable", exc_info=True)

    currencies: dict[str, str] = {}
    try:
        actions, currencies = _action_records(config)
        for action in actions:
            if action.get("type") == _SPEND_ENVELOPE_TYPE:
                continue
            state = action.get("state")
            if state == "executed":
                day, key = _record_date(action.get("executed_at")), (
                    "approvals_executed"
                )
            elif state == "cancelled":
                day, key = _record_date(action.get("cancelled_at")), (
                    "approvals_rejected"
                )
            elif state == "dismissed":
                day, key = _record_date(action.get("dismissed_at")), (
                    "approvals_rejected"
                )
            else:
                continue
            for bucket in windows.buckets_for(day):
                bucket[key] += 1
    except Exception:
        logger.warning("usage: pending actions unreadable", exc_info=True)

    try:
        for reservation in _recorded_spend(config):
            day = _record_date(reservation.get("recorded_at")) or _record_date(
                reservation.get("created_at")
            )
            amount = _decimal(reservation.get("actual"))
            currency = currencies.get(str(reservation.get("envelope_id") or ""))
            for bucket in windows.buckets_for(day):
                bucket["paid_data_calls"] += 1
                if amount is not None and currency:
                    _add_cost(bucket, currency, amount)
    except Exception:
        logger.warning("usage: spend ledger unreadable", exc_info=True)

    return {
        "generated_at": now.astimezone(timezone.utc).isoformat(),
        "month": {"period": now.strftime("%Y-%m"), **_finish(windows.month)},
        "last_30_days": _finish(windows.last_30_days),
        "last_7_days": [
            {"date": day.isoformat(), **_finish(counts)}
            for day, counts in sorted(windows.days.items())
        ],
        "any_records": windows.any_records,
    }
