#!/usr/bin/env python3
"""Outbound calls: the morning brief and urgent-attention calls (WP2).

The rules live here, in code, not in prompts (the plan is explicit about
that):

* The morning call is registered as a job in the foundation's standalone
  cron store, at the time the owner set. The planner below decides what a
  firing means when it happens.
* No outbound calls inside quiet hours, except a wake-up call the owner set
  for that time. A call that would land in quiet hours is held and logged,
  not placed.
* A missed scheduled call retries once after 10 minutes, then once more
  after 30 minutes, then stops and leaves a note.
* Urgent calls stop at the daily limit the owner set.
* Per-item calls (WP20): when a call about a waiting Review Queue item
  reaches nobody — no answer, or a mailbox — exactly one follow-up is
  scheduled a set gap later (default two hours), like a person would.
  The follow-up is cancelled silently if the item leaves the queue
  before it fires: a call goes out only for something still pending.
  Attempts per item are capped per day (default two, first call
  included), a follow-up that would land in quiet hours waits until
  quiet hours end, and every step is in the call log.
* "Voicemail" is an outcome the driver records, not a detection this
  layer performs. The current LiveKit/Telnyx path has no
  answering-machine detection, so a call is recorded as voicemail when
  it connects but no human conversation happens (the SIP participant
  joined and the owner never spoke). Where even that signal is absent,
  a mailbox pickup is indistinguishable from a human answer at the SIP
  layer; the outcome slot exists so the behaviour is ready for real
  detection rather than faking it.
* Every outbound call, answered or not, is logged with its reason and its
  outcome. A "bad time" answer is noted, the call ends quickly, and one
  later time can be recorded with it.

Nothing here dials anything. The planner returns decisions; placing the
call is the telephony step that arrives with number provisioning (a later
WP2 stage). All logic takes an explicit ``now`` so it can be proven in
tests with a fake clock, and the call log is a plain JSONL file beside the
cron store.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import cron_store

MORNING_JOB_ID = "mwp-morning-brief-call"
RETRY_DELAYS = (timedelta(minutes=10), timedelta(minutes=30))
MAX_ATTEMPTS = 1 + len(RETRY_DELAYS)  # first try + two retries, then stop
ITEM_CALL_OUTCOMES = ("answered", "no_answer", "voicemail")


@dataclass
class CallSettings:
    """The owner's call settings: set once by the owner, never guessed."""

    owner_name: str
    business_name: str
    assistant_name: str = "Pal"
    timezone: str = "America/New_York"
    morning_call_time: time = time(8, 0)
    quiet_start: time = time(21, 0)
    quiet_end: time = time(7, 0)
    morning_is_wakeup: bool = False  # owner designated the morning call a wake-up call
    urgent_daily_limit: int = 3
    followup_gap: timedelta = timedelta(hours=2)  # WP20: the one follow-up, this long after a missed item call
    followup_daily_cap: int = 2  # WP20: call attempts per item per day, first call included

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)


@dataclass
class Decision:
    action: str  # "place" | "hold" | "stop"
    reason: str
    next_attempt_at: datetime | None = None
    note: str = ""  # a thread note, when the plan calls for one


class CallLog:
    """Append-only JSONL record of every outbound decision and outcome."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)

    def append(self, kind: str, action: str, reason: str, at: datetime, **extra: Any) -> dict[str, Any]:
        entry = {
            "ts": at.isoformat(),
            "kind": kind,
            "action": action,
            "reason": reason,
            **extra,
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")
        return entry

    def entries(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        return [
            json.loads(line)
            for line in self.path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def count_on(self, kind: str, day: datetime, action: str | None = None) -> int:
        day_str = day.date().isoformat()
        return sum(
            1
            for e in self.entries()
            if e.get("kind") == kind
            and str(e.get("ts", "")).startswith(day_str)
            and (action is None or e.get("action") == action)
        )

    def count_item_attempts(self, item_id: str, day: datetime) -> int:
        """Calls placed for one Review Queue item on one day (WP20).

        An attempt is a call that ended with an outcome — answered,
        no_answer, or voicemail — recorded under kind ``item_call``.
        """
        day_str = day.date().isoformat()
        return sum(
            1
            for e in self.entries()
            if e.get("kind") == "item_call"
            and e.get("item_id") == item_id
            and e.get("action") in ITEM_CALL_OUTCOMES
            and str(e.get("ts", "")).startswith(day_str)
        )


def in_quiet_hours(now: datetime, settings: CallSettings) -> bool:
    """Quiet hours may wrap midnight (the usual 21:00-07:00 shape)."""
    local = now.astimezone(settings.tz).time()
    start, end = settings.quiet_start, settings.quiet_end
    if start <= end:
        return start <= local < end
    return local >= start or local < end


def next_outside_quiet_hours(when: datetime, settings: CallSettings) -> datetime:
    """The first moment at or after ``when`` that is outside quiet hours.

    A moment already outside quiet hours is returned unchanged. Inside
    a wrapping window (21:00-07:00), the evening side ends the next
    morning and the early-morning side ends that same morning.
    """
    if not in_quiet_hours(when, settings):
        return when
    local = when.astimezone(settings.tz)
    end = settings.quiet_end
    candidate = local.replace(hour=end.hour, minute=end.minute, second=0, microsecond=0)
    if settings.quiet_start > settings.quiet_end and local.time() >= settings.quiet_start:
        candidate += timedelta(days=1)  # evening side of a wrapping window
    elif candidate <= local:
        candidate += timedelta(days=1)
    return candidate


def register_morning_call(settings: CallSettings, cron_path: Path | None = None) -> Path:
    """Write (or refresh) the morning-brief job in the foundation cron store."""
    t = settings.morning_call_time
    job = {
        "id": MORNING_JOB_ID,
        "name": "My Work Pal morning brief call",
        "schedule": f"{t.minute} {t.hour} * * *",
        "prompt": (
            f"Place the morning brief call to {settings.owner_name} "
            f"({settings.business_name}): read the daily brief, then walk "
            "the Review Queue. Honour quiet hours and the retry rule."
        ),
        "skills": [],
        "deliver": "voice-call",
        "kind": "morning_brief_call",
        "timezone": settings.timezone,
    }
    return cron_store.upsert_job(job, cron_path)


class OutboundPlanner:
    """Decides place / hold / stop for outbound calls. Never dials."""

    def __init__(self, settings: CallSettings, log: CallLog) -> None:
        self.settings = settings
        self.log = log

    # -- scheduled morning brief ------------------------------------------

    def plan_morning_call(self, now: datetime, *, attempt: int = 0) -> Decision:
        """What to do when the morning job fires (or a retry comes due)."""
        if in_quiet_hours(now, self.settings):
            if attempt == 0 and self.settings.morning_is_wakeup:
                decision = Decision("place", "owner-set wake-up call")
            else:
                decision = Decision(
                    "hold",
                    "quiet hours: held and logged, not placed",
                    note="Morning brief call held: it landed in quiet hours.",
                )
                self.log.append("morning_brief", "hold", decision.reason, now, attempt=attempt)
                return decision
        else:
            decision = Decision("place", "scheduled morning brief")
        self.log.append("morning_brief", decision.action, decision.reason, now, attempt=attempt)
        return decision

    def record_morning_outcome(
        self, now: datetime, *, answered: bool, attempt: int
    ) -> Decision:
        """Apply the retry rule after a morning call attempt.

        Attempt 0 unanswered -> retry in 10 minutes. Attempt 1 unanswered
        -> retry in 30 minutes. Attempt 2 unanswered -> stop, with a note.
        """
        if answered:
            self.log.append("morning_brief", "answered", "owner answered", now, attempt=attempt)
            return Decision("stop", "answered")
        self.log.append("morning_brief", "no_answer", "no answer", now, attempt=attempt)
        if attempt < len(RETRY_DELAYS):
            nxt = now + RETRY_DELAYS[attempt]
            # A retry that would land in quiet hours is held instead.
            if in_quiet_hours(nxt, self.settings):
                self.log.append("morning_brief", "hold", "retry landed in quiet hours", nxt, attempt=attempt + 1)
                return Decision(
                    "stop",
                    "retry landed in quiet hours; held",
                    note="Morning call missed; the retry landed in quiet hours and was held.",
                )
            return Decision("place", f"retry {attempt + 1} after no answer", next_attempt_at=nxt)
        return Decision(
            "stop",
            "no answer after the final retry",
            note="Morning call missed after two retries. No further calls today.",
        )

    # -- urgent-attention calls ---------------------------------------------

    def request_urgent_call(self, now: datetime, reason: str) -> Decision:
        """An urgent-attention trigger: limited per day, quiet in quiet hours."""
        placed_today = self.log.count_on("urgent", now, action="place")
        if placed_today >= self.settings.urgent_daily_limit:
            decision = Decision("hold", f"daily urgent-call limit ({self.settings.urgent_daily_limit}) reached")
        elif in_quiet_hours(now, self.settings):
            decision = Decision("hold", "quiet hours: urgent call held and logged")
        else:
            decision = Decision("place", f"urgent: {reason}")
        self.log.append("urgent", decision.action, reason, now)
        return decision

    # -- per-item calls and the one follow-up (WP20) -------------------------

    def _attention_calls_today(self, day: datetime) -> int:
        """Outbound attention calls placed today, all kinds together.

        The owner's daily urgent-call limit is a limit on how often the
        phone rings for attention, so item calls and their follow-ups
        count against it alongside urgent calls.
        """
        return (
            self.log.count_on("urgent", day, action="place")
            + self.log.count_on("item_call", day, action="place")
            + self.log.count_on("followup", day, action="place")
        )

    def plan_item_call(self, now: datetime, item_id: str, *, reason: str = "") -> Decision:
        """The first call about one waiting Review Queue item.

        Capped per item per day, held in quiet hours, and counted
        against the daily urgent-call limit like every attention call.
        """
        if self.log.count_item_attempts(item_id, now) >= self.settings.followup_daily_cap:
            decision = Decision(
                "stop",
                f"daily attempt cap ({self.settings.followup_daily_cap}) reached for this item",
            )
        elif in_quiet_hours(now, self.settings):
            decision = Decision("hold", "quiet hours: item call held and logged")
        elif self._attention_calls_today(now) >= self.settings.urgent_daily_limit:
            decision = Decision(
                "hold", f"daily urgent-call limit ({self.settings.urgent_daily_limit}) reached"
            )
        else:
            decision = Decision("place", reason or "item waiting for the owner")
        self.log.append("item_call", decision.action, decision.reason, now, item_id=item_id)
        return decision

    def record_item_call_outcome(
        self, now: datetime, item_id: str, *, outcome: str
    ) -> Decision:
        """Record how one item call ended; schedule the one follow-up.

        ``outcome`` is ``answered``, ``no_answer``, or ``voicemail``
        (the call connected but no human conversation happened — see
        the module docstring on answering-machine detection). After a
        first call that reached nobody, exactly one follow-up is
        scheduled ``followup_gap`` later, deferred out of quiet hours.
        After the follow-up, or once the daily cap is met, the item
        gets no more calls today.
        """
        if outcome not in ITEM_CALL_OUTCOMES:
            raise ValueError(f"unknown call outcome: {outcome!r}")
        self.log.append(
            "item_call", outcome, f"item call outcome: {outcome}", now, item_id=item_id
        )
        if outcome == "answered":
            return Decision("stop", "answered")
        attempts = self.log.count_item_attempts(item_id, now)
        if attempts >= 2 or attempts >= self.settings.followup_daily_cap:
            self.log.append(
                "followup",
                "stop",
                "follow-up already made, or the daily cap is reached; "
                "no more calls for this item today",
                now,
                item_id=item_id,
            )
            return Decision("stop", "no further calls for this item today")
        due = now + self.settings.followup_gap
        deferred = in_quiet_hours(due, self.settings)
        if deferred:
            due = next_outside_quiet_hours(due, self.settings)
        reason = "one follow-up scheduled after no contact"
        if deferred:
            reason += "; deferred out of quiet hours"
        self.log.append(
            "followup", "scheduled", reason, now, item_id=item_id,
            next_attempt_at=due.isoformat(),
        )
        return Decision("place", "follow-up scheduled", next_attempt_at=due)

    def pending_followup(self, item_id: str) -> datetime | None:
        """The scheduled follow-up time for an item, if one is still open.

        Read back from the call log: a ``scheduled`` entry opens it, and
        a later ``place``, ``cancel``, or ``stop`` for the same item
        closes it.
        """
        due: datetime | None = None
        for entry in self.log.entries():
            if entry.get("kind") != "followup" or entry.get("item_id") != item_id:
                continue
            if entry.get("action") == "scheduled":
                raw = entry.get("next_attempt_at")
                due = datetime.fromisoformat(raw) if raw else None
            elif entry.get("action") in ("place", "cancel", "stop"):
                due = None
        return due

    def plan_followup(self, now: datetime, item_id: str, *, item_pending: bool) -> Decision:
        """Decide a follow-up when it comes due.

        The driver passes the item's state read from the Review Queue
        at this moment (``bridge.action_state(item_id) == "requested"``):
        if the owner has since handled the item in the app, the
        follow-up is cancelled silently and never placed. A follow-up
        that comes due in quiet hours waits until quiet hours end.
        """
        if not item_pending:
            self.log.append(
                "followup",
                "cancel",
                "item handled in the app; follow-up cancelled",
                now,
                item_id=item_id,
            )
            return Decision("stop", "item no longer pending; follow-up cancelled")
        due = self.pending_followup(item_id)
        if due is None:
            self.log.append(
                "followup", "stop", "no follow-up scheduled for this item", now,
                item_id=item_id,
            )
            return Decision("stop", "no follow-up scheduled")
        if now < due:
            decision = Decision("hold", "follow-up not yet due", next_attempt_at=due)
            self.log.append(
                "followup", "hold", decision.reason, now, item_id=item_id,
                next_attempt_at=due.isoformat(),
            )
            return decision
        if self.log.count_item_attempts(item_id, now) >= self.settings.followup_daily_cap:
            decision = Decision(
                "stop",
                f"daily attempt cap ({self.settings.followup_daily_cap}) reached for this item",
            )
            self.log.append("followup", "stop", decision.reason, now, item_id=item_id)
            return decision
        if in_quiet_hours(now, self.settings):
            deferred = next_outside_quiet_hours(now, self.settings)
            decision = Decision(
                "hold",
                "quiet hours: follow-up waits until quiet hours end",
                next_attempt_at=deferred,
            )
            self.log.append(
                "followup", "hold", decision.reason, now, item_id=item_id,
                next_attempt_at=deferred.isoformat(),
            )
            return decision
        if self._attention_calls_today(now) >= self.settings.urgent_daily_limit:
            decision = Decision(
                "hold", f"daily urgent-call limit ({self.settings.urgent_daily_limit}) reached"
            )
            self.log.append("followup", "hold", decision.reason, now, item_id=item_id)
            return decision
        decision = Decision("place", "follow-up: item still waiting for the owner")
        self.log.append("followup", "place", decision.reason, now, item_id=item_id)
        return decision

    def voicemail_message(self, item_summary: str) -> str:
        """The short message the agent leaves when a mailbox answers.

        Delivered by the conversation layer on a call whose outcome is
        recorded as ``voicemail``; the call ends right after it.
        """
        s = self.settings
        return (
            f"Hello {s.owner_name}, this is {s.assistant_name} from {s.business_name}. "
            f"{item_summary} It is waiting for your okay in the app. "
            "I will try you again later if it is still waiting."
        )

    # -- the owner says it is a bad time -------------------------------------

    def record_bad_time(self, now: datetime, *, later: str | None = None) -> Decision:
        """Note it, end quickly, and record the one later time offered."""
        note = "Owner said it was a bad time."
        if later:
            note += f" Call again: {later}."
        self.log.append("call", "bad_time", note, now)
        return Decision("stop", "bad time", note=note)
