#!/usr/bin/env python3
"""The meeting bot driver: the calendar decides, this module dispatches (WP37).

WP34 gave the worker a meeting layer with no bot: detection, prep,
and transcript intake from where transcripts already land. WP37 adds
the bot itself. Ibrahim's decision (Nov 30, 2026): the agent joins
Zoom, Teams and Google Meet calls live, through a meeting-bot
service used as a utility — the way Telnyx is the phone carrier.
The service (providers/meeting_bot.py; Recall.ai first) only joins,
records and transcribes; everything it produces lands in OUR intake,
OUR notes and OUR review queue.

The driver's tick, in order:

* **Poll the bots already out.** Each dispatched bot's status is
  re-read from the provider. The first time a bot is in the call,
  it posts the consent line in the meeting chat (the assistant's
  name, who it takes notes for, that it is recording, and that the
  host can ask it to leave). A bot that finishes hands its
  transcript to WP34's intake as a ``bot:<bot id>`` candidate, so
  the note, summary and queue items come from the same code path
  as a Drive or drop-folder transcript. A bot that finishes with
  no transcript — meeting cancelled, bot removed, nobody joined —
  records exactly that in the meeting state and produces no note.
  A bot that fails is retried ONCE (a replacement bot) while its
  meeting is still joinable; a second failure is terminal and
  recorded, never a retry loop.
* **Retry failed dispatches.** A create that failed (the service
  unreachable at dispatch time) gets the same one-retry budget.
* **Dispatch new bots.** The calendar is read, WP34's
  ``detect_meeting`` finds the meetings, and a bot is dispatched
  for a meeting starting within the join window (2 minutes before
  its start, until its end) only when the shared join decision
  (providers/meeting_bot.join_decision) says yes: the provider is
  configured, the workspace's ``meetings.auto_join`` is on (default
  OFF — the standing behaviour), the platform is enabled, and the
  meeting has a join link. The bot's display name is the
  assistant's resolved name (WP31) plus " · WorkPal Notes".

State — ``meetings/.bot-state.json`` in the workspace, one entry
per meeting (dispatched bot id, status, attempts, whether the
consent line was posted, the failure when there is one, the note
when one was written) — is what makes restarts safe: a meeting
with an entry is never dispatched twice, and a bot already out is
picked up where the state says it stands. The config is re-read
every tick, so the owner flipping ``meetings.auto_join`` in
company.yaml takes effect on the next cycle with no restart (the
WP31 pattern). Polling runs even when auto-join is off: a bot
already in a call when the owner switches it off is still followed
to completion — the switch gates dispatch, not abandonment.

Safety, in the order it is checked:

* No workspace (sample mode) or the switch off
  (``MWP_MEETING_BOT=off``): the starter returns None and nothing
  runs. Unconfigured provider or auto-join off: every tick is a
  quiet no-op — no bots, no state writes, no error loop.
* Nothing here can take down a live call. The run loop catches
  every tick error, logs it by class, and continues; the worker
  starts the driver on its own thread, and a failure to start is
  logged while the worker carries on.
* Logs and tick summaries are counts and statuses only — no
  transcript text, no meeting content.
"""
from __future__ import annotations

import hashlib
import json
import logging
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

# The foundation's scripts (meeting_links, meeting_notes, providers)
# are imported the same way scheduler_driver imports them.
_SCRIPTS = Path(__file__).resolve().parent.parents[1] / "shared" / "scripts"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from .voice_config import (  # noqa: E402
    resolve_assistant_name,
    resolve_meeting_bot_settings,
    resolve_workspace_dir,
)

logger = logging.getLogger("mwp_voice.meeting_bot_driver")

# A bot is dispatched from 2 minutes before a meeting's start until
# its end (a worker that boots mid-meeting still joins it).
JOIN_EARLY = timedelta(minutes=2)
# A meeting with no end on the calendar is treated as one hour.
DEFAULT_DURATION = timedelta(hours=1)
# One dispatch + one retry, then the failure stands (the WP34 rule:
# no retry loops).
MAX_ATTEMPTS = 2
MAX_DELETE_ATTEMPTS = 5  # WP71: a recording delete that keeps failing stops here

STATE_FILENAME = ".bot-state.json"

# Driver-level entry statuses. dispatched/joining/in_call/processing
# mirror the provider's normalized statuses while a bot is live;
# done / no_transcript / failed are terminal; create_failed is a
# dispatch that never produced a bot and still holds retry budget.
TERMINAL_ENTRY_STATUSES = frozenset({"done", "no_transcript", "failed", "removed"})
_ENTRY_FROM_BOT_STATUS = {
    "scheduled": "dispatched",
    "joining": "joining",
    "in_call": "in_call",
    "processing": "processing",
}

# Injectable seams (tests fake each; production composes the real ones).
ProviderFactory = Callable[[Any], Any]
ClientFactory = Callable[[Any], Any]
ConfigLoader = Callable[[Path], Mapping[str, Any] | None]
Intake = Callable[[Any, Mapping[str, Any]], Mapping[str, Any]]


# ─── small helpers ────────────────────────────────────────────────────


def _parse_dt(value: Any) -> datetime | None:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        parsed = value
    else:
        text = str(value).strip()
        if not text:
            return None
        if text.endswith("Z"):
            text = f"{text[:-1]}+00:00"
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            try:
                parsed = datetime.strptime(text[:10], "%Y-%m-%d")
            except ValueError:
                return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def meeting_key(meeting: Mapping[str, Any]) -> str:
    """The state key for a meeting: its calendar id, or a stable hash."""
    meeting_id = str(meeting.get("id") or "").strip()
    if meeting_id:
        return meeting_id
    raw = f"{meeting.get('join_url') or ''}|{meeting.get('start') or ''}"
    return "anon:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _meeting_window(meeting: Mapping[str, Any]) -> tuple[datetime | None, datetime | None]:
    start = _parse_dt(meeting.get("start"))
    end = _parse_dt(meeting.get("end"))
    if start is not None and end is None:
        end = start + DEFAULT_DURATION
    return start, end


def _business_label(env: Mapping[str, str], config: Mapping[str, Any]) -> str:
    """Who the bot takes notes for: env, then company, then the owner."""
    named = (env.get("MWP_BUSINESS_NAME") or "").strip()
    if named:
        return named
    company = config.get("company")
    if isinstance(company, Mapping) and str(company.get("name") or "").strip():
        return str(company["name"]).strip()
    user = config.get("user")
    if isinstance(user, Mapping) and str(user.get("name") or "").strip():
        return str(user["name"]).strip()
    return "the owner"


def consent_message(assistant_name: str, business_label: str) -> str:
    """The line the bot posts in the meeting chat when it joins."""
    return (
        f"Hi, I'm {assistant_name}, joining to take notes for {business_label}. "
        "I'm recording this meeting; let the host know if you'd like me to leave."
    )


# ─── production seams ─────────────────────────────────────────────────


def _load_workspace_config(root: Path) -> Mapping[str, Any] | None:
    """The workspace config: company.yaml, plus connections.yaml's sections.

    A workspace keeps ``company.yaml`` (the company, the assistant,
    the ``meetings`` switch) and ``connections.yaml`` (the
    ``integrations`` and ``connections`` sections the providers
    read) side by side; the providers expect one mapping, so the
    connections file's sections fill in whatever the company file
    does not carry. Anything unreadable is None — a broken config
    must never dispatch a bot, only ever leave the driver quiet.
    """
    try:
        import config_loader

        config = config_loader.load_config(root / "company.yaml", quiet=True)
    except Exception:
        return None
    if config is None:
        return None
    data: dict[str, Any] = {key: config[key] for key in config.keys()}
    if "connections" not in data or "integrations" not in data:
        try:
            import yaml

            extra = yaml.safe_load(
                (root / "connections.yaml").read_text(encoding="utf-8")
            )
            if isinstance(extra, Mapping):
                for key in ("connections", "integrations"):
                    if key not in data and isinstance(extra.get(key), Mapping):
                        data[key] = extra[key]
        except Exception:
            pass  # no connections file: the sections simply stay absent
    return data


def _production_client(config: Any) -> Any:
    try:
        from workspace_client import get_workspace_client

        return get_workspace_client(config)
    except Exception:
        return None


def _production_intake_factory(root: Path) -> Intake:
    def _intake(config: Any, candidate: Mapping[str, Any]) -> Mapping[str, Any]:
        import meeting_notes
        from providers.meeting_bot import meeting_notes_enabled

        from .meeting_followup import summarizer_for

        # WP71: the call model writes the notes (MWP_MEETING_SUMMARIZER
        # =extractive switches back); a model failure falls back too.
        # Switched off, the WP37 extractive notes stand.
        return meeting_notes.run_intake(
            config, project_root=root, extra_candidates=[candidate],
            summarizer=summarizer_for() if meeting_notes_enabled() else None,
        )

    return _intake


def _production_notifier(root: Path) -> Any:
    def _notify(config: Any, record_keys: list[str]) -> None:
        import meeting_notes
        from providers.meeting_bot import meeting_notes_enabled

        from .meeting_followup import notify_owner_in_slack

        if not meeting_notes_enabled():
            return

        wanted = set(record_keys)
        for record in meeting_notes.read_recent(root / "meetings"):
            if record.get("key") in wanted:
                notify_owner_in_slack(config, record)

    return _notify


# ─── the driver ───────────────────────────────────────────────────────


class MeetingBotDriver:
    """Ticks on an interval; dispatches and follows meeting bots."""

    def __init__(
        self,
        workspace_root: str | Path,
        *,
        tick_seconds: float = 60.0,
        env: Mapping[str, str] | None = None,
        provider_factory: ProviderFactory | None = None,
        client_factory: ClientFactory | None = None,
        config_loader: ConfigLoader | None = None,
        intake: Intake | None = None,
        now_fn: Callable[[], datetime] | None = None,
        notify: Callable[[Any, list[str]], None] | None = None,
    ) -> None:
        import os

        self.workspace_root = Path(workspace_root)
        self.tick_seconds = tick_seconds
        self._env: Mapping[str, str] = os.environ if env is None else env
        self._provider_factory = provider_factory or self._default_provider
        self._client_factory = client_factory or _production_client
        self._config_loader = config_loader or _load_workspace_config
        self._intake = intake or _production_intake_factory(self.workspace_root)
        # WP71: tests inject intake and leave notify off; production
        # pairs the real intake with the real notice.
        self._notify = notify if notify is not None else (
            None if intake is not None else _production_notifier(self.workspace_root))
        self._now_fn = now_fn or (lambda: datetime.now(timezone.utc))
        self._stop = threading.Event()

    # -- seams -----------------------------------------------------------

    def _default_provider(self, config: Any) -> Any:
        from providers.meeting_bot import get_meeting_bot_provider

        return get_meeting_bot_provider(config, env=self._env)

    # -- state -------------------------------------------------------------

    @property
    def _state_path(self) -> Path:
        return self.workspace_root / "meetings" / STATE_FILENAME

    def _load_state(self) -> dict[str, Any]:
        try:
            data = json.loads(self._state_path.read_text(encoding="utf-8"))
        except Exception:
            return {"meetings": {}}
        if isinstance(data, dict) and isinstance(data.get("meetings"), dict):
            return data
        return {"meetings": {}}

    def _save_state(self, state: Mapping[str, Any]) -> None:
        path = self._state_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")

    # -- one bot's lifecycle -------------------------------------------------

    def _create_bot(
        self, provider: Any, config: Mapping[str, Any], meeting: Mapping[str, Any]
    ) -> str:
        assistant = resolve_assistant_name(self._env, config)
        return provider.create_bot(
            str(meeting.get("join_url") or ""),
            f"{assistant} · WorkPal Notes",
            metadata={
                "source": "my-work-pal",
                "meeting_id": str(meeting.get("id") or ""),
                "platform": str(meeting.get("platform") or ""),
            },
        )

    def _dispatch(
        self,
        provider: Any,
        config: Mapping[str, Any],
        meeting: Mapping[str, Any],
        entries: dict[str, Any],
        summary: dict[str, int],
        *,
        attempts: int,
    ) -> None:
        """Create a bot for a meeting and record the entry. Never raises."""
        key = meeting_key(meeting)
        try:
            bot_id = self._create_bot(provider, config, meeting)
        except Exception as exc:
            entries[key] = {
                **_entry_seed(meeting),
                "bot_id": None,
                "status": "create_failed" if attempts < MAX_ATTEMPTS else "failed",
                "attempts": attempts,
                "chat_sent": False,
                "failure": f"bot dispatch failed: {type(exc).__name__}",
                "updated_at": self._now_fn().isoformat(),
            }
            summary["failed"] += 1
            logger.warning(
                "meeting bot: dispatch for %r failed (%s), attempt %s of %s",
                str(meeting.get("title") or "meeting"),
                type(exc).__name__,
                attempts,
                MAX_ATTEMPTS,
            )
            return
        entries[key] = {
            **_entry_seed(meeting),
            "bot_id": bot_id,
            "status": "dispatched",
            "attempts": attempts,
            "chat_sent": False,
            "failure": "",
            "updated_at": self._now_fn().isoformat(),
        }
        summary["dispatched"] += 1
        logger.info(
            "meeting bot: dispatched to %r (%s)",
            str(meeting.get("title") or "meeting"),
            str(meeting.get("platform") or "video link"),
        )

    def _finish_bot(
        self,
        provider: Any,
        config: Mapping[str, Any],
        entry: dict[str, Any],
        bot: Mapping[str, Any],
        summary: dict[str, int],
    ) -> None:
        """A bot reached 'done': transcript -> WP34 intake, exactly once."""
        from providers.meeting_bot import meeting_notes_enabled

        from .meeting_consent import KICKED, load_stops, not_captured_reason

        bot_id = str(entry.get("bot_id") or "")
        sub_code = str(bot.get("sub_code") or "").strip().lower()
        if bot_id in load_stops(self.workspace_root):  # re-read: a stop may land mid-tick
            entry["stop_requested"] = True
        if entry.get("stop_requested") or (
                sub_code in KICKED and meeting_notes_enabled(self._env)):
            # WP71: a participant's stop or the host's removal. Delete
            # what the service holds; never fetch the transcript.
            self._discard(provider, config, entry, summary)
            return
        try:
            transcript = provider.get_transcript(bot_id)
        except Exception as exc:
            # Not terminal: the transcript may simply not be ready.
            # The entry stays live and the next tick tries again; the
            # intake's own state would stop a duplicate regardless.
            logger.warning(
                "meeting bot: transcript fetch for bot %s failed (%s); "
                "will retry on the next tick",
                bot_id,
                type(exc).__name__,
            )
            return
        if not str(transcript or "").strip():
            entry["status"] = "no_transcript"
            entry["failure"] = (
                str(bot.get("message") or "").strip()
                or "the bot finished without a transcript "
                "(meeting cancelled, bot removed, or nobody joined)"
            )
            entry["updated_at"] = self._now_fn().isoformat()
            summary["completed"] += 1
            logger.info(
                "meeting bot: %r ended with no transcript (%s)",
                str(entry.get("title") or "meeting"),
                entry["failure"],
            )
            self._not_captured(config, entry, not_captured_reason(sub_code, empty=True))
            return
        meeting = _entry_meeting(entry)
        # WP71: a meeting joined on the owner's word says so, and what
        # the owner said it is about steers the notes.
        from providers.meeting_bot import load_join_details

        detail = load_join_details(self.workspace_root, env=self._env).get(meeting["id"]) or {}
        if detail.get("choice") == "join":
            meeting["joined_on_request"] = True
            if str(detail.get("about") or "").strip():
                meeting["owner_note"] = str(detail["about"])
        candidate = {
            "key": f"bot:{bot_id}",
            "source": "WorkPal meeting bot",
            "meeting": meeting,
            "label": str(entry.get("title") or "Meeting"),
            "text": str(transcript),
        }
        result = self._intake(config, candidate)
        entry["status"] = "done"
        records = result.get("records") if isinstance(result, Mapping) else None
        if isinstance(records, list) and records and self._notify is not None:
            try:  # WP71: the owner hears about it (Slack DM when Slack is on)
                self._notify(config, [str(r) for r in records])
            except Exception as exc:
                logger.warning("meeting bot: owner notice failed (%s)", type(exc).__name__)
        notes = result.get("notes") if isinstance(result, Mapping) else None
        if isinstance(notes, list) and notes:
            entry["note"] = str(notes[0])
            summary["notes"] += len(notes)
        entry["updated_at"] = self._now_fn().isoformat()
        summary["completed"] += 1
        logger.info(
            "meeting bot: %r finished; transcript handed to the intake",
            str(entry.get("title") or "meeting"),
        )

    def _discard(self, provider: Any, config: Mapping[str, Any], entry: dict[str, Any],
                 summary: dict[str, int]) -> None:
        """WP71: end a capture the meeting refused: delete the service's
        recording, write no note, tell the owner. A delete that keeps
        failing stops after MAX_DELETE_ATTEMPTS and says so honestly."""
        from .meeting_consent import REASON_DELETE_FAILED, REASON_KICKED, REASON_STOPPED

        bot_id = str(entry.get("bot_id") or "")
        reason = REASON_STOPPED if entry.get("stop_requested") else REASON_KICKED
        try:
            provider.delete_media(bot_id)
        except Exception as exc:
            tries = int(entry.get("delete_attempts") or 0) + 1
            entry["delete_attempts"] = tries
            entry["updated_at"] = self._now_fn().isoformat()
            if tries < MAX_DELETE_ATTEMPTS:
                entry["status"] = "deleting"  # not terminal: the next tick retries
                logger.warning("meeting bot: recording delete failed (%s); retrying",
                               type(exc).__name__)
                return
            entry["status"] = "removed"
            entry["failure"] = REASON_DELETE_FAILED
            summary["completed"] += 1
            logger.warning("meeting bot: recording delete failed %s times (%s); "
                           "giving up, owner told", tries, type(exc).__name__)
            self._not_captured(config, entry, REASON_DELETE_FAILED)
            return
        entry["status"] = "removed"
        entry["failure"] = reason
        entry["updated_at"] = self._now_fn().isoformat()
        summary["completed"] += 1
        self._not_captured(config, entry, reason)
        logger.info("meeting bot: capture ended by the meeting; recording deleted")

    def _not_captured(self, config: Mapping[str, Any], entry: Mapping[str, Any],
                      reason: str) -> None:
        """WP71: a meeting the bot could not capture is never silently absent."""
        from providers.meeting_bot import meeting_notes_enabled

        if not meeting_notes_enabled(self._env):
            return
        import meeting_notes

        key = f"bot:{entry.get('bot_id') or meeting_key(_entry_meeting(entry))}"
        try:
            meeting_notes.record_recent(self.workspace_root / "meetings", {
                "key": key,
                "title": str(entry.get("title") or "Meeting")[:160],
                "start": str(entry.get("start") or ""),
                "platform": str(entry.get("platform") or ""),
                "captured": False,
                "reason": reason,
                "written_at": self._now_fn().isoformat(),
            })
        except Exception as exc:
            logger.warning("meeting bot: not-captured record failed (%s)", type(exc).__name__)
            return
        if self._notify is not None:
            try:
                self._notify(config, [key])
            except Exception as exc:
                logger.warning("meeting bot: owner notice failed (%s)", type(exc).__name__)

    def _poll_bots(
        self,
        provider: Any,
        config: Mapping[str, Any],
        entries: dict[str, Any],
        now: datetime,
        summary: dict[str, int],
    ) -> bool:
        """Follow every live bot one step. Returns True when state changed."""
        from .meeting_consent import load_stops

        changed = False
        stops = load_stops(self.workspace_root)
        for entry in entries.values():
            if not isinstance(entry, dict):
                continue
            if entry.get("status") in TERMINAL_ENTRY_STATUSES:
                continue
            if entry.get("status") == "create_failed" or not entry.get("bot_id"):
                continue  # the dispatch retry below owns these
            summary["active"] += 1
            if str(entry["bot_id"]) in stops and not entry.get("stop_requested"):
                entry["stop_requested"] = True  # WP71: a participant typed the stop
                changed = True
                try:
                    provider.leave_call(str(entry["bot_id"]))
                except Exception as exc:
                    logger.warning("meeting bot: leave after stop failed (%s)", type(exc).__name__)
            try:
                bot = provider.get_bot(str(entry["bot_id"]))
            except Exception as exc:
                logger.warning(
                    "meeting bot: status read failed (%s); leaving the "
                    "entry as it stands",
                    type(exc).__name__,
                )
                continue
            status = str(bot.get("status") or "")
            if status == "done":
                before = (entry.get("status"), entry.get("delete_attempts"))
                self._finish_bot(provider, config, entry, bot, summary)
                changed = changed or (entry.get("status"), entry.get("delete_attempts")) != before
                continue
            if status == "failed" and entry.get("stop_requested"):
                # WP71: never send a bot back into a meeting that asked
                # it to leave; delete what was held instead.
                before = (entry.get("status"), entry.get("delete_attempts"))
                self._discard(provider, config, entry, summary)
                changed = changed or (entry.get("status"), entry.get("delete_attempts")) != before
                continue
            if status == "failed":
                entry["failure"] = (
                    str(bot.get("message") or "").strip()
                    or f"the bot service reported a failure ({bot.get('code') or 'fatal'})"
                )
                _start, end = _meeting_window(entry)
                attempts = int(entry.get("attempts") or 1)
                if attempts < MAX_ATTEMPTS and (end is None or now < end):
                    meeting = _entry_meeting(entry)
                    entry["bot_id"] = None  # replaced by _dispatch below
                    self._dispatch(
                        provider, config, meeting, entries, summary,
                        attempts=attempts + 1,
                    )
                    summary["retried"] += 1
                else:
                    from .meeting_consent import not_captured_reason

                    entry["status"] = "failed"
                    entry["updated_at"] = self._now_fn().isoformat()
                    summary["failed"] += 1
                    self._not_captured(
                        config, entry, not_captured_reason(str(bot.get("sub_code") or "")))
                    logger.warning(
                        "meeting bot: %r failed for good (%s)",
                        str(entry.get("title") or "meeting"),
                        entry["failure"],
                    )
                changed = True
                continue
            mapped = _ENTRY_FROM_BOT_STATUS.get(status)
            if mapped and entry.get("status") != mapped:
                entry["status"] = mapped
                entry["updated_at"] = self._now_fn().isoformat()
                changed = True
            if status == "in_call" and not entry.get("chat_sent"):
                if getattr(provider, "supports_chat_message", False):
                    assistant = resolve_assistant_name(self._env, config)
                    line = consent_message(assistant, _business_label(self._env, config))
                    from providers.meeting_bot import meeting_notes_enabled

                    if (getattr(provider, "supports_stop_command", False)
                            and meeting_notes_enabled(self._env)):
                        from .meeting_consent import STOP_LINE

                        line = f"{line} {STOP_LINE}"
                    try:
                        sent = provider.send_chat_message(str(entry["bot_id"]), line)
                    except Exception as exc:
                        logger.warning(
                            "meeting bot: consent message failed (%s); "
                            "it retries on the next tick",
                            type(exc).__name__,
                        )
                        sent = False
                    if sent:
                        entry["chat_sent"] = True
                        entry["updated_at"] = self._now_fn().isoformat()
                        summary["chat_sent"] += 1
                        changed = True
        return changed

    # -- the tick -------------------------------------------------------------

    def tick(self, now: datetime | None = None) -> dict[str, Any]:
        """One pass: follow live bots, then dispatch what is due.

        Never raises: a config that will not load, a calendar that
        will not read, a provider that errors — each leaves the tick
        quiet rather than the worker hurt.
        """
        now = now or self._now_fn()
        summary: dict[str, Any] = {
            "status": "idle",
            "dispatched": 0,
            "retried": 0,
            "chat_sent": 0,
            "completed": 0,
            "notes": 0,
            "failed": 0,
            "active": 0,
        }
        try:
            config = self._config_loader(self.workspace_root)
        except Exception:
            config = None
        if config is None:
            summary["reason"] = "workspace config unavailable"
            return summary
        provider = self._provider_factory(config)
        state = self._load_state()
        entries: dict[str, Any] = state["meetings"]
        changed = False

        # 1. Follow the bots already out — even with auto-join now
        # off, a bot in a call is followed to completion.
        if provider.configured():
            changed = self._poll_bots(provider, config, entries, now, summary) or changed

        # 2+3. Dispatch: fresh meetings in the join window, plus the
        # one retry a failed dispatch is owed. join_decision is the
        # single gate — the same answer the brief prints.
        from providers.meeting_bot import join_decision, load_join_choices, load_meeting_scope

        # WP71: the owner's per-meeting word and scope ({} / None when switched off).
        choices = load_join_choices(self.workspace_root, env=self._env)
        scope = load_meeting_scope(self.workspace_root, env=self._env)

        if provider.configured():
            client = self._client_factory(config)
            meetings: list[dict[str, Any]] = []
            if client is not None and client.supports("calendar.list"):
                try:
                    start = now.date().isoformat()
                    end = (now + timedelta(days=2)).date().isoformat()
                    events = client.calendar_list(start, end)
                except Exception:
                    events = []
                from meeting_links import detect_meetings

                meetings = detect_meetings(events if isinstance(events, list) else [])
            for meeting in meetings:
                key = meeting_key(meeting)
                entry = entries.get(key)
                if isinstance(entry, dict) and entry.get("status") != "create_failed":
                    continue  # already dispatched, live or settled: never twice
                if not join_decision(config, meeting, provider=provider,
                                     choices=choices, scope=scope)["will_join"]:
                    continue
                start_dt, end_dt = _meeting_window(meeting)
                if start_dt is None or end_dt is None:
                    continue
                if now < start_dt - JOIN_EARLY or now >= end_dt:
                    continue  # not yet, or already over
                attempts = 1
                if isinstance(entry, dict):  # a create_failed retry
                    attempts = int(entry.get("attempts") or 1) + 1
                    summary["retried"] += 1
                self._dispatch(provider, config, meeting, entries, summary, attempts=attempts)
                changed = True
            # A create_failed entry whose meeting left the calendar
            # (or ended) settles as failed rather than lingering.
            for key, entry in entries.items():
                if not isinstance(entry, dict) or entry.get("status") != "create_failed":
                    continue
                if any(meeting_key(m) == key for m in meetings):
                    continue
                _s, end_dt = _meeting_window(entry)
                if end_dt is not None and now >= end_dt:
                    entry["status"] = "failed"
                    entry["updated_at"] = now.isoformat()
                    changed = True

        if changed:
            try:
                self._save_state(state)
            except Exception:
                logger.exception("meeting bot: state save failed")
        summary["status"] = "ran"
        return summary

    def run(self) -> None:
        """Tick, wait, repeat, until stopped. The first tick is immediate."""
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:
                logger.exception("meeting bot: tick failed; continuing")
            self._stop.wait(self.tick_seconds)

    def stop(self) -> None:
        self._stop.set()


def _entry_seed(meeting: Mapping[str, Any]) -> dict[str, Any]:
    """The meeting facts an entry carries (enough to rebuild the record)."""
    return {
        "meeting_id": str(meeting.get("id") or ""),
        "title": str(meeting.get("title") or "Untitled meeting"),
        "start": str(meeting.get("start") or ""),
        "end": str(meeting.get("end") or ""),
        "platform": str(meeting.get("platform") or ""),
        "join_url": str(meeting.get("join_url") or ""),
        "attendees": [str(a) for a in meeting.get("attendees") or []],
        "organizer": str(meeting.get("organizer") or ""),
    }


def _entry_meeting(entry: Mapping[str, Any]) -> dict[str, Any]:
    """The WP34 meeting record an entry stands for."""
    return {
        "id": str(entry.get("meeting_id") or ""),
        "title": str(entry.get("title") or "Untitled meeting"),
        "start": str(entry.get("start") or ""),
        "end": str(entry.get("end") or ""),
        "platform": str(entry.get("platform") or ""),
        "join_url": str(entry.get("join_url") or ""),
        "attendees": [str(a) for a in entry.get("attendees") or []],
        "organizer": str(entry.get("organizer") or ""),
    }


# -- worker glue -----------------------------------------------------------------


def build_meeting_bot_driver(
    env: Mapping[str, str] | None = None,
) -> MeetingBotDriver | None:
    """The driver for this environment, or None when it stays off.

    Off means: the switch says off, or there is no real workspace
    (sample mode) — the driver serves the configured workspace only.
    Whether any bot is ever dispatched is the workspace config's
    business (provider configured + meetings.auto_join), not this
    function's.
    """
    settings = resolve_meeting_bot_settings(env)
    if not settings.enabled:
        return None
    workspace = resolve_workspace_dir(env)
    if not workspace:
        return None
    return MeetingBotDriver(
        workspace, tick_seconds=settings.tick_seconds, env=env
    )


def start_meeting_bot_in_background(
    env: Mapping[str, str] | None = None,
) -> threading.Thread | None:
    """Start the driver on its own daemon thread; None when it is off.

    The worker's live calls own the main loop; the meeting bot gets
    a thread of its own so nothing it does — a slow provider read, a
    foundation hiccup, an outright bug — can reach a call in
    progress. Any failure here is logged and swallowed for the same
    reason: the worker carries on without it.
    """
    try:
        driver = build_meeting_bot_driver(env=env)
        if driver is None:
            return None

        def _run() -> None:
            try:
                driver.run()
            except Exception:
                logger.exception("meeting bot driver stopped unexpectedly")

        thread = threading.Thread(target=_run, name="mwp-meeting-bot", daemon=True)
        thread.start()
        return thread
    except Exception:
        logger.exception("meeting bot driver failed to start; worker continues without it")
        return None
