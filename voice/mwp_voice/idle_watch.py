"""Quiet calls (owner requirement, docs/idle-call-handling.md; WP61).

A call that stays open while nobody speaks still burns paid minutes.
When the caller has been silent for a while, WorkPal asks whether they
are still there. If they say nothing more, it says goodbye and ends the
call itself, and the audit trail records why.

It applies to every call: phone in, phone out, and in-app.

The silence comes from the session itself. LiveKit Agents marks the
user ``away`` after ``user_away_timeout`` seconds in which neither
side spoke. While WorkPal is speaking or working on something, the
caller is not away, so a long brief or a slow tool never triggers a
reminder. Any speech from the caller cancels the wrap-up.

The two lengths are settings (``MWP_IDLE_REMINDER_SECONDS``,
``MWP_IDLE_WRAPUP_SECONDS``) with defaults that apply when unset. The
requirement asks for them to become the owner's own settings later.
"""
from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Mapping

logger = logging.getLogger("mwp_voice.idle_watch")

REMINDER_LINE = "Are you still there?"
WRAP_UP_LINE = "I'll let you go for now. Talk soon."
NO_RESPONSE_REASON = "no_response_after_reminder"

DEFAULT_REMINDER_SECONDS = 20.0
DEFAULT_WRAPUP_SECONDS = 15.0


@dataclass(frozen=True)
class IdleTiming:
    reminder_after: float = DEFAULT_REMINDER_SECONDS
    wrap_up_after: float = DEFAULT_WRAPUP_SECONDS


def _seconds(env: Mapping[str, str], name: str, default: float) -> float:
    raw = (env.get(name) or "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    # Never shorter than the answering-machine check's own window, so
    # the reminder cannot play into a voicemail greeting.
    return value if 10.0 <= value <= 600.0 else default


def resolve_idle_timing(env: Mapping[str, str] | None = None) -> IdleTiming:
    """The silence lengths for this deployment; a bad value is the default."""
    env = os.environ if env is None else env
    return IdleTiming(
        reminder_after=_seconds(env, "MWP_IDLE_REMINDER_SECONDS", DEFAULT_REMINDER_SECONDS),
        wrap_up_after=_seconds(env, "MWP_IDLE_WRAPUP_SECONDS", DEFAULT_WRAPUP_SECONDS),
    )


class IdleWatch:
    """Reminder, then wrap-up, driven by the session's user-state events.

    ``say`` speaks a line and returns once it has played (or raises).
    ``record`` writes the audit entry. ``hang_up`` ends the call.
    """

    def __init__(
        self,
        *,
        say: Callable[[str], Awaitable[Any]],
        record: Callable[[str], Any],
        hang_up: Callable[[], Awaitable[Any]],
        timing: IdleTiming = IdleTiming(),
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    ) -> None:
        self._say = say
        self._record = record
        self._hang_up = hang_up
        self._timing = timing
        self._sleep = sleep
        self._task: asyncio.Future | None = None
        self.ended = False
        self.paused = False

    def set_paused(self, paused: bool) -> None:
        """Pause while the caller has muted themselves on purpose.

        An owner who mutes an in-app call to talk to a customer is not
        gone, so the silence does not count. The paused watch cancels
        any reminder in flight; the safety cap still bounds the call.
        """
        self.paused = bool(paused)
        if self.paused:
            self.cancel()

    def on_user_state(self, new_state: str) -> None:
        """Feed each ``user_state_changed`` new state here."""
        if self.ended:
            return
        if new_state == "away":
            if self.paused:
                return
            if self._task is None or self._task.done():
                self._task = asyncio.ensure_future(self._remind_then_wrap_up())
        else:
            # Any sign of life ends the quiet stretch: speech, or a
            # transcript that moved the caller back to listening even
            # when voice activity detection missed it.
            self.cancel()

    def cancel(self) -> None:
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()

    async def _remind_then_wrap_up(self) -> None:
        try:
            await self._say(REMINDER_LINE)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - a failed line still wraps up below
            logger.debug("idle reminder did not play", exc_info=True)
        await self._sleep(self._timing.wrap_up_after)
        # Still nothing from the caller: say goodbye and end the call.
        self.ended = True
        try:
            await self._say(WRAP_UP_LINE)
        except Exception:  # noqa: BLE001 - end the call regardless
            logger.debug("idle wrap-up line did not play", exc_info=True)
        try:
            self._record(NO_RESPONSE_REASON)
        except Exception:  # noqa: BLE001 - logging never blocks the hang-up
            logger.warning("idle wrap-up: audit record failed", exc_info=True)
        await self._hang_up()
