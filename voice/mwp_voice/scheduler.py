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
  layer performs. A call is recorded as voicemail when it connects
  but no human conversation happens (the SIP participant joined and
  the owner never spoke). WP39 adds real detection on top of that
  slot: the worker runs LiveKit's answering-machine detection at the
  start of an outbound call (amd.py), and on a machine verdict the
  agent leaves the fixed generic message (voicemail_message — no
  task details, ever) and the attempt is recorded here as
  ``voicemail``, so the one follow-up fires exactly as it does for
  no-answer. Where detection is unavailable the outcome slot keeps
  the WP20 behaviour rather than faking a verdict.
* The call brain (WP39, call_brain.py) scores every waiting item
  0-100 in code. Attention calls are batched: plan_attention_batch
  assembles ONE call covering the items at or above the batch
  threshold when a call is warranted (an item at or above the urgent
  threshold, or at least two batch-eligible items), ordered by
  score; a lone item below the urgent threshold waits for the
  morning call instead of ringing alone. A minimum gap
  (``min_call_gap``, default 20 minutes) separates attention calls,
  read back from this log so a restart respects it, and items that
  share a dedup key (one email thread, one action type) are one
  call reason, never two. Every batch decision — called and
  not-called alike — is appended to the call log as a
  ``call_decision`` entry with the item, its score and parts, and
  the reason, so "why did it call / not call" is answerable from
  the log alone.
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
    min_call_gap: timedelta = timedelta(minutes=20)  # WP39: minimum gap between attention calls
    batch_threshold: int = 20  # WP39: score at/above which an item joins a batched call
    urgent_threshold: int = 40  # WP39: score at/above which an item warrants a call alone

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)


@dataclass
class Decision:
    action: str  # "place" | "hold" | "stop"
    reason: str
    next_attempt_at: datetime | None = None
    note: str = ""  # a thread note, when the plan calls for one


@dataclass
class BatchDecision:
    """The planner's answer for one batch of scored items (WP39).

    ``items`` are the scored candidate dicts the one call covers,
    ordered by score (highest first, ties on the oldest item, then
    id — total, so the order is stable). The call presents
    ``detail_items`` — the top three — in detail and the rest as
    ``more_count`` ("and N more in the app").
    """

    action: str  # "place" | "hold" | "stop"
    reason: str
    items: list[dict[str, Any]] = field(default_factory=list)
    next_attempt_at: datetime | None = None

    @property
    def detail_items(self) -> list[dict[str, Any]]:
        return self.items[:3]

    @property
    def more_count(self) -> int:
        return max(0, len(self.items) - 3)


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
        WP39: entries that carry a ``call_ref`` (the call's room)
        count once per ref, not once per entry: one physical call
        can earn two outcome entries — the driver's SIP-layer
        "answered" when the phone is picked up, then the worker's
        "voicemail" when answering-machine detection rules it a
        mailbox — and it is still ONE attempt, so the one follow-up
        fires exactly once. Entries without a ref (everything
        written before WP39) each count as their own attempt.
        """
        day_str = day.date().isoformat()
        refs: set[str] = set()
        unreffed = 0
        for e in self.entries():
            if (
                e.get("kind") == "item_call"
                and e.get("item_id") == item_id
                and e.get("action") in ITEM_CALL_OUTCOMES
                and str(e.get("ts", "")).startswith(day_str)
            ):
                ref = e.get("call_ref")
                if ref:
                    refs.add(str(ref))
                else:
                    unreffed += 1
        return len(refs) + unreffed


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

    def request_urgent_call(
        self,
        now: datetime,
        reason: str,
        *,
        item_id: str | None = None,
        score: int | None = None,
        parts: dict[str, int] | None = None,
    ) -> Decision:
        """An urgent-attention trigger: limited per day, quiet in quiet hours.

        WP39: the minimum gap between attention calls applies here
        too (checked after the limit and quiet hours, so their
        reasons win). When the trigger carries a brain score (the
        daily loop's urgent step does), the decision is also logged
        as a ``call_decision`` entry with the score and its parts.
        """
        placed_today = self.log.count_on("urgent", now, action="place")
        if placed_today >= self.settings.urgent_daily_limit:
            decision = Decision("hold", f"daily urgent-call limit ({self.settings.urgent_daily_limit}) reached")
        elif in_quiet_hours(now, self.settings):
            decision = Decision("hold", "quiet hours: urgent call held and logged")
        elif (spacing := self._spacing_hold(now)) is not None:
            decision = spacing
        else:
            decision = Decision("place", f"urgent: {reason}")
        self.log.append("urgent", decision.action, reason, now)
        if score is not None:
            self._log_call_decision(
                now,
                item_id=item_id or "",
                score=score,
                parts=parts or {},
                called=decision.action == "place",
                reason=decision.reason,
                kind_hint="urgent",
            )
        return decision

    # -- the call brain's planner side (WP39) --------------------------------

    def last_attention_call_at(self) -> datetime | None:
        """When the last attention call was placed, from the log.

        Attention kinds are urgent, item_call, followup and
        attention_batch; the morning brief is a scheduled call, not
        attention, and never starts the gap. Reading the log (not
        memory) is what makes the gap survive a driver restart.
        """
        last: datetime | None = None
        for entry in self.log.entries():
            if entry.get("kind") not in (
                "urgent",
                "item_call",
                "followup",
                "attention_batch",
            ):
                continue
            if entry.get("action") != "place":
                continue
            try:
                at = datetime.fromisoformat(str(entry.get("ts", "")))
            except ValueError:
                continue
            if last is None or at > last:
                last = at
        return last

    def _spacing_hold(self, now: datetime) -> Decision | None:
        """A hold when the last attention call is inside the minimum gap."""
        last = self.last_attention_call_at()
        if last is None:
            return None
        earliest = last + self.settings.min_call_gap
        if now >= earliest:
            return None
        return Decision(
            "hold",
            "spacing: minimum gap between attention calls "
            f"({int(self.settings.min_call_gap.total_seconds() // 60)} minutes) "
            "not yet met",
            next_attempt_at=earliest,
        )

    def _log_call_decision(
        self,
        now: datetime,
        *,
        item_id: str,
        score: int,
        parts: dict[str, int],
        called: bool,
        reason: str,
        kind_hint: str = "queue",
        dedup_key: str = "",
    ) -> None:
        """One ``call_decision`` record: the "why I called / didn't" log."""
        self.log.append(
            "call_decision",
            "call" if called else "no_call",
            reason,
            now,
            item_id=item_id,
            score=score,
            score_parts=dict(parts),
            item_kind=kind_hint,
            dedup_key=dedup_key,
        )

    def _covered_today(self, now: datetime) -> tuple[set[str], set[str]]:
        """Item ids and dedup keys that already have a call reason today.

        A placed item call, a placed batch, or a placed follow-up
        covers its items (a follow-up still pending is checked
        separately, via pending_followup): the batch planner never
        opens a second call reason for a covered item.
        """
        day = now.date().isoformat()
        item_ids: set[str] = set()
        dedup_keys: set[str] = set()
        for entry in self.log.entries():
            if not str(entry.get("ts", "")).startswith(day):
                continue
            kind = entry.get("kind")
            if kind == "attention_batch" and entry.get("action") == "place":
                item_ids.update(str(i) for i in entry.get("item_ids") or [])
                dedup_keys.update(str(k) for k in entry.get("dedup_keys") or [])
            elif kind in ("item_call", "followup") and entry.get("action") == "place":
                if entry.get("item_id"):
                    item_ids.add(str(entry["item_id"]))
                if entry.get("dedup_key"):
                    dedup_keys.add(str(entry["dedup_key"]))
        return item_ids, dedup_keys

    def plan_attention_batch(
        self, now: datetime, scored_items: list[dict[str, Any]]
    ) -> BatchDecision:
        """Decide ONE batched attention call over scored items (WP39).

        ``scored_items`` are call_brain.ScoredCandidate dicts (see
        ``ScoredCandidate.as_dict``). The rules, in the order they
        are judged:

        * Dedup first: items sharing a dedup key are one call
          reason; the highest-scored speaks for the group, the rest
          are logged as deduped.
        * Covered items (already called about today, or a follow-up
          pending) and items at their daily attempt cap are skipped.
        * Quiet hours hold everything.
        * A call is warranted when at least one remaining item is at
          or above the urgent threshold, or at least two are at or
          above the batch threshold. A lone item between the
          thresholds waits for the morning call; items below the
          batch threshold always wait.
        * The daily attention limit and the minimum gap hold the
          batch like any attention call.
        * A placed batch covers every remaining item at or above the
          batch threshold, ordered by score.

        Every input item earns a ``call_decision`` entry — called,
        or skipped with its reason — so the log answers for each.
        """
        settings = self.settings

        def _skip(item: dict[str, Any], reason: str) -> None:
            self._log_call_decision(
                now,
                item_id=str(item.get("item_id") or ""),
                score=int(item.get("score") or 0),
                parts=dict(item.get("parts") or {}),
                called=False,
                reason=reason,
                kind_hint=str(item.get("kind") or "queue"),
                dedup_key=str(item.get("dedup_key") or ""),
            )

        # Dedup: one call reason per key, highest score speaks.
        by_key: dict[str, dict[str, Any]] = {}
        deduped: list[dict[str, Any]] = []
        for item in scored_items:
            key = str(item.get("dedup_key") or item.get("item_id") or "")
            current = by_key.get(key)
            if current is None:
                by_key[key] = item
            elif int(item.get("score") or 0) > int(current.get("score") or 0):
                deduped.append(current)
                by_key[key] = item
            else:
                deduped.append(item)
        for item in deduped:
            _skip(item, "dedup: same call reason as a higher-scored item")
        candidates = list(by_key.values())

        covered_ids, covered_keys = self._covered_today(now)
        remaining: list[dict[str, Any]] = []
        for item in candidates:
            item_id = str(item.get("item_id") or "")
            key = str(item.get("dedup_key") or "")
            if item_id in covered_ids or (key and key in covered_keys):
                _skip(item, "already called about today; no second call reason")
            elif self.pending_followup(item_id) is not None:
                _skip(item, "a follow-up is already scheduled for this item")
            elif (
                self.log.count_item_attempts(item_id, now)
                >= settings.followup_daily_cap
            ):
                _skip(item, "daily attempt cap reached for this item")
            else:
                remaining.append(item)

        if not remaining:
            return BatchDecision("stop", "nothing new to call about")
        if in_quiet_hours(now, settings):
            for item in remaining:
                _skip(item, "quiet hours: held for the morning call")
            decision = BatchDecision(
                "hold",
                "quiet hours: batch held and logged",
                next_attempt_at=next_outside_quiet_hours(now, settings),
            )
            self.log.append(
                "attention_batch", "hold", decision.reason, now,
                item_ids=[str(i.get("item_id") or "") for i in remaining],
            )
            return decision

        eligible = [
            i for i in remaining if int(i.get("score") or 0) >= settings.batch_threshold
        ]
        urgent = [
            i for i in remaining if int(i.get("score") or 0) >= settings.urgent_threshold
        ]
        for item in remaining:
            if item not in eligible:
                _skip(item, "below the batch threshold; waits for the morning call")
        if not eligible:
            return BatchDecision(
                "stop", "no item at or above the batch threshold"
            )
        if not urgent and len(eligible) < 2:
            for item in eligible:
                _skip(
                    item,
                    "single item below the urgent threshold; "
                    "waits for the morning call",
                )
            return BatchDecision(
                "stop",
                "a single item below the urgent threshold waits "
                "for the morning call",
            )
        if self._attention_calls_today(now) >= settings.urgent_daily_limit:
            for item in eligible:
                _skip(item, "daily urgent-call limit reached")
            decision = BatchDecision(
                "hold",
                f"daily urgent-call limit ({settings.urgent_daily_limit}) reached",
            )
            self.log.append(
                "attention_batch", "hold", decision.reason, now,
                item_ids=[str(i.get("item_id") or "") for i in eligible],
            )
            return decision
        if (spacing := self._spacing_hold(now)) is not None:
            for item in eligible:
                _skip(item, spacing.reason)
            decision = BatchDecision(
                "hold", spacing.reason, next_attempt_at=spacing.next_attempt_at
            )
            self.log.append(
                "attention_batch", "hold", decision.reason, now,
                item_ids=[str(i.get("item_id") or "") for i in eligible],
            )
            return decision

        ordered = sorted(
            eligible,
            key=lambda i: (
                -int(i.get("score") or 0),
                str(i.get("created_at") or ""),
                str(i.get("item_id") or ""),
            ),
        )
        reason = (
            f"batch: {len(ordered)} item(s) waiting, "
            f"top score {int(ordered[0].get('score') or 0)}"
        )
        self.log.append(
            "attention_batch",
            "place",
            reason,
            now,
            item_ids=[str(i.get("item_id") or "") for i in ordered],
            dedup_keys=[str(i.get("dedup_key") or "") for i in ordered],
            scores=[int(i.get("score") or 0) for i in ordered],
        )
        for item in ordered:
            self._log_call_decision(
                now,
                item_id=str(item.get("item_id") or ""),
                score=int(item.get("score") or 0),
                parts=dict(item.get("parts") or {}),
                called=True,
                reason="called in the batch",
                kind_hint=str(item.get("kind") or "queue"),
                dedup_key=str(item.get("dedup_key") or ""),
            )
        return BatchDecision("place", reason, items=ordered)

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
            + self.log.count_on("attention_batch", day, action="place")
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
        elif (spacing := self._spacing_hold(now)) is not None:
            decision = spacing
        else:
            decision = Decision("place", reason or "item waiting for the owner")
        self.log.append("item_call", decision.action, decision.reason, now, item_id=item_id)
        return decision

    def record_item_call_outcome(
        self, now: datetime, item_id: str, *, outcome: str, call_ref: str | None = None
    ) -> Decision:
        """Record how one item call ended; schedule the one follow-up.

        ``outcome`` is ``answered``, ``no_answer``, or ``voicemail``
        (the call connected but no human conversation happened — see
        the module docstring on answering-machine detection). After a
        first call that reached nobody, exactly one follow-up is
        scheduled ``followup_gap`` later, deferred out of quiet hours.
        After the follow-up, or once the daily cap is met, the item
        gets no more calls today.

        ``call_ref`` (WP39) names the physical call (its room) when
        the caller knows it: the driver's SIP-layer outcome and the
        worker's answering-machine verdict for the SAME call share a
        ref, so the pair counts as one attempt (see
        CallLog.count_item_attempts) and the follow-up still fires
        exactly once.
        """
        if outcome not in ITEM_CALL_OUTCOMES:
            raise ValueError(f"unknown call outcome: {outcome!r}")
        extra = {"call_ref": call_ref} if call_ref else {}
        self.log.append(
            "item_call", outcome, f"item call outcome: {outcome}", now,
            item_id=item_id, **extra,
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
        if (spacing := self._spacing_hold(now)) is not None:
            # A follow-up is due, but another attention call just
            # rang: wait out the rest of the minimum gap rather than
            # ring back to back. The follow-up stays scheduled — the
            # hold entry does not close it (see pending_followup).
            deferred = spacing.next_attempt_at or (
                now + self.settings.min_call_gap
            )
            decision = Decision(
                "hold",
                "spacing: follow-up waits out the minimum gap "
                "between attention calls",
                next_attempt_at=deferred,
            )
            self.log.append(
                "followup", "hold", decision.reason, now, item_id=item_id,
                next_attempt_at=deferred.isoformat(),
            )
            return decision
        decision = Decision("place", "follow-up: item still waiting for the owner")
        self.log.append("followup", "place", decision.reason, now, item_id=item_id)
        return decision

    def voicemail_message(self) -> str:
        """The short message the agent leaves when a mailbox answers.

        WP39: the text is FIXED and generic — names only, never any
        task details. A mailbox is not a private channel: anything
        left on it can be heard by whoever has the phone, so the
        message says only that something is waiting and where to
        find it. (Before WP39 the item's summary was read into the
        message; that is exactly what this rule exists to stop.)
        Delivered by the conversation layer on a call whose outcome
        is recorded as ``voicemail``; the call ends right after it.
        """
        s = self.settings
        return (
            f"Hello {s.owner_name}, this is {s.assistant_name} from {s.business_name}. "
            "WorkPal has something for you; please open the app or call back "
            "when you can. I will try you again later if it is still waiting."
        )

    # -- the owner says it is a bad time -------------------------------------

    def record_bad_time(self, now: datetime, *, later: str | None = None) -> Decision:
        """Note it, end quickly, and record the one later time offered."""
        note = "Owner said it was a bad time."
        if later:
            note += f" Call again: {later}."
        self.log.append("call", "bad_time", note, now)
        return Decision("stop", "bad time", note=note)
