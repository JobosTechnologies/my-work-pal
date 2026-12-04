"""WP70a: the public door for Slack events (POST /slack/events).

Slack signs every request with the app's signing secret. The web
service checks that signature over the raw body, rejects anything older
than five minutes (a replay), answers Slack's one-time URL check, and forwards a slim copy of each event to the worker,
which decides everything else (slack_events.py). The web holds no Slack
bot token and runs no model.

Off (404) unless MWP_SLACK_EVENTS=1. The secret is
MWP_SLACK_SIGNING_SECRET: env only, never logged.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import time
from typing import Any, Mapping

MAX_BODY = 200_000
MAX_AGE_SECONDS = 300
_EVENT_KEYS = ("type", "user", "text", "channel", "channel_type", "ts", "thread_ts",
               "bot_id", "subtype", "app_id")


def signature_ok(secret: str, timestamp: str | None, raw: bytes,
                 signature: str | None, now: float | None = None) -> bool:
    """Slack's v0 signature over ``v0:<timestamp>:<raw body>``."""
    if not secret or not timestamp or not signature:
        return False
    try:
        sent = int(timestamp)
    except ValueError:
        return False
    clock = time.time() if now is None else now
    if abs(clock - sent) > MAX_AGE_SECONDS:
        return False
    base = b"v0:" + timestamp.encode("ascii") + b":" + raw
    expected = "v0=" + hmac.new(secret.encode("utf-8"), base, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


def slim(envelope: Mapping[str, Any]) -> dict[str, Any]:
    """Only what the worker needs: the team, the event id, the event."""
    event = envelope.get("event") if isinstance(envelope.get("event"), Mapping) else {}
    return {
        "team_id": str(envelope.get("team_id") or ""),
        "event_id": str(envelope.get("event_id") or ""),
        "event": {k: str(event[k]) for k in _EVENT_KEYS if event.get(k) is not None},
    }


def handle(raw: bytes, headers: Mapping[str, str], *, enabled: bool, secret: str,
           forward: Any, now: float | None = None) -> tuple[int, dict[str, Any]]:
    """(status, json) for one request. ``forward(slim_event)`` must not block."""
    if not enabled:
        return 404, {"error": "not found"}
    if not secret:
        return 503, {"error": "slack_not_configured"}
    if len(raw) > MAX_BODY:
        return 413, {"error": "too large"}
    if not signature_ok(secret, headers.get("X-Slack-Request-Timestamp"), raw,
                        headers.get("X-Slack-Signature"), now=now):
        return 401, {"error": "bad signature"}
    try:
        envelope = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return 400, {"error": "bad json"}
    if not isinstance(envelope, Mapping):
        return 400, {"error": "bad json"}
    if envelope.get("type") == "url_verification":
        return 200, {"challenge": str(envelope.get("challenge") or "")}
    # Slack's retries are forwarded too: if the first try never reached
    # the worker (say, during a restart), the retry delivers it; the
    # worker dedupes by event id, so nothing is answered twice.
    if envelope.get("type") == "event_callback":
        forward(slim(envelope))
    return 200, {"ok": True}
