"""WP71: the public door for the meeting bot's chat (POST /recall/chat).

When the worker creates a notes bot with ``MWP_RECALL_CHAT_WEBHOOK_URL``
set, Recall posts each chat line typed in the meeting here. The URL
carries a token the operator generated (``?token=``); it is checked in
constant time against ``MWP_RECALL_WEBHOOK_TOKEN``. Only the bot id and
the line's text go on to the worker, which acts on the stop command
alone (voice/mwp_voice/meeting_consent.py). Nothing is logged from the
chat.

Off (404) while the token is unset.
"""
from __future__ import annotations

import hmac
import json
from typing import Any, Mapping

MAX_BODY = 100_000


def parse_chat(payload: Any) -> dict[str, str] | None:
    """{bot_id, text} from a participant_events.chat_message webhook."""
    if not isinstance(payload, Mapping) or payload.get("event") != "participant_events.chat_message":
        return None
    data = payload.get("data") if isinstance(payload.get("data"), Mapping) else {}
    bot = data.get("bot") if isinstance(data.get("bot"), Mapping) else {}
    inner = data.get("data") if isinstance(data.get("data"), Mapping) else {}
    bot_id = str(bot.get("id") or "").strip()
    if not bot_id or len(bot_id) > 100:
        return None
    return {"bot_id": bot_id, "text": str(inner.get("text") or "")[:200]}


def handle(raw: bytes, token: str | None, *, secret: str, forward: Any) -> tuple[int, dict[str, Any]]:
    """(status, json) for one request. ``forward({bot_id, text})`` must not block."""
    if not secret:
        return 404, {"error": "not found"}
    if not token or not hmac.compare_digest(token.encode("utf-8"), secret.encode("utf-8")):
        return 401, {"error": "unauthorized"}
    if len(raw) > MAX_BODY:
        return 413, {"error": "too large"}
    try:
        payload = json.loads(raw.decode("utf-8") or "{}")
    except (ValueError, UnicodeDecodeError):
        return 400, {"error": "bad json"}
    chat = parse_chat(payload)
    if chat is not None:
        forward(chat)
    return 200, {"ok": True}
