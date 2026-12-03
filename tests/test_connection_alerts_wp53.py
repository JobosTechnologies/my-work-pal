#!/usr/bin/env python3
"""WP53 — a failed mail or calendar read is said, not shown as "nothing new".

Before WP53 the Google and Microsoft providers turned any mail or calendar
read failure into an empty list, so an expired token produced a brief that
read "0 mail" — identical to a quiet inbox. These tests pin the new chain:

1. The providers keep the failure text (``last_mail_error`` /
   ``last_calendar_error``) and clear it on the next good read.
2. The daily-briefing collectors turn a failed read into an
   "unavailable" (reconnect) or "failed" (passing) envelope.
3. core_five turns those into one owner line in the brief and the call,
   and a small statuses-only file the app reads.
4. The daily run is marked degraded and records the file.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
for sub in ("shared/scripts", "skills/daily-briefing/scripts", "voice", ""):
    path = str(PLUGIN_ROOT / sub) if sub else str(PLUGIN_ROOT)
    if path not in sys.path:
        sys.path.insert(0, path)

import daily_briefing  # noqa: E402
from mwp_voice import core_five  # noqa: E402
from mwp_voice.daily_loop import run_daily_once  # noqa: E402

NOW = datetime(2026, 12, 3, 8, 0, tzinfo=timezone.utc)
EXPIRED = (
    "NOT_AUTHENTICATED: Google rejected the stored token (expired or revoked)"
)


# ─── 1. Providers keep the failure ─────────────────────────────────────


def _google_client():
    from providers.google_workspace import GoogleWorkspaceClient

    return GoogleWorkspaceClient({"google": {"delegate_email": "owner@test.com"}})


def test_google_mail_search_keeps_failure_then_clears_it(monkeypatch):
    client = _google_client()
    monkeypatch.setattr(client, "_run", lambda cmd, timeout=45: (1, "", EXPIRED))
    with pytest.warns(UserWarning):
        assert client.mail_search("in:inbox") == []
    assert client.last_mail_error == EXPIRED
    monkeypatch.setattr(client, "_run", lambda cmd, timeout=45: (0, "[]", ""))
    assert client.mail_search("in:inbox") == []
    assert client.last_mail_error is None  # a quiet inbox is not a failure


def test_google_calendar_list_keeps_failure_then_clears_it(monkeypatch):
    client = _google_client()
    monkeypatch.setattr(client, "_run", lambda cmd, timeout=45: (1, "", EXPIRED))
    with pytest.warns(UserWarning):
        assert client.calendar_list("2026-12-03", "2026-12-05") == []
    assert client.last_calendar_error == EXPIRED
    monkeypatch.setattr(client, "_run", lambda cmd, timeout=45: (0, '[{"id": "e1"}]', ""))
    assert client.calendar_list("2026-12-03", "2026-12-05") == [{"id": "e1"}]
    assert client.last_calendar_error is None


def _m365_client():
    from providers.m365_graph import M365GraphClient

    return M365GraphClient(
        {"m365": {"tenant_id": "t", "client_id": "c", "user_principal": "owner@test.com"}}
    )


def test_m365_reads_keep_failure_then_clear_it(monkeypatch):
    client = _m365_client()

    def boom(*args, **kwargs):
        raise RuntimeError("Graph API 401: hint: credentials rejected")

    monkeypatch.setattr(client, "_paged_values", boom)
    with pytest.warns(UserWarning):
        assert client.mail_search("in:inbox") == []
    with pytest.warns(UserWarning):
        assert client.calendar_list("2026-12-03", "2026-12-05") == []
    assert "Graph API 401" in client.last_mail_error
    assert "Graph API 401" in client.last_calendar_error

    monkeypatch.setattr(client, "_paged_values", lambda *a, **k: [])
    assert client.mail_search("in:inbox") == []
    assert client.calendar_list("2026-12-03", "2026-12-05") == []
    assert client.last_mail_error is None
    assert client.last_calendar_error is None


# ─── 2. Collectors report the failure ─────────────────────────────────


class _FailingClient:
    provider_name = "google_api"

    def __init__(self, mail_error=None, calendar_error=None, mail_ok_queries=()):
        self.last_mail_error = None
        self.last_calendar_error = None
        self._mail_error = mail_error
        self._calendar_error = calendar_error
        self._mail_ok = set(mail_ok_queries)

    def supports(self, action):
        return True

    def mail_search(self, query, max_results=10):
        if self._mail_error and query not in self._mail_ok:
            self.last_mail_error = self._mail_error
            return []
        self.last_mail_error = None
        return [{"messageId": "m1", "threadId": "t1", "sender": "a@b.com"}] if query in self._mail_ok else []

    def calendar_list(self, start, end):
        if self._calendar_error:
            self.last_calendar_error = self._calendar_error
            return []
        self.last_calendar_error = None
        return []


@pytest.fixture
def gmail_setup(tmp_path, monkeypatch):
    queries = tmp_path / "queries.yaml"
    queries.write_text(
        "queries:\n"
        "  - name: unread\n"
        "    query: 'in:inbox is:unread'\n"
        "  - name: starred\n"
        "    query: 'is:starred'\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(daily_briefing, "ensure_workspace_config", lambda _cfg: None)
    monkeypatch.setattr(daily_briefing, "sibling_or_shared", lambda _cfg, _n: queries)
    config = {
        "integrations": {"workspace": {"provider": "google_api"}},
        "google": {"delegate_email": "owner@test.com"},
        "paths": {"project_root": str(tmp_path)},
    }
    return config, tmp_path


def _use(monkeypatch, client):
    monkeypatch.setattr(daily_briefing, "_get_workspace_client", lambda _cfg: client)


def test_gmail_all_searches_failing_is_unavailable_not_empty(gmail_setup, monkeypatch):
    config, root = gmail_setup
    _use(monkeypatch, _FailingClient(mail_error=EXPIRED))
    out = daily_briefing.wrap_source("gmail", daily_briefing.collect_gmail, config, root)
    assert out["status"] == "unavailable"
    assert out["items"] == []
    assert "NOT_AUTHENTICATED" in out["error"]


def test_gmail_passing_failure_is_failed(gmail_setup, monkeypatch):
    config, root = gmail_setup
    _use(monkeypatch, _FailingClient(mail_error="google_api.py timed out"))
    out = daily_briefing.wrap_source("gmail", daily_briefing.collect_gmail, config, root)
    assert out["status"] == "failed"


def test_gmail_some_searches_failing_keeps_good_items_with_a_note(gmail_setup, monkeypatch):
    config, root = gmail_setup
    client = _FailingClient(mail_error="google_api.py timed out", mail_ok_queries={"in:inbox is:unread"})
    _use(monkeypatch, client)
    out = daily_briefing.collect_gmail(config, root)
    assert out["status"] == "ok"  # so the good items still render
    assert [i["name"] for i in out["items"]] == ["unread"]
    assert "1 search(es) failed" in out["note"]


def test_gmail_quiet_inbox_stays_ok(gmail_setup, monkeypatch):
    config, root = gmail_setup
    _use(monkeypatch, _FailingClient())
    out = daily_briefing.wrap_source("gmail", daily_briefing.collect_gmail, config, root)
    assert out["status"] == "ok"


def test_gmail_mock_client_without_error_attribute_is_unchanged(gmail_setup, monkeypatch):
    # A MagicMock answers any attribute with a mock; that must not read
    # as a failure text.
    config, root = gmail_setup
    client = MagicMock()
    client.mail_search.return_value = []
    _use(monkeypatch, client)
    out = daily_briefing.wrap_source("gmail", daily_briefing.collect_gmail, config, root)
    assert out["status"] == "ok"


def test_calendar_failure_is_reported(tmp_path, monkeypatch):
    monkeypatch.setattr(daily_briefing, "ensure_workspace_config", lambda _cfg: None)
    _use(monkeypatch, _FailingClient(calendar_error="SCOPE_NOT_GRANTED: calendar.readonly"))
    out = daily_briefing.wrap_source("calendar", daily_briefing.collect_calendar, {}, tmp_path)
    assert out["status"] == "unavailable"
    out = daily_briefing.collect_meetings({}, tmp_path)
    assert isinstance(out, dict) and out["status"] == "unavailable"


def test_calendar_empty_day_stays_ok(tmp_path, monkeypatch):
    monkeypatch.setattr(daily_briefing, "ensure_workspace_config", lambda _cfg: None)
    _use(monkeypatch, _FailingClient())
    out = daily_briefing.wrap_source("calendar", daily_briefing.collect_calendar, {}, tmp_path)
    assert out == {"status": "ok", "hash": out["hash"], "items": []}


@pytest.mark.parametrize(
    "error,status",
    [
        (EXPIRED, "unavailable"),
        ("SCOPE_NOT_GRANTED: x", "unavailable"),
        ("Graph API 401: hint: credentials rejected", "unavailable"),
        ("invalid_grant", "unavailable"),
        ("Failed to acquire Microsoft Graph token: expired secret", "unavailable"),
        ("AADSTS700082: The refresh token has expired", "unavailable"),
        ("invalid_client", "unavailable"),
        ("Microsoft 365 is not connected for this workspace: no refresh token", "unavailable"),
        ("google_api.py timed out", "failed"),
        ("Graph API 503: service unavailable", "failed"),
    ],
)
def test_read_failure_status(error, status):
    assert daily_briefing.read_failure_status(error) == status


# ─── 3. The owner line, in the brief and the call ─────────────────────


def _payload(gmail="ok", calendar="ok"):
    return {
        "sections": {
            "system_health": {"status": "ok", "warnings": [], "errors": []},
            "briefing": {
                "live": {
                    "available": True,
                    "date": "2026-12-03",
                    "sources": {
                        "gmail": {"status": gmail, "count": 0, "error": "x"},
                        "calendar": {"status": calendar, "count": 0, "error": "y"},
                    },
                    "urgent_count": 0,
                }
            },
        }
    }


def test_connection_problems_maps_statuses():
    assert core_five.connection_problems(_payload()) == {}
    assert core_five.connection_problems(_payload("unavailable", "failed")) == {
        "email": "reconnect",
        "calendar": "retry",
    }
    assert core_five.connection_problems(_payload("degraded")) == {}
    assert core_five.connection_problems({}) == {}


def test_alert_line_says_who_fixes_it_without_reading_an_address():
    line = core_five.connection_alert_line({"email": "reconnect"})
    assert line.startswith("I couldn't read your email today, so I've left it out.")
    assert "tap Email support" in line and "reconnect it within one business day" in line
    assert "@" not in line  # spoken on the call: no address read aloud
    both = core_five.connection_alert_line({"email": "reconnect", "calendar": "reconnect"})
    assert "your email or calendar" in both
    assert "left them out" in both and "reconnect them" in both and " it " not in both
    retry = core_five.connection_alert_line({"calendar": "retry"})
    assert "couldn't reach your calendar today" in retry
    assert retry.endswith("I'll try again tomorrow.")
    assert "Email support" not in retry
    assert core_five.connection_alert_line({}) is None


def test_clear_connection_health(tmp_path):
    core_five.write_connection_health(tmp_path, _payload("unavailable"), now=NOW)
    core_five.clear_connection_health(tmp_path, now=NOW)
    assert core_five.read_connection_health(tmp_path)["problems"] == {}
    core_five.clear_connection_health(tmp_path)  # again: no error


def test_enrich_payload_puts_the_alert_first_in_health(tmp_path):
    payload = _payload("unavailable")
    core_five.enrich_payload(payload, {}, tmp_path, now=NOW)
    health = payload["sections"]["system_health"]
    assert health["status"] == "warn"
    assert health["warnings"][0].startswith("I couldn't read your email")


def test_today_line_does_not_count_a_failed_read_as_zero():
    line = core_five._today_line(
        _payload("unavailable")["sections"], {"overdue": []}, {"open": []}, NOW.date()
    )
    assert "email not checked" in line
    assert "0 mail" not in line
    assert "0 calendar" in line


def test_section_lines_from_payload_carry_the_alert(tmp_path):
    lines = core_five.build_section_lines({}, tmp_path, payload=_payload("unavailable"), now=NOW)
    assert lines["health"].startswith(
        "System health: needs attention. I couldn't read your email today"
    )
    assert lines["connections"] == {"email": "reconnect"}


# ─── 4. The status file and the daily run ─────────────────────────────


def test_health_file_holds_statuses_only(tmp_path):
    problems = core_five.write_connection_health(tmp_path, _payload("unavailable"), now=NOW)
    assert problems == {"email": "reconnect"}
    raw = (tmp_path / core_five.CONNECTION_HEALTH_FILE).read_text(encoding="utf-8")
    assert "NOT_AUTHENTICATED" not in raw and '"x"' not in raw  # no error text
    assert core_five.read_connection_health(tmp_path) == {
        "checked_at": NOW.isoformat(),
        "problems": {"email": "reconnect"},
        "support_alerted": [],
    }
    lines = core_five.build_section_lines({}, tmp_path, now=NOW)
    assert "I couldn't read your email" in lines["health"]
    assert lines["connections"] == {"email": "reconnect"}


def test_health_file_clears_after_a_good_run(tmp_path):
    core_five.write_connection_health(tmp_path, _payload("unavailable"), now=NOW)
    core_five.write_connection_health(tmp_path, _payload(), now=NOW)
    assert core_five.read_connection_health(tmp_path)["problems"] == {}


def test_run_without_live_sources_keeps_the_last_record(tmp_path):
    core_five.write_connection_health(tmp_path, _payload("unavailable"), now=NOW)
    assert core_five.write_connection_health(tmp_path, {"sections": {}}, now=NOW) is None
    assert core_five.read_connection_health(tmp_path)["problems"] == {"email": "reconnect"}


def test_health_file_ignores_unknown_values(tmp_path):
    (tmp_path / core_five.CONNECTION_HEALTH_FILE).write_text(
        json.dumps({"problems": {"email": "<script>", "drive": "reconnect", "calendar": "retry"}})
    )
    assert core_five.read_connection_health(tmp_path)["problems"] == {"calendar": "retry"}
    (tmp_path / core_five.CONNECTION_HEALTH_FILE).write_text("not json")
    assert core_five.read_connection_health(tmp_path) is None


class _Engine:
    def __init__(self, payload):
        self.outcomes = []
        self.config_loader = SimpleNamespace(load_config=lambda path: {"company": {}})
        self.runtime_log = SimpleNamespace(
            init_run=lambda command, config, quiet=False: "20261203T080000Z-abc123",
            finish_run=self.outcomes.append,
        )
        self.chief_of_staff = SimpleNamespace(
            build_daily_payload=lambda config, path: payload,
            collect_review_queue_panel=lambda config: {"total": 0},
            _run_had_warnings=lambda: False,
        )


def _core():
    return SimpleNamespace(
        collect_deadlines_detail=lambda config: {"available": False},
        collect_queue_candidates=lambda config: [],
        connection_problems=core_five.connection_problems,
        write_connection_health=core_five.write_connection_health,
    )


def test_daily_run_with_a_failed_read_is_degraded_and_recorded(tmp_path):
    engine = _Engine(_payload("unavailable"))
    run_daily_once(tmp_path, engine=engine, now=NOW, core=_core())
    assert engine.outcomes == ["degraded"]
    assert core_five.read_connection_health(tmp_path)["problems"] == {"email": "reconnect"}


def test_daily_run_with_good_reads_stays_success(tmp_path):
    engine = _Engine(_payload())
    run_daily_once(tmp_path, engine=engine, now=NOW, core=_core())
    assert engine.outcomes == ["success"]
    assert core_five.read_connection_health(tmp_path)["problems"] == {}


def test_a_health_write_failure_still_marks_the_run_degraded(tmp_path, caplog):
    def broken(*args, **kwargs):
        raise OSError("disk full")

    core = _core()
    core.write_connection_health = broken
    engine = _Engine(_payload("unavailable"))
    run_daily_once(tmp_path, engine=engine, now=NOW, core=core)
    assert engine.outcomes == ["degraded"]  # a failed write never hides a failed read
    assert "connection health write failed" in caplog.text


def test_alert_joins_other_health_problems(tmp_path):
    payload = _payload("unavailable")
    payload["sections"]["system_health"] = {
        "status": "warn", "warnings": [], "errors": ["1 stuck action"],
    }
    lines = core_five.build_section_lines({}, tmp_path, payload=payload, now=NOW)
    assert lines["health"].startswith("System health: needs attention (1 stuck action).")
    assert "I couldn't read your email today" in lines["health"]


# ─── 5. The app row ────────────────────────────────────────────────────


def test_app_offers_support_for_a_reconnect():
    html = (PLUGIN_ROOT / "ui" / "app" / "index.html").read_text(encoding="utf-8")
    assert "scanPayload.connections" in html
    assert "'Reconnect your ' + what" in html
    assert "link.href = 'mailto:support@jobos.us" in html
    assert "'Needs your attention'" in html
