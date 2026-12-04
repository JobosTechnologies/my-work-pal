"""WP71: consent in the meeting, kept strong.

* **A participant's stop.** When the bot was created with the chat
  webhook (``MWP_RECALL_CHAT_WEBHOOK_URL``), anyone in the meeting can
  type the stop command. The web service checks the webhook token and
  forwards only ``{bot_id, text}``; the worker (:func:`handle_chat`)
  takes the bot out of the call at once and records the stop. The
  driver then deletes the recording the bot service holds, never
  fetches the transcript, writes no note, and tells the owner.
* **The host removes the bot.** Same: recording deleted, no note,
  owner told.
* **The bot never got in** (held in the lobby, blocked, recording
  refused): the meeting is marked not captured and the owner hears
  why, in plain words. Never silently absent.

Logs carry types and counts only, never chat text.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

logger = logging.getLogger("mwp_voice.meeting_consent")

STOP_FILENAME = ".stop-requests.json"
STOP_KEEP = 50
STOP_LINE = "Type 'WorkPal stop' in the chat and I'll leave and delete the recording."
STOPPING_LINE = "Stopping now. I'm leaving, and this recording will be deleted."

_STOP = re.compile(r"^\s*(?:@?workpal\s*(?:notes\s*)?stop|stop\s*workpal(?:\s*notes)?)\s*[.!]*\s*$",
                   re.IGNORECASE)

# Recall sub_codes (docs.recall.ai/docs/sub-codes, read 2026-12-04).
# Not an enum: unknown codes fall to the general line.
KICKED = frozenset({"bot_kicked_from_call"})
_LOBBY = frozenset({"bot_kicked_from_waiting_room", "timeout_exceeded_waiting_room",
                    "call_ended_by_platform_waiting_room_timeout", "zoom_bot_in_waiting_room"})
_BLOCKED = frozenset({"zoom_bot_blocked", "google_meet_bot_blocked",
                      "zoom_authorized_participants_only", "zoom_meeting_not_accessible",
                      "meeting_not_accessible"})

REASON_STOPPED = ("Someone in the meeting asked WorkPal Notes to stop. It left, "
                  "and the recording was deleted.")
REASON_KICKED = "The host removed WorkPal Notes from the call. The recording was deleted."
REASON_LOBBY = "The host didn't let WorkPal Notes in from the waiting room."
REASON_BLOCKED = "This meeting doesn't allow note-taking bots, so WorkPal Notes couldn't join."
REASON_NO_RECORDING = "The host didn't allow recording, so there are no notes."
REASON_EMPTY = "WorkPal Notes left without a transcript. Nobody may have joined."
REASON_GENERAL = "WorkPal Notes couldn't capture this meeting."
REASON_DELETE_FAILED = ("WorkPal Notes left as asked, and no notes were kept, but deleting "
                        "the recording held by the meeting service didn't go through. "
                        "Ask WorkPal support to remove it.")


def is_stop_command(text: str) -> bool:
    return bool(_STOP.match(str(text or "")))


def not_captured_reason(sub_code: str, *, empty: bool = False) -> str:
    code = str(sub_code or "").strip().lower()
    if code in KICKED:
        return REASON_KICKED
    if code in _LOBBY:
        return REASON_LOBBY
    if code in _BLOCKED or code.endswith("_bot_blocked"):
        return REASON_BLOCKED
    if "recording" in code and ("denied" in code or "disabled" in code):
        return REASON_NO_RECORDING
    return REASON_EMPTY if empty else REASON_GENERAL


# -- the stop record (worker writes, driver reads) ------------------------------------

_LOCK = threading.Lock()


def _stop_path(root: Any) -> Path:
    return Path(root) / "meetings" / STOP_FILENAME


def load_stops(root: Any) -> set[str]:
    try:
        data = json.loads(_stop_path(root).read_text(encoding="utf-8"))
    except Exception:
        return set()
    bots = data.get("bots") if isinstance(data, Mapping) else None
    return {str(b) for b in bots if str(b).strip()} if isinstance(bots, list) else set()


def record_stop(root: Any, bot_id: str) -> None:
    with _LOCK:
        bots = [b for b in load_stops(root) if b != bot_id] + [str(bot_id)]
        path = _stop_path(root)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({"bots": bots[-STOP_KEEP:],
                       "updated_at": datetime.now(timezone.utc).isoformat()}, handle)
        os.replace(tmp, path)


def _known_bot(root: Any, bot_id: str) -> bool:
    """Only a bot this workspace dispatched can be stopped here."""
    try:
        state = json.loads((Path(root) / "meetings" / ".bot-state.json").read_text(encoding="utf-8"))
    except Exception:
        return False
    entries = state.get("meetings") if isinstance(state, Mapping) else None
    return isinstance(entries, Mapping) and any(
        isinstance(e, Mapping) and str(e.get("bot_id") or "") == bot_id for e in entries.values())


def handle_chat(root: Any, body: Mapping[str, Any], provider_factory: Any) -> tuple[int, dict[str, Any]]:
    """The worker's side of one forwarded chat line: act only on a stop."""
    bot_id = str(body.get("bot_id") or "").strip()
    if not bot_id or not is_stop_command(str(body.get("text") or "")):
        return 200, {"stopped": False}
    if not _known_bot(root, bot_id):
        logger.warning("meeting stop: a stop came for a bot this workspace did not send")
        return 200, {"stopped": False}
    record_stop(root, bot_id)
    try:
        provider = provider_factory()
        try:
            provider.send_chat_message(bot_id, STOPPING_LINE)
        except Exception:  # noqa: BLE001 - leaving matters more than saying so
            pass
        provider.leave_call(bot_id)
    except Exception as exc:  # noqa: BLE001 - the driver retries the leave
        logger.warning("meeting stop: leave failed (%s); the driver retries", type(exc).__name__)
    logger.info("meeting stop: a participant stopped the notes bot")
    return 200, {"stopped": True}

