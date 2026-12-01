#!/usr/bin/env python3
"""The call brain: a deterministic urgency score for attention (WP39).

Until WP39 the scheduler rang once per waiting Review Queue item —
every item was worth a call, so five waiting items were five calls.
The brain is the layer that decides which items are worth the
owner's phone ringing at all, and it decides in code, not in a
prompt: the same candidate, config and moment always score the same.

The score is 0-100, built from five parts, each capped so no single
signal can carry an item on its own:

* ``deadline`` (0-40) — deadline proximity. An overdue deadline is
  the loudest signal there is: 34 plus one per day overdue, capped
  at 40. Due today 30, within 3 days 22, within 7 days 12, within
  30 days 5. A queue item only earns this part when it carries its
  own due date; a deadline candidate (from the WP38 deadlines
  detail) earns it from its due date directly.
* ``risk`` (0-25) — the action's risk level, the foundation's own
  scale (action_risk): high 25, medium 12, low 4. Deadlines and
  unknown types earn 0: a date is not an outward action.
* ``waiting`` (0-15) — who is waiting. A person the workspace knows
  (its ``people`` records, matched by name or email) earns 15; any
  named person earns 8; nobody identifiable earns 0.
* ``age`` (0-10) — how long the item has been waiting, from its
  ``created_at``: one point per six hours, capped at 10 (60 hours).
  An item nobody can date earns 0 rather than a guess.
* ``rules`` (-10..+10) — the owner's own call rules: an action type
  listed in ``call_rules.urgent_types`` earns +10, one in
  ``call_rules.muted_types`` earns -10.

The total is clamped to 0..100. Two thresholds from the same
``call_rules`` section (voice_config.resolve_call_rules) judge it:
at or above ``batch_threshold`` (default 20) an item joins a
batched call; at or above ``urgent_threshold`` (default 40) it
warrants a call on its own. The planner (scheduler.plan_attention_batch)
owns those decisions and the call log records every score with its
parts, so "why did it call / not call" is always answerable.

The dedup key is part of the score's output: items sharing a key —
the same email thread, or the same action type when no thread is
known — are one call reason, never two (the planner keeps the
highest-scored of a group).

LLM seam (documented, deliberately unused): ``score_candidate``
accepts ``llm_nudge``, a caller-supplied adjustment clamped to
±10 and recorded as its own part when present. No caller passes it
in WP39 — scoring is deterministic code only. A later WP may let a
model propose the nudge; it will still be clamped, logged with the
other parts, and never able to move an item by more than 10.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Iterable, Mapping, Sequence

from .voice_config import CallRules

# Part weights (see the module docstring for the full table).
RISK_POINTS = {"high": 25, "medium": 12, "low": 4}
KNOWN_PERSON_POINTS = 15
NAMED_PERSON_POINTS = 8
AGE_POINT_HOURS = 6
AGE_MAX = 10
URGENT_TYPE_POINTS = 10
MUTED_TYPE_POINTS = -10
LLM_NUDGE_LIMIT = 10


def _deadline_points(days_until: float | None) -> int:
    """The deadline part for a due date's distance, in days.

    Negative is overdue: 34 plus one per day overdue, capped at the
    part's 40 maximum — a deadline a week late is as loud as this
    part gets. None (no date) earns 0.
    """
    if days_until is None:
        return 0
    if days_until < 0:
        return min(40, 34 + int(-days_until))
    if days_until == 0:
        return 30
    if days_until <= 3:
        return 22
    if days_until <= 7:
        return 12
    if days_until <= 30:
        return 5
    return 0


def _parse_datetime(value: Any) -> datetime | None:
    """An ISO timestamp as an aware datetime; None when unusable.

    Naive timestamps are read as UTC (the stores write UTC); a date
    alone is that date's midnight.
    """
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip())
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _age_points(created_at: Any, now: datetime) -> int:
    """One point per six hours waiting, capped; undated items earn 0."""
    created = _parse_datetime(created_at)
    if created is None:
        return 0
    hours = (now - created).total_seconds() / 3600
    if hours <= 0:
        return 0
    return min(AGE_MAX, int(hours // AGE_POINT_HOURS))


def _waiting_points(who: Any, known_people: Sequence[str]) -> int:
    """Who is waiting: a known person 15, any named person 8, else 0."""
    name = str(who or "").strip().lower()
    if not name:
        return 0
    for person in known_people:
        known = str(person or "").strip().lower()
        if known and (known in name or name in known):
            return KNOWN_PERSON_POINTS
    return NAMED_PERSON_POINTS


def known_people_from_config(config: Any) -> list[str]:
    """The workspace's known people, as flat name/email strings.

    Reads the config's ``people`` (or ``contacts``) section when it
    exists — a list of names, emails, or mappings with name/email
    fields. Anything else, including a workspace that keeps no such
    records, is an empty list: the waiting part then only ever
    awards the named-person points, never a guess at importance.
    """
    if not isinstance(config, Mapping):
        return []
    raw = config.get("people")
    if raw is None:
        raw = config.get("contacts")
    people: list[str] = []
    if isinstance(raw, Mapping):
        raw = list(raw.values())
    if isinstance(raw, (list, tuple)):
        for entry in raw:
            if isinstance(entry, str) and entry.strip():
                people.append(entry.strip())
            elif isinstance(entry, Mapping):
                for key in ("name", "email", "address"):
                    value = entry.get(key)
                    if isinstance(value, str) and value.strip():
                        people.append(value.strip())
    return people


@dataclass(frozen=True)
class ScoredCandidate:
    """One candidate item with its urgency score and its parts."""

    item_id: str
    kind: str  # "queue" | "deadline"
    summary: str
    action_type: str
    score: int
    parts: dict[str, int]
    dedup_key: str
    created_at: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "item_id": self.item_id,
            "kind": self.kind,
            "summary": self.summary,
            "action_type": self.action_type,
            "score": self.score,
            "parts": dict(self.parts),
            "dedup_key": self.dedup_key,
            "created_at": self.created_at,
        }


def _dedup_key(candidate: Mapping[str, Any], item_id: str, kind: str) -> str:
    """One call reason per email thread, action type, or deadline.

    A thread id wins when the candidate carries one; a deadline is
    its own reason; a queue item with neither falls back to its
    action type, and to its own id when even that is unknown (a
    bare test item then dedups against nothing but itself).
    """
    thread = str(candidate.get("thread_key") or candidate.get("thread_id") or "")
    if thread:
        return f"thread:{thread}"
    if kind == "deadline":
        return f"deadline:{candidate.get('name') or item_id}"
    action_type = str(candidate.get("type") or candidate.get("action_type") or "")
    if action_type:
        return f"type:{action_type}"
    return f"item:{item_id}"


def score_candidate(
    candidate: Mapping[str, Any],
    *,
    now: datetime,
    rules: CallRules,
    known_people: Sequence[str] = (),
    llm_nudge: int = 0,
) -> ScoredCandidate:
    """Score one candidate. Pure: same inputs, same score, always.

    ``candidate`` is a plain mapping: ``id``, ``kind`` ("queue" or
    "deadline"), ``summary``, ``type`` (the action type), ``risk``
    (high/medium/low), ``created_at``, ``who`` (who is waiting),
    ``due_date`` or ``days_until`` (deadline proximity), and
    optionally ``thread_key``. Missing fields earn 0 for their part,
    never a guess. ``llm_nudge`` is the documented seam (see the
    module docstring): clamped to ±10, recorded as a part, and
    passed by no caller in WP39.
    """
    kind = str(candidate.get("kind") or "queue")
    item_id = str(candidate.get("id") or candidate.get("item_id") or "")
    action_type = str(candidate.get("type") or candidate.get("action_type") or "")

    days_until: float | None = None
    raw_days = candidate.get("days_until")
    if isinstance(raw_days, (int, float)) and not isinstance(raw_days, bool):
        days_until = float(raw_days)
    else:
        due = _parse_datetime(candidate.get("due_date"))
        if due is not None:
            days_until = (due.date() - now.date()).days

    parts: dict[str, int] = {
        "deadline": _deadline_points(days_until),
        "risk": RISK_POINTS.get(str(candidate.get("risk") or "").strip().lower(), 0),
        "waiting": _waiting_points(candidate.get("who"), known_people),
        "age": _age_points(candidate.get("created_at"), now),
        "rules": (
            URGENT_TYPE_POINTS
            if action_type and action_type in rules.urgent_types
            else MUTED_TYPE_POINTS
            if action_type and action_type in rules.muted_types
            else 0
        ),
    }
    if llm_nudge:
        parts["llm_nudge"] = max(-LLM_NUDGE_LIMIT, min(LLM_NUDGE_LIMIT, int(llm_nudge)))
    total = max(0, min(100, sum(parts.values())))
    return ScoredCandidate(
        item_id=item_id,
        kind=kind,
        summary=str(candidate.get("summary") or ""),
        action_type=action_type,
        score=total,
        parts=parts,
        dedup_key=_dedup_key(candidate, item_id, kind),
        created_at=str(candidate.get("created_at") or ""),
    )


def score_candidates(
    candidates: Iterable[Mapping[str, Any]],
    *,
    now: datetime,
    rules: CallRules,
    known_people: Sequence[str] = (),
) -> list[ScoredCandidate]:
    """Score a batch of candidates, in input order."""
    return [
        score_candidate(c, now=now, rules=rules, known_people=known_people)
        for c in candidates
    ]
