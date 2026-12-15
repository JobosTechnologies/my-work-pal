#!/usr/bin/env python3
"""The LiveKit voice worker: the same engine, on a real call.

This is a thin transport shell around conversation.ConversationEngine,
written against LiveKit Agents 1.9 (Apache-2.0), the version pinned in
voice/requirements-voice.txt:

* LiveKit owns the audio: the session, turn-taking and interruption
  (barge-in) handling, and speech in and out. When the owner interrupts,
  the session stops the current speech itself; the engine's ``interrupt``
  hook is called so queued lines are dropped too.
* The conversation owns the talking, in one of two modes
  (``MWP_CONVERSATION_MODE``, see voice_config.py): ``scripted`` plugs
  the conversation engine in at ``llm_node`` (the engine owns the
  conversation: brief, queue, read-back, repairs; the gateway owns
  approval); ``free`` gives a real LLM the floor with the foundation
  bridge as tools, and approval still reaches the gateway only through
  worker code reading the owner's transcribed words
  (free_conversation.py). Either way this module holds the bridge's
  gateway (the human-channel side of the worker); the conversation
  layer never sees it. This module also builds the PIN gate
  (pin_gate.py, WP19) and hands it to both modes: for a critical
  approval, the gateway is reached only after the owner's keypad
  PIN verifies (WP40: a spoken PIN never counts; with no PIN
  configured, or on a call with no keypad, a critical approval is
  refused on the call and left for the app).
* Speech is the latency dial: by default the session uses LiveKit's hosted
  inference speech models (fast, for judging call feel); the local setting
  (faster-whisper + Kokoro) attaches behind the same session shape in a
  later step. The speaking voice is part of the dial: LiveKit Inference
  selects it inside the TTS model string (``cartesia/sonic-3:{voice_id}``),
  resolved from ``MWP_TTS_MODEL`` / ``MWP_TTS_VOICE`` by voice_config.py —
  see docs/voice-options.md. The turn-detection model is LiveKit's own and
  sits under the separate LiveKit Model License, not Apache-2.0 — see
  voice/README.md. Turn timing is part of the same dial (WP19): the
  session's endpointing and interruption values come from
  voice_config.resolve_turn_timing, tuned shorter than the framework
  defaults after the live tests found a robotic pause before replies
  and talking-over when the owner jumped in.

The workspace (WP22): with ``MWP_WORKSPACE_DIR`` set, calls run on the
owner's real workspace (foundation_bridge.VoiceBridge.open) — one bridge
per process, reused across calls, so the review queue, approvals and
audit log persist in that workspace instead of dying with each call.
Unset, calls keep the throwaway sample workspace. The deploy must mount
persistent storage at that path; the code supports the stable path, the
volume is the host's job (see voice/README.md).

The first-boot seed (WP25): a fresh volume is empty and the host offers
no way to upload files into it, so with ``MWP_SEED_URL`` configured the
worker fetches the workspace bundle once, before the first open, from
that one-time URL (workspace_seed.py). Once ``company.yaml`` exists the
seed never runs again, and a failed seed never blocks startup — the
WP22 load above reports the missing workspace as it always did.

The caller check (WP22): an inbound call is verified only when the SIP
caller's number (the participant's ``sip.phoneNumber`` attribute)
matches ``MWP_OWNER_PHONE``; outbound calls are verified by
construction. An unverified caller gets limited mode in both
conversation layers: no brief, no queue, no approvals — only a message
for the owner, recorded in the workspace. The check fails closed: a
missing number is unverified.

Multi-customer routing (WP23): with ``MWP_BUSINESS_REGISTRY`` set, the
one-business assumptions above become per-business. Each inbound job
is routed by the number that was dialled (the SIP participant's
``sip.trunkPhoneNumber`` attribute, with the dispatch metadata's
business id as a second signal): the registry (business_registry.py)
names the business, that business's workspace is opened
(:func:`_bridge_for_business`, one bridge per business per process),
and the caller check compares against THAT business's owner phone.
A dialled number with no registered business opens nothing: the
attempt is written to the central routing log beside the registry,
and the caller hears one neutral "this number is not in service"
line before the call ends. Outbound jobs the per-business scheduler
drivers placed carry their business id in the dispatch metadata, so
the answering worker opens the same business's workspace; the
registry's owner-phone map is the fallback. With no registry
configured, everything behaves exactly as WP20-WP22 left it.

Outbound calling (WP7): the scheduler (scheduler.py) still owns every
decision — when a call may be placed, quiet hours, retries, the urgent
limit. This module only turns a decision into a ringing phone, and only
when outbound is provisioned in the environment (voice_config.py):
``MWP_OUTBOUND_TRUNK_ID`` for a trunk that already exists in the LiveKit
project, or the carrier SIP settings (SignalWire) from which the worker
creates the trunk at start. With neither set, dialling raises a precise
"not provisioned" error, exactly as before WP7. Running this file
without livekit-agents installed, or without LIVEKIT_URL /
LIVEKIT_API_KEY / LIVEKIT_API_SECRET in the environment, stops with a
precise message instead of a stack trace.

The scheduler driver (WP21, scheduler_driver.py) is started from
main() on its own thread when outbound is provisioned and an owner
phone is configured: it consumes the planner's place decisions
(morning brief, urgent triggers, per-item calls and their follow-ups)
and dials them through this module's async dial path, recording every
outcome back through the planner. It never touches a live call.

The daily loop (WP26, daily_loop.py) is also started from main(), on
its own thread, whenever a real workspace is configured: once per day
it runs the foundation's own daily operating loop over that workspace
(the brief, the inbox scan, the queue refresh), recorded by the engine
under the workspace's .runs, so the day's groundwork exists before the
first call asks for it. It needs no phone and no trunk, and it never
touches a live call either.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import tempfile
import threading
import uuid
from dataclasses import replace
from pathlib import Path
from typing import Any

logger = logging.getLogger("mwp_voice.livekit_worker")

from .app_voice import (
    AGENT_NAME as APP_AGENT_NAME,
    APP_IDENTITY,
    CAP_END_LINE,
    CAP_WARNING_LINE,
    OWNER_JOIN_TIMEOUT_SECONDS,
    SESSION_CAP_SECONDS,
    SESSION_WARNING_SECONDS,
    app_greeting,
    app_session_metadata,
    app_session_refusal,
    claim_app_room,
    workspace_id,
)
from .idle_watch import IdleWatch, resolve_idle_timing
from .item_watch import ItemWatch
from .business_registry import (
    BusinessRecord,
    FileBusinessRegistry,
    numbers_match,
    routing_log_for,
)
from .business_services import _same_dir, env_for_other_business
from .business_services import flag_on as _multi_business_on
from .conversation import ConversationEngine
from .foundation_bridge import VoiceBridge
from . import call_unlock
from .call_unlock import CallUnlockSession, opening_line, unlocked_line
from .free_conversation import FreeCallState, build_instructions
from .pin_gate import DtmfPinBuffer
from .voice_config import (
    DEFAULT_OPENING_STYLE,
    DEFAULT_TTS_MODEL,
    DEFAULT_TTS_VOICE,
    voice_pinned,
    OUTBOUND_TRUNK_NAME,
    morning_greeting,
    OutboundConfig,
    resolve_assistant_name,
    resolve_business_registry,
    resolve_conversation_mode,
    resolve_effective_pin_hash,
    resolve_llm_model,
    resolve_opening_style,
    resolve_outbound_config,
    resolve_owner_phone,
    resolve_tts,
    resolve_turn_timing,
    resolve_workspace_dir,
)
from .workspace_seed import maybe_seed_workspace


# The one real-workspace bridge for this process (WP22). Built lazily by
# _build_bridge and reused by every call and by the scheduler driver, so
# the workspace's state.db and audit log are the call's memory, not a
# per-call throwaway.
_REAL_BRIDGE: VoiceBridge | None = None


def _build_bridge() -> VoiceBridge:
    """The bridge for the next call: the real workspace, or a sample.

    With ``MWP_WORKSPACE_DIR`` set (voice_config.resolve_workspace_dir),
    the owner's real workspace is loaded once and the same bridge is
    handed to every call: approvals, the queue and the audit log live
    in that workspace and survive the call. A workspace that cannot be
    loaded raises here — falling back to sample data silently would
    have the assistant cheerfully brief from fiction, which is worse
    than a failed call. Without the setting, each call gets a fresh
    sample workspace, the demo behaviour from before WP22.
    """
    workspace = resolve_workspace_dir()
    if workspace is None:
        root = Path(tempfile.mkdtemp(prefix="mwp-voice-"))
        bridge = VoiceBridge.sample(root)
        bridge.seed_follow_up()
        return bridge
    global _REAL_BRIDGE
    if _REAL_BRIDGE is None:
        # First boot on a fresh volume (WP25, workspace_seed.py): when
        # a one-time seed URL is configured and the volume carries no
        # workspace yet, fetch it before the open below. A no-op once
        # company.yaml exists, and a failure never raises — the open
        # reports a missing workspace in its own words.
        maybe_seed_workspace(workspace)
        _REAL_BRIDGE = VoiceBridge.open(workspace)
    return _REAL_BRIDGE


# ---------------------------------------------------------------------------
# Multi-customer routing (WP23). With MWP_BUSINESS_REGISTRY set, the
# worker serves many businesses from one process: a registry maps each
# business's own number to its workspace, and each business gets one
# bridge, built on first use and reused, exactly as the single real
# workspace is above. Without the setting there is no registry and the
# WP22 single-business path runs untouched.
# ---------------------------------------------------------------------------

_REGISTRY: FileBusinessRegistry | None = None
_REGISTRY_RESOLVED = False
_BUSINESS_BRIDGES: dict[str, VoiceBridge] = {}
_BUSINESS_BRIDGES_LOCK = threading.Lock()


def _business_registry() -> FileBusinessRegistry | None:
    """The configured business registry, loaded once, or None."""
    global _REGISTRY, _REGISTRY_RESOLVED
    if not _REGISTRY_RESOLVED:
        _REGISTRY_RESOLVED = True
        path = resolve_business_registry()
        if path:
            _REGISTRY = FileBusinessRegistry(path)
    return _REGISTRY


def _bridge_for_business(record: BusinessRecord) -> VoiceBridge:
    """The bridge over one business's workspace, built once per process.

    A workspace that cannot be loaded raises — the call fails rather
    than being served from another business's data or the sample.
    """
    # WP82a-2: the workspace API's thread fills this too, so one lock keeps
    # one bridge (one set of locks) per workspace.
    with _BUSINESS_BRIDGES_LOCK:
        bridge = _BUSINESS_BRIDGES.get(record.business_id)
        if bridge is None:
            bridge = VoiceBridge.open(record.workspace_root)
            _BUSINESS_BRIDGES[record.business_id] = bridge
    return bridge


def forget_business_bridge(business_id: str) -> None:
    """WP82c-4c: drop a business's cached bridge (removed, or its workspace
    moved) so the next use reopens it from disk. The bridge is only
    dropped from the map, never closed: a live call keeps its own."""
    with _BUSINESS_BRIDGES_LOCK:
        _BUSINESS_BRIDGES.pop(business_id, None)


def inbound_dialed_number(
    participants: Any, metadata: str | None = None
) -> str | None:
    """The number that was dialled to reach this call, or None.

    LiveKit's inbound SIP participant carries the trunk's number — the
    number dialled — in its ``sip.trunkPhoneNumber`` attribute. The
    dispatch metadata is the fallback (``dialed_number``, then ``to``,
    the shape hand-made dispatches use). WebRTC participants carry
    neither and yield None, which routing treats as unknown.
    """
    for participant in list(participants or []):
        attributes = getattr(participant, "attributes", None) or {}
        if isinstance(attributes, dict):
            number = attributes.get("sip.trunkPhoneNumber")
            if number:
                return str(number)
    if metadata:
        try:
            meta = json.loads(metadata)
        except (TypeError, ValueError):
            meta = None
        if isinstance(meta, dict):
            for key in ("dialed_number", "trunkPhoneNumber", "to"):
                if meta.get(key):
                    return str(meta[key])
    return None


def resolve_inbound_route(
    registry: FileBusinessRegistry,
    *,
    dialed_number: str | None,
    caller_number: str | None = None,
) -> BusinessRecord | None:
    """Route one inbound call: the business whose number was dialled.

    An unknown or unreadable dialled number returns None and is
    written to the central routing log beside the registry — the one
    record of a call that touched no workspace. Logging is
    best-effort: a log failure must never break the call, and the
    routing answer stands either way.
    """
    record = registry.by_number(dialed_number) if dialed_number else None
    if record is not None:
        return record
    path = getattr(registry, "path", None)
    if path is not None:
        try:
            routing_log_for(path).append(
                "routing",
                "unknown_number",
                "call to a number with no registered business; no workspace opened",
                # WP82b: no phone numbers in the routing log, only
                # the last two digits to tell attempts apart.
                dialed=_last_two(dialed_number),
                caller=_last_two(caller_number),
            )
        except Exception:
            pass
    return None


def _last_two(number: str | None) -> str:
    digits = "".join(ch for ch in str(number or "") if ch.isdigit())
    return ("\u2026" + digits[-2:]) if digits else ""


def _business_for_outbound(
    registry: FileBusinessRegistry, metadata: str | None, *, strict: bool = False
) -> BusinessRecord | None:
    """The business an outbound job belongs to, from its dispatch metadata.

    The per-business drivers stamp their business id into the metadata
    (livekit_worker.place_outbound_call_async); that is the primary
    signal. The destination number — the owner's phone — is the
    fallback for dispatches placed any other way.
    """
    if not metadata:
        return None
    try:
        meta = json.loads(metadata)
    except (TypeError, ValueError):
        return None
    if not isinstance(meta, dict):
        return None
    record = registry.by_id(meta.get("business_id"))
    if record is not None:
        return record
    if strict:
        # WP82b (multi-business on): a business id that names no
        # business is refused, never re-guessed from the phone; with no
        # id, a phone shared by several businesses opens nothing.
        if meta.get("business_id"):
            return None
        return registry.only_owner_of(meta.get("to"))
    return registry.by_owner_phone(meta.get("to"))


def route_call(
    registry: FileBusinessRegistry,
    *,
    is_outbound: bool,
    participants: Any,
    metadata: str | None,
    caller_number: str | None,
    strict: bool,
) -> BusinessRecord | None:
    """The business this call belongs to in registry mode, or None.

    Under WP82b (``strict``, multi-business on) an outbound job with no
    business found is logged with no number and ends: it never falls
    back to this worker's own workspace, which would be one more guess.
    """
    if is_outbound:
        record = _business_for_outbound(registry, metadata, strict=strict)
        if record is None and strict:
            path = getattr(registry, "path", None)
            if path is not None:
                try:
                    routing_log_for(path).append(
                        "routing", "outbound_unrouted",
                        "outbound job named no single business; nothing opened")
                except Exception:
                    pass
        return record
    return _route_inbound(registry, participants=participants, metadata=metadata,
                          caller_number=caller_number, strict=strict)


def call_env_for(business: BusinessRecord | None,
                 env: Any = None, *, strict: bool = False) -> Any:
    """The environment a call's settings are read from (WP82b).

    A business other than the one this deployment serves never sees the
    served business's own settings (its PIN override above all), so B's
    calls judge B's PIN, not the pilot's.
    """
    env = os.environ if env is None else env
    if business is None:
        return env
    served = str(env.get("MWP_PILOT_BUSINESS_ID", "") or "").strip()
    own_dir = str(env.get("MWP_WORKSPACE_DIR", "") or "").strip()
    # This deployment's own business: its workspace is MWP_WORKSPACE_DIR
    # (so a mistyped served id never strips the pilot's override), or,
    # with no workspace dir set, its id is the served id.
    if own_dir:
        own = _same_dir(business.workspace_root, own_dir)
    else:
        own = bool(served) and business.business_id == served
    if own:
        return env
    # Anyone else never sees the served business's settings: whenever a
    # served id names who that is, and always with multi-business on
    # (even with no served id, so nobody borrows the pilot's PIN).
    if strict or served:
        return env_for_other_business(env)
    return env


def call_tts_for(business: BusinessRecord | None, config: Any, *, strict: bool,
                 session_tts: Any = None, env: Any = None) -> Any:
    """The voice for this call's agent, or None to keep the session's.

    WP82b-2a: only another business (multi-business on) gets its own:
    its configured voice, never this deployment's ``MWP_TTS_VOICE``. With
    no voice of its own, the product default rather than the pilot's.
    The deployment's own business always keeps today's voice.
    """
    env = os.environ if env is None else env
    if business is None:
        return None
    other = call_env_for(business, env, strict=strict)
    if other is env:
        # WP85: the deployment's own business speaks its Settings choice
        # too (the session voice in registry mode comes from the
        # environment alone), unless MWP_TTS_* pins a voice.
        if voice_pinned(env):
            return None
        default = f"{DEFAULT_TTS_MODEL}:{DEFAULT_TTS_VOICE}"
        try:
            return resolve_tts(env={}, config=config) or default
        except Exception:  # noqa: BLE001 - a bad voice setting never ends the call
            logger.warning("call voice for this business could not be resolved")
            return default
    if not strict:
        return None
    # The deployment's TTS model may carry the pilot's voice
    # ("model:voice"), and any env setting beats the config voice: drop it.
    other = {k: v for k, v in other.items() if k != "MWP_TTS_MODEL"}
    default = f"{DEFAULT_TTS_MODEL}:{DEFAULT_TTS_VOICE}"
    try:
        voice = resolve_tts(env=other, config=config)
        if voice is None and session_tts is not None:
            voice = default
    except Exception:  # noqa: BLE001 - a bad voice setting never ends the call
        logger.warning("call voice for another business could not be resolved")
        return default if session_tts is not None else None
    return voice


from .business_registry import OutboundRefused  # noqa: E402,F401  (WP82b-3: shared with the scheduler)


def outbound_refusal(to_number: str, business_id: str | None, *,
                     registry: FileBusinessRegistry | None, strict: bool) -> str | None:
    """Why an outbound call must not be placed, or None (WP82b-2a).

    Multi-business on, with a registry: a business id that names no
    business, or no id to a phone two or more businesses share. Refused
    before anything rings; the answering worker's hang-up is the backstop.

    WP82b-3: with a registry, a call that names a business (the scheduler's,
    or ``dial.py --business-id``) must ring that business's own owner phone,
    switch on or off: a wrong id or a wrong number never opens one business
    for another's phone.
    """
    if registry is None:
        return None
    try:
        if business_id:
            record = registry.by_id(business_id)
            if record is None:
                return "unknown_business"
            if not numbers_match(to_number, record.owner_phone):
                return "business_mismatch"
            return None
        if not strict:
            return None
        if len(registry.owners_sharing(to_number)) > 1:
            return "shared_phone"
    except Exception:  # noqa: BLE001 - an unreadable registry can't vouch for anyone
        return "registry_unreadable"
    return None


def shared_owner_phone(registry: FileBusinessRegistry | None,
                       business: BusinessRecord | None) -> bool:
    """True when this business's owner phone carries two or more
    businesses (the registry has no account id; the phone is the tie)."""
    if registry is None or business is None or not business.owner_phone:
        return False
    return len(registry.owners_sharing(business.owner_phone)) > 1


def _route_inbound(
    registry: FileBusinessRegistry,
    *,
    participants: Any,
    metadata: str | None,
    caller_number: str | None,
    strict: bool = False,
) -> BusinessRecord | None:
    """Route an inbound job: dispatch-metadata business id, else dialled number.

    Provisioning (provisioning.py) stamps the business id into the
    dispatch rule's agent metadata, so a call arriving through a
    business's own rule names its business directly. The dialled
    number is the primary mechanism and the fallback — it is what a
    call is routed by when the metadata carries nothing.

    WP82c-4b: a call to the calling line opens no business, whatever
    rule it arrived on or whatever business its metadata names.
    """
    from .scheduler_driver import _digits, calling_line_number

    line = calling_line_number()
    if line:
        dialed_now = inbound_dialed_number(participants, metadata)
        if dialed_now and _digits(dialed_now) == _digits(line):
            path = getattr(registry, "path", None)
            if path is not None:
                try:
                    routing_log_for(path).append(
                        "routing", "calling_line",
                        "call to the calling line; no workspace opened",
                        caller=_last_two(caller_number))
                except Exception:
                    pass
            return None
    if metadata:
        try:
            meta = json.loads(metadata)
        except (TypeError, ValueError):
            meta = None
        if isinstance(meta, dict) and meta.get("business_id"):
            record = registry.by_id(str(meta["business_id"]))
            if record is not None and strict:
                # WP82b-2a: the dispatch and the dialled number must agree.
                dialed = inbound_dialed_number(participants, metadata)
                by_number = registry.by_number(dialed) if dialed else None
                # WP82c-carrier: when the call carries a dialled number, it
                # must be this business's own number in the registry. A
                # number given up (cleared from the record) or another
                # business's opens nothing, even if an old rule still
                # names the business.
                refused = False
                if dialed:
                    if by_number is not None:
                        refused = by_number.business_id != record.business_id
                    elif record.number:
                        refused = True  # the record names another number
                    else:
                        # No number on record (the pilot's hand-made line):
                        # refuse only a pool number this business doesn't hold,
                        # such as one it gave up.
                        from .number_pool import pool_number_not_held_by
                        refused = pool_number_not_held_by(dialed, record.business_id)
                if refused:
                    path = getattr(registry, "path", None)
                    if path is not None:
                        try:
                            routing_log_for(path).append(
                                "routing", "business_mismatch",
                                "inbound dispatch and dialled number name different businesses; nothing opened")
                        except Exception:
                            pass
                    return None
            if record is not None:
                return record
            if strict:
                # WP82b-2a: a dispatch naming a business that doesn't
                # exist opens nothing; it is not re-routed by number.
                path = getattr(registry, "path", None)
                if path is not None:
                    try:
                        routing_log_for(path).append(
                            "routing", "unknown_business",
                            "inbound dispatch named no registered business; nothing opened")
                    except Exception:
                        pass
                return None
    dialed = inbound_dialed_number(participants, metadata)
    return resolve_inbound_route(
        registry, dialed_number=dialed, caller_number=caller_number
    )


class _NotInServiceAgent:
    """Factory for the one-line agent that answers an unknown number."""

    LINE = "This number is not in service."
    # WP82c-4b: an owner calling back the number WorkPal called them
    # from. No business is opened, nothing private is said, and no
    # business is guessed from caller ID.
    CALLING_LINE = ("This is WorkPal's calling line. To talk to your "
                    "assistant, call your business number.")

    @staticmethod
    def build(line: str | None = None) -> Any:
        from livekit.agents import Agent

        class NotInServiceAgent(Agent):
            """Speaks the neutral line and nothing else; no tools, no data."""

            def __init__(self) -> None:
                super().__init__(
                    instructions=(
                        "You answer calls to numbers that are not in "
                        "service. Say the not-in-service line and nothing "
                        "else."
                    )
                )

            async def on_enter(self) -> None:
                await self.session.say(
                    line or _NotInServiceAgent.LINE, allow_interruptions=False
                )

        return NotInServiceAgent()


def unrouted_line(dialed_number: str | None, env: Any = None) -> str:
    """What a call that opened no business hears (WP82c-4b): the
    calling-line message when the calling line was dialled, else the
    neutral not-in-service line."""
    from .scheduler_driver import _digits, calling_line_number

    line = calling_line_number(os.environ if env is None else env)
    if line and dialed_number and _digits(line) == _digits(dialed_number):
        return _NotInServiceAgent.CALLING_LINE
    return _NotInServiceAgent.LINE


async def _speak_not_in_service(ctx: Any, session: Any, line: str | None = None) -> None:
    """Answer with the neutral line, then end the call.

    No workspace was opened and no business data exists in this call;
    the line is all the caller gets. Deleting the room ends the call
    for everyone; if that fails, the caller has still heard the line
    and the agent has nothing more to say.
    """
    await session.start(_NotInServiceAgent.build(line), room=ctx.room)
    try:
        from livekit import api

        await ctx.api.room.delete_room(
            api.DeleteRoomRequest(room=ctx.room.name)
        )
    except Exception:
        pass


class _EngineAgent:
    """Factory kept separate so the module imports without livekit present."""

    @staticmethod
    def build(bridge: VoiceBridge, engine: ConversationEngine, tts: Any = None) -> Any:
        from livekit.agents import Agent, llm

        class EngineLLM(llm.LLM):
            """A pipeline stand-in, never a brain.

            LiveKit's session refuses to run a turn without an LLM instance
            attached, but every reply here comes from the conversation
            engine: the agent's ``llm_node`` override answers each turn
            from the engine and never calls the model. If ``chat`` is ever
            reached, something has bypassed the engine, and failing loudly
            is the correct behaviour — this class must never invent speech.
            """

            @property
            def label(self) -> str:
                return "mwp-conversation-engine"

            @property
            def provider(self) -> str:
                return "my-work-pal"

            @property
            def model(self) -> str:
                return "conversation-engine"

            def chat(self, **kwargs: Any) -> Any:
                raise RuntimeError(
                    "the conversation engine is the brain; "
                    "no LLM generation is configured"
                )

        class MyWorkPalAgent(Agent):
            """The engine, plugged in at the pipeline's llm_node.

            llm_node is the one integration point every turn passes
            through — live STT turns and the framework's test runs alike:
            the latest owner message goes to the engine, and the engine's
            lines are yielded as the reply, so the session speaks exactly
            what the engine said and nothing else. A clear yes is handed
            to the gateway here (the worker's human-channel side); the
            engine itself never sees the gateway.
            """

            def __init__(self) -> None:
                super().__init__(
                    instructions=(
                        "You are the voice of My Work Pal. All replies come "
                        "from the conversation engine; never improvise an "
                        "action, a figure, or an approval."
                    ),
                    llm=EngineLLM(),
                    # WP82b-2a: a second business speaks in its own voice.
                    **({"tts": tts} if tts is not None else {}),
                )
                self._mwp_engine = engine
                self._mwp_bridge = bridge
                self._mwp_consumed: str | None = None

            async def on_enter(self) -> None:
                # WP61: an in-app owner is verified by their sign-in,
                # so the engine skips the "am I speaking with" step.
                result = self._mwp_engine.start(
                    owner_confirmed=bool(getattr(self._mwp_engine, "_in_app", False))
                )
                for line in result.say:
                    await self.session.say(line, allow_interruptions=True)

            async def llm_node(self, chat_ctx: Any, tools: Any, model_settings: Any):  # type: ignore[override]
                engine = self._mwp_engine
                latest = None
                for item in reversed(chat_ctx.items):
                    if getattr(item, "role", None) == "user":
                        latest = item
                        break
                if latest is None or latest.id == self._mwp_consumed:
                    return  # no new owner turn: nothing to answer
                self._mwp_consumed = latest.id
                result = engine.hear(latest.text_content or "")
                lines = list(result.say)
                for event in result.events:
                    if event.kind == "decision_made" and event.data.get("decision") == "clear_yes":
                        approved = self._mwp_bridge.gateway.confirm(
                            event.data["action_id"],
                            "clear_yes",
                            event.data.get("approver", engine.owner_name),
                        )
                        lines.extend(engine.on_approved(approved["id"]).say)
                for line in lines:
                    yield line

        return MyWorkPalAgent()


class _FreeAgent:
    """Factory kept separate so the module imports without livekit present."""

    @staticmethod
    def build(
        bridge: VoiceBridge,
        state: FreeCallState,
        *,
        assistant_name: str,
        business_name: str,
        owner_name: str,
        llm: Any,
        caller_verified: bool = True,
        morning_call: bool = False,
        in_app: bool = False,
        opening_style: str = DEFAULT_OPENING_STYLE,
        end_call: Any = None,
        name_business: bool = False,
        tts: Any = None,
        unlock_offered: bool = False,
        unlocked: bool = False,
    ) -> Any:
        from livekit.agents import Agent, function_tool

        request_end = end_call

        class MyWorkPalFreeAgent(Agent):
            """A real LLM converses; the bridge is its only reach.

            The tools delegate to FreeCallState (worker-side code). There
            is deliberately no approve tool: the gateway is reached only
            from the worker's transcription hook, which classifies the
            owner's actual words. ``llm`` is a LiveKit Inference model
            string in production, or a stand-in LLM in tests.
            """

            def __init__(self) -> None:
                super().__init__(
                    instructions=build_instructions(
                        assistant_name=assistant_name,
                        business_name=business_name,
                        owner_name=owner_name,
                        caller_verified=caller_verified,
                        morning_call=morning_call,
                        tz=_owner_tz(state),
                        in_app=in_app,
                        opening_style=opening_style,
                        root=_owner_root(state),
                        name_business=name_business,
                        unlock_offered=unlock_offered,
                        unlocked=unlocked,
                    ),
                    llm=llm,
                    # WP82b-2a: a second business speaks in its own voice.
                    **({"tts": tts} if tts is not None else {}),
                )
                self._mwp_state = state

            async def on_enter(self) -> None:
                if unlocked and caller_verified:
                    # WP82b-2b: the caller typed the call PIN; a fresh
                    # agent (no earlier chat) opens the owner's call.
                    await self.session.say(
                        unlocked_line(owner_name, business_name),
                        allow_interruptions=True,
                    )
                    self.session.generate_reply(
                        instructions="Read the brief now with the morning_brief tool."
                    )
                    return
                if unlock_offered and not caller_verified:
                    # WP82b-2b: a shared line opens locked. Nothing private.
                    await self.session.say(
                        opening_line(assistant_name, business_name),
                        allow_interruptions=True,
                    )
                    return
                if in_app and caller_verified:
                    # WP61: the owner opened the app and tapped to
                    # talk; they are verified by their sign-in.
                    await self.session.say(
                        app_greeting(assistant_name,
                                     business_name if name_business else None),
                        allow_interruptions=True
                    )
                    return
                if morning_call and caller_verified:
                    # The morning brief call (docs/morning-call-script.md):
                    # we rang the owner's own number, so the call opens
                    # with the greeting beat, not an identity check. The
                    # instructions carry the rest: one short exchange,
                    # then the brief in the script's order. The owner's
                    # opening preference (opening_style) decides whether
                    # the beat is there at all: "business" opens with a
                    # plain good morning and the brief follows.
                    await self.session.say(
                        morning_greeting(
                            owner_name, opening_style, assistant_name=assistant_name,
                            business_name=business_name if name_business else None),
                        allow_interruptions=True,
                    )
                    return
                await self.session.say(
                    f"Hello, this is {assistant_name}, your assistant "
                    f"from {business_name}.",
                    allow_interruptions=True,
                )
                if not caller_verified:
                    # Limited mode (WP22): no owner name to confirm,
                    # nothing about the business — just the offer to
                    # take a message.
                    await self.session.say(
                        "I can't share business details on this call, "
                        "but I can take a message for the owner.",
                        allow_interruptions=True,
                    )
                    return
                await self.session.say(
                    f"Am I speaking with {owner_name}?",
                    allow_interruptions=True,
                )

            @function_tool()
            async def leave_message(self, text: str) -> str:
                """Record a message for the owner. The one thing an unverified caller can do."""
                return self._mwp_state.leave_message(text)

            @function_tool()
            async def morning_brief(self) -> str:
                """Read today's morning brief: schedule, inbox highlights, and anything waiting."""
                # WP67b: building it reads the inbox and, when set up, the
                # owner's other apps; off the voice loop so audio never stalls.
                return await asyncio.to_thread(self._mwp_state.morning_brief)

            @function_tool()
            async def review_queue(self) -> str:
                """List the actions waiting in the review queue, with their ids."""
                return self._mwp_state.review_queue()

            @function_tool()
            async def propose_email(self, to: str, subject: str, body: str) -> str:
                """Propose an email. This queues it for approval; it does NOT send anything."""
                return self._mwp_state.propose_email(to, subject, body)

            @function_tool()
            async def find_files(self, words: str, kind: str = "") -> str:
                """Find a file in the owner's Google Drive by a word from its name. kind is 'sheet', 'doc' or empty. Reads only."""
                return self._mwp_state.find_files(words, kind)

            @function_tool()
            async def read_sheet(self, file_id: str) -> str:
                """Read a Google Sheet the find_files tool found, by its id. Reads only."""
                return self._mwp_state.read_sheet(file_id)

            @function_tool()
            async def read_doc(self, file_id: str) -> str:
                """Read a Google Doc the find_files tool found, by its id. Reads only."""
                return self._mwp_state.read_doc(file_id)

            @function_tool()
            async def propose_sheet_row(self, file_id: str, values: list[str]) -> str:
                """Propose adding one row to a Google Sheet found with find_files; values are the cells in column order. This queues it for approval; it does NOT change the sheet."""
                return self._mwp_state.propose_sheet_row(file_id, values)

            @function_tool()
            async def propose_doc(self, title: str, body: str) -> str:
                """Propose creating a Google Doc in the owner's Drive with this title and text. This queues it for approval; it does NOT create anything."""
                return self._mwp_state.propose_doc(title, body)

            @function_tool()
            async def propose_outlook_draft(self, to: str, subject: str, body: str) -> str:
                """Propose saving an email draft in the owner's Outlook. to is one exact address (look it up first). This queues it for approval; it saves and sends nothing."""
                return await asyncio.to_thread(self._mwp_state.propose_outlook_draft, to, subject, body)

            @function_tool()
            async def propose_deal_update(self, deal: str, stage: str = "", amount: str = "", close_date: str = "") -> str:
                """Propose changing one open HubSpot deal, by the deal's name: stage (a HubSpot stage name), amount (a number), close_date (YYYY-MM-DD); leave the others empty. This queues it for approval; it changes nothing."""
                return await asyncio.to_thread(self._mwp_state.propose_deal_update, deal, stage, amount, close_date)

            @function_tool()
            async def propose_invoice_send(self, customer: str, invoice_number: str = "") -> str:
                """Propose having QuickBooks email one unpaid invoice to the customer again, by the customer's name (and the invoice number if they have more than one). This queues it for approval; it sends nothing."""
                return await asyncio.to_thread(self._mwp_state.propose_invoice_send, customer, invoice_number)

            @function_tool()
            async def propose_invoice(self, customer: str, amount: str, due_date: str = "", description: str = "", item: str = "", note: str = "", more_lines: list[str] | None = None) -> str:
                """Propose a new QuickBooks invoice for one customer, by name: amount (the first line's amount, a number, not the total), due_date (YYYY-MM-DD; ask if the owner gave none), description (what the first line is for), item (a QuickBooks item name, only when asked which), note (the owner's own words on the invoice, if any), more_lines (only for an invoice with more than one line: one entry per extra line, written "amount | item | what it's for", item and what it's for may be empty; up to 10 lines in all). This queues it for approval; it creates and sends nothing."""
                return await asyncio.to_thread(self._mwp_state.propose_invoice, customer, amount, due_date, description, item, note, more_lines)

            @function_tool()
            async def propose_customer(self, name: str, email: str = "", company: str = "", phone: str = "") -> str:
                """Propose adding a new customer to QuickBooks: name as it should show there, and their email, company and phone if the owner gave them. Only when the owner says they're new. This queues it for approval; it adds nothing."""
                return await asyncio.to_thread(self._mwp_state.propose_customer, name, email, company, phone)

            @function_tool()
            async def propose_billing_email(self, action_id: str) -> str:
                """Only after the owner says yes to saving the address an invoice was just emailed to (the result offered it): action_id is that invoice email's action id. It saves that address as the customer's billing email in QuickBooks, never any other. This queues it for its own approval; it changes nothing. If the owner says no or moves on, don't call it and don't ask again."""
                return await asyncio.to_thread(self._mwp_state.propose_billing_email, action_id)

            @function_tool()
            async def propose_invoice_message(self, customer: str, message: str, invoice_number: str = "") -> str:
                """Propose putting the owner's message on one of a customer's unpaid QuickBooks invoices: customer, message (the owner's exact words, up to 1000 characters), invoice_number if they have more than one. The customer sees it on the invoice; it replaces any message there. This queues it for approval; it changes nothing and emails nothing."""
                return await asyncio.to_thread(self._mwp_state.propose_invoice_message, customer, message, invoice_number)

            @function_tool()
            async def propose_payment(self, customer: str, amount: str, invoice_number: str = "", paid_on: str = "", method: str = "") -> str:
                """Propose recording a payment a customer already made on one or more of their unpaid QuickBooks invoices: amount (a number), invoice_number (if they have more than one; for one payment covering several, every number, like "1050, 1051"), paid_on (YYYY-MM-DD, empty for today), method (check, cash, card, bank transfer). This queues it for approval; it records nothing and never charges a card."""
                return await asyncio.to_thread(self._mwp_state.propose_payment, customer, amount, invoice_number, paid_on, method)

            @function_tool()
            async def propose_deal_note(self, deal: str, note: str) -> str:
                """Propose adding a note to one open HubSpot deal, by the deal's name. This queues it for approval; it adds nothing."""
                return await asyncio.to_thread(self._mwp_state.propose_deal_note, deal, note)

            @function_tool()
            async def propose_deal_task(self, deal: str, task: str, due_date: str = "") -> str:
                """Propose a follow-up task on one open HubSpot deal. due_date is YYYY-MM-DD; if the owner gave none, ask first. This queues it for approval; it adds nothing."""
                return await asyncio.to_thread(self._mwp_state.propose_deal_task, deal, task, due_date)

            @function_tool()
            async def propose_new_contact(self, name: str, email: str, company: str = "", phone: str = "") -> str:
                """Propose adding a new contact to HubSpot (refused if that email is already there). This queues it for approval; it adds nothing."""
                return await asyncio.to_thread(self._mwp_state.propose_new_contact, name, email, company, phone)

            @function_tool()
            async def propose_new_deal(self, name: str, amount: str = "", close_date: str = "", stage: str = "") -> str:
                """Propose creating a new HubSpot deal. amount a number, close_date YYYY-MM-DD, stage one of the owner's HubSpot stage names (empty for the first stage). This queues it for approval; it creates nothing."""
                return await asyncio.to_thread(self._mwp_state.propose_new_deal, name, amount, close_date, stage)

            @function_tool()
            async def find_contact(self, name: str) -> str:
                """Look up a person's email address by name, from people the owner has emailed with. Reads only."""
                return self._mwp_state.find_contact(name)

            @function_tool()
            async def propose_calendar_invite(
                self,
                title: str,
                start: str,
                minutes: int = 30,
                guests: str = "",
                location: str = "",
                description: str = "",
            ) -> str:
                """Propose a meeting on the owner's calendar. start is the owner's local time as YYYY-MM-DDTHH:MM; for a weekday name, use the date listed for it in your instructions. guests is 'Name <address>' entries from find_contact, comma-separated, or empty. location only if the owner named a place. This queues it for approval; it does NOT book or send anything."""
                return self._mwp_state.propose_calendar_invite(
                    title, start, minutes, guests, location, description
                )

            @function_tool()
            async def read_back(self, action_id: str) -> str:
                """Get the exact read-back text for a waiting action, to speak before asking for a decision."""
                return self._mwp_state.read_back(action_id)

            @function_tool()
            async def execute_action(self, action_id: str) -> str:
                """Run an action the owner has approved after its read-back. Refuses if it is not approved."""
                return self._mwp_state.execute(action_id)

            @function_tool()
            async def cancel_action(self, action_id: str) -> str:
                """Cancel a waiting action so it can never be sent."""
                return self._mwp_state.cancel(action_id)

            @function_tool()
            async def audit_lookup(self, action_id: str) -> str:
                """Look up what the audit trail records for an action, to answer 'why did you do that?'."""
                return self._mwp_state.audit_lookup(action_id)

            @function_tool()
            async def note_tool_request(self, tool: str, task: str) -> str:
                """Call straight away when the owner asks for a tool WorkPal is not connected to: notes the request and shows it in the app (tool is its name; task is what they wanted done)."""
                return self._mwp_state.note_tool_request(tool, task)

            @function_tool()
            async def item_status(self, action_id: str) -> str:
                """Check an item's real state (waiting, approved, sent, booked or failed) before telling the caller where it stands."""
                return self._mwp_state.item_status(action_id)

            @function_tool()
            async def upcoming_meetings(self) -> str:
                """Today's and tomorrow's online meetings, with ids, and whether WorkPal takes notes in each. Reads only."""
                return self._mwp_state.upcoming_meetings()

            @function_tool()
            async def take_meeting_notes(self, meeting_id: str, about: str = "") -> str:
                """Have WorkPal's notes bot join one meeting, by its id from upcoming_meetings. Only when the owner asks. about: what the owner said the meeting is for, if they said, else empty."""
                return self._mwp_state.take_meeting_notes(meeting_id, about)

            @function_tool()
            async def hub_sources(self) -> str:
                """List what can be looked up in the owner's other apps (a sheet, the CRM, the books), each with a source id. Reads only."""
                # The hub is a network call: off the voice loop.
                return await asyncio.to_thread(self._mwp_state.hub_sources)

            @function_tool()
            async def hub_lookup(self, source: str, query: str = "") -> str:
                """Look something up in one of the owner's other apps. source: a source id from hub_sources. query: the owner's words (a name, a month), or empty. Reads only."""
                return await asyncio.to_thread(self._mwp_state.hub_lookup, source, query)

            @function_tool()
            async def brief_questions(self) -> str:
                """The owner's own morning-brief questions."""
                return await asyncio.to_thread(self._mwp_state.brief_questions)

            @function_tool()
            async def check_brief_question(self, question: str, source: str, query: str = "") -> str:
                """Try one morning-brief question now, before adding it. source: a source id from hub_sources. query: words to look for, when that source takes them, else empty."""
                # A read and one model turn: off the voice loop.
                return await asyncio.to_thread(self._mwp_state.check_brief_question, question, source, query)

            @function_tool()
            async def add_brief_question(self) -> str:
                """Add the brief question just read back, only after the owner's clear yes to it."""
                return await asyncio.to_thread(self._mwp_state.add_brief_question)

            @function_tool()
            async def switch_app_change(self, on: bool, app: str = "", change: str = "") -> str:
                """Turn one kind of change in a connected app on or off for this business, when the owner asks. app: quickbooks, hubspot or outlook. change: quickbooks (email invoices), quickbooks_records (new invoices and payments), quickbooks_messages (message on an invoice), quickbooks_customers (customer emails), hubspot (deal changes), hubspot_records (new notes, tasks, contacts, deals) or outlook (email drafts); empty if they didn't say which. on: true to turn on, false to turn off. Changes only what WorkPal may suggest; every change still waits for the owner's yes."""
                return await asyncio.to_thread(self._mwp_state.switch_app_change, app, change, on)

            @function_tool()
            async def apply_app_switch(self) -> str:
                """Turn off the kind of change just asked about, only after the owner's clear yes to that question. If they say no, call nothing."""
                return await asyncio.to_thread(self._mwp_state.apply_app_switch)

            @function_tool()
            async def set_up_routine(self, cadence: str = "", time: str = "", days: str = "", day_of_month: str = "") -> str:
                """Set up a standing invoice chase that only drafts reminders: cadence (daily, weekdays, weekly or monthly), time (24-hour HH:MM), days (weekday names, for weekly), day_of_month (1 to 28, for monthly). Returns a question to ask exactly; nothing changes until apply_routine after the owner's clear yes."""
                return await asyncio.to_thread(self._mwp_state.set_up_routine, cadence, time, days, day_of_month)

            @function_tool()
            async def change_routine(self, which: str = "", cadence: str = "", time: str = "", days: str = "", day_of_month: str = "") -> str:
                """Move one routine to a new schedule: which (the owner's words for it, like "Mondays at 9"), then the new cadence, time (HH:MM), days or day_of_month. Returns a question to ask exactly."""
                return await asyncio.to_thread(self._mwp_state.change_routine, which, cadence, time, days, day_of_month)

            @function_tool()
            async def remove_routine(self, which: str = "") -> str:
                """Remove one routine: which (the owner's words for it). Returns a question to ask exactly."""
                return await asyncio.to_thread(self._mwp_state.remove_routine, which)

            @function_tool()
            async def pause_routine(self, which: str = "") -> str:
                """Pause one routine now: which (the owner's words for it)."""
                return await asyncio.to_thread(self._mwp_state.pause_routine, which)

            @function_tool()
            async def resume_routine(self, which: str = "") -> str:
                """Resume one paused routine now: which (the owner's words for it)."""
                return await asyncio.to_thread(self._mwp_state.resume_routine, which)

            @function_tool()
            async def apply_routine(self) -> str:
                """Do the routine question just asked, only after the owner's clear yes to it. Sets up, moves or removes a routine; never approves or sends anything. If they say no, call nothing."""
                return await asyncio.to_thread(self._mwp_state.apply_routine)

            @function_tool()
            async def read_back_run(self, which: str = "") -> str:
                """Read back the reminders one routine run drafted, to send them all at once. Read its text word for word, then stop: the call itself hears the yes, asks for the PIN and sends. Never approves or sends anything itself."""
                return await asyncio.to_thread(self._mwp_state.read_back_run, which)

            @function_tool()
            async def remove_brief_question(self, question: str) -> str:
                """Remove one of the owner's brief questions, by their words."""
                return await asyncio.to_thread(self._mwp_state.remove_brief_question, question)

            @function_tool()
            async def search_meetings(self, question: str, person: str = "", since: str = "") -> str:
                """Search the owner's past meeting notes to answer what was said or decided. person: a name if the owner asked about someone, else empty. since: YYYY-MM-DD if the owner gave a time frame, else empty. Reads only."""
                return self._mwp_state.search_meetings(question, person, since)

            @function_tool()
            async def skip_meeting_notes(self, meeting_id: str) -> str:
                """Keep WorkPal's notes bot out of one meeting, by its id from upcoming_meetings."""
                return self._mwp_state.skip_meeting_notes(meeting_id)

            @function_tool()
            async def end_call(self) -> str:
                """End the call. Use it when the caller says goodbye, says they are done, or asks you to hang up. Then say one short goodbye; the line closes when you finish speaking."""
                # WP63: on the first live app call the owner said
                # goodbye and the call stayed open; nothing could end it.
                if request_end is None:
                    return "This call cannot be ended from here."
                request_end()
                return "The call ends as soon as you finish speaking. Say one short goodbye now, and nothing else."

        return MyWorkPalFreeAgent()


def _owner_root(state: Any) -> Any:
    """The business root from the call's bridge (WP79g: the prompt leaves
    out kinds of change the owner switched off), else None."""
    return getattr(getattr(state, "_bridge", None), "root", None)


def _owner_tz(state: Any) -> Any:
    """The owner's timezone from the call's bridge, else the default."""
    bridge = getattr(state, "_bridge", None)
    resolver = getattr(bridge, "owner_timezone", None)
    if resolver is None:
        return None
    try:
        return resolver()
    except Exception:  # noqa: BLE001 - the prompt falls back to the default
        return None


def outbound_wait_target(metadata: str | None) -> str | None:
    """The participant identity an outbound job must wait for, else None.

    ``place_outbound_call`` dispatches the agent with metadata
    ``{"direction": "outbound", "to": <number>, ...}`` and dials the SIP
    participant ``sip-<number>`` into the same room. Anything else —
    inbound dispatches, hand-made dispatches, malformed metadata — means
    there is nobody to wait for and the agent may speak at once.
    """
    if not metadata:
        return None
    try:
        meta = json.loads(metadata)
    except (TypeError, ValueError):
        return None
    if not isinstance(meta, dict) or meta.get("direction") != "outbound":
        return None
    to = meta.get("to")
    if not to:
        return None
    return f"sip-{to}"


def is_morning_brief_call(metadata: str | None) -> bool:
    """Whether a dispatch is the scheduler's morning brief call.

    ``place_outbound_call`` stamps the scheduler's reason into the
    dispatch metadata; the morning planner's reason is "scheduled
    morning brief". Only an outbound dispatch can be one — an inbound
    call is the owner calling in, not the morning call going out. The
    morning call follows the target script
    (docs/morning-call-script.md): greeting beat, brief in order, the
    named one-thing close.
    """
    if not metadata:
        return False
    try:
        meta = json.loads(metadata)
    except (TypeError, ValueError):
        return False
    if not isinstance(meta, dict) or meta.get("direction") != "outbound":
        return False
    return "morning" in str(meta.get("reason", "")).lower()


# ---------------------------------------------------------------------------
# The inbound caller check (WP22). The public inbound number is public:
# anyone can dial it, and before WP22 the only guard was a prompt line
# asking who was speaking. These pure helpers read the SIP caller's
# number from the room's participants and compare it with the owner's
# configured number (MWP_OWNER_PHONE); the conversation layers enforce
# the result as limited mode. Outbound calls ring the owner ourselves,
# so they are verified by construction. A caller whose number is
# missing or unmatched is unverified — the check fails closed.
# ---------------------------------------------------------------------------


def _number_digits(number: str | None) -> str:
    return "".join(ch for ch in (number or "") if ch.isdigit())


def phone_numbers_match(a: str | None, b: str | None) -> bool:
    """Same phone number, tolerating a country-code prefix difference.

    Exact digit equality, or — when both sides carry at least ten
    digits — equality of the last ten (the national number), so a
    caller ID presented without the country code still matches the
    owner's E.164 configuration. Anything shorter or emptier never
    matches.
    """
    da, db = _number_digits(a), _number_digits(b)
    if not da or not db:
        return False
    if da == db:
        return True
    return len(da) >= 10 and len(db) >= 10 and da[-10:] == db[-10:]


def inbound_caller_number(participants: Any) -> str | None:
    """The SIP caller's number from the room's participants, or None.

    LiveKit's inbound SIP participant carries ``sip.phoneNumber`` in
    its attributes; the participant identity (the number itself) is
    the fallback. WebRTC participants carry neither and yield None,
    which the check treats as unverified.
    """
    participants = list(participants or [])
    for participant in participants:
        attributes = getattr(participant, "attributes", None) or {}
        if isinstance(attributes, dict):
            number = attributes.get("sip.phoneNumber")
            if number:
                return str(number)
    for participant in participants:
        identity = str(getattr(participant, "identity", "") or "")
        digits = _number_digits(identity)
        if len(digits) >= 7 and all(
            ch.isdigit() or ch in "+ " for ch in identity.strip()
        ):
            return identity
    return None


def caller_is_verified(
    *, outbound: bool, caller_number: str | None, owner_phone: str
) -> bool:
    """Whether this call may hear business data and give approvals."""
    if outbound:
        return True
    return phone_numbers_match(caller_number, owner_phone)


def call_has_keypad(participants: Any, *, outbound: bool) -> bool:
    """Whether this call has a phone keypad for PIN entry (WP40).

    Outbound calls are dialled to a phone, so the keypad is there
    by construction. Inbound, a SIP participant (the phone path)
    carries ``sip.*`` attributes and a SIP participant kind; an
    in-app (WebRTC) participant carries neither, and that call has
    no keypad — a spoken PIN never counts (WP40), so its critical
    approvals are refused and pointed at the app.
    """
    if outbound:
        return True
    for participant in list(participants or []):
        attributes = getattr(participant, "attributes", None) or {}
        if isinstance(attributes, dict) and any(
            str(key).startswith("sip.") for key in attributes
        ):
            return True
        kind = getattr(participant, "kind", None)
        if str(getattr(kind, "name", kind)).upper() == "SIP":
            return True
    return False


# How long an outbound job waits for the callee to join before the
# job gives up (WP39). The dial path waits until answered before the
# participant is created, so a healthy call joins in seconds; the
# timeout exists for the calls that will never join — a dispatch
# whose dial failed after the job started, a carrier that dropped
# the leg — where waiting forever would strand the agent in an
# empty room until the job framework reaped it.
OUTBOUND_WAIT_TIMEOUT_SECONDS = 90.0


async def _await_callee(ctx: Any) -> bool:
    """On an outbound job, wait until the person called has joined.

    The dial path dispatches the agent first and dials second, so without
    this wait the agent starts the session and speaks its greeting into
    an empty room; the owner then picks up to silence or misses the
    opening entirely (build plan, section 2, cause 4). The SIP
    participant joins the room when the call is answered, so waiting for
    it is waiting for the answer. Inbound jobs return at once: the caller
    is already in the room when the agent is dispatched to them.

    Returns False when the wait times out (WP39): the callee is
    never joining, and the caller ends the job instead of speaking
    into an empty room.
    """
    identity = outbound_wait_target(getattr(ctx.job, "metadata", None))
    if identity is None:
        return True
    try:
        await asyncio.wait_for(
            ctx.wait_for_participant(identity=identity),
            timeout=OUTBOUND_WAIT_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError:
        logger.warning(
            "outbound job: callee %s did not join within %.0fs; ending the job",
            identity,
            OUTBOUND_WAIT_TIMEOUT_SECONDS,
        )
        return False
    return True


def _app_job_workspaces(metadata: Any) -> set[str]:
    """The workspace ids this worker would open for an app job."""
    meta = app_session_metadata(metadata) or {}
    ids: set[str] = set()
    registry = _business_registry()
    if registry is not None:
        record = registry.by_id(meta.get("business_id")) if meta.get("business_id") else None
        if record is not None:
            found = workspace_id(record.workspace_root)
            if found:
                ids.add(found)
        return ids
    found = workspace_id(resolve_workspace_dir())
    if found:
        ids.add(found)
    return ids


async def _request_fnc(req: Any) -> None:
    """Accept a job, unless it is an app call this worker must not answer.

    An app call minted for another workspace is rejected here, before
    the job starts, so LiveKit offers it to another worker. Several
    workers can share one LiveKit project and agent name, and only the
    one holding that workspace may answer. A room already answered once
    is rejected too: a join token replayed after the call ended would
    otherwise start a second call from the same room.
    Every other job is accepted exactly as before.
    """
    job = getattr(req, "job", None)
    metadata = getattr(job, "metadata", None)
    meta = app_session_metadata(metadata)
    if meta is not None:
        room = str(getattr(getattr(job, "room", None), "name", "") or "")
        if meta.get("workspace") not in _app_job_workspaces(metadata):
            logger.info("app call offered to the wrong worker; passing it on")
            await req.reject()
            return
        if not claim_app_room(room):
            logger.warning("app call room %s already answered; refused", room)
            await req.reject()
            return
    await req.accept()


async def _await_app_owner(ctx: Any) -> bool:
    """Wait for the app session's owner to join (WP61); False on timeout."""
    try:
        await asyncio.wait_for(
            ctx.wait_for_participant(identity=APP_IDENTITY),
            timeout=OWNER_JOIN_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError:
        logger.warning("app session: the owner did not join; closing the room")
        return False
    return True


async def _app_session_cap(
    ctx: Any,
    session: Any,
    *,
    warn_after: float = SESSION_WARNING_SECONDS,
    end_after: float = SESSION_CAP_SECONDS,
    sleep: Any = None,
    before_line: Any = None,
) -> None:
    """The thirty-minute safety cap on an app call (WP61).

    A spoken warning a minute before, then the closing line and the
    room is deleted. The cap keeps an app tab left open from running
    an agent (and its speech minutes) indefinitely.
    """
    sleep = sleep or asyncio.sleep
    await sleep(warn_after)
    if callable(before_line):
        before_line()
    try:
        await session.say(CAP_WARNING_LINE, allow_interruptions=True)
    except Exception:  # noqa: BLE001 - the session may already be gone
        return
    await sleep(max(0.0, end_after - warn_after))
    try:
        handle = session.say(CAP_END_LINE, allow_interruptions=False)
        if hasattr(handle, "wait_for_playout"):
            await handle.wait_for_playout()
        elif asyncio.iscoroutine(handle) or isinstance(handle, asyncio.Future):
            await handle
    except Exception:  # noqa: BLE001 - end the call regardless
        pass
    await _hang_up(ctx)


def call_context(metadata: str | None) -> dict[str, str]:
    """The dispatch metadata as a flat string dict (WP39).

    The scheduler driver stamps each outbound dispatch with its call
    context — ``call_kind`` (morning_brief / item_call /
    attention_batch / urgent), the item id(s) the call covers, and
    the morning attempt — so the worker that answers can record the
    call's outcome against the right planner entries. Anything
    malformed is an empty context: the call still works, only the
    outcome recording falls back to a plain log line.
    """
    if not metadata:
        return {}
    try:
        meta = json.loads(metadata)
    except (TypeError, ValueError):
        return {}
    if not isinstance(meta, dict):
        return {}
    return {str(k): str(v) for k, v in meta.items()}


def _outcome_planner(
    bridge: Any,
    business: BusinessRecord | None,
    *,
    owner_name: str,
    business_name: str,
    assistant_name: str,
) -> Any:
    """A planner over the same call log the scheduler driver uses.

    The worker records a voicemail outcome through the planner so
    the follow-up rule — the planner's own logic — schedules the
    one follow-up; that only works if both sides write to the same
    log with the same rules. The log path and rules therefore mirror
    scheduler_driver's builders exactly: the business's workspace
    log in registry mode, MWP_CALL_LOG_PATH or the default home
    path in single-business mode, and the workspace's call rules.
    """
    from .scheduler import CallLog, CallSettings, OutboundPlanner
    from .voice_config import resolve_call_rules

    if business is not None:
        log_path = Path(business.workspace_root) / "call-log.jsonl"
        timezone = business.timezone or "America/New_York"
        rules_kwargs = resolve_call_rules(
            business.call_rules_section()
        ).settings_kwargs()
    else:
        raw = (os.environ.get("MWP_CALL_LOG_PATH") or "").strip()
        log_path = (
            Path(raw) if raw else Path.home() / ".myworkpal" / "call-log.jsonl"
        )
        timezone = (os.environ.get("MWP_TIMEZONE") or "").strip() or "America/New_York"
        from .scheduler_driver import _workspace_call_rules

        rules_kwargs = _workspace_call_rules(bridge).settings_kwargs()
    settings = CallSettings(
        owner_name=owner_name,
        business_name=business_name,
        assistant_name=assistant_name,
        timezone=timezone,
        **rules_kwargs,
    )
    return OutboundPlanner(settings, CallLog(log_path))


def _record_voicemail_outcome(
    ctx: Any,
    *,
    bridge: Any,
    business: BusinessRecord | None,
    owner_name: str,
    business_name: str,
    assistant_name: str,
) -> None:
    """Record this call's attempt as voicemail, through the planner.

    The outcome entries carry the room as ``call_ref`` — the same
    ref the driver recorded its SIP-layer outcome under — so the
    pair counts as ONE attempt (CallLog.count_item_attempts) and
    the planner schedules exactly one follow-up. For the morning
    brief the no-answer outcome feeds the retry rule, whose
    derivation in the driver reads the last outcome in the log.
    Never raises: a recording failure is logged and the call still
    ends cleanly.
    """
    try:
        planner = _outcome_planner(
            bridge,
            business,
            owner_name=owner_name,
            business_name=business_name,
            assistant_name=assistant_name,
        )
        from datetime import datetime

        now = datetime.now(planner.settings.tz)
        context = call_context(getattr(ctx.job, "metadata", None))
        room = str(getattr(getattr(ctx, "room", None), "name", "") or "") or None
        kind = context.get("call_kind")
        if kind == "morning_brief":
            try:
                attempt = int(context.get("attempt") or 0)
            except ValueError:
                attempt = 0
            planner.record_morning_outcome(now, answered=False, attempt=attempt)
        elif kind == "attention_batch":
            item_ids = [
                i for i in (context.get("item_ids") or "").split(",") if i
            ]
            for item_id in item_ids:
                planner.record_item_call_outcome(
                    now, item_id, outcome="voicemail", call_ref=room
                )
            if not item_ids:
                planner.log.append(
                    "call", "voicemail", "answering machine detected", now
                )
        elif kind == "item_call" or context.get("item_id"):
            planner.record_item_call_outcome(
                now,
                context.get("item_id", ""),
                outcome="voicemail",
                call_ref=room,
            )
        elif kind == "urgent":
            extra = (
                {"item_id": context["item_id"]} if context.get("item_id") else {}
            )
            planner.log.append(
                "urgent", "voicemail", "answering machine detected", now, **extra
            )
        else:
            planner.log.append(
                "call", "voicemail", "answering machine detected", now
            )
    except Exception:
        logger.exception("voicemail outcome could not be recorded; the call still ends")


OWNER_ENDED_REASON = "caller_said_goodbye"


async def _end_after_goodbye(
    session: Any,
    hang_up: Any,
    *,
    sleep: Any = None,
    max_wait: float = 15.0,
    poll: float = 0.25,
) -> None:
    """Hang up once WorkPal has finished its goodbye (WP63).

    The goodbye is spoken after the end_call tool returns, so this waits
    for it to start, then for the agent to be quiet for two checks in a
    row, and never longer than ``max_wait``: a goodbye that never comes
    still ends the call.
    """
    sleep = sleep or asyncio.sleep
    await sleep(1.0)
    waited, quiet = 1.0, 0
    while waited < max_wait:
        state = str(getattr(session, "agent_state", "listening") or "listening")
        quiet = quiet + 1 if state in ("listening", "idle") else 0
        if quiet >= 2:
            break
        await sleep(poll)
        waited += poll
    await hang_up()


async def _hang_up(ctx: Any) -> None:
    """End the call: delete the room (which drops every leg), then shut down."""
    try:
        from livekit import api

        await ctx.api.room.delete_room(
            api.DeleteRoomRequest(room=str(ctx.room.name))
        )
    except Exception:
        pass  # the shutdown below still ends the job; the room reaps itself
    try:
        ctx.shutdown()
    except Exception:
        pass


async def _screen_outbound(
    ctx: Any,
    session: Any,
    *,
    bridge: Any,
    business: BusinessRecord | None,
    owner_name: str,
    business_name: str,
    assistant_name: str,
) -> None:
    """WP39: run answering-machine detection on an outbound call.

    On a machine verdict: the planner's fixed generic voicemail is
    spoken, the attempt is recorded as voicemail, and the call ends.
    Anything else returns silently and the conversation proceeds.
    A failure anywhere in the screen is contained: the call is
    worth more than the detection.
    """
    try:
        from .amd import screen_outbound_call

        planner = _outcome_planner(
            bridge,
            business,
            owner_name=owner_name,
            business_name=business_name,
            assistant_name=assistant_name,
        )

        async def _say(line: str) -> None:
            await session.say(line, allow_interruptions=False)

        def _record() -> None:
            _record_voicemail_outcome(
                ctx,
                bridge=bridge,
                business=business,
                owner_name=owner_name,
                business_name=business_name,
                assistant_name=assistant_name,
            )

        outcome = await screen_outbound_call(
            session,
            participant_identity=outbound_wait_target(
                getattr(ctx.job, "metadata", None)
            ),
            voicemail_text=planner.voicemail_message(),
            say=_say,
            record_voicemail=_record,
        )
        if outcome == "voicemail":
            await _hang_up(ctx)
    except Exception:
        logger.exception("amd screen failed; the call proceeds without it")


async def _entrypoint(ctx: Any) -> None:
    from livekit import agents
    from livekit.agents import AgentSession

    session_kwargs: dict[str, Any] = {}
    # WP61: an in-app call is known from its dispatch metadata. It is
    # an open line like a phone call, so it shares the phone's turn
    # handling; what differs is who it is (verified by sign-in) and
    # that it has no keypad.
    app_meta = app_session_metadata(getattr(ctx.job, "metadata", None))
    # Turn timing (WP19): how long the session waits before answering,
    # and how quickly it yields when the owner speaks. The framework
    # defaults were the robotic pause and the talking-over of the live
    # tests; the tuned values live in voice_config.resolve_turn_timing.
    session_kwargs["turn_handling"] = resolve_turn_timing().session_turn_handling()
    # Quiet calls (docs/idle-call-handling.md): the session marks the
    # caller away after this much silence on both sides; the IdleWatch
    # below turns that into a reminder, then a wrap-up.
    idle_timing = resolve_idle_timing()
    session_kwargs["user_away_timeout"] = idle_timing.reminder_after
    # Hosted inference speech (the dial's fast setting) when configured.
    if os.environ.get("MWP_STT_MODEL"):
        session_kwargs["stt"] = os.environ["MWP_STT_MODEL"]
    # The speaking voice (WP31): the environment's MWP_TTS_* wins, then
    # the workspace config's assistant.voice — the owner's own choice,
    # written by the app's Settings through the workspace API. The
    # config is in hand before the session is built only in
    # single-business workspace mode, where the bridge is the process's
    # one cached bridge (built at startup in main()); in registry mode
    # the call's business is not known until the room is joined, so the
    # environment alone decides there, as it did before WP31.
    tts_config = None
    if resolve_business_registry() is None and resolve_workspace_dir() is not None:
        tts_config = _build_bridge().config
    tts = resolve_tts(config=tts_config)
    if tts is not None:
        session_kwargs["tts"] = tts
    try:
        from livekit.plugins import silero

        session_kwargs["vad"] = silero.VAD.load()
    except Exception:
        pass  # VAD is an enhancement; the session still runs without it.
    session = AgentSession(**session_kwargs)
    await ctx.connect()
    if app_meta is not None:
        # WP61: wait for the signed-in owner (the token's identity)
        # to be in the room, then check the room really is theirs.
        # Anything else closes the room: no limited-mode fallback,
        # because nobody but the owner can hold an app token.
        if not await _await_app_owner(ctx):
            await _hang_up(ctx)
            return
    elif not await _await_callee(ctx):
        return  # the callee never joined; nobody to talk to
    job_metadata = getattr(ctx.job, "metadata", None)
    is_outbound = outbound_wait_target(job_metadata) is not None
    # The morning brief call follows the target script
    # (docs/morning-call-script.md) in either conversation mode.
    morning_call = is_outbound and is_morning_brief_call(job_metadata)
    room_participants: list[Any] = []
    room = getattr(ctx, "room", None)
    if room is not None:
        room_participants = list(
            (getattr(room, "remote_participants", None) or {}).values()
        )
    caller_number = (
        None
        if (is_outbound or app_meta is not None)
        else inbound_caller_number(room_participants)
    )
    # Routing (WP23): with a business registry configured, this call
    # belongs to the business whose number was dialled (inbound) or
    # whose driver placed it (outbound). That business's workspace is
    # the call's workspace, and its owner phone is what the caller
    # check compares against. An inbound call to a number with no
    # registered business opens nothing: the attempt is already in the
    # central routing log (resolve_inbound_route), and the caller
    # hears the neutral not-in-service line before the call ends.
    # Without a registry, the single business from the environment is
    # the call's business, exactly as WP22 left it.
    registry = _business_registry()
    business: BusinessRecord | None = None
    strict = _multi_business_on()
    if registry is not None:
        business = route_call(
            registry,
            is_outbound=is_outbound,
            participants=room_participants,
            metadata=job_metadata,
            caller_number=caller_number,
            strict=strict,
        )
        if is_outbound and business is None and strict:
            await _hang_up(ctx)
            return
        if not is_outbound:
            if business is None:
                if app_meta is not None:
                    await _hang_up(ctx)
                    return
                await _speak_not_in_service(
                    ctx, session,
                    unrouted_line(inbound_dialed_number(room_participants, job_metadata)))
                return
    # WP61: an app call is accepted only when it was minted for the
    # workspace this worker opens for it, and the room's owner is the
    # app participant (not a phone leg). Anything else closes the
    # room: no limited-mode fallback, because no caller is on a phone.
    in_app = False
    if app_meta is not None:
        own_root = (
            business.workspace_root if business is not None else resolve_workspace_dir()
        )
        refusal = app_session_refusal(
            job_metadata, room_participants, own_workspace=workspace_id(own_root)
        )
        if refusal is not None:
            logger.warning("app call refused: %s", refusal)
            await _hang_up(ctx)
            return
        in_app = True
    if business is not None:
        bridge = _bridge_for_business(business)
        assistant_name = business.assistant_name or "Pal"
        business_name = business.business_name
        owner_name = business.owner_name or "the owner"
        owner_phone = business.owner_phone
    else:
        bridge = _build_bridge()
        # WP31: the name the owner set in the app (the workspace
        # config's assistant.name, via the workspace API) is the name
        # the assistant answers to; MWP_ASSISTANT_NAME still wins.
        assistant_name = resolve_assistant_name(config=bridge.config)
        business_name = os.environ.get("MWP_BUSINESS_NAME", "Sample Co")
        owner_name = os.environ.get("MWP_OWNER_NAME", "the owner")
        owner_phone = resolve_owner_phone()
    # The owner's call-opening preference, resolved from this call's
    # workspace config (assistant.opening_style in its company.yaml —
    # the same file the app Settings write lands in, mirrored live),
    # so a change in Settings is the next call's opening with no
    # restart. Both conversation modes honour it.
    opening_style = resolve_opening_style(config=bridge.config)
    # The PIN gate for critical approvals (WP19): built here, on the
    # worker's human-channel side, through the bridge — which wires its
    # audit road and, on a real workspace, the persistent attempt store,
    # so failed PIN attempts and holds survive across calls (WP22).
    # With no PIN configured it is the not-configured gate: critical
    # approvals are refused on the call and left for the app, with the
    # refusal audit-logged (WP40). WP44: the hash is the effective one
    # for THIS call's business — the deployment's MWP_OWNER_PIN_HASH
    # override first, then the business's own provisioned workspace
    # hash (owner.pin_hash in its company.yaml), so a PIN the owner
    # set in the setup wizard is the PIN the call judges against.
    pin_gate = bridge.make_pin_gate(
        resolve_effective_pin_hash(call_env_for(business, strict=strict), bridge.config)
    )
    # WP82b: with two or more businesses on the owner's phone, the
    # call says which business it is for.
    name_business = strict and shared_owner_phone(registry, business)
    # WP82b-2a: the session's voice was chosen from this deployment's
    # environment before the call was routed; another business speaks
    # in its own.
    agent_tts = call_tts_for(business, bridge.config, strict=strict,
                             session_tts=session_kwargs.get("tts"))
    # The caller check (WP22): outbound jobs ring the owner ourselves
    # (verified by construction); inbound jobs are verified only when
    # the SIP caller's number matches the owner number — in registry
    # mode, the routed business's owner number.
    caller_verified = in_app or caller_is_verified(
        outbound=is_outbound,
        caller_number=caller_number,
        owner_phone=owner_phone,
    )
    # The keypad check (WP40): a phone call (outbound, or inbound
    # over SIP) has DTMF for the PIN step; an in-app call does not,
    # and a spoken PIN never counts — so a keypad-less call cannot
    # approve a critical item at all.
    keypad_available = False if in_app else call_has_keypad(
        room_participants, outbound=is_outbound
    )
    # WP82b-2b: calling in on a line two or more businesses share. Caller
    # ID can't say who is calling, so the call opens locked: nothing
    # private until this business's call PIN is typed on the keypad.
    unlock: CallUnlockSession | None
    caller_verified, unlock, unlock_paused_line = call_unlock.for_call(
        in_app=in_app, is_outbound=is_outbound, business=business, registry=registry,
        registry_path=resolve_business_registry(), multi_business=strict,
        pin_gate=pin_gate, owner_name=owner_name, business_name=business_name,
        keypad=keypad_available, caller_verified=caller_verified,
    )
    logger.info(
        "call opened: channel=%s verified=%s keypad=%s",
        "app" if in_app else ("outbound" if is_outbound else "phone"),
        caller_verified,
        keypad_available,
    )
    # The read-back delivery sink (WP22): whichever conversation layer
    # this call runs, it exposes note_spoken; the hook below feeds it
    # the session's own record of each assistant turn, so a read-back
    # counts as delivered only when its turn completed uninterrupted.
    delivery_sink: Any = None
    if resolve_conversation_mode() == "free":
        state = FreeCallState(
            bridge,
            owner_name=owner_name,
            pin_gate=pin_gate,
            caller_verified=caller_verified,
            caller_number=caller_number,
            keypad_available=keypad_available,
            in_app=in_app,
        )
        state.unlock_pending = unlock is not None
        delivery_sink = state

        def _on_owner_words(event: Any) -> None:
            # The one road from speech to the gateway in free mode: the
            # owner's own transcribed words, classified by worker code.
            if getattr(event, "is_final", False):
                state.note_owner_utterance(event.transcript)
                _speak_announcements()

        session.on("user_input_transcribed", _on_owner_words)
        agent = _FreeAgent.build(
            bridge,
            state,
            assistant_name=assistant_name,
            business_name=business_name,
            owner_name=owner_name,
            llm=resolve_llm_model(),
            caller_verified=caller_verified,
            morning_call=morning_call,
            in_app=in_app,
            opening_style=opening_style,
            end_call=lambda: _request_end(),
            name_business=name_business,
            tts=agent_tts,
            unlock_offered=unlock is not None,
        )
    else:
        engine = ConversationEngine(
            bridge,
            assistant_name=assistant_name,
            business_name=business_name,
            owner_name=owner_name,
            pin_gate=pin_gate,
            caller_verified=caller_verified,
            caller_number=caller_number,
            morning_call=morning_call,
            keypad_available=keypad_available,
            in_app=in_app,
            opening_style=opening_style,
            name_business=name_business,
            unlock_offered=unlock is not None,
        )
        delivery_sink = engine
        agent = _EngineAgent.build(bridge, engine, tts=agent_tts)

    def _on_conversation_item(event: Any) -> None:
        # The delivery signal for the read-back gate: an assistant chat
        # item the session committed, carrying the read-back's
        # recipient + subject, not flagged interrupted. Anything else
        # (the owner's items, partial turns, barged-in speech) marks
        # nothing — a yes can never deliver its own read-back.
        item = getattr(event, "item", None)
        if item is None or getattr(item, "role", None) != "assistant":
            return
        if delivery_sink is not None:
            delivery_sink.note_spoken(
                getattr(item, "text_content", "") or "",
                interrupted=bool(getattr(item, "interrupted", False)),
            )

    session.on("conversation_item_added", _on_conversation_item)

    # Keypad PIN entry (WP22): on SIP calls the room emits
    # sip_dtmf_received with each keypad digit. Digits are collected
    # only while a PIN step is open, submitted on '#', and judged by
    # the gate through the conversation layer's keypad path — they
    # never become speech, never enter a transcript, and are never
    # logged. On non-SIP calls the event simply never fires.
    dtmf_buffer = DtmfPinBuffer()
    # WP79e-1b-2: the buffer starts empty for every new PIN step, so digits
    # typed for one step can never complete another.
    dtmf_step: list[Any] = [None]

    def _speak_announcements() -> None:
        # Lines the call itself must say (the batch's PIN prompt, a held
        # batch, a wrong PIN): fixed words from worker code, never the model.
        take = getattr(delivery_sink, "take_announcements", None)
        if not callable(take):
            return
        for line in take():
            session.say(line, allow_interruptions=True)

    batch_tasks: set[Any] = set()

    async def _batch_entry(digits: str) -> None:
        # WP79e-1b-2: the batch's PIN, approve and send run off the call's
        # audio thread (they take the routines lock and sign each draft).
        try:
            await asyncio.to_thread(delivery_sink.note_pin_entry, digits)
            _speak_announcements()
            if delivery_sink.batch_ready():
                line = await asyncio.to_thread(delivery_sink.send_batch)
                if line:
                    session.say(line, allow_interruptions=True)
        except Exception:  # noqa: BLE001 - logged; the drafts' states stay true
            logger.exception("batch PIN entry failed")

    def _start_batch_entry(digits: str) -> None:
        task = asyncio.ensure_future(_batch_entry(digits))
        batch_tasks.add(task)
        task.add_done_callback(batch_tasks.discard)

    async def _speak_engine_result(result: Any) -> None:
        """Speak a scripted-engine result produced off the llm_node path.

        Mirrors the agent's llm_node gateway handling: a completed
        clear-yes decision is handed to the gateway here, on the
        worker's human-channel side, and the outcome is spoken.
        """
        lines = list(result.say)
        for event in result.events:
            if event.kind == "decision_made" and event.data.get("decision") == "clear_yes":
                try:
                    approved = bridge.gateway.confirm(
                        event.data["action_id"],
                        "clear_yes",
                        event.data.get("approver", delivery_sink.owner_name),
                    )
                except Exception:
                    lines.append("That approval did not go through, so nothing was sent.")
                    continue
                lines.extend(delivery_sink.on_approved(approved["id"]).say)
        for line in lines:
            await session.say(line, allow_interruptions=True)

    unlock_busy = [False]
    unlock_keyed = [False]

    async def _unlock_entry(digits: str) -> None:
        # WP82b-2b: judged off the audio thread (a file lock and a PIN hash).
        try:
            outcome, line = await asyncio.to_thread(unlock.enter, digits)
            if outcome == "ok":
                if isinstance(delivery_sink, FreeCallState):
                    # Flag first, then a fresh agent with no earlier chat.
                    delivery_sink.unlock()
                    session.update_agent(_FreeAgent.build(
                        bridge, delivery_sink,
                        assistant_name=assistant_name, business_name=business_name,
                        owner_name=owner_name, llm=resolve_llm_model(),
                        caller_verified=True, in_app=False,
                        opening_style=opening_style, end_call=lambda: _request_end(),
                        name_business=name_business, tts=agent_tts, unlocked=True,
                    ))
                else:
                    await _speak_engine_result(delivery_sink.unlock())
            elif line:
                session.say(line, allow_interruptions=True)
        except Exception:  # noqa: BLE001 - logged; the call stays locked
            logger.exception("call unlock failed")
        finally:
            dtmf_buffer.reset()
            unlock_busy[0] = False

    def _on_dtmf(dtmf: Any) -> None:
        digit = getattr(dtmf, "digit", "") or ""
        if not digit or delivery_sink is None:
            return
        # Typing the PIN is the caller at work, not a quiet line.
        reset = getattr(session, "reset_away_timer", None)
        if callable(reset):
            reset()
        if call_unlock.keypad_route(unlock, dtmf_step[0]) is not None:
            # WP82b-2b: while the call is locked, the keypad is the unlock
            # and nothing else (its own step id, never an action's).
            unlock_keyed[0] = True
            if dtmf_step[0] != call_unlock.UNLOCK_STEP:
                dtmf_buffer.reset()
                dtmf_step[0] = call_unlock.UNLOCK_STEP
            if unlock_busy[0]:
                return
            submitted = dtmf_buffer.feed(digit)
            if submitted is not None:
                unlock_busy[0] = True
                task = asyncio.ensure_future(_unlock_entry(submitted))
                batch_tasks.add(task)
                task.add_done_callback(batch_tasks.discard)
            return
        if isinstance(delivery_sink, FreeCallState):
            step = delivery_sink.pin_pending_id
            if step != dtmf_step[0]:
                dtmf_buffer.reset()
                dtmf_step[0] = step
            if step is None:
                return
            submitted = dtmf_buffer.feed(digit)
            if submitted is not None:
                if str(step).startswith("run:"):
                    _start_batch_entry(submitted)
                else:
                    delivery_sink.note_pin_entry(submitted)
        else:
            if getattr(delivery_sink, "state", "") != "await_pin":
                return
            submitted = dtmf_buffer.feed(digit)
            if submitted is not None:
                asyncio.ensure_future(
                    _speak_engine_result(delivery_sink.hear_pin(submitted))
                )

    ctx.room.on("sip_dtmf_received", _on_dtmf)

    # Quiet calls, every channel: a reminder after the silence, then a
    # polite wrap-up, recorded in the audit trail, and the call ends.
    channel = "app" if in_app else ("outbound" if is_outbound else "phone")

    def _void_readback() -> None:
        # The reminder (and the cap warning) is a question of its own: a
        # yes after it must never approve the item read back before it.
        forget = getattr(delivery_sink, "forget_readback_delivery", None)
        if callable(forget):
            forget()

    async def _say_and_wait(line: str) -> None:
        _void_readback()
        handle = session.say(line, allow_interruptions=True)
        wait = getattr(handle, "wait_for_playout", None)
        if callable(wait):
            await wait()

    idle = IdleWatch(
        say=_say_and_wait,
        record=lambda reason: bridge.note_call_event(channel, reason),
        hang_up=lambda: _hang_up(ctx),
        timing=idle_timing,
    )

    def _on_user_state(event: Any) -> None:
        idle.on_user_state(str(getattr(event, "new_state", "") or ""))

    session.on("user_state_changed", _on_user_state)
    background: list[Any] = []
    ending: list[Any] = []

    async def _wait_quiet() -> None:
        # Never talk over WorkPal or the caller: wait for a quiet line,
        # but never longer than ten seconds.
        for _ in range(40):
            if str(getattr(session, "agent_state", "listening")) in ("listening", "idle"):
                return
            await asyncio.sleep(0.25)

    def _request_end() -> None:
        # Asked by the conversation (the caller said goodbye): once.
        if ending:
            return
        idle.cancel()
        try:
            bridge.note_call_event(channel, OWNER_ENDED_REASON)
        except Exception:  # noqa: BLE001 - the audit line never keeps a call open
            logger.warning("call end: audit record failed", exc_info=True)
        ending.append(
            asyncio.ensure_future(_end_after_goodbye(session, lambda: _hang_up(ctx)))
        )

    async def _stop_background(*_: Any) -> None:
        idle.cancel()
        for task in background:
            if not task.done():
                task.cancel()

    add_shutdown = getattr(ctx, "add_shutdown_callback", None)
    if callable(add_shutdown):
        add_shutdown(_stop_background)
    if in_app:
        # WP61: the call ends when the owner leaves the room (End
        # call, a closed tab), and at the safety cap.
        def _on_participant_left(participant: Any) -> None:
            if str(getattr(participant, "identity", "") or "") == APP_IDENTITY:
                asyncio.ensure_future(_hang_up(ctx))

        ctx.room.on("participant_disconnected", _on_participant_left)

        # A muted owner is not a quiet line: they muted on purpose
        # (talking to a customer, say), so the silence does not count.
        def _owner_mic(muted: bool) -> Any:
            def _handler(participant: Any, publication: Any) -> None:
                if str(getattr(participant, "identity", "") or "") == APP_IDENTITY:
                    idle.set_paused(muted)
                    reset = getattr(session, "reset_away_timer", None)
                    if not muted and callable(reset):
                        # Back from mute: the quiet stretch starts now.
                        reset()

            return _handler

        ctx.room.on("track_muted", _owner_mic(True))
        ctx.room.on("track_unmuted", _owner_mic(False))
    if unlock is not None:
        unlock_heard = [False]

        def _on_locked_words(event: Any) -> None:
            if unlock.pending:
                unlock_heard[0] = True
                unlock.heard_talk(bool(getattr(event, "is_final", False)))

        session.on("user_input_transcribed", _on_locked_words)
    await session.start(agent, room=ctx.room)
    if unlock is not None:
        if unlock_paused_line:
            session.say(unlock_paused_line, allow_interruptions=True)
        else:
            async def _unlock_reminder() -> None:
                # Once, about 10 seconds in, if nothing was typed or said.
                await asyncio.sleep(call_unlock.REMINDER_SECONDS)
                if (unlock.pending and not unlock.paused
                        and not unlock_keyed[0] and not unlock_heard[0]):
                    session.say(call_unlock.REMINDER_LINE, allow_interruptions=True)

            reminder = asyncio.ensure_future(_unlock_reminder())
            batch_tasks.add(reminder)
            reminder.add_done_callback(batch_tasks.discard)
    if isinstance(delivery_sink, FreeCallState):
        # WP63: when an item discussed on this call goes through or
        # fails (in the app, or on the call), the call says so.
        watch = ItemWatch(
            ids=lambda: [
                i for i in delivery_sink.discussed_ids
                if i not in delivery_sink.run_on_call
            ],
            status_of=bridge.action_status,
            say=_say_and_wait,
            wait_quiet=_wait_quiet,
        )
        background.append(asyncio.ensure_future(watch.run()))
    if in_app:
        background.append(
            asyncio.ensure_future(
                _app_session_cap(ctx, session, before_line=_void_readback)
            )
        )
    if is_outbound:
        # WP39: answering-machine detection, before the conversation
        # gets going. On a machine verdict the generic voicemail is
        # left, the attempt is recorded as voicemail through the
        # planner (the one follow-up follows from that), and the
        # call ends. On a human or unknown verdict this returns
        # without touching anything and the call proceeds.
        await _screen_outbound(
            ctx,
            session,
            bridge=bridge,
            business=business,
            owner_name=owner_name,
            business_name=business_name,
            assistant_name=assistant_name,
        )


# ---------------------------------------------------------------------------
# Outbound calling (WP7): the telephony half of the scheduler's decisions.
#
# The scheduler (scheduler.py) decides place / hold / stop and never dials.
# The functions below are the other half: given a decision to place, they
# ring the owner's phone through the LiveKit SIP API and put this worker's
# agent ("my-work-pal") in the room, so the call that answers is the same
# assistant as an inbound call. Nothing here decides *whether* to call;
# the worker dials only when told. The manual trigger is dial.py
# (``python -m mwp_voice.dial``); a scheduler driver can call the same
# place_outbound_call when it consumes a "place" decision.
# ---------------------------------------------------------------------------

AGENT_NAME = APP_AGENT_NAME  # defined once, in app_voice (WP61)

NOT_PROVISIONED_MESSAGE = (
    "outbound telephony is not provisioned: set MWP_OUTBOUND_TRUNK_ID, "
    "or the carrier SIP settings (MWP_SIP_TRUNK_ADDRESS, MWP_SIP_USERNAME, "
    "MWP_SIP_PASSWORD, MWP_CALLER_ID)"
)


async def ensure_outbound_trunk(lk: Any, config: OutboundConfig) -> str:
    """Return the outbound trunk id, creating the trunk if configured to.

    With ``MWP_OUTBOUND_TRUNK_ID`` set, that trunk is used as-is and no
    API call is made. With the carrier SIP settings, the trunk the worker
    created on an earlier start is reused (matched by name,
    ``OUTBOUND_TRUNK_NAME``); only the first start creates it.
    """
    if config.trunk_id:
        return config.trunk_id
    from livekit import api

    existing = await lk.sip.list_sip_outbound_trunk(
        api.ListSIPOutboundTrunkRequest()
    )
    for trunk in existing.items:
        if trunk.name == OUTBOUND_TRUNK_NAME:
            return trunk.sip_trunk_id
    created = await lk.sip.create_sip_outbound_trunk(
        api.CreateSIPOutboundTrunkRequest(
            trunk=api.SIPOutboundTrunkInfo(
                name=OUTBOUND_TRUNK_NAME,
                address=config.address,
                numbers=[config.caller_id],
                auth_username=config.username,
                auth_password=config.password,
            )
        )
    )
    return created.sip_trunk_id


async def place_outbound_call_async(
    to_number: str,
    *,
    reason: str = "",
    config: OutboundConfig | None = None,
    lk: Any = None,
    caller_id: str | None = None,
    business_id: str | None = None,
    metadata: dict[str, str] | None = None,
) -> dict[str, str]:
    """Place one outbound call and put the agent in its room.

    ``to_number`` is the number to ring (E.164). ``reason`` is the
    scheduler's reason for the call (morning brief, urgent, a retry); it
    travels in the dispatch metadata and is never a decision made here.
    Waits until the callee answers, so the caller learns the outcome.
    Returns the room, trunk and participant identifiers for the call log.

    WP23: ``caller_id`` overrides the from-number presented for this
    one call (the SIP participant's ``sip_number``) — in registry mode
    that is the calling business's own number, so the owner sees their
    own business line calling, not a shared pilot number. The trunk
    itself is still the configured one; the carrier account must allow
    the trunk to send from the business's number. ``business_id``
    rides in the dispatch metadata so the worker that answers opens
    the same business's workspace.

    WP39: ``metadata`` carries the scheduler's call context —
    call_kind, the item id(s) the call covers, the morning attempt —
    into the dispatch metadata, where the answering worker reads it
    to record the call's outcome (the voicemail path). And a failed
    dial now deletes the dispatch it created before the error
    propagates: without the cleanup the agent job starts anyway,
    waits for a participant that will never join, and hangs in an
    empty room. The cleanup is best-effort (a dispatch that cannot
    be deleted is still bounded by the job's participant-wait
    timeout) and never masks the dial's own error.
    """
    config = resolve_outbound_config() if config is None else config
    if not config.provisioned:
        raise RuntimeError(NOT_PROVISIONED_MESSAGE)
    refusal = outbound_refusal(to_number, business_id, registry=_business_registry(),
                               strict=_multi_business_on())
    if refusal is not None:
        raise OutboundRefused(
            "outbound call refused before dialling: "
            + {"unknown_business": "the business id names no business",
               "registry_unreadable": "the business registry can't be read",
               "business_mismatch": "that number isn't this business's owner phone",
               }.get(refusal, "this phone belongs to more than one business; name the business"))
    # WP82c-4b: a call for a named business goes out from that business's
    # honest number (its own, the calling line, or, for this deployment's
    # own business, the trunk's), whatever the caller passed: never a pool
    # number Telnyx doesn't own, never the pilot's line for another business.
    registry = _business_registry()
    record = registry.by_id(business_id) if (registry is not None and business_id) else None
    if record is not None:
        from .scheduler_driver import is_served_business, outbound_caller_id

        if not is_served_business(record) and not record.calls_allowed:
            # WP82c-4c: its plan ended or isn't live: no calls of any kind.
            raise OutboundRefused(
                "outbound call refused before dialling: this business's calls "
                "are off (its plan ended or isn't live)")
        caller_id, why = outbound_caller_id(record)
        if why == "skip":
            raise OutboundRefused(
                "outbound call refused before dialling: this business has no "
                "number that can dial out and no calling line is set")
    # WP82c-8: the shared trunk is only ever created with the deployment's
    # own number, never with one business's caller ID.
    trunk_config = config
    if caller_id:
        config = replace(config, caller_id=caller_id)
    from livekit import api

    own_client = lk is None
    if own_client:
        lk = api.LiveKitAPI()
    try:
        trunk_id = await ensure_outbound_trunk(lk, trunk_config)
        room_name = f"mwp-outbound-{uuid.uuid4().hex[:12]}"
        dispatch_metadata: dict[str, str] = {
            "direction": "outbound",
            "reason": reason,
            "to": to_number,
        }
        if business_id:
            dispatch_metadata["business_id"] = business_id
        if metadata:
            dispatch_metadata.update(
                {str(k): str(v) for k, v in metadata.items()}
            )
        dispatch = await lk.agent_dispatch.create_dispatch(
            api.CreateAgentDispatchRequest(
                agent_name=AGENT_NAME,
                room=room_name,
                metadata=json.dumps(dispatch_metadata),
            )
        )
        try:
            participant = await lk.sip.create_sip_participant(
                api.CreateSIPParticipantRequest(
                    sip_trunk_id=trunk_id,
                    sip_call_to=to_number,
                    sip_number=config.caller_id,
                    room_name=room_name,
                    participant_identity=f"sip-{to_number}",
                    participant_name="Owner (outbound call)",
                    wait_until_answered=True,
                )
            )
        except Exception:
            dispatch_id = getattr(dispatch, "id", None)
            delete_dispatch = getattr(
                getattr(lk, "agent_dispatch", None), "delete_dispatch", None
            )
            if dispatch_id and callable(delete_dispatch):
                try:
                    await delete_dispatch(dispatch_id, room_name)
                except Exception:
                    logger.exception(
                        "failed dial cleanup: dispatch %s for room %s "
                        "could not be deleted",
                        dispatch_id,
                        room_name,
                    )
            raise
        return {
            "room": room_name,
            "trunk_id": trunk_id,
            "participant_id": participant.participant_id,
            "sip_call_id": participant.sip_call_id,
            "to": to_number,
        }
    finally:
        if own_client:
            await lk.aclose()


def place_outbound_call(
    to_number: str,
    *,
    reason: str = "",
    config: OutboundConfig | None = None,
    lk: Any = None,
    caller_id: str | None = None,
    business_id: str | None = None,
    metadata: dict[str, str] | None = None,
) -> dict[str, str]:
    """Synchronous form of :func:`place_outbound_call_async`.

    For the driver that consumes the scheduler's decisions outside the
    agent session's event loop. Raises the "not provisioned" error,
    unchanged, when no outbound configuration is present.
    """
    config = resolve_outbound_config() if config is None else config
    if not config.provisioned:
        raise RuntimeError(NOT_PROVISIONED_MESSAGE)
    return asyncio.run(
        place_outbound_call_async(
            to_number,
            reason=reason,
            config=config,
            lk=lk,
            caller_id=caller_id,
            business_id=business_id,
            metadata=metadata,
        )
    )


def main(argv: list[str] | None = None) -> int:
    try:
        from livekit import agents
    except ImportError:
        print(
            "livekit-agents is not installed in this environment. "
            "Install voice/requirements-voice.txt to run the worker; "
            "the conversation engine and mock call suite run without it.",
            file=sys.stderr,
        )
        return 2
    missing = [
        name
        for name in ("LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET")
        if not os.environ.get(name)
    ]
    if missing and (argv is None or "download-files" not in argv):
        print(
            "Missing LiveKit configuration: " + ", ".join(missing) + ". "
            "No account is provisioned in this stage; see voice/README.md.",
            file=sys.stderr,
        )
        return 2
    workspace_dir = resolve_workspace_dir()
    if workspace_dir and (argv is None or "download-files" not in argv):
        # Fail loudly at start, not on the first call (WP22): a real
        # workspace that cannot load must never quietly become sample
        # data. Building the bridge here also enrols the gateway signer
        # into the workspace once, before any call arrives.
        try:
            _build_bridge()
        except Exception as exc:
            print(
                f"Real workspace at {workspace_dir} failed to load: {exc}. "
                "Fix MWP_WORKSPACE_DIR (or unset it for sample mode) and restart.",
                file=sys.stderr,
            )
            return 2
        print(f"Workspace: the real owner workspace at {workspace_dir}.")
    registry_path = resolve_business_registry()
    if registry_path and (argv is None or "download-files" not in argv):
        # Fail loudly at start, not on the first call (WP23): a
        # registry that cannot load would misroute real customers'
        # calls, which is worse than a worker that will not start.
        try:
            businesses = FileBusinessRegistry(registry_path).all()
        except Exception as exc:
            print(
                f"Business registry at {registry_path} failed to load: {exc}. "
                "Fix MWP_BUSINESS_REGISTRY (or unset it for single-business "
                "mode) and restart.",
                file=sys.stderr,
            )
            return 2
        print(
            f"Business registry: {len(businesses)} business(es) routed "
            "by their own numbers."
        )
    unlock_warning = call_unlock.startup_warning(
        multi_business=_multi_business_on(), registry_mode=bool(registry_path))
    if unlock_warning:
        # WP82b-2b: set where it can't apply; calls open as today.
        print(unlock_warning, file=sys.stderr)
    outbound = resolve_outbound_config()
    if outbound.partial:
        print(
            "Outbound calling is half-configured: "
            + ", ".join(outbound.partial)
            + " set, but MWP_SIP_TRUNK_ADDRESS, MWP_SIP_USERNAME, "
            "MWP_SIP_PASSWORD and MWP_CALLER_ID are all required together "
            "(or set MWP_OUTBOUND_TRUNK_ID instead).",
            file=sys.stderr,
        )
        return 2
    if outbound.needs_trunk_creation and (argv is None or "download-files" not in argv):
        # Fail loudly at start, not at the first morning call: if the
        # carrier settings are wrong, the deploy should say so now.
        from livekit import api

        async def _ensure() -> str:
            lk = api.LiveKitAPI()
            try:
                return await ensure_outbound_trunk(lk, outbound)
            finally:
                await lk.aclose()

        try:
            trunk_id = asyncio.run(_ensure())
        except Exception as exc:
            print(
                f"Outbound trunk setup failed: {exc}. The worker would "
                "be inbound-only; fix the carrier SIP settings and restart.",
                file=sys.stderr,
            )
            return 2
        print(f"Outbound calling: trunk ready ({OUTBOUND_TRUNK_NAME}, {trunk_id}).")
    elif outbound.trunk_id:
        print("Outbound calling: using the configured MWP_OUTBOUND_TRUNK_ID trunk.")
    elif argv is None or "download-files" not in argv:
        print("Outbound calling: not provisioned (inbound only).")
    if argv is None or "download-files" not in argv:
        # The scheduler drivers start FIRST (WP39): the consumers the
        # planner's decisions always needed. They run on their own
        # threads with their own event loops, started here and never
        # touched by a live call; a failure to start is logged inside
        # the starter while the worker carries on. In registry mode
        # (WP23) there is one driver per business, each over that
        # business's workspace and ringing that business's owner from
        # that business's number; otherwise the single WP21 driver
        # serves the environment's one business. Either way a driver
        # starts only when it is enabled, outbound is provisioned,
        # and an owner phone exists. Starting them before the daily
        # loop matters since WP39: the loop's urgent step fires into
        # the single-business driver through the urgent registry, and
        # the driver must be registered before the loop's first run
        # can reach that step.
        registry = _business_registry()
        if registry is not None:
            from .scheduler_driver import start_drivers_in_background

            threads = start_drivers_in_background(
                registry=registry, bridge_for=_bridge_for_business,
                forget_bridge=forget_business_bridge,
            )
            if threads:
                print(
                    f"Scheduler drivers: running for {len(threads)} business(es)."
                )
        else:
            from .scheduler_driver import start_driver_in_background

            if start_driver_in_background(bridge_factory=_build_bridge) is not None:
                print("Scheduler driver: running (planner decisions will be dialled).")
        # The daily loop (WP26): the foundation's daily operating loop
        # on a timer, over the same real workspace the calls use. It
        # needs no phone and no outbound trunk — only the workspace —
        # so it starts whenever one is configured and the switch is on;
        # in sample mode the starter returns None and nothing runs.
        from .daily_loop import start_daily_loop_in_background

        if start_daily_loop_in_background() is not None:
            print("Daily loop: running (foundation daily loop on a timer).")
        # Routines (WP79e-1): the owner's scheduled jobs, on their own
        # thread, over EVERY business (the registry's, else the one
        # workspace). Off unless MWP_ROUTINES=1. They only draft.
        from .routines import start_routines_in_background

        if start_routines_in_background() is not None:
            print("Routines: running (scheduled drafts for every business).")
        # The workspace API (WP30): the app's road to the real queue.
        # It serves this worker's workspace (queue, latest scan, and
        # approvals through the same gateway as a call's) to the web
        # service over the internal network, and exists only when a
        # shared-secret token is configured and a real workspace is
        # loaded; otherwise the starter returns None and nothing
        # listens. It shares the one cached real-workspace bridge
        # (_build_bridge), so the app and the phone see the same rows.
        from .workspace_api import start_workspace_api_in_background

        if start_workspace_api_in_background(bridge_factory=_build_bridge) is not None:
            print("Workspace API: running (the app reads the real queue).")
        # The meeting bot driver (WP37): watches the same workspace's
        # calendar and dispatches the meeting-bot service's bot to
        # meetings the owner enabled auto-join for (company.yaml
        # meetings.auto_join, default off), then feeds finished bots'
        # transcripts into WP34's intake. It starts whenever a real
        # workspace is configured; with no bot provider configured or
        # auto-join off, every tick is a quiet no-op.
        from .meeting_bot_driver import start_meeting_bot_in_background

        if start_meeting_bot_in_background() is not None:
            print("Meeting bot driver: running (bots join meetings when auto-join is on).")
    agents.cli.run_app(
        agents.WorkerOptions(
            entrypoint_fnc=_entrypoint,
            request_fnc=_request_fnc,
            agent_name=AGENT_NAME,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
