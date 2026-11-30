#!/usr/bin/env python3
"""WP35 — Slack wired into the worker engine.

Layers, mirroring how the WP33 tests fake the seams:

1. The Slack provider over a FakeHttp seam (the google_api.py
   HttpClient shape): reads return shaped data; a Slack missing_scope
   answer is translated into the SCOPE_NOT_GRANTED outcome with no raw
   error leaking; with no token the provider reports itself
   unconfigured and reads refuse plainly.
2. The daily loop: daily_briefing.collect_slack puts mentions of the
   owner and unanswered DMs first, then a compact channel digest; an
   unconfigured provider yields the standard unavailable envelope.
3. The review queue end to end: slack_actions prepare creates a
   'requested' action and posts NOTHING; approve + webhook_events
   execute runs the post through the approval gateway, performs the
   chat.postMessage call and writes audit rows. Risk is HIGH and the
   guardrail gate is calibrated like mail.send (destructive).
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
for sub in ("shared/scripts", "skills/document-preparer/scripts", "skills/daily-briefing/scripts"):
    if str(PLUGIN_ROOT / sub) not in sys.path:
        sys.path.insert(0, str(PLUGIN_ROOT / sub))

import state_db  # noqa: E402
from providers import slack_workspace  # noqa: E402
from providers.slack_workspace import (  # noqa: E402
    SlackNotConfiguredError,
    SlackScopeError,
    SlackWorkspaceClient,
)

OWNER = "U_OWNER"
BOT = "U_BOT"
SARAH = "U_SARAH"
TOM = "U_TOM"


# ─── Fake HTTP seam (same shape as google_api.py's HttpClient) ────────


class FakeSlackHttp:
    """Routes canned (status, payload) by (method, url fragment, params subset)."""

    def __init__(self) -> None:
        self.routes: list[tuple[str, str, dict[str, Any], tuple[int, Any]]] = []
        self.calls: list[dict[str, Any]] = []

    def add(self, method: str, fragment: str, payload: Any, status: int = 200,
            params: dict[str, Any] | None = None) -> None:
        self.routes.append((method, fragment, params or {}, (status, payload)))

    def request(self, method, url, *, params=None, json_body=None, data=None,
                headers=None, timeout=45):
        self.calls.append({"method": method, "url": url, "params": params,
                           "json_body": json_body, "data": data})
        for m, fragment, want, response in self.routes:
            if m == method and fragment in url and all(
                (params or {}).get(k) == v for k, v in want.items()
            ):
                return response
        return 404, {"ok": False, "error": "no_fake_route"}

    def calls_to(self, fragment: str) -> list[dict[str, Any]]:
        return [c for c in self.calls if fragment in c["url"]]


def _config(tmp_path: Path, **slack_section: Any) -> dict[str, Any]:
    section: dict[str, Any] = {"token_env": "SLACK_BOT_TOKEN", "owner_user_id": OWNER}
    section.update(slack_section)
    project = tmp_path / "project"
    project.mkdir(exist_ok=True)
    return {
        "connections": {"slack": section},
        "paths": {"project_root": str(project)},
    }


def _client(tmp_path: Path, http: FakeSlackHttp, token: str | None = "xoxb-test",
            **section: Any) -> SlackWorkspaceClient:
    env = {} if token is None else {"SLACK_BOT_TOKEN": token}
    return SlackWorkspaceClient(_config(tmp_path, **section), env=env, http=http)


def _auth_route(http: FakeSlackHttp) -> None:
    http.add("POST", "auth.test", {
        "ok": True, "team": "JobOS Technologies", "team_id": "T1",
        "user_id": BOT, "user": "myworkpal",
    })


# ─── 1. Provider reads over the fake seam ─────────────────────────────


def test_auth_test_and_health_check(tmp_path):
    http = FakeSlackHttp()
    _auth_route(http)
    client = _client(tmp_path, http)
    assert client.configured() is True
    out = client.auth_test()
    assert out == {"team": "JobOS Technologies", "team_id": "T1",
                   "bot_user_id": BOT, "bot_user": "myworkpal"}
    assert client.health_check() is True
    assert client.bot_user_id() == BOT


def test_list_channels_keeps_only_member_channels(tmp_path):
    http = FakeSlackHttp()
    http.add("GET", "conversations.list", {"ok": True, "channels": [
        {"id": "C2", "name": "random", "is_member": True, "num_members": 4},
        {"id": "C1", "name": "general", "is_member": True, "is_private": False, "num_members": 9},
        {"id": "C3", "name": "not-joined", "is_member": False, "num_members": 30},
    ]}, params={"types": "public_channel,private_channel"})
    client = _client(tmp_path, http)
    out = client.list_channels()
    assert [c["name"] for c in out] == ["general", "random"]
    assert out[0]["id"] == "C1" and out[0]["members"] == 9


def test_channel_history_is_shaped_newest_first(tmp_path):
    http = FakeSlackHttp()
    http.add("GET", "conversations.history", {"ok": True, "messages": [
        {"ts": "1700000100.000100", "user": SARAH, "text": "Second  line\nwith breaks",
         "thread_ts": "1700000100.000100", "reply_count": 3},
        {"ts": "1700000000.000100", "user": TOM, "text": "First"},
    ]}, params={"channel": "C1"})
    client = _client(tmp_path, http)
    out = client.channel_history("C1", limit=5)
    assert out[0]["user"] == SARAH and out[0]["reply_count"] == 3
    assert out[0]["text"] == "Second line with breaks"  # whitespace flattened
    assert out[0]["time"].startswith("2023-11-14T22:15:00")
    assert out[1]["thread_ts"] == ""


def test_search_mentions_shape(tmp_path):
    http = FakeSlackHttp()
    http.add("GET", "search.messages", {"ok": True, "messages": {"total": 1, "matches": [
        {"ts": "1700000200.000100", "user": SARAH, "username": "sarah",
         "text": f"<@{OWNER}> can you review?", "channel": {"id": "C1", "name": "general"}},
    ]}})
    client = _client(tmp_path, http)
    out = client.mentions_of(OWNER)
    assert out[0]["channel"] == "general" and out[0]["username"] == "sarah"
    call = http.calls_to("search.messages")[0]
    assert call["params"]["query"] == f"<@{OWNER}>"


def test_missing_scope_becomes_scope_not_granted(tmp_path):
    http = FakeSlackHttp()
    http.add("GET", "search.messages", {
        "ok": False, "error": "missing_scope", "needed": "search:read",
        "provided": "channels:read,chat:write",
    })
    client = _client(tmp_path, http)
    with pytest.raises(SlackScopeError) as excinfo:
        client.mentions_of(OWNER)
    message = str(excinfo.value)
    assert message.startswith("SCOPE_NOT_GRANTED")
    assert "search:read" in message
    assert "provided" not in message  # the raw Slack payload does not leak


def test_unconfigured_provider_is_honest(tmp_path):
    http = FakeSlackHttp()
    client = _client(tmp_path, http, token=None)
    assert client.configured() is False
    assert client.health_check() is False
    status = client.status()
    assert status["connected"] is False and "SLACK_BOT_TOKEN" in status["reason"]
    with pytest.raises(SlackNotConfiguredError):
        client.list_channels()
    assert http.calls == []  # nothing was even attempted


def test_token_env_name_comes_from_config(tmp_path):
    http = FakeSlackHttp()
    _auth_route(http)
    client = SlackWorkspaceClient(
        _config(tmp_path, token_env="MY_CUSTOM_SLACK_TOKEN"),
        env={"MY_CUSTOM_SLACK_TOKEN": "xoxb-custom"}, http=http,
    )
    assert client.configured() is True
    assert client.token_env_name() == "MY_CUSTOM_SLACK_TOKEN"


def test_capabilities_and_risk(tmp_path):
    client = _client(tmp_path, FakeSlackHttp())
    for action in ("slack.list", "slack.history", "slack.search", "slack.post"):
        assert client.supports(action), action
    for action in ("mail.send", "calendar.create", "files.upload", "sheets.append"):
        assert not client.supports(action), action
    from workspace_capabilities import supports as matrix_supports
    assert matrix_supports("google_api", "slack.post") is False
    from action_risk import get_action_risk
    # HIGH, calibrated against mail.send: reaches other people, cannot
    # be reliably unsent.
    assert get_action_risk("slack.post") == "high"
    assert get_action_risk("slack.search") == "low"
    from workspace_guardrails import DESTRUCTIVE_ACTIONS, READ_ACTIONS, WRITE_ACTIONS
    assert "slack.post" in WRITE_ACTIONS and "slack.post" in DESTRUCTIVE_ACTIONS
    assert {"slack.list", "slack.history", "slack.search"} <= READ_ACTIONS


# ─── 2. The guarded write ─────────────────────────────────────────────


def _post_route(http: FakeSlackHttp) -> None:
    http.add("POST", "chat.postMessage",
             {"ok": True, "channel": "C1", "ts": "1700000300.000100",
              "message": {"text": "Hello team"}})


def test_post_blocked_without_the_destructive_gate(tmp_path, monkeypatch):
    monkeypatch.delenv("CHIEF_OF_STAFF_AUTO_APPROVE", raising=False)
    monkeypatch.delenv("CHIEF_OF_STAFF_ALLOW_DESTRUCTIVE", raising=False)
    http = FakeSlackHttp()
    _post_route(http)
    client = _client(tmp_path, http)
    out = client.post_message("C1", "Hello team")
    assert out["success"] is False and out["action"] == "slack.post"
    assert http.calls_to("chat.postMessage") == []

    # Auto-approve alone is not enough — same dual gate as mail.send.
    monkeypatch.setenv("CHIEF_OF_STAFF_AUTO_APPROVE", "1")
    out = client.post_message("C1", "Hello team")
    assert out["success"] is False
    assert http.calls_to("chat.postMessage") == []


def test_post_runs_with_both_gates_open(tmp_path, monkeypatch):
    monkeypatch.setenv("CHIEF_OF_STAFF_AUTO_APPROVE", "1")
    monkeypatch.setenv("CHIEF_OF_STAFF_ALLOW_DESTRUCTIVE", "1")
    http = FakeSlackHttp()
    _post_route(http)
    client = _client(tmp_path, http)
    out = client.post_message("C1", "Hello team")
    assert out["success"] is True and out["data"]["ts"] == "1700000300.000100"
    call = http.calls_to("chat.postMessage")[0]
    assert call["json_body"]["channel"] == "C1"
    assert call["json_body"]["text"] == "Hello team"
    audit = Path(_config(tmp_path)["paths"]["project_root"]) / ".audit" / "workspace.log"
    assert audit.exists() and "slack.post" in audit.read_text()


# ─── 3. Daily loop payload source ─────────────────────────────────────


def _digest_http(now: float) -> FakeSlackHttp:
    http = FakeSlackHttp()
    _auth_route(http)
    recent = f"{now - 600:.6f}"
    older = f"{now - 1200:.6f}"
    http.add("GET", "search.messages", {"ok": True, "messages": {"total": 2, "matches": [
        {"ts": recent, "user": SARAH, "username": "sarah",
         "text": f"<@{OWNER}> please check the quote", "channel": {"id": "C1", "name": "general"}},
        {"ts": older, "user": OWNER, "username": "owner",
         "text": f"<@{OWNER}> note to self", "channel": {"id": "C1", "name": "general"}},
    ]}})
    http.add("GET", "conversations.list", {"ok": True, "channels": [
        {"id": "C1", "name": "general", "is_member": True, "num_members": 5},
    ]}, params={"types": "public_channel,private_channel"})
    http.add("GET", "conversations.list", {"ok": True, "channels": [
        {"id": "D1", "user": SARAH}, {"id": "D2", "user": TOM},
    ]}, params={"types": "im"})
    http.add("GET", "conversations.history", {"ok": True, "messages": [
        {"ts": recent, "user": SARAH, "text": "Did the invoice go out?"},
    ]}, params={"channel": "D1"})
    http.add("GET", "conversations.history", {"ok": True, "messages": [
        {"ts": recent, "user": BOT, "text": "Already handled."},
        {"ts": older, "user": TOM, "text": "Thanks!"},
    ]}, params={"channel": "D2"})
    http.add("GET", "conversations.history", {"ok": True, "messages": [
        {"ts": recent, "user": SARAH, "text": "Big thread", "reply_count": 5},
        {"ts": older, "user": TOM, "text": "Standup notes"},
        {"ts": f"{now - 90 * 3600:.6f}", "user": TOM, "text": "Ancient history"},
    ]}, params={"channel": "C1"})
    http.add("GET", "users.info", {"ok": True, "user": {
        "id": SARAH, "profile": {"display_name": "Sarah Linden"}}},
        params={"user": SARAH})
    return http


def _collect_with_client(tmp_path: Path, client: SlackWorkspaceClient):
    import daily_briefing
    with patch.object(slack_workspace, "get_slack_client", return_value=client):
        return daily_briefing.collect_slack(_config(tmp_path), tmp_path)


def test_slack_source_orders_mentions_dms_then_digest(tmp_path):
    now = time.time()
    client = _client(tmp_path, _digest_http(now))
    out = _collect_with_client(tmp_path, client)
    assert isinstance(out, list)
    kinds = [i["kind"] for i in out]
    # The owner's own mention-shaped post is excluded; the answered DM
    # (D2, bot spoke last) is excluded; the 90h-old message is outside
    # the 48h digest window.
    assert kinds == ["mention", "dm", "channel"]
    mention, dm, digest = out
    assert mention["user"] == "Sarah Linden"  # users.info enrichment
    assert "quote" in mention["text"]
    assert dm["user"] == "Sarah Linden" and "invoice" in dm["text"]
    assert digest["channel"] == "general" and digest["messages"] == 2
    assert digest["top_thread"]["replies"] == 5
    import daily_briefing
    assert "slack" in daily_briefing.SOURCE_NAMES


def test_slack_source_unavailable_without_a_token(tmp_path):
    client = _client(tmp_path, FakeSlackHttp(), token=None)
    out = _collect_with_client(tmp_path, client)
    assert isinstance(out, dict) and out["status"] == "unavailable"
    assert out["items"] == [] and "SLACK_BOT_TOKEN" in out["error"]


def test_slack_source_degrades_with_a_note_on_missing_search_scope(tmp_path):
    now = time.time()
    http = _digest_http(now)
    http.routes = [r for r in http.routes if "search.messages" not in r[1]]
    http.add("GET", "search.messages", {
        "ok": False, "error": "missing_scope", "needed": "search:read", "provided": "",
    })
    out = _collect_with_client(tmp_path, _client(tmp_path, http))
    assert isinstance(out, dict) and out["status"] == "ok"
    assert "SCOPE_NOT_GRANTED" in out["note"]
    assert [i["kind"] for i in out["items"]] == ["dm", "channel"]


def test_slack_source_unavailable_when_every_read_is_scope_blocked(tmp_path):
    http = FakeSlackHttp()
    blocked = {"ok": False, "error": "missing_scope", "needed": "channels:read", "provided": ""}
    http.add("GET", "search.messages", blocked)
    http.add("GET", "conversations.list", blocked)
    out = _collect_with_client(tmp_path, _client(tmp_path, http))
    assert isinstance(out, dict) and out["status"] == "unavailable"
    assert "SCOPE_NOT_GRANTED" in out["error"]


# ─── 4. Queue end to end through the approval gateway ─────────────────


def _execute(cfg: dict[str, Any], client: SlackWorkspaceClient, action_id: str) -> int:
    import webhook_events
    ns = argparse.Namespace(config=None, action_id=action_id, summary=False)
    with patch.object(webhook_events, "load_config", return_value=cfg), \
         patch.object(slack_workspace, "get_slack_client", return_value=client):
        return webhook_events.cmd_execute(ns)


def test_prepare_cli_queues_without_posting(tmp_path, monkeypatch):
    import slack_actions
    cfg = _config(tmp_path)
    http = FakeSlackHttp()
    _post_route(http)
    client = _client(tmp_path, http)
    monkeypatch.setattr(slack_actions, "load_config", lambda _p: cfg)
    with patch.object(slack_workspace, "get_slack_client", return_value=client):
        rc = slack_actions.main(["prepare-post", "--channel", "C1", "--text", "Hello team"])
    assert rc == 0
    requested = state_db.list_pending_actions(cfg, state="requested")
    assert len(requested) == 1
    action = requested[0]
    assert action["type"] == "slack.post" and action["provider"] == "slack"
    assert action["payload"] == {"channel": "C1", "text": "Hello team"}
    assert http.calls == []  # preparing never posts (nor even reads)


def test_slack_post_executes_through_the_gateway_after_approval(tmp_path):
    cfg = _config(tmp_path)
    http = FakeSlackHttp()
    _post_route(http)
    client = _client(tmp_path, http)

    action = state_db.create_pending_action(
        cfg, "slack.post", "slack", "C1",
        {"channel": "C1", "text": "Hello team"},
        summary="Post the standup note to #general",
    )
    assert action is not None
    assert state_db.get_pending_action(cfg, action["id"])["state"] == "requested"
    assert http.calls == []

    state_db.approve_pending_action(cfg, action["id"], approver="owner")
    rc = _execute(cfg, client, action["id"])
    assert rc == 0
    stored = state_db.get_pending_action(cfg, action["id"])
    assert stored["state"] == "executed"
    assert stored["result"]["data"]["ts"] == "1700000300.000100"
    call = http.calls_to("chat.postMessage")[0]
    assert call["json_body"] == {"channel": "C1", "text": "Hello team"}
    audit = Path(cfg["paths"]["project_root"]) / ".audit" / "workspace.log"
    assert audit.exists() and "slack.post" in audit.read_text()


def test_execution_without_a_token_fails_cleanly_and_stays_retryable(tmp_path):
    cfg = _config(tmp_path)
    http = FakeSlackHttp()
    _post_route(http)
    client = _client(tmp_path, http, token=None)

    action = state_db.create_pending_action(
        cfg, "slack.post", "slack", "C1",
        {"channel": "C1", "text": "Hello team"},
        summary="Post the standup note",
    )
    assert action is not None
    state_db.approve_pending_action(cfg, action["id"], approver="owner")
    rc = _execute(cfg, client, action["id"])
    assert rc == 1
    stored = state_db.get_pending_action(cfg, action["id"])
    assert stored["state"] == "approved"  # refused before any post: retryable
    assert "SLACK_BOT_TOKEN" in str(stored.get("last_error") or "")
    assert http.calls == []


def test_review_queue_preview_text_for_slack_post(tmp_path):
    import review_queue
    effect = review_queue._expected_effect(
        "slack.post", "C1", {"channel": "C1", "text": "Hello team"})
    assert "Post a Slack message to C1" in effect and "Hello team" in effect
    hint = review_queue._reversal_hint("slack.post")
    assert "No reliable reversal" in hint
    # Silence the unused-import lint for json in this module's namespace.
    assert json.dumps({"ok": True})
