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
but is never hidden. The ``voicemail`` outcome stays where WP20 put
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
"""
from __future__ import annotations

import asyncio
import logging
import os
import sys
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Awaitable, Callable, Mapping

# scheduler.py imports the foundation's cron_store; make that importable
# the same way foundation_bridge does, so this module stands alone.
_SCRIPTS = Path(__file__).resolve().parent.parents[1] / "shared" / "scripts"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from .scheduler import (
    MAX_ATTEMPTS,
    RETRY_DELAYS,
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

    async def _dial_number(self, reason: str) -> dict[str, str]:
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

    async def _place(self, now: datetime, *, kind: str, reason: str, item_id: str | None = None) -> bool:
        """Dial once. True: answered at the SIP layer. False: not answered.

        A dial that raises is both: recorded here as a ``dial_failed``
        log entry with the error, and reported as not answered so the
        planner's retry and follow-up rules apply to it.
        """
        try:
            await self._dial_number(reason)
            return True
        except Exception as exc:  # a failed dial must never crash the tick
            extra = {"item_id": item_id} if item_id else {}
            self.planner.log.append(
                "driver", "dial_failed", f"{kind} call failed to dial: {exc}", now, **extra
            )
            logger.warning("scheduler driver: %s call to the owner failed to dial: %s", kind, exc)
            return False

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
        if any(e.get("action") == "answered" for _, e in outcomes):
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
        answered = await self._place(now, kind="morning_brief", reason=decision.reason)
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
            answered = await self._place(
                now, kind="followup", reason=decision.reason, item_id=item_id
            )
            self.planner.record_item_call_outcome(
                now, item_id, outcome="answered" if answered else "no_answer"
            )
            summary["followups"] += 1
            summary["placed"] += 1

    async def _tick_first_calls(self, now: datetime, summary: dict[str, Any]) -> None:
        if self.bridge is None:
            return
        try:
            items = self.bridge.queue_items()
        except Exception:
            logger.exception("scheduler driver: queue read failed")
            return
        for item in items:
            item_id = str(item.action_id)
            if self.planner.log.count_item_attempts(item_id, now) > 0:
                continue  # already called about today; its follow-up path owns it
            if self.planner.pending_followup(item_id) is not None:
                continue
            placed_today = any(
                e.get("kind") == "item_call"
                and e.get("item_id") == item_id
                and e.get("action") == "place"
                and str(e.get("ts", "")).startswith(now.date().isoformat())
                for e in self.planner.log.entries()
            )
            if placed_today:
                continue  # placed by an earlier tick; outcome is that call's business
            held_until = self._held_until.get(f"item:{item_id}")
            if held_until is not None and now < held_until:
                continue
            decision = self.planner.plan_item_call(
                now, item_id, reason=f"item waiting for the owner: {item.summary}"
            )
            if decision.action == "hold":
                if in_quiet_hours(now, self.settings):
                    self._held_until[f"item:{item_id}"] = next_outside_quiet_hours(
                        now, self.settings
                    )
                else:
                    self._held_until[f"item:{item_id}"] = now + timedelta(hours=1)
                continue
            if decision.action != "place":
                continue
            answered = await self._place(
                now, kind="item_call", reason=decision.reason, item_id=item_id
            )
            self.planner.record_item_call_outcome(
                now, item_id, outcome="answered" if answered else "no_answer"
            )
            summary["first_calls"] += 1
            summary["placed"] += 1

    # -- urgent calls (event-driven) --------------------------------------------

    async def request_urgent(self, reason: str, *, now: datetime | None = None) -> Decision:
        """An urgent-attention trigger: ask the planner, dial on "place".

        The planner's decision is consumed only when dialling is
        possible; an unprovisioned driver holds without asking, so the
        log never records a "place" that did not ring (the daily limit
        counts those).
        """
        now = self._now() if now is None else now
        if not self._active():
            return Decision("hold", "outbound not provisioned; urgent call not placed")
        decision = self.planner.request_urgent_call(now, reason)
        if decision.action == "place":
            answered = await self._place(now, kind="urgent", reason=reason)
            self.planner.log.append(
                "urgent", "answered" if answered else "no_answer", reason, now
            )
        return decision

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
        await self._tick_morning(now, summary)
        await self._tick_followups(now, summary)
        await self._tick_first_calls(now, summary)
        return summary

    async def run(self, stop: asyncio.Event | None = None) -> None:
        """Tick on the interval until stopped. A failed tick never ends it."""
        while stop is None or not stop.is_set():
            try:
                await self.tick()
            except Exception:
                logger.exception("scheduler driver: tick failed; continuing")
            if stop is None:
                await asyncio.sleep(self.tick_seconds)
            else:
                try:
                    await asyncio.wait_for(stop.wait(), timeout=self.tick_seconds)
                except asyncio.TimeoutError:
                    pass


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
        settings = CallSettings(
            owner_name=record.owner_name or "the owner",
            business_name=record.business_name,
            assistant_name=record.assistant_name or "Pal",
            timezone=record.timezone or "America/New_York",
            **resolve_call_rules(record.call_rules_section()).settings_kwargs(),
        )
        # The call log lives in the business's own workspace: one
        # business's calling history is that business's data.
        call_log = CallLog(Path(record.workspace_root) / "call-log.jsonl")
        planner = OutboundPlanner(settings, call_log)
        drivers.append(
            SchedulerDriver(
                planner,
                owner_phone=record.owner_phone,
                bridge=bridge_for(record) if bridge_for is not None else None,
                dial=dial,
                outbound_config=outbound,
                tick_seconds=driver_settings.tick_seconds,
                caller_id=record.effective_caller_id or None,
                business_id=record.business_id,
            )
        )
    return drivers


def start_drivers_in_background(
    *,
    registry: Any,
    bridge_for: Callable[[Any], Any] | None = None,
    env: Mapping[str, str] | None = None,
) -> list[threading.Thread]:
    """Start every business's driver, each on its own thread and loop.

    Same safety shape as start_driver_in_background, per business: a
    driver that fails to build or start is logged and skipped while
    the others — and the worker's live calls — carry on.
    """
    threads: list[threading.Thread] = []
    try:
        drivers = build_drivers_from_registry(
            registry, bridge_for=bridge_for, env=env
        )
    except Exception:
        logger.exception("scheduler drivers failed to build; worker continues without them")
        return threads
    for driver in drivers:

        def _run(driver: SchedulerDriver = driver) -> None:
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
        threads.append(thread)
    return threads
