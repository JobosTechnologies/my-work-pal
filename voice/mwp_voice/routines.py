"""WP79e-1: routines. Jobs the owner sets up once, which then run on a schedule.

A routine is a starter job that runs on a schedule the owner chose (for
example, "chase unpaid invoices every Monday at 9"). It drafts. It never
sends. Every draft waits in the approval queue for the owner's yes,
exactly like a draft from a one-off job.

Where it lives: ``routines.json`` in each business's own workspace root.
One business can never see or run another's routines. Each business may
keep up to :data:`MAX_ROUTINES`.

Schedules: daily, weekdays, weekly on chosen days, or monthly on day 1
to 28. Times snap to 15 minutes and are read in the business's own
timezone. A routine runs at most once per local day.

The once-per-day key: when the scheduler starts a run it writes
``last_period`` (the local date) and ``last_run`` (status ``running``)
in one locked write, before any work. A restart, a second tick, or two
ticks at once therefore find the period already taken. A run cut off
mid-way is settled as ``interrupted`` and is not re-run that day. The
chase is safe to repeat anyway, because it never drafts an invoice that
already has a draft waiting.

The scheduler (:class:`RoutinesDriver`) runs on its own thread. It
loops over every business in the registry (or the one workspace in
single-business mode), so routines are not pilot-only.

Off unless ``MWP_ROUTINES=1`` (worker and web).
"""
from __future__ import annotations

import contextlib
import errno
import json
import logging
import os
import threading
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Protocol, Sequence

logger = logging.getLogger("mwp_voice.routines")

FLAG = "MWP_ROUTINES"
FILENAME = "routines.json"
MAX_ROUTINES = 10
SNAP_MINUTES = 15
KINDS = {"chase_invoices": "Chase unpaid invoices"}
CADENCES = ("daily", "weekdays", "weekly", "monthly")
DAY_NAMES = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
DAY_SHORT = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
BATCH_MAX = 10                  # the most drafts one yes may send
REMIND_GAP = timedelta(days=7)
MAX_REMINDERS = 3
STALE_RUNNING = timedelta(minutes=30)
# WP79e-1b-3b: after this many owner turn-downs in a row, an invoice is
# left alone until the owner asks. Only these cancels are the owner's own
# no: every other cancel (switching a kind off, a replaced draft, a stuck
# action closed out) is not a turn-down.
TURN_DOWNS_TO_SKIP = 2
TURN_DOWN_REASONS = frozenset({
    "rejected by owner in the app",          # workspace_api reject
    "cancelled by owner on voice call",      # FoundationBridge.cancel: "stop" / "cancel it" on a call
})
# A Slack notice that didn't go through is tried again on later passes:
# at most 3 tries in all, within 6 hours, never 9 PM to 7 AM.
NOTICE_TRIES = 3
NOTICE_WINDOW = timedelta(hours=6)
NOTICE_BACKOFF = (timedelta(minutes=30), timedelta(hours=2))
QUIET_FROM, QUIET_UNTIL = 21, 7
_NUMBER_WORDS = ("no", "one", "two", "three", "four", "five", "six", "seven",
                 "eight", "nine", "ten")

# This process's thread lock, plus a lock file beside routines.json that
# other processes honour (WP79g-2's pattern), so a second worker replica
# can never claim the same run.
_LOCK = threading.Lock()


@contextlib.contextmanager
def _file_locked(target: Path):
    target.parent.mkdir(parents=True, exist_ok=True)
    with _LOCK, open(str(target) + ".lock", "a+b") as fh:
        if os.name == "nt":
            import msvcrt

            fh.seek(0)
            while True:
                try:
                    msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)
                    break
                except OSError as exc:   # LK_LOCK gives up after ~10s; wait on
                    if exc.errno not in (errno.EDEADLK, errno.EACCES):
                        raise
            try:
                yield
            finally:
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def on(env: Mapping[str, str] | None = None) -> bool:
    env = os.environ if env is None else env
    return str(env.get(FLAG, "")).strip() == "1"


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat()


def _parse(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        when = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def count_word(n: int) -> str:
    return _NUMBER_WORDS[n] if 0 <= n <= 10 else str(n)


# -- the schedule ---------------------------------------------------------------------


class ScheduleError(ValueError):
    """A schedule the owner can't have, said in plain words."""


def snap_time(text: Any) -> str:
    """'9:07' -> '09:00'; '9:08' -> '09:15'. Rounds to the nearest 15
    minutes, never past 23:45."""
    try:
        hh, mm = str(text).strip().split(":")
        hour, minute = int(hh), int(mm)
    except (ValueError, AttributeError):
        raise ScheduleError("Pick a time like 9:00.") from None
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ScheduleError("Pick a time like 9:00.")
    total = min(round((hour * 60 + minute) / SNAP_MINUTES) * SNAP_MINUTES, 23 * 60 + 45)
    return f"{total // 60:02d}:{total % 60:02d}"


def clean_schedule(body: Mapping[str, Any]) -> dict[str, Any]:
    """The schedule part of a create request, checked and normalised."""
    cadence = body.get("cadence")
    if cadence not in CADENCES:
        raise ScheduleError("Pick daily, weekdays, weekly or monthly.")
    out: dict[str, Any] = {"cadence": cadence, "time": snap_time(body.get("time"))}
    if cadence == "weekly":
        days = body.get("days")
        if not isinstance(days, list) or not days:
            raise ScheduleError("Pick at least one day.")
        if not all(isinstance(d, int) and not isinstance(d, bool) and 0 <= d <= 6 for d in days):
            raise ScheduleError("Pick at least one day.")
        out["days"] = sorted(set(days))
    elif cadence == "monthly":
        day = body.get("day_of_month")
        if not isinstance(day, int) or isinstance(day, bool) or not 1 <= day <= 28:
            raise ScheduleError("Pick a day from 1 to 28.")
        out["day_of_month"] = day
    return out


def runs_on(routine: Mapping[str, Any], day: date) -> bool:
    cadence = routine.get("cadence")
    if cadence == "daily":
        return True
    if cadence == "weekdays":
        return day.weekday() < 5
    if cadence == "weekly":
        return day.weekday() in (routine.get("days") or [])
    if cadence == "monthly":
        return day.day == routine.get("day_of_month")
    return False


def _slot(routine: Mapping[str, Any]) -> time:
    hh, mm = str(routine.get("time") or "09:00").split(":")
    return time(int(hh), int(mm))


def due_period(routine: Mapping[str, Any], now: datetime, tz: Any) -> str | None:
    """The local date to run for, or None when nothing is due.

    Wall-clock rules, so DST is safe: in the spring gap the local clock
    jumps past the slot and the run starts at once; in the autumn repeat
    the period key stops a second run. A routine made after today's slot
    first runs on its next day. A missed slot (worker down) still runs
    later the same local day, never on a later day.
    """
    if routine.get("paused"):
        return None
    local = now.astimezone(tz)
    today = local.date()
    if not runs_on(routine, today):
        return None
    slot = _slot(routine)
    if local.time().replace(tzinfo=None) < slot:
        return None
    period = today.isoformat()
    if routine.get("last_period") == period:
        return None
    for stamp in ("created_at", "moved_at"):      # made or moved after today's slot: next day
        made = _parse(routine.get(stamp))
        if made is None:
            continue
        made = made.astimezone(tz)
        if made.date() > today or (made.date() == today and made.time().replace(tzinfo=None) >= slot):
            return None
    return period


def next_run(routine: Mapping[str, Any], now: datetime, tz: Any) -> date | None:
    """The local date of the next run (today if today's is still to come)."""
    if routine.get("paused"):
        return None
    local = now.astimezone(tz)
    slot = _slot(routine)
    for offset in range(0, 62):
        day = local.date() + timedelta(days=offset)
        if not runs_on(routine, day):
            continue
        if offset == 0:
            if routine.get("last_period") == day.isoformat():
                continue
            if local.time().replace(tzinfo=None) >= slot and due_period(routine, now, tz) is None:
                continue
        return day
    return None


def _clock(routine: Mapping[str, Any]) -> str:
    slot = _slot(routine)
    hour = slot.hour % 12 or 12
    suffix = "AM" if slot.hour < 12 else "PM"
    return f"{hour}:{slot.minute:02d} {suffix}"


def _spoken_clock(routine: Mapping[str, Any]) -> str:
    slot = _slot(routine)
    hour = slot.hour % 12 or 12
    part = "in the morning" if slot.hour < 12 else "in the afternoon" if slot.hour < 17 else "in the evening"
    return f"{hour}{':%02d' % slot.minute if slot.minute else ''} {part}"


def _ordinal(n: int) -> str:
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def _join(items: Sequence[str]) -> str:
    items = list(items)
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def cadence_words(routine: Mapping[str, Any], *, short: bool = False) -> str:
    """'Mondays', 'Every day', 'Weekdays', 'Mondays and Thursdays', 'The 1st of each month'."""
    cadence = routine.get("cadence")
    if cadence == "daily":
        return "Every day"
    if cadence == "weekdays":
        return "Weekdays"
    if cadence == "weekly":
        names = DAY_SHORT if short else DAY_NAMES
        return _join([names[d] + "s" for d in routine.get("days") or []])
    if cadence == "monthly":
        return f"The {_ordinal(int(routine.get('day_of_month') or 1))} of each month"
    return ""


def _every(routine: Mapping[str, Any]) -> str:
    """'Every Monday', 'Every day', 'Every weekday', 'On the 1st of each month'."""
    cadence = routine.get("cadence")
    if cadence == "daily":
        return "Every day"
    if cadence == "weekdays":
        return "Every weekday"
    if cadence == "weekly":
        return "Every " + _join([DAY_NAMES[d] for d in routine.get("days") or []])
    return f"On the {_ordinal(int(routine.get('day_of_month') or 1))} of each month"


def day_words(day: date) -> str:
    """'Monday the 21st'."""
    return f"{DAY_NAMES[day.weekday()]} the {_ordinal(day.day)}"


# -- what the owner hears and reads -----------------------------------------------------


def readback(routine: Mapping[str, Any]) -> str:
    """The read-back before a routine is made. The owner says yes to this."""
    return (f"{_every(routine)} at {_spoken_clock(routine)}, I'll find unpaid invoices and "
            "draft a reminder for each. Nothing goes out until you say yes. Set that up?")


def created_line(routine: Mapping[str, Any], now: datetime, tz: Any) -> str:
    first = next_run(routine, now, tz)
    return f"Done. First run {day_words(first)}." if first else "Done."


def paused_line(routine: Mapping[str, Any]) -> str:
    return f"Paused. I won't chase invoices {_on_words(routine)} until you resume it."


def resumed_line(routine: Mapping[str, Any], now: datetime, tz: Any) -> str:
    first = next_run(routine, now, tz)
    return f"Resumed. Next run {day_words(first)}." if first else "Resumed."


def removed_line(routine: Mapping[str, Any]) -> str:
    return f"Removed. I won't chase invoices {_on_words(routine)} any more."


def _on_words(routine: Mapping[str, Any]) -> str:
    cadence = routine.get("cadence")
    if cadence == "daily":
        return "every day"
    if cadence == "weekdays":
        return "on weekdays"
    if cadence == "weekly":
        return "on " + _join([DAY_NAMES[d] + "s" for d in routine.get("days") or []])
    return f"on the {_ordinal(int(routine.get('day_of_month') or 1))}"


def money(amount: Any, currency: Any) -> str:
    try:
        value = float(amount)
    except (TypeError, ValueError):
        return ""
    text = f"{value:,.2f}" if value != int(value) else f"{int(value):,}"
    code = str(currency or "USD").upper()
    return f"${text}" if code in ("USD", "$") else f"{text} {code}"


def run_title(run_day: date) -> str:
    return f"{DAY_NAMES[run_day.weekday()]} invoice chase"


def ready_line(run_day: date, items: Sequence[Mapping[str, Any]]) -> str:
    """'Monday invoice chase: 3 reminders ready. Acme $1,200, Bloom $450, Cole $300.'"""
    n = len(items)
    names = ", ".join(f"{i.get('who') or 'A client'} {i.get('amount') or ''}".strip() for i in items)
    word = "reminder" if n == 1 else "reminders"
    return f"{run_title(run_day)}: {count_word(n).capitalize()} {word} ready. {names}."


def ask_line(n: int) -> str:
    if n == 1:
        return "Send it, or look at it first?"
    if n == 2:
        return "Send both, or go one by one?"
    return f"Send all {count_word(n)}, or go one by one?"


def stop_line(who: str) -> str:
    return f"{who or 'This client'} has had {count_word(MAX_REMINDERS)} reminders. You may want to call them."


def skip_notice(who: str) -> str:
    """Said once, when an invoice is first left alone after two turn-downs."""
    who = who or "this client"
    return f"You said no to {who}'s reminder twice, so I'll stop drafting it."


def skip_card(who: str) -> str:
    """The card's line while the skip holds."""
    who = who or "this client"
    return f"Skipping {who}: you said no to the last two reminders."


def is_turn_down(state: Any, reason: Any) -> bool:
    """Only the owner's own cancel, before any yes. A dismiss comes from an
    operator or Hermes, and a spoken "no" leaves the draft waiting (it
    later expires): neither counts."""
    return state == "cancelled" and str(reason or "").strip() in TURN_DOWN_REASONS


def turned_down_streak(entries: Sequence[Mapping[str, Any]],
                       outcome: Callable[[str], tuple[str | None, str]]) -> str | None:
    """The newest turn-down's id when the owner turned down this invoice's
    last :data:`TURN_DOWNS_TO_SKIP` settled drafts; else None.

    A sent (or failed) draft breaks the streak, so sending one resets it.
    Drafts still waiting, expired ones and cancels that weren't the
    owner's no are passed over: they neither count nor break it.
    """
    dated = []
    for p in entries:
        when = _parse(p.get("at"))
        pid = str(p.get("id") or "")
        if pid and when is not None:
            dated.append((when, pid))
    dated.sort(reverse=True)
    seen: set[str] = set()
    downs: list[str] = []
    for _when, pid in dated:
        if pid in seen:
            continue
        seen.add(pid)
        state, reason = outcome(pid)
        if state in ("executed", "failed", "executing", "approved"):
            return None                       # a yes breaks the streak
        if is_turn_down(state, reason):
            downs.append(pid)
            if len(downs) >= TURN_DOWNS_TO_SKIP:
                return downs[0]
    return None


def failed_line(routine: Mapping[str, Any], run_day: date, reason: str, now: datetime, tz: Any) -> str:
    nxt = next_run(routine, now, tz)
    gap = (nxt - run_day).days if nxt else None
    if gap == 1:
        when = "tomorrow"
    elif gap is not None and 2 <= gap <= 6:
        when = f"on {DAY_NAMES[nxt.weekday()]}"
    elif gap == 7:
        when = f"next {DAY_NAMES[nxt.weekday()]}"
    elif nxt:
        when = f"on {day_words(nxt)}"
    else:
        when = "at its next time"
    return (f"Your {DAY_NAMES[run_day.weekday()]} chase didn't run because {reason}. "
            f"I'll try again {when}.")


# -- the store ------------------------------------------------------------------------


class RoutineError(ValueError):
    """A refused change, with a code the API returns."""

    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.code = code
        self.message = message


def _shape(kind: str, schedule: Mapping[str, Any]) -> tuple[Any, ...]:
    return (kind, schedule.get("cadence"), schedule.get("time"),
            tuple(schedule.get("days") or ()), schedule.get("day_of_month"))


class RoutinesStore:
    """One business's routines, in ``routines.json`` under its root.

    Rewritten atomically on every change. A missing or damaged file
    reads as "no routines" and is never overwritten by a read.
    """

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.path = self.root / FILENAME

    def _locked(self) -> Any:
        return _file_locked(self.path)

    def _load(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"routines": [], "reminders": {}, "told": {}}
        if not isinstance(data, dict):
            return {"routines": [], "reminders": {}, "told": {}}
        routines = [r for r in data.get("routines") or [] if isinstance(r, dict)]
        reminders = data.get("reminders") if isinstance(data.get("reminders"), dict) else {}
        told = data.get("told") if isinstance(data.get("told"), dict) else {}
        return {"routines": routines, "reminders": reminders, "told": told}

    def _save(self, data: Mapping[str, Any]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(f"{self.path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, self.path)

    def all(self) -> list[dict[str, Any]]:
        with self._locked():
            return [dict(r) for r in self._load()["routines"]]

    def get(self, routine_id: str) -> dict[str, Any] | None:
        for r in self.all():
            if r.get("id") == routine_id:
                return r
        return None

    def create(self, kind: str, schedule: Mapping[str, Any], *, now: datetime) -> dict[str, Any]:
        if kind not in KINDS:
            raise RoutineError("unknown_kind", "That kind of routine isn't available.")
        with self._locked():
            data = self._load()
            if len(data["routines"]) >= MAX_ROUTINES:
                raise RoutineError(
                    "too_many",
                    f"You have {MAX_ROUTINES} routines, the most one business can have. "
                    "Remove one to add another.")
            shape = _shape(kind, schedule)
            if any(_shape(str(r.get("kind")), r) == shape for r in data["routines"]):
                raise RoutineError("same_schedule", "You already have this routine at that time.")
            routine = {
                "id": "r-" + uuid.uuid4().hex[:10],
                "kind": kind,
                **dict(schedule),
                "paused": False,
                "created_at": _iso(now),
                "last_period": None,
                "last_run": None,
            }
            data["routines"].append(routine)
            self._save(data)
            return dict(routine)

    def _change(self, routine_id: str, fn: Callable[[dict[str, Any], dict[str, Any]], Any]) -> Any:
        with self._locked():
            data = self._load()
            for r in data["routines"]:
                if r.get("id") == routine_id:
                    out = fn(r, data)
                    self._save(data)
                    return out
        raise RoutineError("not_found", "That routine isn't there any more.")

    def reschedule(self, routine_id: str, schedule: Mapping[str, Any], *,
                   now: datetime) -> dict[str, Any]:
        """WP79e-1b-1: a new schedule for one routine, in place: same id, same
        pause state and last run. The period already run stays run, so a
        move to later the same day never runs twice, and a move to a slot
        already past today waits for its next day, like a new routine."""
        try:
            schedule = clean_schedule(schedule)
        except ScheduleError as exc:
            raise RoutineError("bad_schedule", str(exc)) from None

        def apply(r: dict[str, Any], data: dict[str, Any]) -> dict[str, Any]:
            shape = _shape(str(r.get("kind")), schedule)
            if any(o is not r and _shape(str(o.get("kind")), o) == shape
                   for o in data["routines"]):
                raise RoutineError("same_schedule", "You already have this routine at that time.")
            for key in ("cadence", "time", "days", "day_of_month"):
                r.pop(key, None)
            r.update(schedule)
            r["moved_at"] = _iso(now)
            return dict(r)
        return self._change(routine_id, apply)

    def set_paused(self, routine_id: str, paused: bool) -> dict[str, Any]:
        def apply(r: dict[str, Any], _data: dict[str, Any]) -> dict[str, Any]:
            r["paused"] = bool(paused)
            return dict(r)
        return self._change(routine_id, apply)

    def remove(self, routine_id: str) -> dict[str, Any]:
        with self._locked():
            data = self._load()
            kept, gone = [], None
            for r in data["routines"]:
                if r.get("id") == routine_id:
                    gone = r
                else:
                    kept.append(r)
            if gone is None:
                raise RoutineError("not_found", "That routine isn't there any more.")
            data["routines"] = kept
            self._save(data)
            return dict(gone)

    # -- the scheduler's half ---------------------------------------------------

    def claim(self, routine_id: str, now: datetime, tz: Any) -> tuple[dict[str, Any], str, str] | None:
        """Take this period for one run, before any work: (routine, period, run_id).

        None when nothing is due (paused, not today, not yet, already
        run today, or removed meanwhile). The period key and the
        ``running`` mark are one locked write.
        """
        with self._locked():
            data = self._load()
            for r in data["routines"]:
                if r.get("id") != routine_id:
                    continue
                period = due_period(r, now, tz)
                if period is None:
                    return None
                run_id = "run-" + uuid.uuid4().hex[:10]
                r["last_period"] = period
                r["last_run"] = {"run_id": run_id, "period": period, "at": _iso(now),
                                 "status": "running"}
                self._save(data)
                return dict(r), period, run_id
        return None

    def finish(self, routine_id: str, run_id: str, result: "RunResult", *, now: datetime) -> None:
        """Record a run's outcome. Only the run that claimed it may settle it."""
        with self._locked():
            data = self._load()
            for r in data["routines"]:
                last = r.get("last_run") or {}
                if r.get("id") == routine_id and last.get("run_id") == run_id:
                    last.update(status=result.status, finished_at=_iso(now),
                                summary=result.summary, items=list(result.items),
                                stopped=list(result.stopped),
                                skipping=[s["who"] for s in result.skipping],
                                skipped=list(result.skipped))
                    r["last_run"] = last
                    break
            if result.status in ("done", "nothing"):
                # Kept only while the skip holds: a paid or restarted invoice drops out.
                still = {s["invoice"] for s in result.skipping}
                data["told"] = {k: v for k, v in data["told"].items() if k in still}
            for s in result.skipping:
                data["told"][s["invoice"]] = s["newest"]
            for inv_id, entries in result.reminders.items():
                kept = data["reminders"].setdefault(inv_id, [])
                kept.extend(entries)
                data["reminders"][inv_id] = kept[-12:]
            self._save(data)

    def sweep_stale(self, now: datetime) -> int:
        """A run left ``running`` past the stale window was cut off. It is
        settled as interrupted and not re-run this period."""
        settled = 0
        with self._locked():
            data = self._load()
            for r in data["routines"]:
                last = r.get("last_run") or {}
                if last.get("status") != "running":
                    continue
                started = _parse(last.get("at"))
                if started is not None and now - started < STALE_RUNNING:
                    continue
                last.update(status="interrupted", finished_at=_iso(now),
                            summary="The run was cut off before it finished.")
                settled += 1
            if settled:
                self._save(data)
        return settled

    def told(self) -> dict[str, str]:
        """Per invoice, the newest turn-down the owner was already told about."""
        with self._locked():
            return {str(k): str(v) for k, v in self._load()["told"].items()}

    def mark_notice(self, routine_id: str, run_id: str, now: datetime) -> None:
        """The run's Slack notice didn't go through: try again later."""
        with self._locked():
            data = self._load()
            for r in data["routines"]:
                last = r.get("last_run") or {}
                if r.get("id") == routine_id and last.get("run_id") == run_id:
                    if isinstance(last.get("notice"), dict):
                        return
                    last["notice"] = {"tries": 1, "first_at": _iso(now),
                                      "next_at": _iso(now + NOTICE_BACKOFF[0])}
                    self._save(data)
                    return

    def take_notice(self, routine_id: str, run_id: str, now: datetime) -> bool:
        """Claim one retry before sending: the same run, still pending,
        tries left, and due. Counted first, so two workers never both send."""
        with self._locked():
            data = self._load()
            for r in data["routines"]:
                last = r.get("last_run") or {}
                note = last.get("notice")
                if r.get("id") != routine_id or last.get("run_id") != run_id:
                    continue
                if not isinstance(note, dict) or int(note.get("tries") or 0) >= NOTICE_TRIES:
                    return False
                nxt = _parse(note.get("next_at"))
                if nxt is not None and now < nxt:
                    return False
                note["tries"] = int(note.get("tries") or 0) + 1
                gap = NOTICE_BACKOFF[min(note["tries"] - 1, len(NOTICE_BACKOFF) - 1)]
                note["next_at"] = _iso(now + gap)
                self._save(data)
                return True
        return False

    def clear_notice(self, routine_id: str, run_id: str) -> None:
        with self._locked():
            data = self._load()
            for r in data["routines"]:
                last = r.get("last_run") or {}
                if r.get("id") == routine_id and last.get("run_id") == run_id and "notice" in last:
                    del last["notice"]
                    self._save(data)
                    return

    def reminders(self) -> dict[str, list[dict[str, Any]]]:
        with self._locked():
            return {k: list(v) for k, v in self._load()["reminders"].items()
                    if isinstance(v, list)}


# -- the chase -----------------------------------------------------------------------


@dataclass
class RunResult:
    status: str                      # done | nothing | failed
    summary: str
    items: list[dict[str, Any]] = field(default_factory=list)   # {id, invoice, who, amount}
    stopped: list[str] = field(default_factory=list)            # names past the reminder cap
    # WP79e-1b-3b: invoices left alone after two turn-downs ({invoice, who,
    # newest}), and the names the owner hasn't been told about yet.
    skipping: list[dict[str, Any]] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    reminders: dict[str, list[dict[str, Any]]] = field(default_factory=dict)


class ChaseQueue(Protocol):
    """The approval-queue reads and the one write the chase needs."""

    def overdue(self) -> list[dict[str, Any]]: ...
    def emails(self) -> dict[str, str]: ...
    def waiting_invoices(self) -> set[str]: ...
    def state_of(self, action_id: str) -> str | None: ...
    def history(self) -> dict[str, list[dict[str, Any]]]: ...
    def queue(self, inv: Mapping[str, Any], email: str, run_id: str) -> str | None: ...


def run_chase(queue: ChaseQueue, reminders: Mapping[str, Sequence[Mapping[str, Any]]],
              run_id: str, now: datetime, *, told: Mapping[str, str] | None = None) -> RunResult:
    """Draft one reminder per unpaid, overdue invoice, with the guards.

    * An invoice with a draft already waiting is not drafted again.
    * An invoice drafted in the last 7 days is skipped, whether that
      draft was sent, is waiting, or was turned down, and whether a
      routine or a one-off chase drafted it. A turned-down draft is not
      re-drafted until the week is up.
    * After :data:`MAX_REMINDERS` sent reminders the chase stops
      drafting for that invoice and says to call instead.
    * No email address on file: no draft (said in the summary).
    * After the owner turned down its last two drafts, an invoice is left
      alone until a reminder for it is sent; the owner is told once.
    """
    told = told or {}
    reason_of = getattr(queue, "reason_of", None)

    def outcome(action_id: str) -> tuple[str | None, str]:
        state = queue.state_of(action_id)
        reason = reason_of(action_id) if (callable(reason_of) and state == "cancelled") else ""
        return state, reason or ""

    try:
        overdue = [i for i in queue.overdue() if str(i.get("direction") or "") == "sent"]
    except Exception as exc:  # noqa: BLE001 - said plainly, never a fake success
        logger.warning("routines: invoices unreadable (%s)", type(exc).__name__)
        return RunResult("failed", "I couldn't read your invoices")
    if not overdue:
        return RunResult("nothing", "nothing overdue")
    try:
        emails = queue.emails()
        waiting = queue.waiting_invoices()
        queued_before = queue.history()
    except Exception as exc:  # noqa: BLE001
        logger.warning("routines: queue unreadable (%s)", type(exc).__name__)
        return RunResult("failed", "I couldn't check your approvals")
    result = RunResult("done", "")
    no_email = 0
    for inv in overdue:
        inv_id = str(inv.get("id") or "")
        who = str(inv.get("counterparty") or "")
        if not inv_id or inv_id in waiting:
            continue
        past = list(reminders.get(inv_id) or [])
        known = {str(p.get("id") or "") for p in past}
        past += [p for p in queued_before.get(inv_id) or [] if str(p.get("id") or "") not in known]
        newest = turned_down_streak(past, outcome)    # before the 7-day gap: told on time
        if newest:
            result.skipping.append({"invoice": inv_id, "who": who or inv_id, "newest": newest})
            if told.get(inv_id) != newest:
                result.skipped.append(who or inv_id)
            continue
        recent = [p for p in past if (when := _parse(p.get("at"))) and now - when < REMIND_GAP]
        if recent:
            continue
        sent = sum(1 for p in past if queue.state_of(str(p.get("id") or "")) == "executed")
        if sent >= MAX_REMINDERS:
            result.stopped.append(who or inv_id)
            continue
        email = emails.get(inv_id, "")
        if not email:
            no_email += 1
            continue
        action_id = queue.queue(inv, email, run_id)
        if not action_id:
            continue
        result.items.append({"id": action_id, "invoice": inv_id, "who": who,
                             "amount": money(inv.get("amount"), inv.get("currency"))})
        result.reminders.setdefault(inv_id, []).append({"id": action_id, "at": _iso(now)})
    parts = []
    if result.items:
        n = len(result.items)
        parts.append(f"{count_word(n).capitalize()} reminder{'s' if n != 1 else ''} drafted")
    if no_email:
        parts.append(f"{count_word(no_email)} with no email address on file")
    if not result.items and not result.stopped and not result.skipped:
        result.status = "nothing"
        result.summary = "; ".join(parts) or "nothing new to chase"
    else:
        result.summary = "; ".join(parts) or "nothing new to chase"
    return result


class StateDbChaseQueue:
    """The production queue: the workspace's own records and approval queue."""

    def __init__(self, config: Any, root: Path, today: date) -> None:
        self._config = config
        self._root = Path(root)
        self._today = today
        self._provider: str | None = None

    def overdue(self) -> list[dict[str, Any]]:
        from . import core_five

        return core_five.collect_bookkeeper_detail(self._config, self._root,
                                                   today=self._today).get("overdue") or []

    def emails(self) -> dict[str, str]:
        from .jobs import _invoice_emails

        return _invoice_emails(self._config, self._root)

    def waiting_invoices(self) -> set[str]:
        import state_db

        out = set()
        for action in state_db.list_pending_actions(self._config, state="requested",
                                                    include_expired=False) or []:
            payload = action.get("payload") if isinstance(action, Mapping) else None
            if isinstance(payload, Mapping) and payload.get("source") == "invoice_chase":
                out.add(str(payload.get("invoice_id") or ""))
        return out

    def history(self) -> dict[str, list[dict[str, Any]]]:
        """Every chase draft in the queue, routine or one-off, by invoice."""
        import state_db

        out: dict[str, list[dict[str, Any]]] = {}
        for action in state_db.list_pending_actions(self._config, include_expired=True) or []:
            payload = action.get("payload") if isinstance(action, Mapping) else None
            if not (isinstance(payload, Mapping) and payload.get("source") == "invoice_chase"):
                continue
            out.setdefault(str(payload.get("invoice_id") or ""), []).append(
                {"id": str(action.get("id") or ""), "at": action.get("created_at")})
        return out

    def state_of(self, action_id: str) -> str | None:
        import state_db

        if not action_id:
            return None
        action = state_db.get_pending_action(self._config, action_id)
        return str(action.get("state")) if isinstance(action, Mapping) else None

    def reason_of(self, action_id: str) -> str:
        """Why a draft was cancelled, so only the owner's own no counts.

        A draft the owner had already said yes to and then stopped is
        hesitation, not a no: it reads as no reason, so it never counts."""
        import state_db

        if not action_id:
            return ""
        action = state_db.get_pending_action(self._config, action_id)
        if not isinstance(action, Mapping) or action.get("approved_at"):
            return ""
        return str(action.get("cancel_reason") or "")

    def queue(self, inv: Mapping[str, Any], email: str, run_id: str) -> str | None:
        from .jobs import queue_chase_draft

        action = queue_chase_draft(self._config, self._root, inv, email,
                                   extra={"routine_run": run_id})
        return str(action.get("id")) if isinstance(action, Mapping) and action.get("id") else None


# -- after a run: what the owner is told ------------------------------------------------


def waiting_items(root: Path, config: Any, routine: Mapping[str, Any],
                  state_of: Callable[[str], str | None] | None = None) -> list[dict[str, Any]]:
    """The last run's drafts that are still waiting for a yes."""
    last = routine.get("last_run") or {}
    items = [i for i in last.get("items") or [] if isinstance(i, Mapping)]
    if not items:
        return []
    if state_of is None:
        import state_db

        def state_of(action_id: str) -> str | None:  # type: ignore[misc]
            action = state_db.get_pending_action(config, action_id)
            return str(action.get("state")) if isinstance(action, Mapping) else None
    out = []
    for item in items:
        try:
            if state_of(str(item.get("id") or "")) == "requested":
                out.append(dict(item))
        except Exception:  # noqa: BLE001 - an unreadable item is not offered
            continue
    return out


def brief_sentences(root: Path, config: Any, now: datetime, tz: Any,
                    state_of: Callable[[str], str | None] | None = None) -> list[str]:
    """For the next call: one line per routine with drafts still waiting."""
    out = []
    for routine in RoutinesStore(root).all():
        last = routine.get("last_run") or {}
        waiting = waiting_items(root, config, routine, state_of)
        when = _parse(last.get("at"))
        if not waiting or when is None:
            continue
        run_day = when.astimezone(tz).date()
        out.append(ready_line(run_day, waiting) + " They're waiting for your yes.")
    return out


def card_row(routine: Mapping[str, Any], now: datetime, tz: Any) -> dict[str, Any]:
    """One routine as the app's card shows it."""
    last = routine.get("last_run") or None
    nxt = next_run(routine, now, tz)
    row: dict[str, Any] = {
        "id": routine.get("id"),
        "kind": routine.get("kind"),
        "name": KINDS.get(str(routine.get("kind")), "Routine"),
        "cadence": routine.get("cadence"),
        "days": routine.get("days"),
        "day_of_month": routine.get("day_of_month"),
        "time": routine.get("time"),
        "paused": bool(routine.get("paused")),
        "when": f"{cadence_words(routine)}, {_clock(routine)}",
        "next": (f"{DAY_SHORT[nxt.weekday()]} {nxt.strftime('%b')} {nxt.day}" if nxt else None),
        "last": None,
    }
    if last:
        when = _parse(last.get("finished_at") or last.get("at"))
        stamp = ""
        if when is not None:
            local = when.astimezone(tz)
            stamp = f"{DAY_SHORT[local.weekday()]} {_clock({'time': local.strftime('%H:%M')})}"
        status = last.get("status")
        if status == "nothing":
            text = (f"Last run {stamp}: nothing new to draft." if last.get("skipping")
                    else f"Last run {stamp}: nothing overdue.")
        elif status == "done":
            n = len(last.get("items") or [])
            text = f"Last run {stamp}: {count_word(n)} reminder{'s' if n != 1 else ''} drafted."
        elif status == "running":
            text = "Running now."
        elif status == "interrupted":
            text = f"Last run {stamp}: stopped partway. Anything it drafted is in your approvals."
        else:
            text = f"Last run {stamp}: didn't run ({last.get('summary') or 'an error'})."
        row["last"] = text
        row["last_status"] = status
        row["run_id"] = last.get("run_id")
        row["stopped"] = ([stop_line(w) for w in last.get("stopped") or []]
                          + [skip_card(w) for w in last.get("skipping") or []])
    return row


# -- the scheduler ----------------------------------------------------------------------


@dataclass(frozen=True)
class Business:
    business_id: str
    root: Path


# A run hook: given the business, the routine, its run id, the local run
# day and the moment, do the work and return the result. Tests inject
# fakes; production loads the business config and runs the chase.
RunHook = Callable[[Business, Mapping[str, Any], str, datetime], RunResult]
# A notify hook: tell the owner after a run (Slack DM when connected).
NotifyHook = Callable[[Business, Mapping[str, Any], RunResult, datetime], None]
TzFor = Callable[[Business], Any]


# A resend hook: try a run's Slack notice again, rebuilt from what is
# still true now. Returns None when there is nothing left to say (the
# notice is dropped), anything else when sent; raises when it failed.
ResendHook = Callable[[Business, Mapping[str, Any], datetime], Any]


def notice_due(routine: Mapping[str, Any], now: datetime, tz: Any) -> str | None:
    """For a run whose Slack notice didn't go through: "send", "wait",
    "drop", or None when no notice is pending."""
    last = routine.get("last_run") or {}
    note = last.get("notice")
    if not isinstance(note, Mapping):
        return None
    first = _parse(note.get("first_at"))
    if (routine.get("paused") or first is None or now - first > NOTICE_WINDOW
            or int(note.get("tries") or 0) >= NOTICE_TRIES):
        return "drop"
    hour = now.astimezone(tz).hour
    if hour >= QUIET_FROM or hour < QUIET_UNTIL:
        return "wait"
    nxt = _parse(note.get("next_at"))
    return "send" if nxt is None or now >= nxt else "wait"


def _retry_notices(store: "RoutinesStore", business: Business, routines: Sequence[Mapping[str, Any]],
                   now: datetime, tz: Any, resend: ResendHook) -> None:
    mine = getattr(resend, "mine", None)
    for routine in routines:
        due = notice_due(routine, now, tz)
        if due is None or due == "wait":
            continue
        if callable(mine) and not mine(business):
            # Another worker's business: never claimed, never dropped here.
            continue
        rid = str(routine.get("id"))
        run_id = str((routine.get("last_run") or {}).get("run_id") or "")
        if due == "drop":
            store.clear_notice(rid, run_id)
            continue
        if not store.take_notice(rid, run_id, now):
            continue
        try:
            sent = resend(business, store.get(rid) or routine, now)
        except Exception as exc:  # noqa: BLE001 - already counted; tried again later
            logger.warning("routines: notice retry failed (%s)", type(exc).__name__)
            continue
        store.clear_notice(rid, run_id)      # sent, or nothing left to say
        if sent is None:
            logger.info("routines: notice dropped, nothing left to say")


def tick(businesses: Iterable[Business], now: datetime, *, run: RunHook,
         tz_for: TzFor, notify: NotifyHook | None = None,
         resend: ResendHook | None = None) -> int:
    """One pass over every business: run whatever is due. Returns runs started.

    Contained per business and per routine: one failure never stops the
    next. A business is read only from its own root.
    """
    started = 0
    seen: set[Path] = set()
    for business in businesses:
        try:
            key = business.root.resolve()
        except OSError:
            key = business.root
        if key in seen:
            continue
        seen.add(key)
        store = RoutinesStore(business.root)
        if not store.path.exists():
            continue
        try:
            store.sweep_stale(now)
            tz = tz_for(business)
            routines = store.all()
        except Exception as exc:  # noqa: BLE001
            logger.warning("routines: %s unreadable (%s)", business.business_id, type(exc).__name__)
            continue
        if resend is not None:
            try:
                _retry_notices(store, business, routines, now, tz, resend)
                routines = store.all()
            except Exception as exc:  # noqa: BLE001 - never stops the runs
                logger.warning("routines: notice retries failed (%s)", type(exc).__name__)
        for routine in routines:
            try:
                claimed = store.claim(str(routine.get("id")), now, tz)
            except Exception as exc:  # noqa: BLE001
                logger.warning("routines: claim failed (%s)", type(exc).__name__)
                continue
            if claimed is None:
                continue
            taken, _period, run_id = claimed
            started += 1
            try:
                result = run(business, taken, run_id, now)
            except Exception as exc:  # noqa: BLE001 - settled as failed, never silent
                logger.warning("routines: run failed (%s)", type(exc).__name__)
                result = RunResult("failed", "something went wrong on our side")
            try:
                store.finish(str(taken.get("id")), run_id, result, now=now)
            except Exception as exc:  # noqa: BLE001
                logger.warning("routines: finish failed (%s)", type(exc).__name__)
                continue
            if notify is not None and result.status in ("done", "failed"):
                try:
                    notify(business, store.get(str(taken.get("id"))) or taken, result, now)
                except Exception as exc:  # noqa: BLE001 - the card still shows it
                    logger.warning("routines: notice failed (%s)", type(exc).__name__)
                    if resend is not None:
                        try:
                            store.mark_notice(str(taken.get("id")), run_id, now)
                        except Exception as mark_exc:  # noqa: BLE001
                            logger.warning("routines: notice retry not recorded (%s)",
                                           type(mark_exc).__name__)
    return started


def notice_text(routine: Mapping[str, Any], result: RunResult, now: datetime, tz: Any,
                *, channel: str) -> str | None:
    """The one message after a run. None when there is nothing to say.

    Slack can't approve, so the Slack notice says where to say yes.
    """
    run_day = now.astimezone(tz).date()
    if result.status == "failed":
        return failed_line(routine, run_day, result.summary, now, tz)
    if result.status != "done":
        return None
    lines = []
    if result.items:
        lines.append(ready_line(run_day, result.items))
        if channel == "slack":
            lines.append("Nothing goes out until you say yes, in the app or on your next call.")
        else:
            lines.append(ask_line(len(result.items)))
    lines.extend(stop_line(w) for w in result.stopped)
    lines.extend(skip_notice(w) for w in result.skipped)
    return _titled(run_day, lines, bool(result.items))


def _titled(run_day: date, lines: Sequence[str], has_ready: bool) -> str | None:
    """A notice with no ready line still says which run it's about."""
    if not lines:
        return None
    text = " ".join(lines)
    return text if has_ready else f"{run_title(run_day)}: {text}"


def still_waiting_line(routine: Mapping[str, Any], run_day: date,
                       items: Sequence[Mapping[str, Any]]) -> str:
    """A retried notice: only what is still waiting now."""
    n = len(items)
    names = ", ".join(f"{i.get('who') or 'A client'} {i.get('amount') or ''}".strip() for i in items)
    word = "reminder" if n == 1 else "reminders"
    verb = "is" if n == 1 else "are"
    return f"{run_title(run_day)}: {count_word(n).capitalize()} {word} {verb} still waiting. {names}."


def retry_text(root: Path, config: Any, routine: Mapping[str, Any], now: datetime, tz: Any,
               state_of: Callable[[str], str | None] | None = None) -> str | None:
    """A run's Slack notice rebuilt from what is true now: drafts already
    handled are left out. None when there is nothing left to say."""
    last = routine.get("last_run") or {}
    when = _parse(last.get("at"))
    if when is None:
        return None
    run_day = when.astimezone(tz).date()
    if last.get("status") == "failed":
        return failed_line(routine, run_day, str(last.get("summary") or "something went wrong"),
                           now, tz)
    if last.get("status") != "done":
        return None
    lines = []
    waiting = waiting_items(root, config, routine, state_of)
    if waiting:
        lines.append(still_waiting_line(routine, run_day, waiting))
        lines.append("Nothing goes out until you say yes, in the app or on your next call.")
    lines.extend(stop_line(w) for w in last.get("stopped") or [])
    lines.extend(skip_notice(w) for w in last.get("skipped") or [])
    return _titled(run_day, lines, bool(waiting))


def _config_for(root: Path) -> Any:
    from .jobs import _load_config

    return _load_config(Path(root))


def business_tz(config: Any) -> Any:
    """The business's own zone: its config's ``delivery.timezone`` first.
    Only a business that names none falls back to the worker's
    ``MWP_TIMEZONE``, then the house default. (``owner_brief`` puts the
    worker's zone first, which is wrong for a registry of businesses.)"""
    from zoneinfo import ZoneInfo

    from .owner_brief import owner_timezone

    delivery = config.get("delivery") if isinstance(config, Mapping) else None
    name = str(delivery.get("timezone") or "").strip() if isinstance(delivery, Mapping) else ""
    if name:
        try:
            return ZoneInfo(name)
        except Exception:  # noqa: BLE001 - an unknown name falls through
            pass
    return owner_timezone(config if isinstance(config, Mapping) else {})


def production_tz(business: Business) -> Any:
    try:
        return business_tz(_config_for(business.root))
    except Exception:  # noqa: BLE001 - the house default zone
        return business_tz({})


def production_run(business: Business, routine: Mapping[str, Any], run_id: str,
                   now: datetime) -> RunResult:
    config = _config_for(business.root)
    tz = production_tz(business)
    queue = StateDbChaseQueue(config, business.root, now.astimezone(tz).date())
    store = RoutinesStore(business.root)
    return run_chase(queue, store.reminders(), run_id, now, told=store.told())


def _served_here(business: Business, env: Mapping[str, str] | None = None) -> bool:
    """Whether this worker's own Slack settings belong to this business.

    The Slack bot token comes from this process's environment, so it is
    the served workspace's (``MWP_WORKSPACE_DIR``). Another business in
    the registry is never told through it."""
    from .voice_config import resolve_workspace_dir

    served = resolve_workspace_dir(env)
    if not served:
        return False
    try:
        return Path(served).resolve() == business.root.resolve()
    except OSError:
        return False


def production_notify(business: Business, routine: Mapping[str, Any], result: RunResult,
                      now: datetime) -> None:
    """A Slack DM when this is the business this worker serves and it has
    Slack connected. Otherwise the app's Everyday jobs card and the next
    call carry it."""
    if not _served_here(business):
        return
    config = _config_for(business.root)
    try:
        from providers.slack_workspace import get_slack_client, slack_config
    except Exception:  # noqa: BLE001 - no Slack support in this build
        return
    if not slack_config(config):
        return
    text = notice_text(routine, result, now, production_tz(business), channel="slack")
    if not text:
        return
    get_slack_client(config).reply_to_owner(text)


def production_resend(business: Business, routine: Mapping[str, Any], now: datetime) -> Any:
    """Try a run's Slack notice again, rebuilt fresh. None: nothing to say
    (or this worker can't reach this business's Slack), so it's dropped."""
    if not _served_here(business):
        return None
    config = _config_for(business.root)
    try:
        from providers.slack_workspace import get_slack_client, slack_config
    except Exception:  # noqa: BLE001
        return None
    if not slack_config(config):
        return None
    text = retry_text(business.root, config, routine, now, production_tz(business))
    if not text:
        return None
    return get_slack_client(config).reply_to_owner(text)


def _resend_mine(business: Business) -> bool:
    """Whether this worker can reach this business's Slack at all."""
    if not _served_here(business):
        return False
    try:
        from providers.slack_workspace import slack_config

        return bool(slack_config(_config_for(business.root)))
    except Exception:  # noqa: BLE001
        return False


production_resend.mine = _resend_mine  # type: ignore[attr-defined]


def businesses_from_env(env: Mapping[str, str] | None = None) -> list[Business]:
    """Every business this worker serves: the registry's, else the one workspace."""
    from .voice_config import resolve_business_registry, resolve_workspace_dir

    env = os.environ if env is None else env
    registry = resolve_business_registry(env)
    if registry:
        from .business_registry import FileBusinessRegistry

        return [Business(r.business_id, Path(r.workspace_root))
                for r in FileBusinessRegistry(registry).all() if r.workspace_root]
    workspace = resolve_workspace_dir(env)
    return [Business("", Path(workspace))] if workspace else []


class RoutinesDriver:
    """Ticks on an interval over every business. Single-flight."""

    def __init__(self, *, businesses: Callable[[], Iterable[Business]] = businesses_from_env,
                 run: RunHook = production_run, tz_for: TzFor = production_tz,
                 notify: NotifyHook | None = production_notify, tick_seconds: float = 60.0,
                 now_fn: Callable[[], datetime] | None = None,
                 resend: ResendHook | None = production_resend) -> None:
        self._businesses = businesses
        self._run = run
        self._tz_for = tz_for
        self._notify = notify
        self._resend = resend
        self.tick_seconds = tick_seconds
        self._now_fn = now_fn or (lambda: datetime.now(timezone.utc))
        self._lock = threading.Lock()
        self._stop = threading.Event()

    def tick(self) -> int:
        if not self._lock.acquire(blocking=False):
            return 0
        try:
            try:
                businesses = list(self._businesses())
            except Exception as exc:  # noqa: BLE001
                logger.warning("routines: business list failed (%s)", type(exc).__name__)
                return 0
            return tick(businesses, self._now_fn(), run=self._run, tz_for=self._tz_for,
                        notify=self._notify, resend=self._resend)
        finally:
            self._lock.release()

    def run_forever(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception as exc:  # noqa: BLE001 - the thread never dies
                logger.warning("routines: tick failed (%s)", type(exc).__name__)
            self._stop.wait(self.tick_seconds)

    def stop(self) -> None:
        self._stop.set()


def start_routines_in_background(env: Mapping[str, str] | None = None) -> threading.Thread | None:
    """Start the scheduler thread when ``MWP_ROUTINES=1`` and a business exists."""
    if not on(env):
        return None
    try:
        if not businesses_from_env(env):
            return None
    except Exception as exc:  # noqa: BLE001
        logger.warning("routines: not started (%s)", type(exc).__name__)
        return None
    driver = RoutinesDriver(businesses=lambda: businesses_from_env(env))
    thread = threading.Thread(target=driver.run_forever, name="mwp-routines", daemon=True)
    thread.start()
    return thread
