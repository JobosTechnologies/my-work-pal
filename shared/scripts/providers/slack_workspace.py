#!/usr/bin/env python3
"""Slack provider (WP35) — the worker engine's own Slack surface.

Slack used to exist only as an Active connection in the connector hub,
which the engine never reads. WP35 wires Slack the way WP33 wired the
Google tools: a direct provider in the foundation, reads flowing into
the daily loop, and exactly one write that exists ONLY as a queued
action through the approval gateway.

The connection is the "My Work Pal" Slack app (workspace "JobOS
Technologies", app A0CMY2CUL6Q) installed with a bot token. The token
itself lives in ONE place: the environment variable the config names
(``connections.slack.token_env``, default ``SLACK_BOT_TOKEN``) — the
same env-var-name-only pattern as WP34's Zoom seam. Config never
carries a token value. Without the token the provider reports itself
unconfigured and every surface degrades honestly; nothing fabricates
Slack data.

Reads (bot-token Web API, all through one injectable HTTP seam):

* ``auth_test`` — auth.test: team + the bot's own user id.
* ``list_channels`` — conversations.list filtered to channels the bot
  belongs to (channels:read / groups:read).
* ``channel_history`` — conversations.history, shaped messages
  (channels:history / groups:history / im:history / mpim:history).
* ``list_dm_channels`` — the bot's DM channels (im:read).
* ``search_messages`` — search.messages (search:read), used for
  mentions of the owner.
* ``user_name`` — users.info display names (users:read), best-effort
  enrichment only: any failure falls back to the raw user id.

Scope honesty mirrors WP33: Slack answers a missing bot scope with
``{"ok": false, "error": "missing_scope", "needed": ...}``; that is
translated into a :class:`SlackScopeError` whose message leads with
the SCOPE_NOT_GRANTED marker and names the missing scope, so the
brief and the queue show the outcome instead of a raw API error.

The one write is ``post_message`` — action ``slack.post``, HIGH risk
(action_risk.py), destructive-gated like ``mail.send``
(workspace_guardrails.py): a channel post reaches other people and
cannot be reliably unsent. It is @guarded and runs only as the
execution of an approved queue item (see slack_actions.py prepare →
review_queue approve → webhook_events.py execute →
action_execution.run_approved).
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

# Ensure parent dir is importable for the guardrails (mirrors the other
# providers, which are imported both as providers.* and top-level).
_PARENT = Path(__file__).resolve().parent.parent
if str(_PARENT) not in sys.path:
    sys.path.insert(0, str(_PARENT))

from workspace_guardrails import guarded  # noqa: E402

SLACK_API_BASE = "https://slack.com/api"
PROVIDER_NAME = "slack"
DEFAULT_TOKEN_ENV = "SLACK_BOT_TOKEN"

# Bot scopes each surface needs, for the scope declarations below and
# the SCOPE_NOT_GRANTED messages. The app was registered with 17 bot
# scopes; a read whose scope the installed app lacks degrades through
# SlackScopeError, never a raw error.
SCOPES_FOR: dict[str, tuple[str, ...]] = {
    "auth.test": (),
    "conversations.list:channels": ("channels:read", "groups:read"),
    "conversations.list:im": ("im:read",),
    "conversations.history:channel": ("channels:history", "groups:history"),
    "conversations.history:im": ("im:history",),
    "search.messages": ("search:read",),
    "users.info": ("users:read",),
    "chat.postMessage": ("chat:write",),
}


class SlackError(RuntimeError):
    """A Slack Web API failure, in the provider's own words."""


class SlackNotConfiguredError(SlackError):
    """No bot token: the provider cannot read or post anything."""


class SlackScopeError(SlackError):
    """Slack reports the app lacks a scope this surface needs (WP35).

    The SCOPE_NOT_GRANTED marker leads the message so the brief and
    the review queue can show the outcome plainly instead of a raw
    Slack error — the same contract as WP33's Google outcome.
    """


class SlackHttp:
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
            params=dict(params) if params else None,
            json=dict(json_body) if json_body is not None else None,
            data=data,
            headers=dict(headers) if headers else None,
            timeout=timeout,
        )
        if resp.content:
            try:
                return resp.status_code, resp.json()
            except ValueError:
                return resp.status_code, resp.content
        return resp.status_code, {}


def slack_config(config: Any) -> dict[str, Any]:
    """The ``connections.slack`` section of a config mapping ({} if absent)."""
    if not isinstance(config, Mapping):
        return {}
    connections = config.get("connections")
    if not isinstance(connections, Mapping):
        return {}
    slack = connections.get("slack")
    return dict(slack) if isinstance(slack, Mapping) else {}


def _excerpt(text: Any, limit: int = 200) -> str:
    flat = " ".join(str(text or "").split())
    return flat if len(flat) <= limit else flat[: limit - 1].rstrip() + "…"


def _ts_to_iso(ts: Any) -> str:
    """Slack ts ('1700000000.000100') → ISO-8601 UTC; '' when unusable."""
    try:
        return datetime.fromtimestamp(float(ts), tz=timezone.utc).isoformat()
    except (TypeError, ValueError):
        return ""


class SlackWorkspaceClient:
    """Slack provider: reads for the daily loop + the one guarded write."""

    provider_name = PROVIDER_NAME

    def __init__(
        self,
        config: Any,
        env: Mapping[str, str] | None = None,
        http: Any = None,
    ) -> None:
        self.config = config
        self._provider_name = PROVIDER_NAME
        self._section = slack_config(config)
        self._env = os.environ if env is None else env
        self._http = http or SlackHttp()
        self._auth_cache: dict[str, Any] | None = None
        self._name_cache: dict[str, str] = {}
        # The last read failure text, so surfaces like the daily brief
        # can show WHY Slack is quiet (mirrors google_api's pattern).
        self.last_error: str | None = None

    # -- configuration / state ------------------------------------------

    def token_env_name(self) -> str:
        """The env var the config names for the bot token (never a value)."""
        return str(self._section.get("token_env") or DEFAULT_TOKEN_ENV).strip() or DEFAULT_TOKEN_ENV

    def _token(self) -> str:
        return str(self._env.get(self.token_env_name()) or "").strip()

    def configured(self) -> bool:
        """True when a bot token is present in the named env var."""
        return bool(self._token())

    def owner_user_id(self) -> str:
        """The owner's Slack user id from config ('' when not declared).

        Mention detection needs to know who the owner is; the id is
        config, not a secret, and lives in connections.slack.
        """
        return str(self._section.get("owner_user_id") or "").strip()

    def status(self) -> dict[str, Any]:
        """Honest state, in plain words (mirrors the WP34 zoom seam)."""
        if not self.configured():
            return {
                "connected": False,
                "configured": False,
                "reason": (
                    f"Slack is not connected: env var {self.token_env_name()} "
                    "(connections.slack.token_env) is not set — the bot token "
                    "from the Slack app's OAuth & Permissions page goes there."
                ),
            }
        return {
            "connected": True,
            "configured": True,
            "reason": "Slack bot token is set; reads run against the Slack Web API.",
        }

    def acting_identity(self, family: str) -> str | None:  # noqa: ARG002 - provider contract
        """The bot's identity is knowable only via auth.test (a network
        call), so the pre-flight account check stays unverified."""
        return None

    # -- capability reporting (workspace_capabilities contract) ----------

    def capabilities(self) -> dict[str, bool]:
        from workspace_capabilities import get_capabilities

        return get_capabilities(self.provider_name)

    def supports(self, action: str) -> bool:
        return self.capabilities().get(action, False)

    def unsupported_reason(self, action: str) -> str | None:
        return None

    # -- HTTP plumbing -----------------------------------------------------

    def _call(self, api_method: str, *, params: Mapping[str, Any] | None = None,
              json_body: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """One Web API call. Raises Slack* errors; returns the payload."""
        token = self._token()
        if not token:
            raise SlackNotConfiguredError(self.status()["reason"])
        url = f"{SLACK_API_BASE}/{api_method}"
        headers = {"Authorization": f"Bearer {token}"}
        try:
            status, payload = self._http.request(
                "POST" if json_body is not None else "GET",
                url,
                params=params,
                json_body=json_body,
                headers=headers,
                timeout=45,
            )
        except Exception as exc:  # noqa: BLE001 — transport becomes a provider error
            raise SlackError(f"Slack {api_method} request failed: {exc}") from exc
        if status == 429:
            raise SlackError(f"Slack {api_method} rate-limited (429); try again shortly.")
        if not isinstance(payload, Mapping):
            raise SlackError(f"Slack {api_method} returned an unreadable response ({status}).")
        if payload.get("ok"):
            return dict(payload)
        error = str(payload.get("error") or "unknown_error")
        if error == "missing_scope":
            needed = str(payload.get("needed") or "").strip()
            scope_note = f" ({needed})" if needed else ""
            raise SlackScopeError(
                f"SCOPE_NOT_GRANTED: the Slack app lacks a scope {api_method} "
                f"needs{scope_note}. The owner adds the scope in the Slack "
                "app configuration and reinstalls the app to the workspace."
            )
        raise SlackError(f"Slack {api_method} failed: {error}")

    # -- reads ---------------------------------------------------------------

    def auth_test(self) -> dict[str, Any]:
        """auth.test, shaped: {team, team_id, bot_user_id, bot_user}."""
        payload = self._call("auth.test", json_body={})
        out = {
            "team": str(payload.get("team") or ""),
            "team_id": str(payload.get("team_id") or ""),
            "bot_user_id": str(payload.get("user_id") or ""),
            "bot_user": str(payload.get("user") or ""),
        }
        self._auth_cache = out
        return out

    def bot_user_id(self) -> str:
        """The bot's own user id (cached auth.test; '' when unknown)."""
        if self._auth_cache is None:
            try:
                self.auth_test()
            except SlackError:
                return ""
        return str((self._auth_cache or {}).get("bot_user_id") or "")

    def health_check(self) -> bool:
        """True when a token is set AND auth.test answers ok."""
        if not self.configured():
            return False
        try:
            self.auth_test()
            return True
        except SlackError:
            return False

    def list_channels(self) -> list[dict[str, Any]]:
        """Channels the bot belongs to: {id, name, is_private, members}."""
        payload = self._call(
            "conversations.list",
            params={"types": "public_channel,private_channel",
                    "exclude_archived": "true", "limit": 200},
        )
        out: list[dict[str, Any]] = []
        for ch in payload.get("channels") or []:
            if not isinstance(ch, Mapping) or not ch.get("is_member"):
                continue
            out.append({
                "id": str(ch.get("id") or ""),
                "name": str(ch.get("name") or ""),
                "is_private": bool(ch.get("is_private")),
                "members": ch.get("num_members"),
            })
        return sorted(out, key=lambda c: c["name"])

    def list_dm_channels(self) -> list[dict[str, Any]]:
        """The bot's DM channels: {id, user} (the human on the other side)."""
        payload = self._call(
            "conversations.list",
            params={"types": "im", "exclude_archived": "true", "limit": 200},
        )
        out: list[dict[str, Any]] = []
        for ch in payload.get("channels") or []:
            if not isinstance(ch, Mapping):
                continue
            out.append({"id": str(ch.get("id") or ""), "user": str(ch.get("user") or "")})
        return out

    def channel_history(self, channel_id: str, limit: int = 20,
                        oldest: str | None = None) -> list[dict[str, Any]]:
        """Recent messages in one channel/DM, newest first, shaped:
        {ts, time, user, text, thread_ts, reply_count}."""
        params: dict[str, Any] = {"channel": channel_id, "limit": limit}
        if oldest:
            params["oldest"] = oldest
        payload = self._call("conversations.history", params=params)
        out: list[dict[str, Any]] = []
        for msg in payload.get("messages") or []:
            if not isinstance(msg, Mapping):
                continue
            out.append({
                "ts": str(msg.get("ts") or ""),
                "time": _ts_to_iso(msg.get("ts")),
                "user": str(msg.get("user") or ""),
                "text": _excerpt(msg.get("text")),
                "thread_ts": str(msg.get("thread_ts") or ""),
                "reply_count": int(msg.get("reply_count") or 0),
            })
        return out

    def search_messages(self, query: str, count: int = 20) -> list[dict[str, Any]]:
        """search.messages, shaped like history plus the channel name:
        {ts, time, user, username, text, channel_id, channel}."""
        payload = self._call(
            "search.messages",
            params={"query": query, "count": count, "sort": "timestamp", "sort_dir": "desc"},
        )
        messages = payload.get("messages")
        matches = messages.get("matches") if isinstance(messages, Mapping) else []
        out: list[dict[str, Any]] = []
        for match in matches or []:
            if not isinstance(match, Mapping):
                continue
            channel = match.get("channel") if isinstance(match.get("channel"), Mapping) else {}
            out.append({
                "ts": str(match.get("ts") or ""),
                "time": _ts_to_iso(match.get("ts")),
                "user": str(match.get("user") or ""),
                "username": str(match.get("username") or ""),
                "text": _excerpt(match.get("text")),
                "channel_id": str(channel.get("id") or ""),
                "channel": str(channel.get("name") or ""),
            })
        return out

    def mentions_of(self, user_id: str, count: int = 20) -> list[dict[str, Any]]:
        """Messages mentioning ``user_id`` (Slack's <@U…> syntax)."""
        return self.search_messages(f"<@{user_id}>", count=count)

    def user_name(self, user_id: str) -> str:
        """Display name for a user id; the id itself on ANY failure.

        Best-effort enrichment (users:read): a missing scope or an API
        error must never fail a read, so failures degrade to the id.
        """
        if not user_id:
            return ""
        if user_id in self._name_cache:
            return self._name_cache[user_id]
        name = user_id
        try:
            payload = self._call("users.info", params={"user": user_id})
            user = payload.get("user")
            if isinstance(user, Mapping):
                profile = user.get("profile") if isinstance(user.get("profile"), Mapping) else {}
                name = str(
                    profile.get("display_name") or profile.get("real_name")
                    or user.get("real_name") or user.get("name") or user_id
                )
        except SlackError:
            pass
        self._name_cache[user_id] = name
        return name

    # -- the one write (queued only) -----------------------------------------

    @guarded("slack.post", target_arg="channel", audit_provider="slack",
             audit_tool="slack Web API chat.postMessage", tool_slug="chat.postMessage",
             block_error="cancelled by guardrail (requires CHIEF_OF_STAFF_ALLOW_DESTRUCTIVE=1)")
    def post_message(self, channel: str, text: str,
                     thread_ts: str | None = None) -> dict[str, Any]:
        """Post a message to a channel or DM (action ``slack.post``).

        Runs only as the guarded execution of an approved queue item —
        the approval gateway sets the env flags @guarded checks. A post
        reaches other people and cannot be reliably unsent, so it is
        destructive-gated exactly like mail_send.
        """
        if not str(channel or "").strip():
            raise ValueError("slack.post requires a channel id")
        if not str(text or "").strip():
            raise ValueError("slack.post requires message text")
        body: dict[str, Any] = {"channel": channel, "text": text}
        if thread_ts:
            body["thread_ts"] = thread_ts
        payload = self._call("chat.postMessage", json_body=body)
        message = payload.get("message") if isinstance(payload.get("message"), Mapping) else {}
        return {
            "channel": str(payload.get("channel") or channel),
            "ts": str(payload.get("ts") or ""),
            "text": _excerpt(message.get("text") or text),
        }


    # -- WP70a: WorkPal talking in Slack ----------------------------------
    # Two narrow writes, deliberately NOT post_message: neither takes a
    # free channel. reply_to_owner can only reach the owner's own DM
    # (it opens it from the configured owner id), the way WorkPal speaks
    # to the owner on a call. teammate_notice posts one fixed line, with
    # no model text and no business data, where a teammate asked.
    # Anything else WorkPal would post stays the queued, approved
    # slack.post above.

    def _owner_dm(self) -> str:
        owner = self.owner_user_id()
        if not owner:
            raise SlackNotConfiguredError(
                "connections.slack.owner_user_id is not set: WorkPal does not "
                "know who the owner is in Slack."
            )
        payload = self._call("conversations.open", json_body={"users": owner})
        channel = payload.get("channel") if isinstance(payload.get("channel"), Mapping) else {}
        channel_id = str(channel.get("id") or "")
        if not channel_id:
            raise SlackError("Slack conversations.open returned no channel.")
        return channel_id

    def reply_to_owner(self, text: str, thread_ts: str | None = None) -> dict[str, Any]:
        """Post to the owner's own DM with WorkPal, and nowhere else."""
        if not str(text or "").strip():
            raise ValueError("a reply needs text")
        channel = self._owner_dm()
        # No previews: a link the model was led to write (say, by an
        # email it read) must never be fetched by Slack's servers.
        body: dict[str, Any] = {"channel": channel, "text": str(text)[:3500],
                                "unfurl_links": False, "unfurl_media": False}
        if thread_ts:
            body["thread_ts"] = thread_ts
        payload = self._call("chat.postMessage", json_body=body)
        return {"channel": channel, "ts": str(payload.get("ts") or "")}

    def teammate_notice(self, channel: str, line: str,
                        thread_ts: str | None = None) -> dict[str, Any]:
        """Post the one fixed teammate line where the teammate asked.

        ``line`` must be :data:`TEAMMATE_LINE` filled with the owner's
        first name: anything else is refused, so no model text or
        business data can ride this road.
        """
        if not str(channel or "").strip():
            raise ValueError("a notice needs a channel")
        first = self.owner_first_name()
        if line != TEAMMATE_LINE.format(owner=first):
            raise ValueError("only the fixed teammate line may be posted here")
        body: dict[str, Any] = {"channel": channel, "text": line,
                                "unfurl_links": False, "unfurl_media": False}
        if thread_ts:
            body["thread_ts"] = thread_ts
        payload = self._call("chat.postMessage", json_body=body)
        return {"channel": channel, "ts": str(payload.get("ts") or "")}

    def owner_first_name(self) -> str:
        """The owner's name for the teammate line ("the owner" if unset)."""
        name = str(self._section.get("owner_name") or self._env.get("MWP_OWNER_NAME") or "").strip()
        return name.split()[0] if name else "the owner"


# WP70a: the only words WorkPal says to someone other than the owner.
TEAMMATE_LINE = (
    "Hi! I only work for {owner} right now, so I can't help with this here. "
    "I've let {owner} know you asked."
)


def get_slack_client(config: Any, env: Mapping[str, str] | None = None,
                     http: Any = None) -> SlackWorkspaceClient:
    """Factory mirroring get_workspace_client's shape, for Slack."""
    return SlackWorkspaceClient(config, env=env, http=http)
