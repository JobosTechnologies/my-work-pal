"""WP84c: Google counts as connected for email only when the sign-in can read
the inbox; the calendar scan and another business's child process follow
the per-business sign-in rule."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace  # noqa: F401

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "shared" / "scripts", ROOT / "voice",
           ROOT / "skills" / "calendar-manager" / "scripts",
           ROOT / "skills" / "daily-briefing" / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from mwp_voice import voice_config  # noqa: E402

G = "https://www.googleapis.com/auth/"


@pytest.mark.parametrize("scopes,ok", [
    (G + "gmail.readonly", True),
    (G + "gmail.modify " + G + "calendar", True),
    ("https://mail.google.com/", True),
    ([G + "gmail.send", G + "gmail.compose"], False),
    (G + "gmail.metadata", False),
    (G + "gmail.labels", False),
    ("", False),
    (None, False),
])
def test_only_a_grant_that_can_read_the_inbox_counts(scopes, ok):
    assert voice_config.gmail_read_granted(scopes) is ok


def _token(root, scope):
    (root / "google-token.json").write_text(json.dumps(
        {"refresh_token": "r", "scope": scope}), encoding="utf-8")


def test_a_send_only_sign_in_is_not_connected_for_email(tmp_path):
    _token(tmp_path, G + "gmail.send " + G + "calendar.readonly")
    assert voice_config._google_email_connected({}, tmp_path, {}) is False
    _token(tmp_path, G + "gmail.readonly " + G + "gmail.send")
    assert voice_config._google_email_connected({}, tmp_path, {}) is True


def test_another_business_child_drops_the_worker_connections_config(tmp_path, monkeypatch):
    from providers.google_workspace import GoogleWorkspaceClient

    pilot, other = tmp_path / "pilot", tmp_path / "other"
    pilot.mkdir(); other.mkdir()
    monkeypatch.setenv("MWP_MULTI_BUSINESS", "1")
    monkeypatch.setenv("MWP_WORKSPACE_DIR", str(pilot))
    monkeypatch.setenv("MWP_CONNECTIONS_CONFIG", str(pilot / "connections.yaml"))
    env = GoogleWorkspaceClient({"paths": {"project_root": str(other)}})._child_env()
    assert env is not None and "MWP_CONNECTIONS_CONFIG" not in env


def test_the_calendar_scan_uses_the_business_s_own_sign_in(tmp_path, monkeypatch):
    import calendar_scan

    pilot, other = tmp_path / "pilot", tmp_path / "other"
    pilot.mkdir(); other.mkdir()
    monkeypatch.setenv("MWP_MULTI_BUSINESS", "1")
    monkeypatch.setenv("MWP_WORKSPACE_DIR", str(pilot))
    monkeypatch.setenv("MWP_GOOGLE_TOKEN_PATH", str(pilot / "google-token.json"))
    monkeypatch.setattr(calendar_scan, "configure",
                        lambda path: {"paths": {"project_root": str(other)}, "google": {}})
    seen = {}

    def fake_run(cmd, **kw):
        seen["cmd"], seen["env"] = cmd, kw.get("env")
        return SimpleNamespace(returncode=0, stdout="[]", stderr="")

    monkeypatch.setattr(calendar_scan.subprocess, "run", fake_run)
    calendar_scan.scan(SimpleNamespace(config=None, tomorrow=False))
    assert seen["cmd"][seen["cmd"].index("--token-path") + 1] == str(other / "google-token.json")
    assert "MWP_GOOGLE_TOKEN_PATH" not in seen["env"]


def test_short_and_comma_separated_scope_names_count():
    assert voice_config.gmail_read_granted("gmail.readonly,gmail.send")
    assert voice_config.gmail_read_granted(["gmail.modify"])
    assert not voice_config.gmail_read_granted("gmail.send,calendar")


def test_tomorrow_prep_checks_the_calendar_not_the_mail(tmp_path, monkeypatch):
    from mwp_voice import jobs

    _token(tmp_path, G + "gmail.send " + G + "calendar.readonly")
    import daily_briefing
    monkeypatch.setattr(daily_briefing, "collect_meetings", lambda c, r: [], raising=False)
    from datetime import datetime, timezone
    out = jobs._run_tomorrow_prep({}, tmp_path, datetime(2026, 12, 15, tzinfo=timezone.utc), {})
    assert "Calendar is not connected" not in out.summary
    _token(tmp_path, G + "gmail.readonly")
    out = jobs._run_tomorrow_prep({}, tmp_path, datetime(2026, 12, 15, tzinfo=timezone.utc), {})
    assert out.summary == "Calendar is not connected yet."


def test_another_business_reads_its_own_oauth_client_names(tmp_path, monkeypatch):
    from providers.google_workspace import GoogleWorkspaceClient

    pilot, other = tmp_path / "pilot", tmp_path / "other"
    pilot.mkdir(); other.mkdir()
    (other / "connections.yaml").write_text("google: {}\n", encoding="utf-8")
    monkeypatch.setenv("MWP_MULTI_BUSINESS", "1")
    monkeypatch.setenv("MWP_WORKSPACE_DIR", str(pilot))
    cmd = GoogleWorkspaceClient({"paths": {"project_root": str(other)}})._build_cmd("gmail", "search", "x")
    assert cmd[cmd.index("--config") + 1] == str(other / "connections.yaml")
    assert cmd.index("--config") < cmd.index("gmail")
