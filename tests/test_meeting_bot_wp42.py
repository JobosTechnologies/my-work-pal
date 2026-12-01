"""WP42 — the Recall provider can be configured from the environment.

The pilot's workspace config lives on the worker's data volume and
cannot be edited from outside, so where the workspace's
``connections.meeting_bot`` section is silent the worker's
environment speaks, field by field:

* no section at all + ``RECALL_API_KEY`` set -> configured, base URL
  from ``RECALL_API_BASE_URL`` when set, else the US East default;
* explicit workspace config always wins (its ``api_base_url`` beats
  the env base URL; its ``api_key_env`` name beats the default
  ``RECALL_API_KEY`` — the named variable is the one read);
* neither config nor key -> unconfigured exactly as WP37 left it,
  and the env fallback never turns ``meetings.auto_join`` on.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
for sub in ("shared/scripts", "skills/daily-briefing/scripts", "voice"):
    if str(PLUGIN_ROOT / sub) not in sys.path:
        sys.path.insert(0, str(PLUGIN_ROOT / sub))

from providers.meeting_bot import (  # noqa: E402
    DEFAULT_RECALL_BASE_URL,
    MeetingBotNotConfiguredError,
    RecallMeetingBotProvider,
    get_meeting_bot_provider,
    join_decision,
)

US_WEST = "https://us-west-2.recall.ai"
EU = "https://eu-central-1.recall.ai"


class FakeRecallHttp:
    """Routes by (method, url fragment); records every call."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.routes: dict[tuple[str, str], tuple[int, Any]] = {}

    def add(self, method: str, fragment: str, payload: Any, status: int = 200) -> None:
        self.routes[(method, fragment)] = (status, payload)

    def request(self, method, url, *, params=None, json_body=None, data=None,
                headers=None, timeout=45):
        self.calls.append({
            "method": method, "url": url, "json_body": json_body,
            "headers": headers or {},
        })
        for (m, fragment), response in self.routes.items():
            if m == method and fragment in url:
                return response
        return 404, {"detail": "no fake route"}


# ─── env-configured: no workspace section at all ──────────────────────


def test_env_key_only_configures_with_default_base_url():
    http = FakeRecallHttp()
    http.add("POST", "/api/v1/bot/", {"id": "bot-1"}, status=201)
    provider = get_meeting_bot_provider({}, env={"RECALL_API_KEY": "key-123"}, http=http)
    assert isinstance(provider, RecallMeetingBotProvider)
    assert provider.configured() is True
    assert provider.base_url() == DEFAULT_RECALL_BASE_URL
    bot_id = provider.create_bot("https://zoom.us/j/1", "Pal · WorkPal Notes")
    assert bot_id == "bot-1"
    assert http.calls[0]["url"] == "https://us-east-1.recall.ai/api/v1/bot/"
    assert http.calls[0]["headers"] == {"Authorization": "Token key-123"}


def test_env_key_and_base_url_override():
    http = FakeRecallHttp()
    http.add("POST", "/api/v1/bot/", {"id": "bot-2"}, status=201)
    provider = get_meeting_bot_provider(
        {"connections": {}},  # connections present, no meeting_bot section
        env={"RECALL_API_KEY": "key-123", "RECALL_API_BASE_URL": US_WEST},
        http=http,
    )
    assert provider.configured() is True
    assert provider.base_url() == US_WEST
    provider.create_bot("https://zoom.us/j/1", "Pal · WorkPal Notes")
    assert http.calls[0]["url"] == f"{US_WEST}/api/v1/bot/"


# ─── workspace config wins over env, field by field ───────────────────


def test_workspace_base_url_beats_env_base_url():
    provider = RecallMeetingBotProvider(
        {"connections": {"meeting_bot": {"provider": "recall", "api_base_url": EU}}},
        env={"RECALL_API_KEY": "key-123", "RECALL_API_BASE_URL": US_WEST},
        http=FakeRecallHttp(),
    )
    assert provider.base_url() == EU


def test_env_base_url_fills_a_silent_workspace_field():
    # The section names the provider and the key variable but no base
    # URL: the env fallback supplies just that field.
    provider = RecallMeetingBotProvider(
        {"connections": {"meeting_bot": {"provider": "recall", "api_key_env": "RECALL_API_KEY"}}},
        env={"RECALL_API_KEY": "key-123", "RECALL_API_BASE_URL": US_WEST},
        http=FakeRecallHttp(),
    )
    assert provider.configured() is True
    assert provider.base_url() == US_WEST


def test_workspace_key_env_name_beats_default_recall_key():
    http = FakeRecallHttp()
    http.add("POST", "/api/v1/bot/", {"id": "bot-3"}, status=201)
    provider = RecallMeetingBotProvider(
        {"connections": {"meeting_bot": {"provider": "recall", "api_key_env": "MY_RECALL_KEY"}}},
        env={"RECALL_API_KEY": "the-default-key", "MY_RECALL_KEY": "the-named-key"},
        http=http,
    )
    assert provider.configured() is True
    provider.create_bot("https://zoom.us/j/1", "Pal · WorkPal Notes")
    assert http.calls[0]["headers"] == {"Authorization": "Token the-named-key"}


def test_workspace_key_env_name_is_the_one_read():
    # The section names MY_RECALL_KEY and only the default variable is
    # set: the provider stays unconfigured — the env fallback does not
    # second-guess an explicit workspace choice.
    provider = RecallMeetingBotProvider(
        {"connections": {"meeting_bot": {"provider": "recall", "api_key_env": "MY_RECALL_KEY"}}},
        env={"RECALL_API_KEY": "the-default-key"},
        http=FakeRecallHttp(),
    )
    assert provider.configured() is False
    assert "MY_RECALL_KEY" in provider.status()["reason"]


def test_unknown_provider_name_still_wins_over_env():
    # A section naming another provider is explicit config: the env
    # fallback must not silently resurrect Recall behind it.
    provider = get_meeting_bot_provider(
        {"connections": {"meeting_bot": {"provider": "acme"}}},
        env={"RECALL_API_KEY": "key-123", "RECALL_API_BASE_URL": US_WEST},
    )
    assert provider.configured() is False
    assert "acme" in provider.status()["reason"]


# ─── the honest unconfigured state stands ─────────────────────────────


def test_no_config_no_key_stays_unconfigured():
    http = FakeRecallHttp()
    provider = get_meeting_bot_provider({}, env={}, http=http)
    assert provider.configured() is False
    status = provider.status()
    assert status["connected"] is False and "RECALL_API_KEY" in status["reason"]
    with pytest.raises(MeetingBotNotConfiguredError):
        provider.create_bot("https://zoom.us/j/1", "Pal · WorkPal Notes")
    assert http.calls == []


def test_base_url_env_alone_never_configures():
    provider = get_meeting_bot_provider(
        {}, env={"RECALL_API_BASE_URL": US_WEST}, http=FakeRecallHttp()
    )
    assert provider.configured() is False
    assert provider.base_url() == US_WEST  # resolved, but inert without a key


def test_env_configuration_never_enables_auto_join():
    config: dict[str, Any] = {"meetings": {}}
    decision = join_decision(
        config,
        {"platform": "zoom", "join_url": "https://zoom.us/j/1"},
        env={"RECALL_API_KEY": "key-123", "RECALL_API_BASE_URL": US_WEST},
    )
    assert decision == {"will_join": False, "reason": "auto-join is off"}
