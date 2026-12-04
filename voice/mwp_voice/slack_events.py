"""WP70a: Slack events on the worker (POST /internal/slack/event).

The web service checks Slack's signature and forwards a slim event
here. This module decides, failing closed:

* Off unless ``MWP_SLACK_EVENTS=1``.
* Only this workspace's Slack team (``connections.slack.team_id``) and
  only a person: bot messages, edits and other subtypes, and WorkPal's
  own messages are ignored, so it never answers itself.
* Each Slack event is handled once (deduped by ``event_id``).
* The owner (``connections.slack.owner_user_id``) gets a real answer
  (:mod:`slack_chat`), always in their own DM with WorkPal: a channel
  @mention is answered there too, never in the channel.
* Anyone else gets one fixed line, at most once a day, and the owner
  gets a DM saying who asked and what. No model runs for them and no
  business data reaches them.
* The owner's Slack answers are capped per day (``MWP_SLACK_DAILY_LIMIT``,
  default 60), because every answer is a model turn.

Every post writes an audit row. The answer runs in the background: the
route returns at once, so Slack's 3-second window is never at risk.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable, Mapping

logger = logging.getLogger(__name__)

FLAG = "MWP_SLACK_EVENTS"
LIMIT_ENV = "MWP_SLACK_DAILY_LIMIT"
DEFAULT_DAILY_LIMIT = 60
SEEN_TTL_SECONDS = 24 * 3600
TEAMMATE_GAP_SECONDS = 24 * 3600
TEAMMATE_NOTES_PER_DAY = 3
HISTORY_TTL_SECONDS = 30 * 60
HISTORY_TURNS = 6
STATE_FILE = Path(".slack") / "events.json"

LIMIT_LINE = (
    "I've reached today's Slack limit, so I'll pick up again tomorrow. "
    "Until then, ask me in the WorkPal app or on a call."
)
TROUBLE_LINE = "Sorry, I couldn't answer that just now. Please try again in a minute."


def enabled(env: Mapping[str, str] | None = None) -> bool:
    env = os.environ if env is None else env
    return str(env.get(FLAG, "") or "").strip() == "1"


def slim_event(event: Any) -> dict[str, str]:
    """Only the fields this module reads, as strings."""
    if not isinstance(event, Mapping):
        return {}
    keys = ("type", "user", "text", "channel", "channel_type", "ts", "thread_ts",
            "bot_id", "subtype", "app_id")
    return {k: str(event.get(k) or "") for k in keys if event.get(k) is not None}


class SlackEventService:
    def __init__(
        self,
        bridge: Any,
        *,
        env: Mapping[str, str] | None = None,
        client: Any = None,
        model: Any = None,
        names: Mapping[str, str] | None = None,
        clock: Callable[[], float] = time.time,
        run_in_background: bool = True,
    ) -> None:
        self._bridge = bridge
        self._env = os.environ if env is None else env
        self._client = client
        self._model = model
        self._names = dict(names or {})
        self._clock = clock
        self._background = run_in_background
        self._lock = threading.Lock()
        self._history: dict[str, list[tuple[float, dict[str, str]]]] = {}

    # -- configuration -------------------------------------------------------

    def _section(self) -> Mapping[str, Any]:
        from providers.slack_workspace import slack_config

        return slack_config(getattr(self._bridge, "config", None))

    def _slack(self) -> Any:
        if self._client is None:
            from providers.slack_workspace import get_slack_client

            self._client = get_slack_client(self._bridge.config, env=self._env)
        return self._client

    def _turn_model(self) -> Any:
        if self._model is None:
            from .slack_chat import LiveKitTextModel
            from .voice_config import resolve_llm_model

            self._model = LiveKitTextModel(resolve_llm_model(self._env))
        return self._model

    def _daily_limit(self) -> int:
        try:
            return max(0, int(str(self._env.get(LIMIT_ENV) or DEFAULT_DAILY_LIMIT)))
        except ValueError:
            return DEFAULT_DAILY_LIMIT

    # -- the small persistent record (dedupe, teammate gap, daily count) -----

    def _state_path(self) -> Path:
        return Path(self._bridge.root) / STATE_FILE

    def _load(self) -> dict[str, Any]:
        path = self._state_path()
        if not path.exists():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001 - a broken record starts fresh, loudly
            logger.warning("slack: event record unreadable (%s); starting fresh",
                           type(exc).__name__)
            return {}
        return data if isinstance(data, dict) else {}

    def _save(self, data: Mapping[str, Any]) -> None:
        path = self._state_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".events.")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh)
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def _first_time(self, event_id: str) -> bool:
        """True once per event id (Slack retries and duplicates drop)."""
        now = self._clock()
        with self._lock:
            data = self._load()
            seen = {k: v for k, v in (data.get("seen") or {}).items()
                    if isinstance(v, (int, float)) and now - v < SEEN_TTL_SECONDS}
            if event_id in seen:
                return False
            seen[event_id] = now
            data["seen"] = seen
            self._save(data)
            return True

    def _take_owner_turn(self) -> bool:
        day = time.strftime("%Y-%m-%d", time.gmtime(self._clock()))
        with self._lock:
            data = self._load()
            turns = data.get("turns") if isinstance(data.get("turns"), dict) else {}
            used = int(turns.get(day) or 0)
            if used >= self._daily_limit():
                return False
            data["turns"] = {day: used + 1}
            self._save(data)
            return True

    def _teammate_note_due(self, user: str) -> bool:
        """At most TEAMMATE_NOTES_PER_DAY notes about one teammate a day,
        so nobody can flood the owner's DMs or the audit log."""
        day = time.strftime("%Y-%m-%d", time.gmtime(self._clock()))
        with self._lock:
            data = self._load()
            notes = data.get("notes") if isinstance(data.get("notes"), dict) else {}
            today = notes.get(day) if isinstance(notes.get(day), dict) else {}
            used = int(today.get(user) or 0)
            if used >= TEAMMATE_NOTES_PER_DAY:
                return False
            today[user] = used + 1
            data["notes"] = {day: today}
            self._save(data)
            return True

    def _teammate_due(self, user: str) -> bool:
        now = self._clock()
        with self._lock:
            data = self._load()
            told = {k: v for k, v in (data.get("teammates") or {}).items()
                    if isinstance(v, (int, float)) and now - v < TEAMMATE_GAP_SECONDS}
            if user in told:
                return False
            told[user] = now
            data["teammates"] = told
            self._save(data)
            return True

    # -- the route -----------------------------------------------------------

    def accept(self, body: Any) -> tuple[int, dict[str, Any]]:
        """Check one forwarded event; run it in the background if it counts."""
        if not enabled(self._env):
            return 404, {"error": "not_found"}
        if not isinstance(body, Mapping):
            return 400, {"error": "bad_event"}
        section = self._section()
        team = str(section.get("team_id") or "").strip()
        owner = str(section.get("owner_user_id") or "").strip()
        if not team or not owner:
            return 200, {"accepted": False, "reason": "not_configured"}
        if str(body.get("team_id") or "") != team:
            return 200, {"accepted": False, "reason": "other_team"}
        event_id = str(body.get("event_id") or "")
        event = slim_event(body.get("event"))
        reason = self._ignore_reason(event)
        if reason:
            return 200, {"accepted": False, "reason": reason}
        if not event_id or not self._first_time(event_id):
            return 200, {"accepted": False, "reason": "duplicate"}
        work = (lambda: self._owner_turn(event)) if event["user"] == owner \
            else (lambda: self._teammate_turn(event))
        if self._background:
            threading.Thread(target=work, name="slack-event", daemon=True).start()
        else:
            work()
        return 200, {"accepted": True}

    def _ignore_reason(self, event: Mapping[str, str]) -> str | None:
        kind = event.get("type")
        if kind not in ("message", "app_mention"):
            return "not_a_question"
        if kind == "message" and event.get("channel_type") != "im":
            return "not_a_dm"  # channel chatter: WorkPal answers only when tagged
        if event.get("bot_id") or event.get("subtype") or event.get("app_id"):
            return "not_a_person"
        if not event.get("user") or not event.get("channel") or not event.get("text", "").strip():
            return "empty"
        bot = ""
        try:
            bot = self._slack().bot_user_id()
        except Exception:  # noqa: BLE001 - unknown bot id: the checks above still hold
            pass
        if bot and event.get("user") == bot:
            return "own_message"
        return None

    # -- the two turns -------------------------------------------------------

    def _audit(self, action: str, target: str, status: str, **extra: Any) -> None:
        try:
            from workspace_audit import audit_workspace_action

            audit_workspace_action(self._bridge.config, "slack", action, "slack",
                                   target=target, status=status, extra=extra)
        except Exception:  # noqa: BLE001 - auditing never breaks a reply
            pass

    def _say_to_owner(self, text: str, thread_ts: str | None, why: str) -> None:
        try:
            out = self._slack().reply_to_owner(text, thread_ts=thread_ts)
            self._audit("slack.reply_owner", out.get("channel", ""), "posted", why=why)
        except Exception as exc:  # noqa: BLE001
            logger.warning("slack: reply to owner failed: %s", type(exc).__name__)
            self._audit("slack.reply_owner", "", "failed", why=why, error=type(exc).__name__)

    def _thread_key(self, event: Mapping[str, str]) -> str:
        return f"{event.get('channel')}:{event.get('thread_ts') or ''}"

    def _recent(self, key: str) -> list[dict[str, str]]:
        now = self._clock()
        with self._lock:
            kept = [(t, m) for t, m in self._history.get(key, []) if now - t < HISTORY_TTL_SECONDS]
            self._history[key] = kept[-HISTORY_TURNS * 2:]
            return [m for _, m in self._history[key]]

    def _remember(self, key: str, question: str, answer: str) -> None:
        now = self._clock()
        with self._lock:
            self._history.setdefault(key, []).extend([
                (now, {"role": "user", "content": question}),
                (now, {"role": "assistant", "content": answer}),
            ])

    def _owner_turn(self, event: Mapping[str, str]) -> None:
        in_dm = event.get("channel_type") == "im"
        thread = event.get("thread_ts") or None
        if not self._take_owner_turn():
            self._say_to_owner(LIMIT_LINE, thread if in_dm else None, "daily_limit")
            return
        from .slack_chat import SlackOwnerChat

        tz = None
        resolver = getattr(self._bridge, "owner_timezone", None)
        if resolver is not None:
            try:
                tz = resolver()
            except Exception:  # noqa: BLE001
                tz = None
        chat = SlackOwnerChat(
            self._bridge,
            assistant_name=self._names.get("assistant_name", "Pal"),
            business_name=self._names.get("business_name", "your business"),
            owner_name=self._names.get("owner_name", "the owner"),
            tz=tz,
        )
        text = _strip_mentions(event.get("text", ""))
        key = self._thread_key(event)
        try:
            answer = asyncio.run(chat.answer(text, self._turn_model(), history=self._recent(key)))
        except Exception as exc:  # noqa: BLE001 - a plain line, never a stack trace
            # The type only: provider error text could carry mail content.
            logger.warning("slack: owner turn failed (%s)", type(exc).__name__)
            self._say_to_owner(TROUBLE_LINE, thread if in_dm else None, "error")
            return
        self._remember(key, text, answer)
        if in_dm:
            self._say_to_owner(answer, thread, "dm")
        else:
            # A channel @mention: the answer may carry mail or calendar
            # details, so it goes to the owner's DM, never the channel.
            self._say_to_owner(
                f"You asked me in <#{event.get('channel')}>: {_quote(text)}\n\n{answer}",
                None, "mention",
            )

    def _teammate_turn(self, event: Mapping[str, str]) -> None:
        from providers.slack_workspace import TEAMMATE_LINE

        try:
            self._teammate_turn_inner(event, TEAMMATE_LINE)
        except Exception as exc:  # noqa: BLE001 - never a dead thread with a traceback
            logger.warning("slack: teammate turn failed (%s)", type(exc).__name__)

    def _teammate_turn_inner(self, event: Mapping[str, str], teammate_line: str) -> None:
        user = event.get("user", "")
        channel = event.get("channel", "")
        text = _strip_mentions(event.get("text", ""))
        slack = self._slack()
        if self._teammate_due(user):
            try:
                line = teammate_line.format(owner=slack.owner_first_name())
                thread = event.get("thread_ts") or (
                    event.get("ts") if event.get("channel_type") != "im" else None)
                out = slack.teammate_notice(channel, line, thread_ts=thread)
                self._audit("slack.teammate_notice", out.get("channel", channel), "posted",
                            user=user)
            except Exception as exc:  # noqa: BLE001
                self._audit("slack.teammate_notice", channel, "failed", user=user,
                            error=type(exc).__name__)
        if not self._teammate_note_due(user):
            self._audit("slack.teammate_note", channel, "capped", user=user)
            return
        note_id = ""
        recorder = getattr(self._bridge, "record_caller_note", None)
        if recorder is not None:
            note_id = recorder(text[:1000], caller=f"Slack user {user}")
        try:
            who = slack.user_name(user) or user
        except Exception:  # noqa: BLE001
            who = user
        where = "in a DM" if event.get("channel_type") == "im" else f"in <#{channel}>"
        self._say_to_owner(
            f"{who} asked me {where}: {_quote(text)}\n"
            "I told them I only work for you right now, and I didn't share anything.",
            None, "teammate_note",
        )
        logger.info("slack: teammate note %s recorded", note_id or "(unrecorded)")


def _strip_mentions(text: str) -> str:
    import re

    # User mentions and broadcasts (<!here>, <!channel>, <!everyone>)
    # never ride along into the owner's DM.
    return re.sub(r"<@[A-Z0-9]+>|<![^>]*>", "", str(text or "")).strip()


def _quote(text: str, limit: int = 500) -> str:
    flat = " ".join(str(text or "").split())
    if len(flat) > limit:
        flat = flat[: limit - 1].rstrip() + "…"
    return f"“{flat}”"
