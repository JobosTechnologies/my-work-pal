"""WP64: cards the call puts in the app, in the moment.

Two kinds, both honest about what WorkPal can do today:

* ``tool`` — the owner asked for a tool WorkPal is not connected to.
  The request is noted (audit trail) and the app shows "<Tool> isn't
  connected yet / I've noted that you asked for it. We'll let you know
  when it's ready." No Connect button:
  nothing connects from the app yet, so none is offered.
  WP79c: ``brief`` marks a morning-brief question the owner's apps
  can't answer yet; the card names the app, never the question.
* ``reconnect`` — an approved item could not use Google. The card names
  who renews the access (support) and by when.

The call runs in the LiveKit job process; the app reads through the
workspace API in the main worker process. Both share the workspace
root, so the cards live in a small JSON file there, like
``connection_health.json``. Writing is contained: a failed write never
breaks the call. The owner's task text is never stored here.
"""
from __future__ import annotations

import json
import logging
import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

FILENAME = "call_notices.json"
MAX_NOTICES = 10
MAX_AGE = timedelta(hours=2)
MAX_TOOL_CHARS = 40
# WP79c: a brief question no connected app came close to answering.
ALL_APPS = "connected apps"

# The owner's Google mail and calendar ARE connected; a request naming
# them is never "not connected" (a broken token is a reconnect instead).
_GOOGLE_NAMES = frozenset({
    "google", "gmail", "google mail", "email", "e-mail", "mail",
    "calendar", "google calendar", "gcal", "google workspace",
})

logger = logging.getLogger("mwp_voice.connect_cards")


def clean_tool(name: Any) -> str:
    """A tool name fit to show: one line, plain, at most 40 characters."""
    text = re.sub(r"\s+", " ", str(name or "")).strip()
    text = "".join(ch for ch in text if ch.isprintable())
    return text[:MAX_TOOL_CHARS].strip()


_FILLER_BEFORE = ("my ", "the ", "our ")
_FILLER_AFTER = (" inbox", " account", " app", " emails", " events")
_NOT_GOOGLE_MAIL = ("outlook", "microsoft", "office", "yahoo", "icloud", "drive",
                    "sheets", "docs", "meet", "zoom")


def is_google(name: Any) -> bool:
    """The owner's connected Google mail or calendar, however phrased
    ("my Gmail", "Gmail inbox", "Google Mail account", "my calendar")."""
    text = clean_tool(name).lower()
    changed = True
    while changed:
        changed = False
        for word in _FILLER_BEFORE:
            if text.startswith(word):
                text, changed = text[len(word):].strip(), True
        for word in _FILLER_AFTER:
            if text.endswith(word):
                text, changed = text[: -len(word)].strip(), True
    if text in _GOOGLE_NAMES:
        return True
    if any(other in text for other in _NOT_GOOGLE_MAIL):
        return False
    return "gmail" in text or ("google" in text and ("mail" in text or "calendar" in text))


def _path(root: str | Path) -> Path:
    return Path(root) / FILENAME


def _read(root: str | Path) -> list[dict[str, Any]]:
    try:
        data = json.loads(_path(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [n for n in data if isinstance(n, dict)] if isinstance(data, list) else []


def _parse(at: Any) -> datetime | None:
    try:
        when = datetime.fromisoformat(str(at))
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def add_notice(
    root: str | Path,
    kind: str,
    *,
    tool: str = "",
    what: str = "",
    support_told: bool = False,
    brief: bool = False,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """Record one card; the same tool or connection is refreshed, not doubled."""
    now = now or datetime.now(timezone.utc)
    notice: dict[str, Any] = {"kind": kind, "at": now.isoformat()}
    if kind == "tool":
        tool = clean_tool(tool)
        if not tool:
            return None
        notice["tool"] = tool
        if brief:
            notice["brief"] = True
        same = lambda n: (n.get("kind") == "tool" and bool(n.get("brief")) == brief  # noqa: E731
                          and str(n.get("tool", "")).lower() == tool.lower())
    elif kind == "reconnect":
        if what not in ("email", "calendar"):
            return None
        notice.update(what=what, support_told=bool(support_told))
        same = lambda n: n.get("kind") == "reconnect" and n.get("what") == what  # noqa: E731
    else:
        return None
    try:
        kept = [n for n in _read(root) if not same(n)]
        notice["id"] = "n-" + uuid.uuid4().hex[:12]
        kept.append(notice)
        kept = kept[-MAX_NOTICES:]
        path = _path(root)
        # Two processes write here (the call, and the app's approve);
        # a temp name per process keeps one from renaming the other's
        # half-written file into place. A lost update between them is
        # accepted for two-hour cards.
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(kept), encoding="utf-8")
        os.replace(tmp, path)
        return notice
    except Exception:  # noqa: BLE001 - a card never breaks the call
        logger.warning("call notice not recorded", exc_info=True)
        return None


def recent_notices(root: str | Path, now: datetime | None = None) -> list[dict[str, Any]]:
    """Cards from the last two hours, oldest first, in the app's shape."""
    now = now or datetime.now(timezone.utc)
    out = []
    for n in _read(root):
        when = _parse(n.get("at"))
        if when is None or now - when > MAX_AGE or not n.get("id"):
            continue
        if n.get("kind") == "tool" and clean_tool(n.get("tool")):
            card = {"id": str(n["id"]), "kind": "tool", "tool": clean_tool(n["tool"])}
            if n.get("brief"):
                card["brief"] = True
                card["all_apps"] = card["tool"] == ALL_APPS
            out.append(card)
        elif n.get("kind") == "reconnect" and n.get("what") in ("email", "calendar"):
            out.append({
                "id": str(n["id"]), "kind": "reconnect", "what": n["what"],
                "support_told": bool(n.get("support_told")),
            })
    return out
