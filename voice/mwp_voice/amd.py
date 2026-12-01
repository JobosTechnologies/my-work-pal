#!/usr/bin/env python3
"""Answering-machine detection for outbound calls (WP39).

The seam: one small interface — :class:`AnsweringMachineDetector` —
with a verdict (:class:`AmdVerdict`: human / machine / unknown)
and an ``available`` flag. Tests fake the interface; production
uses :class:`LiveKitAmdDetector`, which wraps the answering-machine
detection built into the installed LiveKit Agents SDK
(``livekit.agents.AMD``, livekit-agents 1.9.0 — verified present in
the pinned version, not assumed). When the SDK is not importable,
:func:`default_detector` returns :class:`UnavailableAmdDetector`:
``available`` is False, detection reports ``unknown``, and the call
behaves exactly as it did before WP39. Nothing here ever invents a
verdict — an error inside detection is an ``unknown``, logged, and
the conversation proceeds as a human call.

How the production detector is driven (the SDK's own contract):
the session is started first, AMD is entered for the SIP
participant's identity, and ``execute()`` runs classification until
it completes. Two deliberate choices:

* ``voicemail_instructions=None`` (and screening / IVR likewise):
  the SDK then completes detection at the first machine prediction
  WITHOUT the model composing a message. The generic voicemail text
  is spoken by our own code afterwards (``session.say`` of the
  planner's fixed ``voicemail_message()``), so the words left on a
  mailbox are exactly the fixed text — no model paraphrase, no task
  details, ever.
* Detection starts as early as this architecture allows: the
  scheduler's dial path creates the SIP participant before the job
  starts (the SDK's preferred order is the reverse), so the agent
  enters AMD immediately after ``session.start``, before it speaks.
  The mailbox greeting is a single long turn; classification works
  on the turns it hears from that point.

:func:`screen_outbound_call` is the orchestration the entrypoint
runs: detect; on a machine verdict, say the generic message and
invoke the ``record_voicemail`` callback (the entrypoint records
the attempt as ``voicemail`` through the planner, which is what
schedules the one follow-up); the caller then ends the call. On a
human or unknown verdict nothing is said and nothing is recorded —
the conversation proceeds untouched.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Protocol

logger = logging.getLogger("mwp_voice.amd")

# The SDK's machine categories (livekit.agents AMDCategory values):
# a screening assistant, an IVR menu, a voicemail box, or a carrier
# "unavailable" machine. All four mean "not the owner": the generic
# message is left (harmless on a dead line) and the attempt counts
# as unanswered.
MACHINE_CATEGORIES = frozenset(
    {
        "machine-vm",
        "machine-screening",
        "machine-ivr",
        "machine-unavailable",
    }
)


@dataclass(frozen=True)
class AmdVerdict:
    """One detection outcome. ``category`` is the coarse verdict."""

    available: bool
    category: str  # "human" | "machine" | "unknown"
    raw_category: str = ""  # the SDK's category value, when there is one

    @property
    def is_machine(self) -> bool:
        return self.category == "machine"

    @property
    def is_human(self) -> bool:
        return self.category == "human"


class AnsweringMachineDetector(Protocol):
    """The seam: given a started session, judge who answered."""

    available: bool

    async def detect(
        self, session: Any, *, participant_identity: str | None = None
    ) -> AmdVerdict:
        ...


class UnavailableAmdDetector:
    """The honest not-available state: no SDK, no detection."""

    available = False

    async def detect(
        self, session: Any, *, participant_identity: str | None = None
    ) -> AmdVerdict:
        return AmdVerdict(available=False, category="unknown")


class LiveKitAmdDetector:
    """Detection via the installed LiveKit Agents SDK's AMD."""

    available = True

    async def detect(
        self, session: Any, *, participant_identity: str | None = None
    ) -> AmdVerdict:
        try:
            from livekit.agents import AMD

            async with AMD(
                session,
                participant_identity=participant_identity,
                voicemail_instructions=None,
                screening_instructions=None,
                ivr_instructions=None,
                human_instructions=None,
            ) as amd:
                event = await amd.execute()
        except Exception:
            # A detection failure must never break a live call: the
            # verdict is "unknown" and the conversation proceeds.
            logger.exception("amd: LiveKit detection failed; treating as unknown")
            return AmdVerdict(available=True, category="unknown")
        raw = str(getattr(getattr(event, "category", None), "value", "") or "")
        if raw == "human":
            return AmdVerdict(available=True, category="human", raw_category=raw)
        if raw in MACHINE_CATEGORIES:
            return AmdVerdict(available=True, category="machine", raw_category=raw)
        return AmdVerdict(available=True, category="unknown", raw_category=raw)


def default_detector() -> AnsweringMachineDetector:
    """The production detector for this environment.

    LiveKit's AMD when the SDK is importable (it is part of the
    pinned livekit-agents, not a plugin), the unavailable detector
    otherwise — so this module, and everything importing it, works
    in the foundation's test environment too.
    """
    try:
        import livekit.agents  # noqa: F401
    except Exception:
        return UnavailableAmdDetector()
    return LiveKitAmdDetector()


async def screen_outbound_call(
    session: Any,
    *,
    participant_identity: str | None,
    voicemail_text: str,
    say: Callable[[str], Awaitable[None]],
    record_voicemail: Callable[[], None],
    detector: AnsweringMachineDetector | None = None,
) -> str:
    """Run detection at the start of an outbound call.

    Returns "voicemail" when a machine answered: the generic
    ``voicemail_text`` is spoken via ``say`` and ``record_voicemail``
    is invoked (the caller ends the call next). Returns "human" or
    "unknown" otherwise, having said and recorded nothing.
    """
    detector = detector if detector is not None else default_detector()
    verdict = await detector.detect(session, participant_identity=participant_identity)
    if not verdict.is_machine:
        return "human" if verdict.is_human else "unknown"
    await say(voicemail_text)
    record_voicemail()
    return "voicemail"
