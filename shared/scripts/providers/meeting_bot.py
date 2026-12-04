#!/usr/bin/env python3
"""Meeting-bot provider seam (WP37) — the agent joins calls live.

Ibrahim's decision (Nov 30, 2026): "let have our agent join calls."
The joining runs through a meeting-bot service used as a UTILITY,
the way the phone carrier (Telnyx) is a utility: our code, brain,
notes and review queue stay ours; the service only joins the call,
records it and transcribes it. This module is the seam that keeps
that true — every provider-specific fact lives here, behind one
interface, so the service can be swapped, or replaced later by our
own platform bot registrations (an Azure bot for Teams, a Zoom
Meeting SDK app), without the driver, the intake or the brief
changing at all.

The interface (:class:`MeetingBotProvider`):

* ``create_bot(meeting_url, bot_name, metadata=...)`` -> bot id
* ``get_bot(bot_id)`` -> a NORMALIZED status dict:
  ``{id, status, code, message, meeting_url}`` where ``status`` is
  one of ``scheduled`` / ``joining`` / ``in_call`` / ``processing`` /
  ``done`` / ``failed``. ``done`` and ``failed`` are terminal.
  ``code`` is the provider's own latest status word, kept so logs
  and state can say exactly what the service reported.
* ``get_transcript(bot_id)`` -> transcript text, one
  ``"Speaker: words"`` line per utterance, or "" when the bot has
  no transcript (nobody joined, the bot was removed, the meeting
  was cancelled — the driver records that plainly, from the bot's
  own status message where the service gives one).
* ``send_chat_message(bot_id, message)`` -> bool, for providers
  that support it (``supports_chat_message``).

The first provider is Recall.ai (:class:`RecallMeetingBotProvider`).
ALL Recall specifics — the regional base URL, the ``Token`` auth
header, the ``/api/v1/bot/`` endpoints, the status-change codes —
live in that one class, over one injectable HTTP seam, so a
correction to the Recall mapping touches only this file.

Configuration is the house pattern (WP34's Zoom seam, WP35's
Slack): the workspace config's ``connections.meeting_bot`` section
names the provider, the API key's ENVIRONMENT VARIABLE (default
``RECALL_API_KEY``) and optionally the base URL — never a key value.
Without the key the provider reports not connected with a plain
reason and fabricates nothing: no bot, no status, no transcript.

WP42 adds an operations fallback so a workspace whose config file
cannot be edited from outside (the pilot's lives on the worker's
data volume) can still be wired: where the workspace section is
silent, the worker's environment speaks, field by field —
``RECALL_API_KEY`` is the default key variable, and
``RECALL_API_BASE_URL`` can name the region (the pilot's Recall
workspace is US West: ``https://us-west-2.recall.ai``). Explicit
workspace config always wins over the environment. The fallback
configures the provider only; it never turns ``meetings.auto_join``
on — that stays the owner's switch in company.yaml.

Auto-join policy also lives here, so the driver and the daily brief
can never disagree about whether a bot will join:

* ``meetings.auto_join`` in company.yaml — default FALSE. Off is
  the standing behaviour: the bot joins nothing until the owner
  turns it on.
* ``meetings.join_platforms`` — an optional list (``zoom``,
  ``google_meet``, ``teams``, ``other``); absent means all
  platforms.
* :func:`join_decision` answers for one meeting:
  ``{will_join, reason}`` in plain words.
"""
from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping

PROVIDER_NAME = "recall"
DEFAULT_API_KEY_ENV = "RECALL_API_KEY"
DEFAULT_API_BASE_URL_ENV = "RECALL_API_BASE_URL"
DEFAULT_RECALL_BASE_URL = "https://us-east-1.recall.ai"
CHAT_WEBHOOK_ENV = "MWP_RECALL_CHAT_WEBHOOK_URL"

# Normalized bot statuses. done/failed are the terminal pair.
STATUS_SCHEDULED = "scheduled"
STATUS_JOINING = "joining"
STATUS_IN_CALL = "in_call"
STATUS_PROCESSING = "processing"
STATUS_DONE = "done"
STATUS_FAILED = "failed"
TERMINAL_STATUSES = frozenset({STATUS_DONE, STATUS_FAILED})


class MeetingBotError(RuntimeError):
    """A meeting-bot provider failure, in the provider's own words."""


class MeetingBotNotConfiguredError(MeetingBotError):
    """No API key: the provider cannot create or read any bot."""


# ─── config ───────────────────────────────────────────────────────────


def meeting_bot_config(config: Any) -> dict[str, Any]:
    """The ``connections.meeting_bot`` section of a config ({} if absent)."""
    if not isinstance(config, Mapping):
        return {}
    connections = config.get("connections")
    if not isinstance(connections, Mapping):
        return {}
    section = connections.get("meeting_bot")
    return dict(section) if isinstance(section, Mapping) else {}


def meetings_config(config: Any) -> dict[str, Any]:
    """The top-level ``meetings`` section of company.yaml ({} if absent)."""
    if not isinstance(config, Mapping):
        return {}
    section = config.get("meetings")
    return dict(section) if isinstance(section, Mapping) else {}


_TRUTHY = frozenset({"true", "yes", "on", "1"})


def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in _TRUTHY
    return False


def auto_join_enabled(config: Any) -> bool:
    """company.yaml ``meetings.auto_join`` — default FALSE, always."""
    return _truthy(meetings_config(config).get("auto_join"))


def join_platforms(config: Any) -> list[str] | None:
    """company.yaml ``meetings.join_platforms``; None means all platforms."""
    raw = meetings_config(config).get("join_platforms")
    if not isinstance(raw, (list, tuple)):
        return None
    platforms = [str(p).strip().lower() for p in raw if str(p).strip()]
    return platforms or None


# ─── per-meeting choices (WP71) ───────────────────────────────────────
# The owner can say "take notes in my 2pm" or "skip my 2pm" (on a call
# or in Slack). The choice is kept per calendar event id in the
# workspace, and join_decision reads it, so the driver and the brief
# never disagree. "skip" always wins; "join" works even with
# meetings.auto_join off (the plan's opt-in per meeting).

CHOICES_FILENAME = ".join-choices.json"
CHOICES_KEEP_DAYS = 14

# WP71: the whole owner-facing meeting-notes capability (the owner's
# per-meeting word and scope, AI notes, the card, the brief lines, the
# Slack DM, not-captured notices) sits behind one switch that starts
# OFF. Off, the WP37 bot behaves exactly as before (meetings.auto_join).
FEATURE_ENV = "MWP_MEETING_NOTES"

# The owner's scope, the field's pattern: which meetings get notes
# without being asked. "manual" (the default) means only those the
# owner picks.
SCOPES = ("manual", "external", "internal", "all")


def meeting_notes_enabled(env: Mapping[str, str] | None = None) -> bool:
    env = os.environ if env is None else env
    return str(env.get(FEATURE_ENV, "") or "").strip() == "1"


def _choices_path(root: Any) -> Path:
    return Path(root) / "meetings" / CHOICES_FILENAME


def _read_choices_file(root: Any) -> dict[str, Any]:
    try:
        data = json.loads(_choices_path(root).read_text(encoding="utf-8"))
    except Exception:
        return {}
    return dict(data) if isinstance(data, Mapping) else {}


def load_join_details(root: Any, *, env: Mapping[str, str] | None = None) -> dict[str, dict[str, Any]]:
    """{event id: {"choice", "about", "title"}}; {} when none, unreadable or switched off."""
    if not root or not meeting_notes_enabled(env):
        return {}
    out: dict[str, dict[str, Any]] = {}
    choices = _read_choices_file(root).get("choices") or {}
    for key, value in choices.items() if isinstance(choices, Mapping) else []:
        detail = dict(value) if isinstance(value, Mapping) else {"choice": value}
        if detail.get("choice") in ("join", "skip"):
            out[str(key)] = detail
    return out


def load_join_choices(root: Any, *, env: Mapping[str, str] | None = None) -> dict[str, str]:
    """{calendar event id: "join" | "skip"}; {} when none, unreadable or switched off."""
    return {k: str(v["choice"]) for k, v in load_join_details(root, env=env).items()}


def load_meeting_scope(root: Any, *, env: Mapping[str, str] | None = None) -> str | None:
    """The owner's scope, or None when switched off (config auto_join rules)."""
    if not root or not meeting_notes_enabled(env):
        return None
    scope = str(_read_choices_file(root).get("scope") or "manual")
    return scope if scope in SCOPES else "manual"


def _write_choices_file(root: Any, data: Mapping[str, Any]) -> None:
    path = _choices_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(dict(data), handle)
    os.replace(tmp, path)


_CHOICES_LOCK = threading.Lock()


def set_meeting_scope(root: Any, scope: str) -> None:
    if scope not in SCOPES:
        raise ValueError(f"scope must be one of {', '.join(SCOPES)}")
    with _CHOICES_LOCK:
        data = _read_choices_file(root)
        data["scope"] = scope
        _write_choices_file(root, data)


def set_join_choice(root: Any, meeting_id: str, choice: str, *, title: str = "",
                    about: str = "", now: datetime | None = None) -> None:
    """Record the owner's choice for one meeting (owner-only file)."""
    with _CHOICES_LOCK:
        _set_join_choice(root, meeting_id, choice, title=title, about=about, now=now)


def _set_join_choice(root: Any, meeting_id: str, choice: str, *, title: str,
                     about: str, now: datetime | None) -> None:
    if choice not in ("join", "skip"):
        raise ValueError("choice must be 'join' or 'skip'")
    meeting_id = str(meeting_id or "").strip()
    if not meeting_id:
        raise ValueError("a meeting id is needed")
    now = now or datetime.now(timezone.utc)
    data = _read_choices_file(root)
    choices = dict(data.get("choices") or {}) if isinstance(data.get("choices"), Mapping) else {}
    cutoff = now - timedelta(days=CHOICES_KEEP_DAYS)
    kept: dict[str, Any] = {}
    for key, value in choices.items():
        at = value.get("at") if isinstance(value, Mapping) else None
        try:
            if at and datetime.fromisoformat(str(at)) < cutoff:
                continue
        except ValueError:
            pass
        kept[key] = value
    kept[meeting_id] = {"choice": choice, "title": str(title)[:120],
                        "about": str(about or "").strip()[:300], "at": now.isoformat()}
    data["choices"] = kept
    _write_choices_file(root, data)


# ─── the interface ────────────────────────────────────────────────────


class MeetingBotProvider:
    """One meeting-bot service, behind the seam. See the module docstring."""

    provider_name = "meeting_bot"
    supports_chat_message = False

    def configured(self) -> bool:
        raise NotImplementedError

    def status(self) -> dict[str, Any]:
        raise NotImplementedError

    def create_bot(
        self,
        meeting_url: str,
        bot_name: str,
        *,
        metadata: Mapping[str, Any] | None = None,
    ) -> str:
        raise NotImplementedError

    def get_bot(self, bot_id: str) -> dict[str, Any]:
        raise NotImplementedError

    def get_transcript(self, bot_id: str) -> str:
        raise NotImplementedError

    def send_chat_message(self, bot_id: str, message: str) -> bool:
        """Post a chat message into the call; False when unsupported."""
        return False

    # WP71: consent. A participant's stop and a host's removal end the
    # capture and delete what the service holds.
    supports_stop_command = False

    def leave_call(self, bot_id: str) -> bool:
        """Take the bot out of the call now; False when unsupported."""
        return False

    def delete_media(self, bot_id: str) -> bool:
        """Delete the recording the service holds; False when unsupported."""
        return False


class _UnavailableProvider(MeetingBotProvider):
    """A configured provider name this build does not know.

    Reports itself honestly — never configured, never a bot — so a
    typo in config degrades to "not connected" with the reason
    named, instead of a crash or a silent Recall fallback.
    """

    def __init__(self, name: str) -> None:
        self.provider_name = name or "meeting_bot"
        self._name = name

    def configured(self) -> bool:
        return False

    def status(self) -> dict[str, Any]:
        return {
            "connected": False,
            "configured": False,
            "provider": self.provider_name,
            "reason": (
                f"Meeting bot is not connected: connections.meeting_bot.provider "
                f"names {self._name!r}, which this build does not know "
                f"(only 'recall' is built)."
            ),
        }

    def _raise(self) -> None:
        raise MeetingBotNotConfiguredError(self.status()["reason"])

    def create_bot(self, meeting_url, bot_name, *, metadata=None) -> str:
        self._raise()
        raise AssertionError("unreachable")

    def get_bot(self, bot_id: str) -> dict[str, Any]:
        self._raise()
        raise AssertionError("unreachable")

    def get_transcript(self, bot_id: str) -> str:
        self._raise()
        raise AssertionError("unreachable")


# ─── Recall.ai ────────────────────────────────────────────────────────
# Everything below this line that names Recall is the ONLY Recall
# knowledge in the product. Endpoints (API v1):
#   POST {base}/api/v1/bot/                        create a bot
#   GET  {base}/api/v1/bot/{id}/                   bot + status_changes
#   POST {base}/api/v1/bot/{id}/send_chat_message/ join/leave chat
#   GET  {base}/api/v1/bot/{id}/transcript/        [{speaker, words}]
#   POST {base}/api/v1/bot/{id}/leave_call/        WP71: leave now
#   POST {base}/api/v1/bot/{id}/delete_media/      WP71: delete recording
# WP71: when MWP_RECALL_CHAT_WEBHOOK_URL is set, the bot is created
# with a real-time webhook for participant_events.chat_message, so a
# participant can type the stop command (see meeting_consent.py).
# Auth: "Authorization: Token <api key>". Status-change codes:
# ready, joining_call, in_waiting_room, in_call_not_recording,
# in_call_recording, call_ended, done, fatal.

_RECALL_STATUS_MAP = {
    "ready": STATUS_SCHEDULED,
    "joining_call": STATUS_JOINING,
    "in_waiting_room": STATUS_JOINING,
    "in_call_not_recording": STATUS_IN_CALL,
    "in_call_recording": STATUS_IN_CALL,
    "call_ended": STATUS_PROCESSING,
    "done": STATUS_DONE,
    "fatal": STATUS_FAILED,
}


class RecallHttp:
    """Thin requests wrapper returning (status, parsed_json).

    The provider's ONE HTTP seam: tests inject a fake with the same
    ``request`` signature (the google_api.py HttpClient shape).
    """

    def request(
        self,
        method: str,
        url: str,
        *,
        params: Mapping[str, Any] | None = None,
        json_body: Mapping[str, Any] | None = None,
        data: bytes | None = None,
        headers: Mapping[str, str] | None = None,
        timeout: int = 45,
    ) -> tuple[int, Any]:
        import requests

        resp = requests.request(
            method,
            url,
            params=params,
            json=json_body,
            data=data,
            headers=headers,
            timeout=timeout,
        )
        try:
            return resp.status_code, resp.json()
        except ValueError:
            return resp.status_code, {}


class RecallMeetingBotProvider(MeetingBotProvider):
    """Recall.ai behind the seam. See the module docstring."""

    provider_name = PROVIDER_NAME
    supports_chat_message = True

    def __init__(
        self,
        config: Any,
        env: Mapping[str, str] | None = None,
        http: Any = None,
    ) -> None:
        self._section = meeting_bot_config(config)
        self._env = os.environ if env is None else env
        self._http = http if http is not None else RecallHttp()

    # -- configuration ---------------------------------------------------

    def api_key_env_name(self) -> str:
        return str(self._section.get("api_key_env") or "").strip() or DEFAULT_API_KEY_ENV

    def base_url(self) -> str:
        # Field-by-field precedence (WP42): the workspace section's
        # api_base_url wins; where it is silent, RECALL_API_BASE_URL
        # in the worker's environment names the region; otherwise the
        # US East default stands.
        raw = str(self._section.get("api_base_url") or "").strip()
        if not raw:
            raw = str(self._env.get(DEFAULT_API_BASE_URL_ENV) or "").strip()
        return (raw or DEFAULT_RECALL_BASE_URL).rstrip("/")

    def _api_key(self) -> str:
        return str(self._env.get(self.api_key_env_name()) or "").strip()

    def configured(self) -> bool:
        """True when the API key the config names is set in the environment."""
        return bool(self._api_key())

    def status(self) -> dict[str, Any]:
        if not self.configured():
            return {
                "connected": False,
                "configured": False,
                "provider": self.provider_name,
                "reason": (
                    f"Meeting bot is not connected: env var "
                    f"{self.api_key_env_name()} (connections.meeting_bot.api_key_env) "
                    f"is not set."
                ),
            }
        return {
            "connected": True,
            "configured": True,
            "provider": self.provider_name,
            "reason": "Recall.ai meeting bot is configured.",
        }

    # -- HTTP --------------------------------------------------------------

    def _request(self, method: str, path: str, *, json_body: Any = None) -> Any:
        key = self._api_key()
        if not key:
            raise MeetingBotNotConfiguredError(self.status()["reason"])
        status, payload = self._http.request(
            method,
            f"{self.base_url()}{path}",
            json_body=json_body,
            headers={"Authorization": f"Token {key}"},
        )
        if status == 404:
            raise MeetingBotError(f"Recall API: {method} {path} returned 404")
        if status >= 400:
            detail = ""
            if isinstance(payload, Mapping):
                detail = str(payload.get("detail") or payload.get("message") or "")
            raise MeetingBotError(
                f"Recall API: {method} {path} failed with HTTP {status}"
                + (f": {detail}" if detail else "")
            )
        return payload

    # -- the interface ------------------------------------------------------

    def create_bot(
        self,
        meeting_url: str,
        bot_name: str,
        *,
        metadata: Mapping[str, Any] | None = None,
    ) -> str:
        body: dict[str, Any] = {"meeting_url": meeting_url, "bot_name": bot_name}
        if metadata:
            body["metadata"] = dict(metadata)
        hook = self.chat_webhook_url()
        if hook:
            # Only the chat hook is added; transcription settings are
            # left as they were. Prove on a test meeting before setting
            # the URL for a real owner.
            body["recording_config"] = {
                "participant_events": {},
                "realtime_endpoints": [{
                    "type": "webhook", "url": hook,
                    "events": ["participant_events.chat_message"],
                }],
            }
        payload = self._request("POST", "/api/v1/bot/", json_body=body)
        bot_id = str((payload or {}).get("id") or "").strip()
        if not bot_id:
            raise MeetingBotError("Recall API: bot creation returned no bot id")
        return bot_id

    def get_bot(self, bot_id: str) -> dict[str, Any]:
        payload = self._request("GET", f"/api/v1/bot/{bot_id}/") or {}
        changes = payload.get("status_changes")
        latest: Mapping[str, Any] = {}
        if isinstance(changes, list) and changes:
            last = changes[-1]
            if isinstance(last, Mapping):
                latest = last
        code = str(latest.get("code") or "")
        return {
            "id": str(payload.get("id") or bot_id),
            "status": _RECALL_STATUS_MAP.get(code, STATUS_PROCESSING),
            "code": code,
            "message": str(latest.get("message") or latest.get("sub_code") or ""),
            # WP71: the reason rides an earlier change (call_ended's
            # bot_kicked_from_call; the later "done" carries none), so
            # take the newest sub_code across every change.
            "sub_code": next(
                (str(c.get("sub_code")) for c in reversed(changes)
                 if isinstance(c, Mapping) and str(c.get("sub_code") or "").strip()), ""
            ) if isinstance(changes, list) else "",
            "meeting_url": str(payload.get("meeting_url") or ""),
        }

    def chat_webhook_url(self) -> str:
        url = str(self._env.get(CHAT_WEBHOOK_ENV, "") or "").strip()
        return url if url.startswith("https://") else ""

    @property
    def supports_stop_command(self) -> bool:  # type: ignore[override]
        return bool(self.chat_webhook_url())

    def leave_call(self, bot_id: str) -> bool:
        self._request("POST", f"/api/v1/bot/{bot_id}/leave_call/", json_body={})
        return True

    def delete_media(self, bot_id: str) -> bool:
        self._request("POST", f"/api/v1/bot/{bot_id}/delete_media/", json_body={})
        return True

    def send_chat_message(self, bot_id: str, message: str) -> bool:
        self._request(
            "POST",
            f"/api/v1/bot/{bot_id}/send_chat_message/",
            json_body={"message": message, "to": "everyone"},
        )
        return True

    def get_transcript(self, bot_id: str) -> str:
        try:
            payload = self._request("GET", f"/api/v1/bot/{bot_id}/transcript/")
        except MeetingBotError as exc:
            if "404" in str(exc):
                return ""  # no transcript exists for this bot
            raise
        lines: list[str] = []
        for utterance in payload or []:
            if not isinstance(utterance, Mapping):
                continue
            words = utterance.get("words")
            if not isinstance(words, list):
                continue
            text = " ".join(
                str(w.get("text") or "")
                for w in words
                if isinstance(w, Mapping) and str(w.get("text") or "").strip()
            ).strip()
            if not text:
                continue
            speaker = str(utterance.get("speaker") or "").strip() or "Speaker"
            lines.append(f"{speaker}: {text}")
        return "\n".join(lines)


def get_meeting_bot_provider(
    config: Any,
    env: Mapping[str, str] | None = None,
    http: Any = None,
) -> MeetingBotProvider:
    """The provider the config names ('recall' unless it says otherwise)."""
    section = meeting_bot_config(config)
    name = str(section.get("provider") or "").strip().lower() or PROVIDER_NAME
    if name == PROVIDER_NAME:
        return RecallMeetingBotProvider(config, env=env, http=http)
    return _UnavailableProvider(name)


# ─── the join decision (driver + brief share this) ────────────────────


def _owner_domain(config: Any) -> str:
    user = config.get("user") if isinstance(config, Mapping) else None
    email = str((user or {}).get("email") or "") if isinstance(user, Mapping) else ""
    return email.rpartition("@")[2].strip().lower()


def _scope_allows(scope: str, config: Any, meeting: Mapping[str, Any]) -> tuple[bool, str]:
    """(allowed, plain reason when not) for the owner's scope."""
    if scope == "all":
        return True, ""
    if scope not in ("external", "internal"):
        return False, "notes are only for meetings you pick"
    domain = _owner_domain(config)
    others = [str(a).strip().lower() for a in meeting.get("attendees") or [] if str(a).strip()]
    if not domain or not others:
        return False, "I can't tell who's in this meeting, so I only join if you pick it"
    external = any(a.rpartition("@")[2] != domain for a in others)
    if scope == "external":
        return (True, "") if external else (False, "notes are set to outside meetings only")
    return (True, "") if not external else (False, "notes are set to team meetings only")


def join_decision(
    config: Any,
    meeting: Mapping[str, Any],
    *,
    env: Mapping[str, str] | None = None,
    provider: MeetingBotProvider | None = None,
    choices: Mapping[str, str] | None = None,
    scope: str | None = None,
) -> dict[str, Any]:
    """Will a bot join this meeting? ``{will_join, reason}``, plain words.

    WP71: ``choices`` (from :func:`load_join_choices`) carries the
    owner's per-meeting word. "skip" always wins; "join" needs only a
    connected bot service and a link, whatever auto-join says.

    The checks run in the order an owner would ask them: is auto-join
    on at all, is the bot service connected, is this platform
    enabled, is there a link to join. The driver dispatches only on
    ``will_join``; the daily brief prints the same answer, so the
    owner is never surprised by a bot — or by its absence.
    """
    choice = (choices or {}).get(str(meeting.get("id") or "").strip())
    if choice == "skip":
        return {"will_join": False, "reason": "you asked me to skip this one"}
    if choice == "join":
        provider = provider or get_meeting_bot_provider(config, env=env)
        if not provider.configured():
            return {"will_join": False, "reason": "meeting bot is not connected"}
        if not str(meeting.get("join_url") or "").strip():
            return {"will_join": False, "reason": "no join link"}
        return {"will_join": True, "reason": "you asked me to take notes in this one"}
    if scope is not None:
        # WP71: the owner's scope replaces the config switch.
        allowed, why = _scope_allows(scope, config, meeting)
        if not allowed:
            return {"will_join": False, "reason": why}
    elif not auto_join_enabled(config):
        return {"will_join": False, "reason": "auto-join is off"}
    provider = provider or get_meeting_bot_provider(config, env=env)
    if not provider.configured():
        return {"will_join": False, "reason": "meeting bot is not connected"}
    platforms = join_platforms(config)
    platform = str(meeting.get("platform") or "")
    if platforms is not None and platform not in platforms:
        return {"will_join": False, "reason": f"{platform or 'this platform'} is not enabled for auto-join"}
    if not str(meeting.get("join_url") or "").strip():
        return {"will_join": False, "reason": "no join link"}
    return {"will_join": True, "reason": "the WorkPal bot will join to take notes"}
