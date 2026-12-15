#!/usr/bin/env python3
"""The scheduler driver: the planner decides, this module dials (WP21).

scheduler.py's OutboundPlanner has always returned decisions — place,
hold, stop — and never dialled; dial.py's trigger was a person at a
shell. This driver is the missing consumer: on a tick it asks the
planner what is due, turns each "place" into one call through
livekit_worker's async dial path, and records the outcome back through
the planner, so retries, follow-ups, caps and the call log stay the
planner's business, exactly as WP20 designed them.

What a tick covers, in order:

* The morning brief. Whether an attempt is due is derived from the
  call log and the owner's settings each tick (first attempt at the
  set time; retries at the planner's 10/30-minute delays, read back
  from the last recorded outcome), so a driver restart picks the day
  up where the log says it stands. The planner still makes the call:
  plan_morning_call may hold (quiet hours), and a hold ends the
  morning for today.
* Due follow-ups (WP20). Item ids come from the call log; an item is
  dialled only when its scheduled follow-up time has arrived, and the
  item's Review Queue state is re-read at that moment
  (``bridge.action_state(item_id) == "requested"``) and handed to
  plan_followup — an item the owner handled in the app is cancelled
  there and never rings.
* First calls about waiting Review Queue items. Each pending item
  with no call activity today is offered to plan_item_call once;
  holds are remembered in memory so a held item is not re-planned
  every tick (a restart may re-plan once, which costs one log line).
* Urgent calls are event-driven, not tick-driven: :meth:`request_urgent`
  is the entry point a trigger calls. It asks the planner and dials
  immediately on a "place"; the outcome is written to the call log
  under the same kind the planner counts.

Outcomes at this layer are the SIP layer's truth: the dial path waits
until the callee answers, so a dial that returns means the call was
answered and one that raises means it was not. A raise is also
written to the log as a ``driver`` / ``dial_failed`` entry with the
error, alongside the planner outcome it produced — a broken trunk
reads as "no answer" to the retry rules (their caps bound the cost)
but is never hidden. A call refused before dialling (nothing rang:
WP82b-3) is a ``driver`` / ``dial_refused`` entry instead, written once a
day per call kind. The ``voicemail`` outcome stays where WP20 put
it: recorded by the conversation layer, which owns the "connected
but nobody spoke" signal; the driver cannot see it and does not
fake it.

Safety, in the order it is checked:

* The driver dials only when outbound is provisioned
  (voice_config.resolve_outbound_config) and an owner phone is set.
  Otherwise every tick is a quiet no-op: no planner calls, no log
  entries, no error loop. Unprovisioned is a normal state (inbound-
  only deployments), not a failure.
* The driver never overrides a hold. Quiet hours, the per-item cap
  and the daily attention limit are the planner's; a hold places
  nothing, full stop.
* Nothing here can take down a live call. The run loop catches every
  tick error, logs it, and continues; the worker starts the driver on
  its own thread with its own event loop, and a failure to start is
  logged while the worker carries on inbound-only.

WP23 makes the driver plural: with a business registry configured
(business_registry.py), build_drivers_from_registry builds one driver
per business — that business's planner, call log (inside its own
workspace), owner phone and caller ID — and start_drivers_in_background
runs them side by side. Single-business mode is unchanged: the
environment's one owner phone, the environment's caller ID.

WP27 makes the planner's call rules the business's own settings:
each driver's CallSettings takes its morning time, quiet hours,
urgent limit and follow-up gap and cap from
voice_config.resolve_call_rules — in single-business mode from the
workspace company.yaml's ``call_rules`` section (with
``delivery.briefing_time`` as the morning time's fallback), in
registry mode from the optional call-rule fields on the business's
registry record. No configuration anywhere means the defaults, which
are the owner's Nov 29, 2026 design, exactly as the constants behaved
before WP27.

WP31 closes the loop the app's Settings opened: those writes land in
the same company.yaml (through the workspace API), and the
single-business driver now re-resolves its rules from the bridge
config on every tick — a settings change the owner makes in the app
is the rule the next planning cycle uses, with no worker restart.
Registry-mode drivers keep their build-time rules: their records
live in the registry, not in a workspace this driver can re-read.

WP39 replaces the per-item first calls with the call brain: waiting
items are scored (call_brain.py) and offered to the planner's
plan_attention_batch, which assembles ONE call for everything worth
ringing about — the top items in detail, the rest as a count — and
logs a decision for every item it judged. The batch's items ride in
the dispatch metadata (kind + item ids), so the worker that answers
knows exactly which items the call covers; that is also how a
voicemail verdict the worker records (amd.py) finds its items. The
driver also becomes the daily loop's urgent road: the single-
business driver registers itself as the process's urgent target,
and the loop's urgent step fires scored items into request_urgent
through a thread-safe hop onto this driver's own event loop.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Awaitable, Callable, Mapping

# scheduler.py imports the foundation's cron_store; make that importable
# the same way foundation_bridge does, so this module stands alone.
_SCRIPTS = Path(__file__).resolve().parent.parents[1] / "shared" / "scripts"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from .business_registry import OutboundRefused
from .call_brain import known_people_from_config, score_candidates
from .scheduler import (
    MAX_ATTEMPTS,
    RETRY_DELAYS,
    BatchDecision,
    CallLog,
    CallSettings,
    Decision,
    OutboundPlanner,
    in_quiet_hours,
    next_outside_quiet_hours,
)
from .voice_config import (
    CallRules,
    OutboundConfig,
    resolve_assistant_name,
    resolve_call_rules,
    resolve_driver_settings,
    resolve_outbound_config,
    resolve_workspace_dir,
)

logger = logging.getLogger("mwp_voice.scheduler_driver")

# WP82c-4b: the number WorkPal calls owners from when a business's own
# number can't dial out (a pool number: LiveKit numbers are inbound
# only). A Telnyx number of its own, never the pilot's business line:
# an owner who calls it back hears the calling-line message, not
# another business's assistant.
CALLING_LINE_ENV = "MWP_CALLING_LINE_NUMBER"
# How often the worker looks for businesses added since it started.
RESCAN_SECONDS = 300.0
_WARNED_SAME_LINE = False


def _digits(number: str | None) -> str:
    # The last ten digits: US numbers in any written form compare equal.
    # Two non-US numbers sharing their last ten digits would too; the
    # pool and the calling line are US-only (LiveKit numbers are).
    return "".join(ch for ch in str(number or "") if ch.isdigit())[-10:]


def calling_line_number(env: Mapping[str, str] | None = None) -> str:
    """The calling line, or "" when unset or set to the pilot's own
    outbound number (MWP_CALLER_ID), which would send owners' callbacks
    to the pilot's business."""
    env = os.environ if env is None else env
    line = str(env.get(CALLING_LINE_ENV, "") or "").strip()
    if not line:
        return ""
    pilot = str(env.get("MWP_CALLER_ID", "") or "").strip()
    if pilot and _digits(pilot) == _digits(line):
        global _WARNED_SAME_LINE
        if not _WARNED_SAME_LINE:
            _WARNED_SAME_LINE = True
            logger.warning("%s is the same as MWP_CALLER_ID (the pilot's line); "
                           "ignoring it", CALLING_LINE_ENV)
        return ""
    return line


def is_served_business(record: Any, env: Mapping[str, str] | None = None) -> bool:
    """This deployment's own business (the pilot), the one record allowed
    to call from the trunk's number (MWP_CALLER_ID). Matched on the
    workspace dir first, then MWP_PILOT_BUSINESS_ID, as call_env_for
    does. With neither set, every record is the served one, as before
    WP82c-4b, but only on a one-business deployment: with multi-business
    or the pool on, no record is (fail closed), so a new signup never
    calls from the pilot's line because of a missing variable."""
    env = os.environ if env is None else env
    own_dir = str(env.get("MWP_WORKSPACE_DIR", "") or "").strip()
    served = str(env.get("MWP_PILOT_BUSINESS_ID", "") or "").strip()
    root = str(getattr(record, "workspace_root", "") or "").strip()
    if own_dir and root:
        try:
            if Path(root).resolve() == Path(own_dir).resolve():
                return True
        except OSError:
            pass
    if served:
        return str(getattr(record, "business_id", "") or "") == served
    if own_dir:
        return False
    from .business_services import flag_on

    return not (flag_on(env) or str(env.get("MWP_NUMBER_POOL", "") or "").strip())


def outbound_caller_id(record: Any, env: Mapping[str, str] | None = None, *,
                       pool_status: str | None = None) -> tuple[str | None, str]:
    """The from-number for a business's calls to its owner (WP82c-4b).

    Returns (caller_id, why):
    - "own": the business's own number, which can dial out;
    - "trunk" (caller_id None): the trunk's number, MWP_CALLER_ID, only
      for this deployment's own business (the pilot);
    - "calling_line": MWP_CALLING_LINE_NUMBER, for a business whose
      number is a pool number (LiveKit numbers can't dial out; Telnyx
      doesn't own them), whose pool can't be read, or that has no
      number yet or any more;
    - "skip": one of those with no calling line set. Never the pool
      number and never the pilot's line for another business, so an
      owner's callback can't reach someone else's assistant.
    """
    # WP82c-8: the owner's own number, verified by this worker and checked
    # at Telnyx within 36 hours, comes first. Never for the pilot, which
    # keeps the trunk's number.
    if not is_served_business(record, env):
        from .own_caller_id import verified_own_number

        own = verified_own_number(record, env)
        if own:
            return own, "verified_own"
    explicit = str(getattr(record, "caller_id", "") or "").strip()
    number = str(getattr(record, "number", "") or "").strip()
    # The caller ID on record wins (an operator may set a dial-out number by
    # hand), unless it is itself a pool number: confirm() writes the pool
    # number into caller_id too.
    first = explicit or number
    if first:
        from .number_pool import pool_number_status

        status = pool_status or pool_number_status(first, env)
        if status == "not_pool":
            return first, "own"
        why = "pool unreadable" if status == "unknown" else "pool number"
    elif is_served_business(record, env):
        return None, "trunk"
    else:
        why = "no number"
    line = calling_line_number(env)
    if line:
        return line, "calling_line"
    logger.warning("business %s can't be called: %s and %s is not set",
                   getattr(record, "business_id", ""), why, CALLING_LINE_ENV)
    return None, "skip"

# The dial seam: an async callable that rings one number and returns
# when the callee answers (or raises when they do not). Tests inject a
# fake; production uses livekit_worker's place_outbound_call_async.
DialCallable = Callable[..., Awaitable[dict[str, str]]]


class SchedulerDriver:
    """Consumes OutboundPlanner decisions and dials the "place" ones."""

    def __init__(
        self,
        planner: OutboundPlanner,
        *,
        owner_phone: str,
        bridge: Any = None,
        item_pending_fn: Callable[[str], bool | None] | None = None,
        dial: DialCallable | None = None,
        outbound_config: OutboundConfig | None = None,
        tick_seconds: float = 60.0,
        caller_id: str | None = None,
        business_id: str | None = None,
        rules_refresher: Callable[[], CallRules] | None = None,
        brain_rules: Callable[[], CallRules] | None = None,
    ) -> None:
        self.planner = planner
        self.owner_phone = owner_phone
        self.bridge = bridge
        self.tick_seconds = tick_seconds
        # WP31: where the workspace-mode driver re-reads its call
        # rules each tick, so a settings write (the app's, through
        # the workspace API) applies to the next planning cycle
        # without a restart. None keeps the build-time rules for the
        # driver's whole life (registry mode, and every driver built
        # before WP31).
        self._rules_refresher = rules_refresher
        # WP39: where the call brain's rules come from each planning
        # cycle — the same source as the planner's rules when the
        # builder wires one (the workspace refresher, or a registry
        # record's rules). Without one, the brain reads the
        # thresholds off the planner's settings and no type lists.
        self._brain_rules = brain_rules
        # The driver's own event loop, captured by run() so other
        # threads (the daily loop's urgent step) can hand urgent
        # triggers to request_urgent safely.
        self._loop: asyncio.AbstractEventLoop | None = None
        # WP82c-4c: set from any thread to stop this driver. Checked before
        # every dial and between the steps of a tick, so a stopped driver
        # never rings again, not even later in the same tick.
        self.stopped = threading.Event()
        # WP23: in registry mode a driver serves ONE business, and its
        # calls present that business's own number as caller ID and
        # carry its business id in the dispatch metadata, so the worker
        # that answers the call opens the same business's workspace.
        # Both stay None in single-business mode, where the dial is
        # invoked exactly as WP21 invoked it.
        self.caller_id = caller_id
        self.business_id = business_id
        self._item_pending_fn = item_pending_fn
        self._outbound_config = (
            resolve_outbound_config() if outbound_config is None else outbound_config
        )
        self._dial = dial
        # Items whose last plan was a hold, and when they may be
        # re-planned. In memory on purpose: the planner's log stays the
        # record of decisions, this only stops the driver re-asking
        # (and re-logging the same hold) on every tick.
        self._held_until: dict[str, datetime] = {}
        # WP39: the last batch plan's fingerprint (item:score:key per
        # scored item). An unchanged queue is not re-planned until
        # its hold expires — the planner logs per item, and the same
        # no-call decisions must not repeat every tick.
        self._last_batch_fingerprint: str | None = None

    # -- seams -------------------------------------------------------------

    @property
    def settings(self) -> CallSettings:
        return self.planner.settings

    def _now(self) -> datetime:
        return datetime.now(self.settings.tz)

    def _provisioned(self) -> bool:
        return self._outbound_config.provisioned

    def _active(self) -> bool:
        """Dialling is possible at all: provisioned, with a number to ring."""
        return self._provisioned() and bool(self.owner_phone)

    async def _dial_number(
        self, reason: str, *, metadata: Mapping[str, str] | None = None
    ) -> dict[str, str]:
        if self._dial is not None:
            if self.caller_id or self.business_id:
                # Registry mode (WP23): a custom dial used here must
                # accept the business's caller ID and id alongside the
                # destination, the way place_outbound_call_async does.
                return await self._dial(
                    self.owner_phone,
                    reason=reason,
                    caller_id=self.caller_id,
                    business_id=self.business_id,
                )
            return await self._dial(self.owner_phone, reason=reason)
        # Lazy import: livekit_worker imports this module from main(),
        # and this module must stay importable without livekit present.
        from .livekit_worker import place_outbound_call_async

        return await place_outbound_call_async(
            self.owner_phone,
            reason=reason,
            config=self._outbound_config,
            caller_id=self.caller_id,
            business_id=self.business_id,
            metadata=dict(metadata) if metadata else None,
        )

    def _item_pending(self, item_id: str) -> bool | None:
        """The item's queue state, read now; None when it cannot be read.

        WP20's contract: a follow-up is planned only against a fresh
        read. With no bridge and no reader there is no fresh read, so
        the answer is None and the driver leaves the item alone.
        """
        if self._item_pending_fn is not None:
            return self._item_pending_fn(item_id)
        if self.bridge is None:
            return None
        return self.bridge.action_state(item_id) == "requested"

    # -- dialling one decision ----------------------------------------------

    async def _place(
        self,
        now: datetime,
        *,
        kind: str,
        reason: str,
        item_id: str | None = None,
        metadata: Mapping[str, str] | None = None,
    ) -> dict[str, str] | None:
        """Dial once. The dial result on answer; None when not answered.

        A dial that raises is both: recorded here as a ``dial_failed``
        log entry with the error, and reported as not answered so the
        planner's retry and follow-up rules apply to it. The result
        carries the call's room, which callers pass back to the
        planner as the outcomes' ``call_ref`` (WP39) — the worker's
        answering-machine verdict for the same room then counts as
        the same attempt, not a second one.
        """
        if self.stopped.is_set():
            raise DriverStopped()
        try:
            return await self._dial_number(reason, metadata=metadata)
        except OutboundRefused as exc:
            # WP82b-3: refused before dialling (nothing rang). A setup
            # problem, not a failed dial: logged once a day per call kind,
            # never once per window. The planner's own attempt limits still
            # apply, as for any unanswered call.
            already = any(
                e.get("kind") == "driver" and e.get("action") == "dial_refused"
                and e.get("call_kind") == kind
                and str(e.get("ts", "")).startswith(now.date().isoformat())
                for e in self.planner.log.entries()
            )
            if not already:
                self.planner.log.append(
                    "driver", "dial_refused", f"{kind} call refused before dialling: {exc}",
                    now, call_kind=kind, **({"item_id": item_id} if item_id else {}),
                )
                logger.warning("scheduler driver: %s call refused before dialling: %s", kind, exc)
            return None
        except Exception as exc:  # a failed dial must never crash the tick
            extra = {"item_id": item_id} if item_id else {}
            self.planner.log.append(
                "driver", "dial_failed", f"{kind} call failed to dial: {exc}", now, **extra
            )
            logger.warning("scheduler driver: %s call to the owner failed to dial: %s", kind, exc)
            return None

    # -- the morning brief ----------------------------------------------------

    def _morning_due_attempt(self, now: datetime) -> int | None:
        """The morning attempt number due now, derived from the call log.

        Answered today, a hold today, the final attempt already made,
        or a plan already logged for the next attempt (a tick that
        died mid-call) all mean: not due. A restart therefore resumes
        the day from the log instead of ringing twice.
        """
        settings = self.settings
        local = now.astimezone(settings.tz)
        entries = [
            e
            for e in self.planner.log.entries()
            if e.get("kind") == "morning_brief"
            and str(e.get("ts", "")).startswith(local.date().isoformat())
        ]
        outcomes = [
            (i, e) for i, e in enumerate(entries) if e.get("action") in ("answered", "no_answer")
        ]
        # The LAST outcome is the truth (WP39): a call the driver
        # recorded "answered" at the SIP layer can be superseded by
        # the worker's voicemail verdict for the same call (recorded
        # as a no-answer outcome by the planner), and then the retry
        # rule derives from that, not from the earlier entry.
        if outcomes and outcomes[-1][1].get("action") == "answered":
            return None
        if outcomes:
            last_index, last = outcomes[-1]
            attempt_done = int(last.get("attempt", 0))
            if attempt_done >= MAX_ATTEMPTS - 1:
                return None
            next_attempt = attempt_done + 1
            last_at = datetime.fromisoformat(str(last["ts"]))
            if now < last_at + RETRY_DELAYS[attempt_done]:
                return None
            # A plan (or hold) already logged for this attempt means a
            # previous tick started it; do not ring a second time.
            if any(
                int(e.get("attempt", -1)) == next_attempt
                for e in entries[last_index + 1 :]
            ):
                return None
            return next_attempt
        if any(e.get("action") == "hold" for e in entries):
            return None  # held and logged by the planner: done for today
        if entries:
            return None  # a plan was logged but no outcome: mid-call crash guard
        morning_at = datetime.combine(
            local.date(), settings.morning_call_time, tzinfo=settings.tz
        )
        return 0 if local >= morning_at else None

    async def _tick_morning(self, now: datetime, summary: dict[str, Any]) -> None:
        attempt = self._morning_due_attempt(now)
        if attempt is None:
            return
        decision = self.planner.plan_morning_call(now, attempt=attempt)
        if decision.action != "place":
            summary["morning"] = decision.action
            return
        result = await self._place(
            now,
            kind="morning_brief",
            reason=decision.reason,
            metadata={"call_kind": "morning_brief", "attempt": str(attempt)},
        )
        answered = result is not None
        self.planner.record_morning_outcome(now, answered=answered, attempt=attempt)
        summary["morning"] = "answered" if answered else "no_answer"
        summary["placed"] += 1

    # -- per-item calls and follow-ups -----------------------------------------

    def _known_item_ids(self) -> list[str]:
        ids = {
            str(e["item_id"])
            for e in self.planner.log.entries()
            if e.get("item_id")
        }
        return sorted(ids)

    async def _tick_followups(self, now: datetime, summary: dict[str, Any]) -> None:
        for item_id in self._known_item_ids():
            due = self.planner.pending_followup(item_id)
            if due is None or now < due:
                continue
            held_until = self._held_until.get(f"followup:{item_id}")
            if held_until is not None and now < held_until:
                continue
            try:
                pending = self._item_pending(item_id)
            except Exception:
                logger.exception("scheduler driver: queue read failed for %s", item_id)
                continue
            if pending is None:
                continue  # no fresh read available: WP20 says do not call
            decision = self.planner.plan_followup(now, item_id, item_pending=pending)
            if decision.action == "hold" and decision.next_attempt_at is not None:
                self._held_until[f"followup:{item_id}"] = decision.next_attempt_at
                continue
            if decision.action != "place":
                summary["followups_cancelled_or_stopped"] += 1
                continue
            result = await self._place(
                now,
                kind="followup",
                reason=decision.reason,
                item_id=item_id,
                metadata={"call_kind": "item_call", "item_id": item_id},
            )
            self.planner.record_item_call_outcome(
                now,
                item_id,
                outcome="answered" if result is not None else "no_answer",
                call_ref=(result or {}).get("room"),
            )
            summary["followups"] += 1
            summary["placed"] += 1

    # -- the call brain: batched attention calls (WP39) -------------------------

    def _current_brain_rules(self) -> CallRules:
        """The brain's rules for this cycle (see __init__'s note)."""
        if self._brain_rules is not None:
            try:
                return self._brain_rules()
            except Exception:
                logger.exception(
                    "scheduler driver: brain rules failed to resolve; "
                    "using the planner's thresholds"
                )
        settings = self.planner.settings
        return CallRules(
            morning_call_time=settings.morning_call_time,
            quiet_start=settings.quiet_start,
            quiet_end=settings.quiet_end,
            urgent_daily_limit=settings.urgent_daily_limit,
            followup_gap=settings.followup_gap,
            followup_daily_cap=settings.followup_daily_cap,
            min_call_gap=settings.min_call_gap,
            batch_threshold=settings.batch_threshold,
            urgent_threshold=settings.urgent_threshold,
        )

    def _queue_candidates(self, items: list[Any]) -> list[dict[str, Any]]:
        """Score-ready candidate dicts for the bridge's queue items.

        The item itself carries the summary, the risk level and the
        recipient (who is waiting). Type and creation time — which
        drive the dedup key and the age part — are enriched from the
        WP38 queue candidates over the bridge's config when the
        bridge has one; without them the score simply earns 0 for
        those parts, never a guess.
        """
        enrich: dict[str, Mapping[str, Any]] = {}
        config = getattr(self.bridge, "config", None)
        if config is not None:
            try:
                from . import core_five

                for row in core_five.collect_queue_candidates(config):
                    enrich[str(row.get("id") or "")] = row
            except Exception:
                logger.exception(
                    "scheduler driver: queue enrichment failed; "
                    "scoring the bare items"
                )
        candidates: list[dict[str, Any]] = []
        for item in items:
            item_id = str(item.action_id)
            extra = enrich.get(item_id, {})
            risk = getattr(item, "risk_level", None) or extra.get("risk")
            if not risk and self.bridge is not None:
                try:
                    risk = self.bridge.risk_level(item_id)
                except Exception:
                    risk = None
            candidates.append(
                {
                    "id": item_id,
                    "kind": "queue",
                    "summary": str(getattr(item, "summary", "") or ""),
                    "type": str(extra.get("type") or ""),
                    "risk": risk,
                    "created_at": str(
                        getattr(item, "created_at", None)
                        or extra.get("created_at")
                        or ""
                    ),
                    "who": getattr(item, "to", None) or "",
                }
            )
        return candidates

    def _known_people(self) -> list[str]:
        config = getattr(self.bridge, "config", None)
        if config is None:
            return []
        try:
            return known_people_from_config(config)
        except Exception:
            return []

    @staticmethod
    def _batch_reason(decision: BatchDecision) -> str:
        """The dial reason for a batch: the top items, then the count."""
        tops = "; ".join(
            str(i.get("summary") or i.get("item_id") or "")
            for i in decision.detail_items
        )
        reason = f"{len(decision.items)} item(s) waiting for the owner: {tops}"
        if decision.more_count:
            reason += f"; and {decision.more_count} more in the app"
        return reason

    async def _tick_attention(self, now: datetime, summary: dict[str, Any]) -> None:
        """Score the waiting queue and place at most one batched call.

        Planning is throttled by a fingerprint of the scored queue:
        the planner logs a decision per item, so re-planning an
        unchanged queue every tick would flood the call log with the
        same no-call entries. An unchanged fingerprint waits out the
        hold the last plan set (a stop re-checks in 15 minutes; a
        place waits out the minimum gap); any change — a new item,
        a handled item, a moved score — plans again at once.
        """
        if self.bridge is None:
            return
        try:
            items = self.bridge.queue_items()
        except Exception:
            logger.exception("scheduler driver: queue read failed")
            return
        if not items:
            return
        scored = score_candidates(
            self._queue_candidates(items),
            now=now,
            rules=self._current_brain_rules(),
            known_people=self._known_people(),
        )
        fingerprint = "|".join(
            f"{s.item_id}:{s.score}:{s.dedup_key}" for s in scored
        )
        held_until = self._held_until.get("batch")
        if (
            fingerprint == self._last_batch_fingerprint
            and held_until is not None
            and now < held_until
        ):
            return
        decision = self.planner.plan_attention_batch(
            now, [s.as_dict() for s in scored]
        )
        self._last_batch_fingerprint = fingerprint
        if decision.action == "hold":
            if decision.next_attempt_at is not None:
                self._held_until["batch"] = decision.next_attempt_at
            elif in_quiet_hours(now, self.settings):
                self._held_until["batch"] = next_outside_quiet_hours(
                    now, self.settings
                )
            else:
                self._held_until["batch"] = now + timedelta(hours=1)
            return
        if decision.action != "place":
            self._held_until["batch"] = now + timedelta(minutes=15)
            return
        item_ids = [str(i.get("item_id") or "") for i in decision.items]
        result = await self._place(
            now,
            kind="attention_batch",
            reason=self._batch_reason(decision),
            metadata={
                "call_kind": "attention_batch",
                "item_ids": ",".join(item_ids),
            },
        )
        answered = result is not None
        call_ref = (result or {}).get("room")
        for item_id in item_ids:
            self.planner.record_item_call_outcome(
                now,
                item_id,
                outcome="answered" if answered else "no_answer",
                call_ref=call_ref,
            )
        self._held_until["batch"] = now + self.settings.min_call_gap
        summary["first_calls"] += 1
        summary["batch_items"] = len(item_ids)
        summary["placed"] += 1

    # -- urgent calls (event-driven) --------------------------------------------

    async def request_urgent(
        self,
        reason: str,
        *,
        now: datetime | None = None,
        item_id: str | None = None,
        score: int | None = None,
        parts: dict[str, int] | None = None,
    ) -> Decision:
        """An urgent-attention trigger: ask the planner, dial on "place".

        The planner's decision is consumed only when dialling is
        possible; an unprovisioned driver holds without asking, so the
        log never records a "place" that did not ring (the daily limit
        counts those). WP39: a trigger that carries a brain score (the
        daily loop's urgent step) hands it to the planner, which logs
        the decision with the score and its parts.
        """
        now = self._now() if now is None else now
        if not self._active():
            return Decision("hold", "outbound not provisioned; urgent call not placed")
        decision = self.planner.request_urgent_call(
            now, reason, item_id=item_id, score=score, parts=parts
        )
        if decision.action == "place":
            metadata = {"call_kind": "urgent"}
            if item_id:
                metadata["item_id"] = item_id
            result = await self._place(
                now, kind="urgent", reason=reason, metadata=metadata
            )
            self.planner.log.append(
                "urgent",
                "answered" if result is not None else "no_answer",
                reason,
                now,
            )
        return decision

    def request_urgent_threadsafe(
        self,
        reason: str,
        *,
        item_id: str | None = None,
        score: int | None = None,
        parts: dict[str, int] | None = None,
    ) -> bool:
        """Hand an urgent trigger to this driver from another thread.

        The daily loop runs on its own thread; the driver owns an
        event loop (captured by run()). Returns True when the trigger
        was submitted to that loop — the planner's decision then
        happens there, in the driver's own context — and False when
        the driver is not running, so the caller (the loop's urgent
        step) can count honestly what it actually passed on.
        """
        loop = self._loop
        if loop is None or loop.is_closed() or not loop.is_running():
            return False
        try:
            asyncio.run_coroutine_threadsafe(
                self.request_urgent(
                    reason, item_id=item_id, score=score, parts=parts
                ),
                loop,
            )
        except RuntimeError:
            return False
        return True

    # -- the tick and the loop ----------------------------------------------------

    def _refresh_rules(self) -> None:
        """Re-resolve the call rules for this planning cycle (WP31).

        The refresher re-reads the workspace config the bridge holds
        (the workspace API keeps that config current when a settings
        write lands), and any rule that changed is applied to the
        planner's settings in place — identity fields (owner, business,
        assistant, timezone) are the driver's own and never move here.
        A refresher failure keeps the current rules and is logged: a
        config hiccup must never stop the tick or change when a phone
        rings on its own.
        """
        if self._rules_refresher is None:
            return
        try:
            kwargs = self._rules_refresher().settings_kwargs()
        except Exception:
            logger.exception(
                "scheduler driver: call-rules refresh failed; keeping the "
                "current rules"
            )
            return
        changed = [
            name
            for name, value in kwargs.items()
            if getattr(self.planner.settings, name) != value
        ]
        if not changed:
            return
        for name in changed:
            setattr(self.planner.settings, name, kwargs[name])
        logger.info(
            "scheduler driver: call rules updated from the workspace "
            "config (%s)",
            ", ".join(sorted(changed)),
        )

    async def tick(self, now: datetime | None = None) -> dict[str, Any]:
        """One pass over everything due. Never raises for a dial failure."""
        now = self._now() if now is None else now
        summary: dict[str, Any] = {
            "status": "idle",
            "placed": 0,
            "first_calls": 0,
            "batch_items": 0,
            "followups": 0,
            "followups_cancelled_or_stopped": 0,
        }
        if not self._provisioned():
            summary["reason"] = "outbound not provisioned"
            return summary
        if not self.owner_phone:
            summary["reason"] = "no owner phone configured (MWP_OWNER_PHONE)"
            return summary
        summary["status"] = "ran"
        self._refresh_rules()
        try:
            for step in (self._tick_morning, self._tick_followups, self._tick_attention):
                if self.stopped.is_set():
                    raise DriverStopped()
                await step(now, summary)
        except DriverStopped:
            summary["status"] = "stopped"
        return summary

    async def run(self, stop: asyncio.Event | None = None) -> None:
        """Tick on the interval until stopped. A failed tick never ends it."""
        self._loop = asyncio.get_running_loop()
        while (stop is None or not stop.is_set()) and not self.stopped.is_set():
            try:
                await self.tick()
            except Exception:
                logger.exception("scheduler driver: tick failed; continuing")
            # Wait in short steps so a stop lands within a second.
            waited = 0.0
            while waited < self.tick_seconds and not self.stopped.is_set():
                if stop is not None and stop.is_set():
                    break
                step = min(1.0, self.tick_seconds - waited)
                await asyncio.sleep(step)
                waited += step


class DriverStopped(Exception):
    """A stopped driver reached a dial or a tick step: nothing more runs."""


# -- worker glue -----------------------------------------------------------------


def _workspace_config(
    bridge: Any = None, env: Mapping[str, str] | None = None
) -> Mapping[str, Any] | None:
    """The workspace's company config, from the bridge or from disk.

    The bridge the worker already opened over the workspace is the
    first source (its loaded company config — the same mapping the
    workspace API keeps current when a WP31 settings write lands);
    with no bridge, the workspace named by ``MWP_WORKSPACE_DIR`` is
    loaded directly with the foundation's own loader. Anything
    unusable — no bridge, no workspace, an unreadable config — is
    None: a broken config must never stop the driver, only ever leave
    it behaving exactly as it did before the config existed.
    """
    env = os.environ if env is None else env
    config: Any = getattr(bridge, "config", None) if bridge is not None else None
    if config is None:
        workspace = resolve_workspace_dir(env)
        if workspace:
            try:
                import config_loader

                config = config_loader.load_config(
                    Path(workspace) / "company.yaml", quiet=True
                )
            except Exception:
                logger.exception(
                    "workspace config at %s could not be loaded; "
                    "using the defaults",
                    workspace,
                )
                config = None
    return config if isinstance(config, Mapping) else None


def _workspace_call_rules(
    bridge: Any = None, env: Mapping[str, str] | None = None
) -> CallRules:
    """The workspace's call rules (WP27), from its company.yaml."""
    config = _workspace_config(bridge, env)
    if config is None:
        return resolve_call_rules(None)
    section = config.get("call_rules")
    delivery = config.get("delivery")
    briefing = (
        delivery.get("briefing_time") if isinstance(delivery, Mapping) else None
    )
    return resolve_call_rules(
        section if isinstance(section, Mapping) else None, briefing_time=briefing
    )


def build_driver_from_env(
    *, bridge: Any = None, env: Mapping[str, str] | None = None
) -> SchedulerDriver | None:
    """Build the driver from the environment, or None when it should not run.

    None is the quiet answer for a disabled driver, an unprovisioned
    outbound configuration, or no owner phone — all normal states in
    which the worker simply has no scheduler to run.
    """
    env = os.environ if env is None else env
    driver_settings = resolve_driver_settings(env)
    if not driver_settings.enabled or not driver_settings.owner_phone:
        return None
    outbound = resolve_outbound_config(env)
    if not outbound.provisioned:
        return None
    config = _workspace_config(bridge, env)
    settings = CallSettings(
        owner_name=(env.get("MWP_OWNER_NAME") or "").strip() or "the owner",
        business_name=(env.get("MWP_BUSINESS_NAME") or "").strip() or "Sample Co",
        assistant_name=resolve_assistant_name(env, config),
        timezone=(env.get("MWP_TIMEZONE") or "").strip() or "America/New_York",
        **_workspace_call_rules(bridge, env).settings_kwargs(),
    )
    log_path = (env.get("MWP_CALL_LOG_PATH") or "").strip()
    call_log = CallLog(
        Path(log_path) if log_path else Path.home() / ".myworkpal" / "call-log.jsonl"
    )
    planner = OutboundPlanner(settings, call_log)
    # WP31: in workspace mode the driver re-resolves its rules from
    # the workspace config every tick, so an app settings write (which
    # lands in that config through the workspace API) takes effect on
    # the next planning cycle. Without a workspace there is nothing
    # to re-read and the build-time rules stand.
    refresher = None
    if bridge is not None or resolve_workspace_dir(env):
        refresher = lambda: _workspace_call_rules(bridge, env)  # noqa: E731
    return SchedulerDriver(
        planner,
        owner_phone=driver_settings.owner_phone,
        bridge=bridge,
        outbound_config=outbound,
        tick_seconds=driver_settings.tick_seconds,
        rules_refresher=refresher,
        # WP39: the brain reads its rules from the same source the
        # planner's rules refresh from, so a settings write moves
        # both together.
        brain_rules=refresher,
    )


def start_driver_in_background(
    *, bridge_factory: Callable[[], Any] | None = None, env: Mapping[str, str] | None = None
) -> threading.Thread | None:
    """Start the driver on its own daemon thread; None when it is not running.

    The worker's live calls own the main loop; the driver gets a
    thread and an event loop of its own so nothing it does — a slow
    dial, a foundation hiccup, an outright bug — can reach a call in
    progress. Any failure here is logged and swallowed for the same
    reason: the worker carries on, inbound-only.
    """
    try:
        bridge = bridge_factory() if bridge_factory is not None else None
        driver = build_driver_from_env(bridge=bridge, env=env)
        if driver is None:
            return None
        # WP39: the daily loop's urgent step fires into this driver
        # (the loop serves the same single workspace; registry mode
        # has no daily loop and never registers here).
        set_active_urgent_driver(driver)

        def _run() -> None:
            try:
                asyncio.run(driver.run())
            except Exception:
                logger.exception("scheduler driver stopped unexpectedly")

        thread = threading.Thread(
            target=_run, name="mwp-scheduler-driver", daemon=True
        )
        thread.start()
        return thread
    except Exception:
        logger.exception("scheduler driver failed to start; worker continues without it")
        return None


# -- the daily loop's urgent road (WP39) -----------------------------------------
# The daily loop and the scheduler driver share a process but no
# objects: separate threads, separate cadences, neither waits on the
# other (daily_loop.py's own contract). The urgent step needs one
# narrow bridge between them — "this scored item crossed the urgent
# threshold" — and this registry is it: the single-business driver
# registers itself at start, the loop's production trigger fires
# through fire_urgent, and an unregistered process (no driver, or
# registry mode) answers False, which the loop counts honestly as
# "not passed on".

_active_urgent_driver: SchedulerDriver | None = None


def set_active_urgent_driver(driver: SchedulerDriver | None) -> None:
    """Register (or clear) the driver urgent triggers fire into."""
    global _active_urgent_driver
    _active_urgent_driver = driver


def fire_urgent(
    reason: str,
    *,
    item_id: str | None = None,
    score: int | None = None,
    parts: dict[str, int] | None = None,
) -> bool:
    """Fire one urgent trigger at the registered driver, if any.

    True means the trigger was submitted to the driver's loop (its
    planner then decides place / hold there); False means no driver
    is registered or running, and nothing was passed anywhere.
    """
    driver = _active_urgent_driver
    if driver is None:
        return False
    return driver.request_urgent_threadsafe(
        reason, item_id=item_id, score=score, parts=parts
    )


# -- one driver per business (WP23) ----------------------------------------------
# In registry mode there is no single owner phone to serve: each
# business in the registry gets its own driver, built over that
# business's workspace, ringing that business's owner from that
# business's own number. The planner, the call log and the bridge are
# all per business — one business's morning brief, follow-ups and caps
# can never touch another's, because they share nothing but the tick.


def build_drivers_from_registry(
    registry: Any,
    *,
    bridge_for: Callable[[Any], Any] | None = None,
    dial: DialCallable | None = None,
    outbound_config: OutboundConfig | None = None,
    env: Mapping[str, str] | None = None,
    skip_ids: set[str] | None = None,
) -> list[SchedulerDriver]:
    """One driver per registered business, or [] when drivers are off.

    The guards mirror build_driver_from_env: the driver switch off, or
    outbound unprovisioned, means no drivers at all — a normal state,
    reported by the empty list, never an error. ``bridge_for`` resolves
    a business record to its workspace bridge (the worker passes its
    per-business bridge cache); without it, drivers still place morning
    and urgent calls but skip queue-driven calls, exactly as a
    bridgeless single-business driver does.
    """
    env = os.environ if env is None else env
    driver_settings = resolve_driver_settings(env)
    if not driver_settings.enabled:
        return []
    outbound = (
        resolve_outbound_config(env) if outbound_config is None else outbound_config
    )
    if not outbound.provisioned:
        return []
    drivers: list[SchedulerDriver] = []
    for record in registry.all():
        if not record.owner_phone:
            continue  # a business with no owner phone has nobody to ring
        if skip_ids and record.business_id in skip_ids:
            continue  # WP82c-4b: already running; never re-open its bridge
        if not is_served_business(record, env) and not record.calls_allowed:
            continue  # WP82c-4c: its plan ended or isn't live
        try:
            caller_id, why = outbound_caller_id(record, env)
            if why == "skip":
                continue
            drivers.append(_driver_for_record(
                record, caller_id, bridge_for=bridge_for, dial=dial,
                outbound=outbound, driver_settings=driver_settings))
        except Exception:  # noqa: BLE001
            # One half-set-up business never stops the others' drivers.
            logger.warning("scheduler driver for business %s failed to build",
                           record.business_id, exc_info=True)
    return drivers


def _driver_for_record(record: Any, caller_id: str | None, *, bridge_for, dial,
                       outbound, driver_settings) -> SchedulerDriver:
    """One business's driver (WP82c-4b: built per record, so one
    failure is that business's alone)."""
    record_rules = resolve_call_rules(record.call_rules_section())
    settings = CallSettings(
        owner_name=record.owner_name or "the owner",
        business_name=record.business_name,
        assistant_name=record.assistant_name or "Pal",
        timezone=record.timezone or "America/New_York",
        **record_rules.settings_kwargs(),
    )
    # The call log lives in the business's own workspace: one
    # business's calling history is that business's data.
    call_log = CallLog(Path(record.workspace_root) / "call-log.jsonl")
    planner = OutboundPlanner(settings, call_log)
    return SchedulerDriver(
        planner,
        owner_phone=record.owner_phone,
        bridge=bridge_for(record) if bridge_for is not None else None,
        dial=dial,
        outbound_config=outbound,
        tick_seconds=driver_settings.tick_seconds,
        caller_id=caller_id,
        business_id=record.business_id,
        brain_rules=lambda rules=record_rules: rules,
    )


def start_drivers_in_background(
    *,
    registry: Any,
    bridge_for: Callable[[Any], Any] | None = None,
    env: Mapping[str, str] | None = None,
    rescan_seconds: float = RESCAN_SECONDS,
    forget_bridge: Callable[[str], None] | None = None,
) -> list[threading.Thread]:
    """Start every business's driver, each on its own thread and loop.

    Same safety shape as start_driver_in_background, per business: a
    driver that fails to build or start is logged and skipped while
    the others — and the worker's live calls — carry on. WP82c-4c: the
    rescan also stops and restarts drivers whose business changed.
    """
    supervisor = DriverSupervisor(registry, bridge_for=bridge_for, env=env,
                                  forget_bridge=forget_bridge)
    threads = supervisor.rescan()
    if rescan_seconds and rescan_seconds > 0:
        def _watch() -> None:
            while True:
                time.sleep(rescan_seconds)
                try:
                    supervisor.rescan()
                except Exception:  # noqa: BLE001
                    logger.warning("scheduler driver rescan failed", exc_info=True)

        threading.Thread(target=_watch, name="mwp-scheduler-rescan", daemon=True).start()
    return threads


def _start_driver_thread(driver: SchedulerDriver) -> threading.Thread:
    def _run() -> None:
        try:
            asyncio.run(driver.run())
        except Exception:
            logger.exception(
                "scheduler driver for business %s stopped unexpectedly",
                driver.business_id,
            )

    thread = threading.Thread(
        target=_run,
        name=f"mwp-scheduler-driver-{driver.business_id}",
        daemon=True,
    )
    thread.start()
    return thread


def _alive(thread: Any) -> bool:
    is_alive = getattr(thread, "is_alive", None)
    return bool(is_alive()) if callable(is_alive) else False


def driver_fingerprint(record: Any, env: Mapping[str, str] | None = None) -> str | None:
    """What a running driver was built from (WP82c-4c), or None when this
    business should have no driver: no owner phone, calls off (its plan
    ended or isn't live), or no honest number to call from. Raises
    LookupError when the pool can't be read, so a pool blip changes
    nothing."""
    if not getattr(record, "owner_phone", ""):
        return None
    if not is_served_business(record, env) and not record.calls_allowed:
        return None
    explicit = str(getattr(record, "caller_id", "") or "").strip()
    number = str(getattr(record, "number", "") or "").strip()
    first = explicit or number
    status = None
    if first:
        from .number_pool import pool_number_status

        status = pool_number_status(first, env)
        if status == "unknown":
            raise LookupError("pool unreadable")
    # The same pool read decides the caller ID, so a blip between two reads
    # can't flip the fingerprint and restart the driver.
    caller_id, why = outbound_caller_id(record, env, pool_status=status)
    if why == "skip":
        return None
    return json.dumps({
        "phone": record.owner_phone, "caller_id": caller_id,
        "root": record.workspace_root, "owner": record.owner_name,
        "business": record.business_name, "assistant": record.assistant_name,
        "tz": record.timezone, "rules": record.call_rules_section(),
    }, sort_keys=True, default=str)


class DriverSupervisor:
    """Keeps one driver per eligible business in step with the registry.

    Each rescan (WP82c-4c):
    - stops the driver of a business removed, whose calls are off, or whose
      fingerprint changed (owner phone, caller ID, call rules...);
    - starts a replacement only once the old driver's thread has finished,
      so two drivers for one business never run at once (if it hasn't,
      the next rescan tries again);
    - restarts a driver whose thread died;
    - leaves a business alone when the pool can't be read (no restarts on
      a blip).
    A stopped driver never dials again: it checks its stop before every
    dial and between the steps of a tick.
    """

    def __init__(self, registry: Any, *, bridge_for: Callable[[Any], Any] | None = None,
                 env: Mapping[str, str] | None = None,
                 start: Callable[[SchedulerDriver], Any] = _start_driver_thread,
                 forget_bridge: Callable[[str], None] | None = None) -> None:
        self._registry = registry
        self._bridge_for = bridge_for
        self._env = env
        self._start = start
        self._forget_bridge = forget_bridge
        self.running: dict[str, dict[str, Any]] = {}
        self.stopping: dict[str, list[Any]] = {}
        self._lock = threading.Lock()

    def _stop(self, business_id: str, why: str, *, drop_bridge: bool) -> None:
        entry = self.running.pop(business_id)
        entry["driver"].stopped.set()
        self.stopping.setdefault(business_id, []).append(entry["thread"])
        logger.info("scheduler driver for business %s stopping (%s)", business_id, why)
        if drop_bridge and self._forget_bridge is not None:
            try:
                self._forget_bridge(business_id)
            except Exception:  # noqa: BLE001
                pass

    def rescan(self) -> list[Any]:
        with self._lock:
            return self._rescan()

    def _rescan(self) -> list[Any]:
        env = os.environ if self._env is None else self._env
        settings = resolve_driver_settings(env)
        try:
            outbound = resolve_outbound_config(env)
        except Exception:  # noqa: BLE001
            return []
        on = settings.enabled and outbound.provisioned
        try:
            records = {r.business_id: r for r in self._registry.all()}
        except Exception:  # noqa: BLE001
            logger.warning("scheduler drivers: registry unreadable; nothing changed")
            return []
        wanted: dict[str, str] = {}
        unsure: set[str] = set()
        for bid, record in records.items():
            if not on:
                continue
            try:
                fp = driver_fingerprint(record, env)
            except LookupError:
                unsure.add(bid)
                continue
            except Exception:  # noqa: BLE001
                logger.warning("scheduler driver for business %s: settings unreadable", bid)
                unsure.add(bid)
                continue
            if fp is not None:
                wanted[bid] = fp
        for bid in list(self.running):
            if bid in unsure:
                continue
            entry = self.running[bid]
            if bid not in records:
                self._stop(bid, "business removed", drop_bridge=True)
            elif bid not in wanted:
                self._stop(bid, "calls off", drop_bridge=False)
            elif wanted[bid] != entry["fp"]:
                old_root = json.loads(entry["fp"]).get("root")
                self._stop(bid, "settings changed",
                           drop_bridge=old_root != records[bid].workspace_root)
            elif not _alive(entry["thread"]) and entry.get("real", True):
                self.running.pop(bid)  # its thread died: start it again below
                logger.warning("scheduler driver for business %s had stopped; restarting", bid)
        for bid in list(self.stopping):
            self.stopping[bid] = [t for t in self.stopping[bid] if _alive(t)]
            if not self.stopping[bid]:
                del self.stopping[bid]
        started: list[Any] = []
        for bid, fp in wanted.items():
            if bid in self.running or bid in self.stopping:
                continue  # running, or its old driver hasn't finished yet
            record = records[bid]
            try:
                caller_id, _why = outbound_caller_id(record, env)
                driver = _driver_for_record(record, caller_id, bridge_for=self._bridge_for,
                                            dial=None, outbound=outbound,
                                            driver_settings=settings)
                thread = self._start(driver)
            except Exception:  # noqa: BLE001
                logger.warning("scheduler driver for business %s failed to build", bid,
                               exc_info=True)
                continue
            self.running[bid] = {"fp": fp, "driver": driver, "thread": thread,
                                 "real": hasattr(thread, "is_alive")}
            started.append(thread)
        return started


def start_new_drivers(
    registry: Any,
    started: set[str],
    *,
    bridge_for: Callable[[Any], Any] | None = None,
    env: Mapping[str, str] | None = None,
    start: Callable[[SchedulerDriver], threading.Thread] = _start_driver_thread,
) -> list[threading.Thread]:
    """WP82c-4b's add-only pass, kept for callers that track ids themselves.
    New code uses DriverSupervisor, which also stops and restarts."""
    threads: list[threading.Thread] = []
    try:
        drivers = build_drivers_from_registry(
            registry, bridge_for=bridge_for, env=env, skip_ids=set(started)
        )
    except Exception:
        logger.exception("scheduler drivers failed to build; worker continues without them")
        return threads
    for driver in drivers:
        if driver.business_id in started:
            continue
        threads.append(start(driver))
        started.add(driver.business_id)
    return threads
