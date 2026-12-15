#!/usr/bin/env python3
"""WP47: starter jobs — real read-only work the owner starts from the app.

The app home carries four starter chips ("Triage my inbox", "Brief
me for today", "Chase overdue invoices", "Prep me for tomorrow").
A tap shows the brief the job runs under; Start records a job here,
in the served workspace's ``jobs.json``, and the daily loop's driver
processes pending jobs on its tick (see daily_loop.py). The web
tier reaches this store only through the workspace API
(``POST``/``GET /internal/jobs``); the store itself is a plain file
in the workspace, like the PIN gate's account state.

Each kind maps to a capability the engine already has, and nothing
else:

* ``inbox_triage`` — the briefing's inbox scan
  (``daily_briefing.collect_gmail``, the same source the daily run
  reads), over the workspace's connected mailbox. The scan is a
  read; anything it prepares joins the approval queue through the
  usual doors, never through this job.
* ``day_brief`` — the morning brief, built now by the same
  core-five builder the call and the app home use
  (``core_five.build_section_lines``), stored with the job.
* ``invoice_chase`` — the bookkeeper pass
  (``core_five.collect_bookkeeper_detail``). Overdue invoices are
  listed in the result; a follow-up draft for an invoice with an
  email address on file is QUEUED as a pending action for the
  owner's approval. A job never sends anything.
* ``tomorrow_prep`` — tomorrow's detected meetings (the WP34
  meetings source, with its read-only prep) and deadlines due
  tomorrow, written up as a short prep note stored with the job.

Honesty rules, the house's: a job whose underlying capability is
not configured fails with a plain reason ("Email is not connected
yet."), never a fake success; a runner that raises fails the job
with a plain line and logs the exception class only. Duplicate
starts are one job: while a kind is pending or running, another
start of the same kind returns the existing job. A job left
``running`` by a worker that stopped mid-run is failed as
interrupted once it is stale, so it can never block its kind
forever.
"""
from __future__ import annotations

import json
import logging
import os
import sys
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from .voice_config import resolve_calendar_connected, resolve_email_connected

logger = logging.getLogger("mwp_voice.jobs")

_VOICE_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _VOICE_DIR.parents[1]
_SCRIPTS = _REPO_ROOT / "shared" / "scripts"
_BRIEFING_SCRIPTS = _REPO_ROOT / "skills" / "daily-briefing" / "scripts"
_BOOKKEEPER_SCRIPTS = _REPO_ROOT / "skills" / "bookkeeper" / "scripts"
for _p in (_SCRIPTS, _BRIEFING_SCRIPTS, _BOOKKEEPER_SCRIPTS):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

JOB_KINDS = ("inbox_triage", "day_brief", "invoice_chase", "tomorrow_prep")

KIND_LABELS = {
    "inbox_triage": "Triage my inbox",
    "day_brief": "Brief me for today",
    "invoice_chase": "Chase overdue invoices",
    "tomorrow_prep": "Prep me for tomorrow",
}

_STORE_NAME = "jobs.json"
_MAX_JOBS_KEPT = 50
_STALE_RUNNING = timedelta(minutes=15)
_ACTIVE_STATES = ("pending", "running")

# One lock for every store mutation in this process: the workspace
# API (creating jobs) and the daily loop (running them) are two
# threads over the same file.
_STORE_LOCK = threading.Lock()


@dataclass(frozen=True)
class JobOutcome:
    """One job run's result: counts and plain lines, never raw content."""

    ok: bool
    summary: str
    detail: str | None = None


# A runner takes the loaded workspace config, the workspace root,
# the moment the run started and the worker's environment, and
# returns the outcome. Tests inject fakes; production composes the
# engine's own capabilities below.
JobRunner = Callable[[Any, Path, datetime, Mapping[str, str]], JobOutcome]


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat()


def _parse_iso(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


# -- the store --------------------------------------------------------------------


class JobsStore:
    """The workspace's starter jobs, in ``jobs.json`` under its root.

    One JSON document, rewritten atomically on every change (the
    settings writer's pattern). Reads tolerate a missing or damaged
    file as "no jobs" — a corrupt store must never take the API or
    the loop down with it.
    """

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.path = self.root / _STORE_NAME

    def _load(self) -> list[dict[str, Any]]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return []
        jobs = data.get("jobs") if isinstance(data, Mapping) else None
        if not isinstance(jobs, list):
            return []
        return [j for j in jobs if isinstance(j, dict)]

    def _save(self, jobs: list[dict[str, Any]]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(
            json.dumps({"jobs": jobs[-_MAX_JOBS_KEPT:]}, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(tmp, self.path)

    def create(
        self, kind: str, *, now: datetime | None = None
    ) -> tuple[dict[str, Any], bool]:
        """Record a pending job of ``kind``; (job, created).

        While a job of the same kind is pending or running, the
        existing job comes back with ``created`` False — a second
        Start tap is the same job, not a second run.
        """
        now = now or datetime.now(timezone.utc)
        with _STORE_LOCK:
            jobs = self._load()
            for job in jobs:
                if job.get("kind") == kind and job.get("status") in _ACTIVE_STATES:
                    return dict(job), False
            job = {
                "id": uuid.uuid4().hex[:12],
                "kind": kind,
                "status": "pending",
                "created_at": _iso(now),
                "started_at": None,
                "finished_at": None,
                "summary": None,
                "detail": None,
            }
            jobs.append(job)
            self._save(jobs)
            return dict(job), True

    def list(self, *, limit: int = 20) -> list[dict[str, Any]]:
        """The most recent jobs, newest first, in the API's shape."""
        with _STORE_LOCK:
            jobs = self._load()
        out = []
        for job in reversed(jobs[-limit:]):
            out.append(
                {
                    "id": job.get("id"),
                    "kind": job.get("kind"),
                    "status": job.get("status"),
                    "created_at": job.get("created_at"),
                    "started_at": job.get("started_at"),
                    "finished_at": job.get("finished_at"),
                    "summary": job.get("summary"),
                    "detail": job.get("detail"),
                }
            )
        return out

    def _update(self, job_id: str, **fields: Any) -> None:
        with _STORE_LOCK:
            jobs = self._load()
            for job in jobs:
                if job.get("id") == job_id:
                    job.update(fields)
                    break
            self._save(jobs)

    def history(self) -> list[dict[str, Any]]:
        """Every recorded job, in stored order (WP48's usage read).

        Unlike :meth:`list`, nothing is capped or reshaped: the
        usage summary counts settled jobs by their own timestamps
        and needs the whole kept history, not the recent page.
        """
        with _STORE_LOCK:
            return [dict(job) for job in self._load()]

    def pending(self) -> list[dict[str, Any]]:
        """Jobs waiting to run, oldest first."""
        with _STORE_LOCK:
            jobs = self._load()
        return [
            dict(j) for j in jobs if j.get("status") == "pending"
        ]

    def fail_stale_running(self, *, now: datetime) -> int:
        """Fail jobs left ``running`` by a worker that stopped mid-run.

        A running job older than the stale window cannot still be
        running — this process runs one job at a time, in order —
        so it is recorded as interrupted rather than blocking its
        kind's dedup forever. Returns how many were settled.
        """
        settled = 0
        with _STORE_LOCK:
            jobs = self._load()
            changed = False
            for job in jobs:
                if job.get("status") != "running":
                    continue
                started = _parse_iso(job.get("started_at"))
                if started is not None and now - started < _STALE_RUNNING:
                    continue
                job["status"] = "failed"
                job["finished_at"] = _iso(now)
                job["summary"] = "The job was interrupted before it finished."
                changed = True
                settled += 1
            if changed:
                self._save(jobs)
        return settled

    def mark_running(self, job_id: str, *, now: datetime) -> None:
        self._update(job_id, status="running", started_at=_iso(now))

    def mark_done(
        self, job_id: str, outcome: JobOutcome, *, now: datetime
    ) -> None:
        self._update(
            job_id,
            status="done" if outcome.ok else "failed",
            finished_at=_iso(now),
            summary=outcome.summary,
            detail=outcome.detail,
        )


# -- the production runners ---------------------------------------------------------


def _run_inbox_triage(
    config: Any, root: Path, now: datetime, env: Mapping[str, str]
) -> JobOutcome:
    """The briefing's inbox scan, run now over the connected mailbox."""
    if not resolve_email_connected(config, root, env):
        return JobOutcome(False, "Email is not connected yet.")
    import daily_briefing

    wrapped = daily_briefing.wrap_source(
        "gmail", daily_briefing.collect_gmail, config, root
    )
    if wrapped.get("status") in ("unavailable", "failed"):
        return JobOutcome(
            False,
            "The inbox scan could not run just now. "
            "Check the email connection and try again.",
        )
    scanned = 0
    for entry in wrapped.get("items") or []:
        if isinstance(entry, Mapping):
            result = entry.get("result")
            if isinstance(result, list):
                scanned += len(result)
    summary = (
        f"Scanned {scanned} message(s) in your inbox."
        if scanned
        else "The inbox scan ran and found nothing new."
    )
    try:
        from . import core_five

        waiting = len(core_five.collect_queue_candidates(config))
        summary += f" {waiting} item(s) are waiting in your approval queue."
    except Exception:
        pass  # the scan's own count stands; the queue read is a bonus
    return JobOutcome(True, summary)


def _run_day_brief(
    config: Any, root: Path, now: datetime, env: Mapping[str, str]
) -> JobOutcome:
    """The morning brief, built now by the core-five builder."""
    from . import core_five

    lines = core_five.build_section_lines(config, root, now=now)
    summary = (
        str(lines.get("one_thing_line") or "")
        or str(lines.get("today") or "")
        or "Your brief is ready."
    )
    return JobOutcome(True, summary, core_five.render_brief_text(lines))


def _invoice_emails(config: Any, root: Path) -> dict[str, str]:
    """Invoice id -> an email address on the record, where one exists."""
    from weekly_summary import _load_records

    sources: dict[str, Any] = {}
    records = _load_records(
        config if isinstance(config, Mapping) else {},
        "invoices.yaml",
        "invoices",
        "invoices",
        sources,
        root=Path(root),
    )
    out: dict[str, str] = {}
    for inv in records or []:
        if not isinstance(inv, Mapping):
            continue
        email = (
            inv.get("email")
            or inv.get("contact_email")
            or inv.get("counterparty_email")
            or ""
        )
        if email:
            out[str(inv.get("id") or "")] = str(email)
    return out


def chase_subject(inv_id: Any) -> str:
    """The chase reminder's subject (one place, so a call can check it)."""
    return f"Invoice {inv_id} payment reminder"


def chase_body(who: Any, inv_id: Any, amount: Any, due_date: Any, days_overdue: Any) -> str:
    """The chase reminder's text. WP79e-1b-2 checks a queued draft against
    it, so a draft edited since it was made is never sent in a batch."""
    return (
        f"Hi {who or 'there'},\n\n"
        f"A friendly reminder that invoice {inv_id} for {amount} "
        f"was due on {due_date} and is now "
        f"{days_overdue} days overdue. If payment is "
        "already on its way, thank you, and please ignore this "
        "note. Otherwise, could you let us know when to expect "
        "it?\n\nThank you."
    )


def queue_chase_draft(
    config: Any,
    root: Path,
    inv: Mapping[str, Any],
    email: str,
    *,
    provider: str | None = None,
    action_type: str | None = None,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Queue one reminder draft for an overdue invoice. It is NOT sent.

    Shared by the one-off chase and WP79e-1's routines, so both draft
    the same email. ``extra`` adds payload fields (a routine's run id).
    """
    import state_db

    from . import core_five

    if provider is None:
        from .foundation_bridge import _workspace_provider

        provider = _workspace_provider(root, config)
    if action_type is None:
        action_type = (
            "gmail.send" if provider in ("google_api", "demo") else "mail.send"
        )
    inv_id = str(inv.get("id") or "")
    who = str(inv.get("counterparty") or "")
    amount = f"{inv.get('currency')} {core_five._money(inv.get('amount'))}"
    body = chase_body(who, inv_id, amount, inv.get("due_date"), inv.get("days_overdue"))
    payload = {
        "to": email,
        "subject": chase_subject(inv_id),
        "body": body,
        "source": "invoice_chase",
        "invoice_id": inv_id,
    }
    payload.update(dict(extra or {}))
    return state_db.create_pending_action(
        config,
        action_type,
        provider,
        email,
        payload,
        summary=f"Chase overdue invoice {inv_id} ({who or email})",
    )


def _run_invoice_chase(
    config: Any, root: Path, now: datetime, env: Mapping[str, str]
) -> JobOutcome:
    """The bookkeeper pass: list overdue invoices, queue draft chases.

    Drafts are pending actions in the approval queue (the bridge's
    propose_email shape, written through state_db directly) — the
    owner approves or rejects each one like any other item, and
    nothing sends from here. An invoice with no email address on
    file is listed but gets no draft; an invoice already being
    chased in the queue is not drafted twice.
    """
    from . import core_five

    detail = core_five.collect_bookkeeper_detail(config, root)
    overdue = [
        inv
        for inv in detail.get("overdue") or []
        if str(inv.get("direction") or "") == "sent"
    ]
    if not overdue:
        return JobOutcome(True, "No overdue invoices. Nothing to chase.")
    lines = []
    queued = 0
    queue_ok = True
    try:
        import state_db

        from .foundation_bridge import _workspace_provider

        provider = _workspace_provider(root, config)
        action_type = (
            "gmail.send" if provider in ("google_api", "demo") else "mail.send"
        )
        existing = (
            state_db.list_pending_actions(
                config, state="requested", include_expired=False
            )
            or []
        )
        already = set()
        for action in existing:
            if not isinstance(action, Mapping):
                continue
            payload = action.get("payload")
            if isinstance(payload, Mapping) and payload.get("source") == (
                "invoice_chase"
            ):
                already.add(str(payload.get("invoice_id") or ""))
        emails = _invoice_emails(config, root)
    except Exception:
        # The listing above still stands; without the queue read no
        # drafts are queued and no claim is made about them.
        queue_ok = False
        state_db = None  # type: ignore[assignment]
        already = set()
        emails = {}
    for inv in overdue:
        inv_id = str(inv.get("id") or "")
        who = str(inv.get("counterparty") or "")
        amount = f"{inv.get('currency')} {core_five._money(inv.get('amount'))}"
        line = (
            f"Invoice {inv_id}: {who + ', ' if who else ''}{amount}, "
            f"due {inv.get('due_date')} ({inv.get('days_overdue')} days overdue)."
        )
        email = emails.get(inv_id, "")
        if state_db is not None and email and inv_id not in already:
            action = queue_chase_draft(
                config, root, inv, email, provider=provider, action_type=action_type
            )
            if action:
                queued += 1
                already.add(inv_id)
                line += " A follow-up draft is waiting in your approval queue."
        elif inv_id in already:
            line += " A follow-up draft is already waiting in your approval queue."
        elif queue_ok and not email:
            line += " No email address on file, so no draft was queued."
        lines.append(line)
    summary = f"{len(overdue)} overdue invoice(s) found."
    if queued:
        summary += (
            f" {queued} follow-up draft(s) are waiting in your approval queue."
        )
    return JobOutcome(True, summary, "\n".join(lines))


def _run_tomorrow_prep(
    config: Any, root: Path, now: datetime, env: Mapping[str, str]
) -> JobOutcome:
    """Tomorrow's meetings and deadlines as a short prep note."""
    if not resolve_calendar_connected(config, root, env):
        return JobOutcome(False, "Calendar is not connected yet.")
    import daily_briefing

    try:
        result = daily_briefing.collect_meetings(config, root)
    except Exception:
        return JobOutcome(
            False, "Tomorrow's meetings could not be read just now."
        )
    if isinstance(result, Mapping):
        if result.get("status") == "unavailable":
            return JobOutcome(False, "Calendar is not connected yet.")
        meetings = result.get("items") or []
    else:
        meetings = result or []
    tomorrow = (now + timedelta(days=1)).date()
    mine = [
        m
        for m in meetings
        if isinstance(m, Mapping)
        and str(m.get("start") or "")[:10] == tomorrow.isoformat()
    ]
    due: list[Mapping[str, Any]] = []
    try:
        from . import core_five

        deadlines = core_five.collect_deadlines_detail(
            config, today=now.date()
        )
        due = [
            d
            for d in deadlines.get("due_soon") or []
            if d.get("days_until") == 1
        ]
    except Exception:
        due = []
    lines = [f"Tomorrow, {tomorrow.isoformat()}."]
    for meeting in mine:
        start = str(meeting.get("start") or "")
        when = start[11:16] if len(start) >= 16 and start[10] == "T" else ""
        title = str(meeting.get("title") or "Untitled meeting")
        lines.append(f"- {when + ' ' if when else ''}{title}")
        prep = meeting.get("prep")
        if isinstance(prep, Mapping):
            threads = len(prep.get("threads") or [])
            files = len(prep.get("files") or [])
            if threads or files:
                lines.append(
                    f"  Prep found: {threads} recent thread(s), "
                    f"{files} file(s)."
                )
    for entry in due:
        lines.append(f"- Deadline due tomorrow: {entry.get('name')}")
    if not mine and not due:
        lines.append("Nothing on the calendar and no deadlines due.")
    summary = (
        f"{len(mine)} meeting(s) tomorrow"
        + (f" and {len(due)} deadline(s) due." if due else ".")
    )
    return JobOutcome(True, summary, "\n".join(lines))


PRODUCTION_RUNNERS: dict[str, JobRunner] = {
    "inbox_triage": _run_inbox_triage,
    "day_brief": _run_day_brief,
    "invoice_chase": _run_invoice_chase,
    "tomorrow_prep": _run_tomorrow_prep,
}


# -- processing (the daily loop's step) --------------------------------------------


def _load_config(root: Path) -> Any:
    """The workspace config, the daily loop's own way (config_loader)."""
    import config_loader

    return config_loader.load_config(root / "company.yaml")


def process_pending_jobs(
    root: str | Path,
    *,
    runners: Mapping[str, JobRunner] | None = None,
    env: Mapping[str, str] | None = None,
    now: datetime | None = None,
    config: Any = None,
) -> int:
    """Run every pending job in the workspace; returns how many ran.

    Called by the daily loop on every tick, whether or not the day's
    daily run is due — a job the owner just started must not wait
    for tomorrow's run. Contained like every other loop step: a
    failure settles its own job and is logged by exception class;
    nothing here raises. With no store file there is nothing to do
    and the config is never loaded.
    """
    root = Path(root)
    store = JobsStore(root)
    if not store.path.exists():
        return 0
    now = now or datetime.now(timezone.utc)
    env = os.environ if env is None else env
    runners = PRODUCTION_RUNNERS if runners is None else runners
    try:
        store.fail_stale_running(now=now)
    except Exception:
        logger.warning("jobs: stale sweep failed", exc_info=True)
    pending = store.pending()
    if not pending:
        return 0
    if config is None:
        try:
            config = _load_config(root)
        except Exception:
            config = None
    if config is None:
        for job in pending:
            store.mark_done(
                str(job.get("id")),
                JobOutcome(False, "The workspace settings could not be loaded."),
                now=datetime.now(timezone.utc),
            )
        return len(pending)
    ran = 0
    for job in pending:
        kind = str(job.get("kind") or "")
        runner = runners.get(kind)
        store.mark_running(str(job.get("id")), now=datetime.now(timezone.utc))
        if runner is None:
            outcome = JobOutcome(False, "That kind of job is not available.")
        else:
            try:
                outcome = runner(
                    config, root, datetime.now(timezone.utc), env
                )
            except Exception as exc:
                logger.warning(
                    "jobs: %s job failed (%s)", kind, type(exc).__name__
                )
                outcome = JobOutcome(
                    False, "The job could not finish just now. Try again."
                )
        store.mark_done(
            str(job.get("id")), outcome, now=datetime.now(timezone.utc)
        )
        ran += 1
    if ran:
        logger.info("jobs: processed %d starter job(s)", ran)
    return ran
