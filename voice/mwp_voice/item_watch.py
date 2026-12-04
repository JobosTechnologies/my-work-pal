"""Tell the owner on the call when an item settles (WP63).

On the first live in-app call the owner approved an invite in the app,
the approval failed, and the call never heard: the voice kept saying
the meeting was waiting for a tap on a card that was gone. The app and
the call run in different processes, but both read the workspace's
state store. So the call watches the items it proposed: when one goes
through or fails, the call says so once, in plain words, after WorkPal
has finished speaking. What the voice says about an item then matches
the item's real state.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Awaitable, Callable

logger = logging.getLogger("mwp_voice.item_watch")

CALENDAR_TYPES = ("calendar.create", "calendar.create_event", "gcal.create")
POLL_SECONDS = 3.0


def _is_calendar(action_type: str) -> bool:
    return action_type in CALENDAR_TYPES or action_type.startswith("calendar.")


def _needs_reconnect(error: str) -> bool:
    try:
        import daily_briefing

        return daily_briefing.read_failure_status(error) == "unavailable"
    except Exception:  # noqa: BLE001 - unknown means "not this case"
        return "NOT_AUTHENTICATED" in error


def settled_line(status: dict[str, str]) -> str | None:
    """What to tell the owner when an item reaches this state, or None."""
    state = status.get("state", "")
    action_type = status.get("type", "")
    if action_type in ("sheets.append", "docs.create"):
        return _file_settled_line(action_type, state)
    calendar = _is_calendar(action_type)
    if state == "executed":
        return (
            "Good news: that meeting is booked on your calendar."
            if calendar
            else "That email has gone out."
        )
    if state == "failed":
        noun, done = ("invite", "booked") if calendar else ("email", "sent")
        if _needs_reconnect(status.get("error", "")):
            from .foundation_bridge import reconnect_help

            return (
                f"That {noun} didn't go through. Your Google connection needs "
                f"reconnecting, so nothing was {done}. "
                + reconnect_help(bool(status.get("support_told")))
            )
        where = "your calendar" if calendar else "your Sent mail"
        return (
            f"That {noun} didn't go through, and I couldn't confirm whether "
            f"anything was {done}. Please check {where} before asking me "
            "again. The details are on your screen."
        )
    return None


def _file_settled_line(action_type: str, state: str) -> str | None:
    """WP72: a sheet row or new doc, in its own words."""
    sheet = action_type == "sheets.append"
    if state == "executed":
        return "That row is in your sheet." if sheet else "Your new doc is in your Drive."
    if state == "failed":
        where = "the sheet" if sheet else "your Drive"
        return (
            "That didn't go through, and I couldn't confirm whether anything "
            f"changed. Please check {where} first, so we don't add it twice. "
            "The details are on your screen."
        )
    return None


def status_words(action_id: str, status: dict[str, str] | None) -> str:
    """The item's real state, for the model to say (the item_status tool)."""
    if status is None:
        return f"There is no item with id {action_id}."
    state = status.get("state", "")
    words = {
        "requested": "waiting in the review queue for the owner's decision",
        "approved": "approved and about to run",
        "executing": "running right now",
        "executed": "done: it went through",
        "failed": "failed: it did not go through",
        "rejected": "rejected, so it will not go out",
        "cancelled": "cancelled, so it will not go out",
        "expired": "expired, so it will not go out",
    }.get(state, state or "unknown")
    line = f"Item {action_id} is {words}."
    if state == "failed":
        settled = settled_line(status)
        if settled:
            line += " Tell the owner: " + settled
    return line


class ItemWatch:
    """Polls the items proposed on this call and speaks when one settles."""

    def __init__(
        self,
        *,
        ids: Callable[[], list[str]],
        status_of: Callable[[str], dict[str, str] | None],
        say: Callable[[str], Awaitable[Any]],
        wait_quiet: Callable[[], Awaitable[Any]] | None = None,
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
        interval: float = POLL_SECONDS,
    ) -> None:
        self._ids = ids
        self._status_of = status_of
        self._say = say
        self._wait_quiet = wait_quiet
        self._sleep = sleep
        self._interval = interval
        self._told: set[str] = set()

    def due(self) -> list[str]:
        """Lines owed to the owner now; each item is told about once."""
        lines: list[str] = []
        for action_id in list(self._ids()):
            if action_id in self._told:
                continue
            try:
                status = self._status_of(action_id)
            except Exception:  # noqa: BLE001 - a bad read never ends the call
                logger.debug("item watch: status read failed", exc_info=True)
                continue
            if not status:
                continue
            line = settled_line(status)
            if line:
                self._told.add(action_id)
                lines.append(line)
        return lines

    async def run(self) -> None:
        while True:
            await self._sleep(self._interval)
            for line in self.due():
                if self._wait_quiet is not None:
                    await self._wait_quiet()
                try:
                    await self._say(line)
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001 - the item is still on screen
                    logger.debug("item watch: line did not play", exc_info=True)
