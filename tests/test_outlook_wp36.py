#!/usr/bin/env python3
"""WP36 — Outlook / Microsoft 365 wired into the worker engine.

The foundation already had the m365 provider; what was missing was the
engine wiring. These tests prove, with the Graph HTTP seam faked
throughout (no network, no msal):

1. Provider selection is a workspace-level choice: the factory and the
   voice bridge both resolve google_api / m365 from the workspace's
   own config, the pilot's Google resolution is unchanged, and an
   unknown provider fails at load (factory / bridge open), not mid-loop.
2. The refresh-token story: credentials come from the env var the
   config names (never from config), the exchange runs through the
   provider's token seam, a rotated refresh token is kept in memory,
   and with nothing configured the provider reports not-connected with
   a plain reason instead of leaking a raw error.
3. Scope gaps surface as SCOPE_NOT_GRANTED (the WP33/WP35 outcome),
   with the base Graph text and permission hint preserved.
4. Meeting detection over an m365 calendar event carrying a Teams
   join URL yields platform=teams (WP34's conference_link passthrough).
5. Parity: the daily-loop collect + text brief render over the m365
   provider produce the same sections as the Google-shaped path, and
   a queued mail.send over an m365 workspace executes through the
   bridge's guarded path with the same queue/audit behaviour.
"""
from __future__ import annotations

import sys
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
for sub in ("shared/scripts", "skills/daily-briefing/scripts", "voice"):
    if str(PLUGIN_ROOT / sub) not in sys.path:
        sys.path.insert(0, str(PLUGIN_ROOT / sub))

OWNER = "owner@acme.example"
TEAMS_URL = "https://teams.microsoft.com/l/meetup-join/19%3Ameeting_abc"


# ─── helpers ────────────────────────────────────────────────────────


def _today_at(hour: int, minute: int = 0) -> str:
    return datetime.combine(
        date.today(), time(hour, minute), tzinfo=timezone.utc
    ).isoformat()


def m365_config(**m365_overrides: Any) -> dict[str, Any]:
    m365: dict[str, Any] = {
        "tenant_id": "tenant-guid",
        "client_id": "client-guid",
        "client_secret_env": "M365_CLIENT_SECRET",
        "auth": "refresh_token",
        "refresh_token_env": "M365_REFRESH_TOKEN",
        "user_principal": OWNER,
    }
    m365.update(m365_overrides)
    return {
        "integrations": {"workspace": {"provider": "m365"}},
        "m365": m365,
        "user": {"email": OWNER},
        "paths": {"project_root": "/tmp/test-wp36"},
    }


def graph_message() -> dict[str, Any]:
    return {
        "id": "AAMk1",
        "from": {"emailAddress": {"name": "Jane", "address": "jane@acme.example"}},
        "subject": "Q3 invoice",
        "receivedDateTime": "2026-11-30T08:30:00Z",
        "conversationId": "conv-1",
        "bodyPreview": "Please review the attached invoice",
        "categories": [],
        "hasAttachments": True,
        "webLink": "https://outlook.office365.com/mail/AAMk1",
    }


def graph_event() -> dict[str, Any]:
    return {
        "id": "evt-teams",
        "subject": "Supplier call — Patel Gems",
        "start": {"dateTime": _today_at(13, 30).replace("+00:00", "Z"), "timeZone": "UTC"},
        "end": {"dateTime": _today_at(14, 0).replace("+00:00", "Z"), "timeZone": "UTC"},
        "attendees": [
            {"emailAddress": {"address": "orders@patelgems.example"}, "type": "required"}
        ],
        "organizer": {"emailAddress": {"address": OWNER}},
        "location": {"displayName": ""},
        "onlineMeeting": {"joinUrl": TEAMS_URL},
        "isCancelled": False,
        "showAs": "busy",
    }


def graph_file() -> dict[str, Any]:
    return {
        "id": "file1",
        "name": "Patel Gems — terms.pdf",
        "file": {"mimeType": "application/pdf"},
        "lastModifiedDateTime": "2026-11-29T10:00:00Z",
        "createdDateTime": "2026-11-20T10:00:00Z",
        "webUrl": "https://acme-my.sharepoint.com/terms",
        "parentReference": {"id": "parent1"},
    }


def fake_graph_client():
    """A real M365GraphClient whose token + Graph seams are faked."""
    from providers.m365_graph import M365GraphClient

    client = M365GraphClient(m365_config())
    client._get_token = lambda: "fake-access-token"  # noqa: SLF001
    calls: list[tuple[str, str]] = []

    def fake_request(method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        calls.append((method, path))
        if "sendMail" in path:
            return {}
        if "calendarView" in path:
            return {"value": [graph_event()]}
        if "/messages" in path:
            return {"value": [graph_message()]}
        if "/drive/root/search" in path:
            return {"value": [graph_file()]}
        return {"value": []}

    client._request = fake_request  # noqa: SLF001
    client.graph_calls = calls  # type: ignore[attr-defined]
    return client


class TokenResp:
    def __init__(self, status: int, payload: dict[str, Any]):
        self.status_code = status
        self._payload = payload

    def json(self) -> dict[str, Any]:
        return self._payload


# ─── 1. Provider selection ──────────────────────────────────────────


class TestProviderSelection:
    def test_factory_resolves_m365(self):
        from providers.m365_graph import M365GraphClient
        from workspace_client import get_workspace_client

        client = get_workspace_client(m365_config())
        assert isinstance(client, M365GraphClient)
        assert client.provider_name == "m365"

    def test_factory_resolves_google_unchanged(self):
        from providers.google_workspace import GoogleWorkspaceClient
        from workspace_client import get_workspace_client

        config = {
            "integrations": {"workspace": {"provider": "google_api"}},
            "google": {"account_email": "owner@gmail.example"},
            "paths": {"project_root": "/tmp/test-wp36"},
        }
        client = get_workspace_client(config)
        assert isinstance(client, GoogleWorkspaceClient)
        assert client.provider_name == "google_api"

    def test_factory_unknown_provider_fails_at_load(self):
        from workspace_client import get_workspace_client

        config = {"integrations": {"workspace": {"provider": "bogus"}}}
        with pytest.raises(ValueError, match="Unknown workspace provider: bogus"):
            get_workspace_client(config)

    def test_bridge_provider_resolution_order(self, tmp_path):
        from mwp_voice.foundation_bridge import _workspace_provider

        # connections.yaml wins over the config sections.
        root = tmp_path / "ws"
        root.mkdir()
        (root / "connections.yaml").write_text(
            "integrations:\n  workspace:\n    provider: m365\n"
        )
        assert _workspace_provider(root, {"google": {"x": 1}}) == "m365"
        # Section fallbacks: google first (pilot order), then m365.
        bare = tmp_path / "bare"
        bare.mkdir()
        assert _workspace_provider(bare, {"google": {"x": 1}}) == "google_api"
        assert _workspace_provider(bare, {"m365": {"x": 1}}) == "m365"
        assert _workspace_provider(bare, {}) == "demo"


def write_m365_workspace(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "company.yaml").write_text(
        f"""
company:
  name: "Acme Ltd"
  jurisdiction: US
  currency: USD
  incorporation_date: "2026-07-01"
  financial_year_end: "31 Dec"
  business_type: technology
paths:
  project_root: "{root}"
  wiki_path: "./wiki"
  templates: "./templates"
user:
  email: "{OWNER}"
integrations:
  workspace:
    provider: m365
    mode: direct
m365:
  tenant_id: "tenant-guid"
  client_id: "client-guid"
  client_secret_env: "M365_CLIENT_SECRET"
  auth: "refresh_token"
  refresh_token_env: "M365_REFRESH_TOKEN"
  user_principal: "{OWNER}"
"""
    )
    (root / "connections.yaml").write_text(
        "integrations:\n  workspace:\n    provider: m365\n    mode: direct\n"
    )
    return root


class TestBridgeSelection:
    def test_bridge_open_selects_m365_client(self, tmp_path):
        from mwp_voice.foundation_bridge import VoiceBridge
        from providers.m365_graph import M365GraphClient

        bridge = VoiceBridge.open(write_m365_workspace(tmp_path / "ws"))
        assert bridge.workspace_provider == "m365"
        assert isinstance(bridge._mailbox, M365GraphClient)  # noqa: SLF001

    def test_bridge_open_unknown_provider_fails_at_open(self, tmp_path):
        from mwp_voice.foundation_bridge import VoiceBridge

        root = write_m365_workspace(tmp_path / "ws")
        (root / "connections.yaml").write_text(
            "integrations:\n  workspace:\n    provider: bogus\n"
        )
        with pytest.raises(RuntimeError, match="not wired into the voice bridge"):
            VoiceBridge.open(root)


# ─── 2. The refresh-token story ─────────────────────────────────────


class TestRefreshToken:
    def test_not_configured_reports_plain_reason(self, monkeypatch):
        from providers.m365_graph import M365GraphClient, M365NotConfiguredError

        monkeypatch.delenv("M365_REFRESH_TOKEN", raising=False)
        client = M365GraphClient(m365_config())
        with pytest.raises(M365NotConfiguredError) as exc:
            client._get_token()  # noqa: SLF001
        reason = str(exc.value)
        assert "not connected" in reason
        assert "M365_REFRESH_TOKEN" in reason  # names the env var, not a value
        # The honest surfaces: health check False, reads empty — no raise.
        assert client.health_check() is False
        with pytest.warns(UserWarning):
            assert client.mail_search("is:unread") == []

    def test_exchange_through_token_seam_and_rotation(self, monkeypatch):
        from providers.m365_graph import M365GraphClient

        monkeypatch.setenv("M365_REFRESH_TOKEN", "rt-original")
        monkeypatch.delenv("M365_CLIENT_SECRET", raising=False)
        client = M365GraphClient(m365_config())
        seen: list[tuple[str, dict[str, str]]] = []

        def fake_token_request(url: str, form: dict[str, str]) -> TokenResp:
            seen.append((url, dict(form)))
            return TokenResp(200, {
                "access_token": "access-1",
                "expires_in": 3600,
                "refresh_token": "rt-rotated",
            })

        client._token_request = fake_token_request  # noqa: SLF001
        assert client._get_token() == "access-1"  # noqa: SLF001
        url, form = seen[0]
        assert url == (
            "https://login.microsoftonline.com/tenant-guid/oauth2/v2.0/token"
        )
        assert form["grant_type"] == "refresh_token"
        assert form["refresh_token"] == "rt-original"
        assert form["client_id"] == "client-guid"
        assert "client_secret" not in form  # public client: none configured
        # Cached: a second call does not re-exchange.
        assert client._get_token() == "access-1"  # noqa: SLF001
        assert len(seen) == 1
        # After expiry the rotated token (memory only) is what exchanges.
        client._token_expires_at = 0.0  # noqa: SLF001
        client._token = None  # noqa: SLF001
        assert client._get_token() == "access-1"  # noqa: SLF001
        assert seen[1][1]["refresh_token"] == "rt-rotated"

    def test_refused_exchange_never_leaks_the_token(self, monkeypatch):
        from providers.m365_graph import M365GraphClient

        monkeypatch.setenv("M365_REFRESH_TOKEN", "rt-secret-value")
        client = M365GraphClient(m365_config())
        client._token_request = lambda url, form: TokenResp(400, {  # noqa: SLF001
            "error": "invalid_grant",
            "error_description": "The refresh token has expired",
        })
        with pytest.raises(RuntimeError) as exc:
            client._get_token()  # noqa: SLF001
        assert "rt-secret-value" not in str(exc.value)
        assert "invalid_grant" in str(exc.value) or "expired" in str(exc.value)


# ─── 3. Scope gaps ──────────────────────────────────────────────────


class TestScopeGap:
    def test_access_denied_403_surfaces_scope_not_granted(self):
        from providers.m365_graph import M365GraphClient

        client = M365GraphClient(m365_config(auth="client_credentials"))
        client._get_token = lambda: "tok"  # noqa: SLF001

        class Resp:
            status_code = 403
            content = b"{}"
            headers: dict[str, str] = {}
            text = ""

            def json(self) -> dict[str, Any]:
                return {"error": {"code": "ErrorAccessDenied",
                                  "message": "Access is denied"}}

        client._send = lambda *a, **k: Resp()  # noqa: SLF001
        with pytest.warns(UserWarning) as rec:
            assert client.mail_search("is:unread") == []
        msg = "\n".join(str(w.message) for w in rec)
        assert "SCOPE_NOT_GRANTED" in msg
        assert "Graph API 403" in msg  # base text preserved


# ─── 4. Meeting detection over m365 ─────────────────────────────────


class TestTeamsDetection:
    def test_normalized_event_detects_teams(self):
        import meeting_links
        from providers.m365_graph import M365GraphClient

        shaped = M365GraphClient._normalize_event(graph_event())  # noqa: SLF001
        assert shaped["conference_link"] == TEAMS_URL
        meeting = meeting_links.detect_meeting(shaped)
        assert meeting is not None
        assert meeting["platform"] == "teams"
        assert meeting["join_url"] == TEAMS_URL
        assert meeting["title"] == "Supplier call — Patel Gems"


# ─── 5. Parity: daily collect + render, queued send ─────────────────


def write_collect_workspace(root: Path, provider: str) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    if provider == "m365":
        section = f"""
m365:
  tenant_id: "tenant-guid"
  client_id: "client-guid"
  auth: "refresh_token"
  refresh_token_env: "M365_REFRESH_TOKEN"
  user_principal: "{OWNER}"
"""
    else:
        section = f"""
google:
  account_email: "{OWNER}"
  delegate_email: "{OWNER}"
"""
    (root / "company.yaml").write_text(
        f"""
company:
  name: "Acme Ltd"
  jurisdiction: US
  currency: USD
  incorporation_date: "2026-07-01"
  financial_year_end: "31 Dec"
  business_type: technology
paths:
  project_root: "{root}"
  wiki_path: "./wiki"
  templates: "./templates"
user:
  email: "{OWNER}"
integrations:
  workspace:
    provider: {provider}
    mode: direct
{section}
"""
    )
    (root / "queries.yaml").write_text(
        'queries:\n  - name: "Unread"\n    query: "is:unread"\n    max: 10\n'
    )
    return root


class GoogleShapedClient:
    """The Google path's neutral surface, with google_api-shaped records."""

    provider_name = "google_api"

    def supports(self, action: str) -> bool:
        action = {
            "gmail.search": "mail.search",
            "drive.search": "files.search",
        }.get(action, action)
        return action in {"mail.search", "calendar.list", "files.search"}

    def mail_search(self, query: str, max_results: int = 10) -> list[dict[str, Any]]:
        return [{
            "id": "msg1", "sender": "jane@acme.example", "subject": "Q3 invoice",
            "date": "2026-11-30T08:30:00Z", "snippet": "Please review",
            "thread_id": "conv-1",
        }]

    def calendar_list(self, start: str, end: str) -> list[dict[str, Any]]:
        return [{
            "id": "evt-zoom", "title": "Supplier call — Patel Gems",
            "start": _today_at(13, 30), "end": _today_at(14, 0),
            "attendees": ["orders@patelgems.example"], "organizer": OWNER,
            "location": "https://zoom.us/j/555111222", "status": "confirmed",
        }]

    def files_search(self, query: str, max_results: int = 10) -> list[dict[str, Any]]:
        return [{
            "id": "file1", "name": "Patel Gems — terms.pdf",
            "mimeType": "application/pdf",
            "webViewLink": "https://drive.example/terms",
            "modifiedTime": "2026-11-29T10:00:00Z",
        }]


SECTION_TITLES = [
    "Urgent", "Calendar", "Meetings", "Deadlines", "Gmail", "Drive",
    "Slack", "Pipeline", "Todos", "Invoices", "Email Organisation",
]


def _sections_present(rendered: str) -> set[str]:
    return {t for t in SECTION_TITLES if t in rendered}


class TestDailyParity:
    def _collect_and_render(self, tmp_path, monkeypatch, provider: str, client: Any):
        import daily_briefing

        root = write_collect_workspace(tmp_path / provider, provider)
        monkeypatch.setattr(
            daily_briefing, "_get_workspace_client", lambda _cfg: client
        )
        monkeypatch.delenv("M365_REFRESH_TOKEN", raising=False)
        briefing = daily_briefing.collect(str(root / "company.yaml"))
        return briefing, daily_briefing.render(briefing)

    def test_m365_collect_and_render(self, tmp_path, monkeypatch):
        briefing, text = self._collect_and_render(
            tmp_path, monkeypatch, "m365", fake_graph_client()
        )
        sources = briefing["sources"]
        assert set(sources) == set(__import__("daily_briefing").SOURCE_NAMES)
        # The Outlook message arrived through the mail source, shaped neutrally.
        mail_items = sources["gmail"]["items"]
        results = [m for entry in mail_items for m in entry.get("result", [])]
        assert any(m["subject"] == "Q3 invoice" for m in results)
        # The Teams meeting was detected from the m365 calendar.
        meetings = sources["meetings"]["items"]
        assert len(meetings) == 1
        assert meetings[0]["platform"] == "teams"
        # The OneDrive file landed in the Drive source with a real date
        # (the m365 file shape is read, not just the Google spelling).
        drive = sources["drive"]["items"]
        assert drive and drive[0]["name"] == "Patel Gems — terms.pdf"
        assert drive[0]["modifiedTime"] == "2026-11-29T10:00:00Z"
        assert "Supplier call — Patel Gems" in text
        assert "Teams" in text

    def test_same_sections_as_google_path(self, tmp_path, monkeypatch):
        _, m365_text = self._collect_and_render(
            tmp_path / "a", monkeypatch, "m365", fake_graph_client()
        )
        _, google_text = self._collect_and_render(
            tmp_path / "b", monkeypatch, "google_api", GoogleShapedClient()
        )
        assert _sections_present(m365_text) == _sections_present(google_text)
        assert "Supplier call — Patel Gems" in google_text


class TestQueuedSendParity:
    def test_queued_mail_send_executes_over_m365(self, tmp_path):
        from mwp_voice.foundation_bridge import VoiceBridge
        from providers.m365_graph import M365GraphClient

        bridge = VoiceBridge.open(write_m365_workspace(tmp_path / "ws"))
        mailbox = bridge._mailbox  # noqa: SLF001
        assert isinstance(mailbox, M365GraphClient)
        sent: list[tuple[str, str]] = []
        mailbox._get_token = lambda: "tok"  # noqa: SLF001

        def fake_request(method: str, path: str, **kwargs: Any) -> dict[str, Any]:
            sent.append((method, path))
            return {}

        mailbox._request = fake_request  # noqa: SLF001

        action = bridge.propose_email("client@acme.example", "Hello", "Body text")
        # Neutral type + the workspace's own provider — no Google spelling.
        assert action["type"] == "mail.send"
        assert action["provider"] == "m365"
        assert [i.action_id for i in bridge.queue_items()] == [action["id"]]

        bridge.gateway.confirm(action["id"], "clear_yes", "Acme Owner")
        assert bridge.action_state(action["id"]) == "approved"

        outcome = bridge.execute(action["id"])
        assert outcome.ok, outcome.message
        assert any("sendMail" in path for _, path in sent)
        assert bridge.action_state(action["id"]) == "executed"
        statuses = [e.get("status") for e in bridge.audit_trail(action["id"])]
        assert "approved" in statuses
        assert "executed" in statuses
