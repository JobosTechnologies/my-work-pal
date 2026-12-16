"""WP84: the 2026-12-15 test call's brief could not read the owner's email.

The Gmail read runs google_api.py, which on its own looks only at
MWP_GOOGLE_TOKEN_PATH, then a fixed default, while the app found the
workspace's token (connections.yaml / company.yaml token_path, or
<root>/google-token.json) and showed "connected". The read now gets the
workspace's token. And a brief whose email read failed (fully or partly)
never ends with "Nothing needs you today."
"""
from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "shared" / "scripts", ROOT / "skills" / "daily-briefing" / "scripts",
           ROOT / "voice"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from mwp_voice import core_five, owner_brief  # noqa: E402
from providers.google_workspace import GoogleWorkspaceClient  # noqa: E402


@pytest.fixture()
def ws(tmp_path, monkeypatch):
    monkeypatch.delenv("MWP_GOOGLE_TOKEN_PATH", raising=False)
    monkeypatch.delenv("MWP_CONNECTIONS_CONFIG", raising=False)
    monkeypatch.delenv("CHIEF_OF_STAFF_CONFIG", raising=False)
    return tmp_path


def _cmd(root, extra=None):
    config = {"paths": {"project_root": str(root)}}
    config.update(extra or {})
    return GoogleWorkspaceClient(config)._build_cmd("gmail", "search", "is:unread")


def test_the_token_on_the_workspace_volume_is_read(ws):
    (ws / "google-token.json").write_text("{}", encoding="utf-8")
    cmd = _cmd(ws)
    i = cmd.index("--token-path")
    assert cmd[i + 1] == str(ws / "google-token.json")
    assert i < cmd.index("gmail")  # a global flag, before the service name


def test_the_real_google_api_parser_takes_the_flag(ws):
    import google_api

    (ws / "google-token.json").write_text("{}", encoding="utf-8")
    args = google_api.build_parser().parse_args(_cmd(ws)[2:])
    assert args.token_path == str(ws / "google-token.json")


def test_two_workspaces_in_one_process_never_share_a_token(ws, monkeypatch):
    a, b = ws / "a", ws / "b"
    for root in (a, b):
        root.mkdir()
        (root / "google-token.json").write_text("{}", encoding="utf-8")
    # A brief for A set the process-wide config; B's client must not follow it.
    monkeypatch.setenv("CHIEF_OF_STAFF_CONFIG", str(a / "company.yaml"))
    cmd = _cmd(b)
    assert cmd[cmd.index("--token-path") + 1] == str(b / "google-token.json")


def test_connections_yaml_names_the_token_with_root(ws):
    (ws / "connections.yaml").write_text(
        "google:\n  auth:\n    oauth:\n      token_path: '{root}/tokens/g.json'\n", encoding="utf-8")
    cmd = _cmd(ws)
    assert cmd[cmd.index("--token-path") + 1] == str(ws / "tokens" / "g.json")


def test_company_yaml_names_the_token(ws):
    cmd = _cmd(ws, {"google": {"auth": {"oauth": {"token_path": str(ws / "t.json")}}}})
    assert cmd[cmd.index("--token-path") + 1] == str(ws / "t.json")


def test_an_explicit_env_path_or_connections_file_still_wins(ws, monkeypatch):
    (ws / "google-token.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("MWP_GOOGLE_TOKEN_PATH", str(ws / "elsewhere.json"))
    assert "--token-path" not in _cmd(ws)
    # ...unless it carries a {root} google_api.py can't expand on its own.
    monkeypatch.setenv("MWP_GOOGLE_TOKEN_PATH", "{root}/x.json")
    cmd = _cmd(ws)
    assert cmd[cmd.index("--token-path") + 1] == str(ws / "x.json")
    monkeypatch.delenv("MWP_GOOGLE_TOKEN_PATH")
    monkeypatch.setenv("MWP_CONNECTIONS_CONFIG", str(ws / "elsewhere.yaml"))
    assert "--token-path" not in _cmd(ws)


def test_nothing_named_keeps_today_s_behaviour(ws):
    assert "--token-path" not in _cmd(ws)
    assert "--token-path" not in GoogleWorkspaceClient({})._build_cmd("gmail", "search", "x")


# -- no false clear plate --------------------------------------------------------

UTC = ZoneInfo("UTC")
NOW = datetime(2026, 12, 15, 13, 0, tzinfo=UTC)


def _said(briefing, **kw):
    problems = owner_brief.connection_problems(briefing)
    line = core_five.connection_alert_line(problems) if problems else None
    brief = owner_brief.build(briefing=briefing, details={}, now=NOW, tz=UTC,
                              first_name="Ada", connection_line=line, **kw)
    return " ".join(brief["sentences"]), problems


def test_a_failed_email_read_never_says_nothing_needs_you():
    said, problems = _said({"sources": {"gmail": {"status": "failed", "items": []}}})
    assert problems == {"email": "retry"}
    assert owner_brief.NOTHING not in said
    assert owner_brief.NOTHING_PARTIAL in said


def test_a_partly_failed_read_says_part_of_your_email():
    briefing = {"sources": {"gmail": {"status": "ok", "items": [], "partial_failure": True}}}
    said, problems = _said(briefing)
    assert problems == {"email": "partial"}
    assert "could only read part of your email" in said
    assert "couldn't reach" not in said
    assert owner_brief.NOTHING not in said and owner_brief.NOTHING_PARTIAL in said
    payload = {"sections": {"briefing": {"live": {"available": True,
                                                    "sources": briefing["sources"]}}}}
    assert core_five.connection_problems(payload) == {"email": core_five.PARTIAL}
    assert "could only read part of your email" in core_five.connection_alert_line(
        {"email": core_five.PARTIAL})


def test_failed_beats_partial_and_both_partial_join_with_and():
    src = {"gmail": {"status": "failed", "partial_failure": True}}
    assert owner_brief.connection_problems({"sources": src}) == {"email": "retry"}
    line = owner_brief.spoken_connection_line({"email": "partial", "calendar": "partial"})
    assert "part of your email and calendar" in line


def test_a_partial_mark_survives_the_health_record(tmp_path):
    owner_brief.record_read_health(
        tmp_path, {"sources": {"gmail": {"status": "ok", "partial_failure": True}}},
        NOW, {})
    health = core_five.read_connection_health(tmp_path) or {}
    assert (health.get("problems") or {}).get("email") == core_five.PARTIAL


def test_a_quiet_day_that_read_everything_is_still_a_clear_plate():
    said, problems = _said({"sources": {"gmail": {"status": "ok", "items": []}}})
    assert problems == {} and owner_brief.NOTHING in said


def test_collect_gmail_marks_a_partly_failed_search_set(monkeypatch, tmp_path):
    import daily_briefing

    class Client:
        last_mail_error = None

        def __init__(self):
            self.calls = 0

        def mail_search(self, query, max_results=10):
            self.calls += 1
            if self.calls == 1:
                self.last_mail_error = "NOT_AUTHENTICATED: test"
                return []
            self.last_mail_error = None
            return [{"id": "m1", "thread_id": "t1", "subject": "Quote", "sender": "a@example.com"}]

    monkeypatch.setattr(daily_briefing, "ensure_workspace_config", lambda c: None)
    monkeypatch.setattr(daily_briefing, "sibling_or_shared", lambda c, n: tmp_path / n)
    monkeypatch.setattr(daily_briefing, "load_yaml", lambda p: {"queries": [
        {"name": "a", "query": "is:unread"}, {"name": "b", "query": "is:starred"}]})
    monkeypatch.setattr(daily_briefing, "_get_workspace_client", lambda c: Client())
    monkeypatch.setattr(daily_briefing, "_build_operator_reply_index", lambda *a, **k: {})
    out = daily_briefing.wrap_source("gmail", daily_briefing.collect_gmail, {}, tmp_path)
    assert out["status"] == "ok" and out["partial_failure"] is True
    assert owner_brief.connection_problems({"sources": {"gmail": out}}) == {"email": "partial"}


def test_the_daily_run_keeps_the_partial_mark(monkeypatch):
    import chief_of_staff
    import daily_briefing

    monkeypatch.setattr(chief_of_staff, "daily_briefing_mod", daily_briefing)
    monkeypatch.setattr(daily_briefing, "collect", lambda *a, **k: {
        "date": "2026-12-15",
        "sources": {"gmail": {"status": "ok", "items": [], "partial_failure": True}}})
    live = chief_of_staff._collect_live_briefing_sources(None)
    assert live["sources"]["gmail"]["partial_failure"] is True
    payload = {"sections": {"briefing": {"live": live}}}
    assert core_five.connection_problems(payload) == {"email": core_five.PARTIAL}


def test_the_checklist_names_the_secret_the_code_reads():
    doc = (ROOT / "docs" / "go-live-checklist.md").read_text(encoding="utf-8")
    assert "MWP_GOOGLE_OAUTH_CLIENT_SECRET" in doc
    assert "MWP_GOOGLE_OAUTH_SECRET =" not in doc
