"""WP84e: Google connected but unable to read mail gets one plain row and an
honest call line ("doesn't have permission ... yet"), never "Connect your
email" beside a Google card that says Connected, never "stopped working"."""
from __future__ import annotations

import json
import sys
import threading
from datetime import datetime
from http.server import ThreadingHTTPServer
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "tests", ROOT / "shared" / "scripts",
           ROOT / "skills" / "daily-briefing" / "scripts", ROOT / "voice"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from mwp_voice import connect_cards, core_five, owner_brief, voice_config  # noqa: E402
from mwp_voice.foundation_bridge import VoiceBridge  # noqa: E402
from mwp_voice.workspace_api import WorkspaceApiService, make_handler  # noqa: E402
from test_google_reconnect_wp81 import TOKEN, _call  # noqa: E402

APP = (ROOT / "ui" / "app" / "index.html").read_text(encoding="utf-8")
G = "https://www.googleapis.com/auth/"


def _token(root, scope, **extra):
    rec = {"refresh_token": "r", **extra}
    if scope is not None:
        rec["scope"] = scope
    (root / "google-token.json").write_text(json.dumps(rec), encoding="utf-8")


@pytest.mark.parametrize("scope,missing", [
    (G + "gmail.send " + G + "calendar.readonly", True),
    (G + "gmail.readonly", False),
    (None, False),  # scopes unknown: never shown on a guess
])
def test_read_missing_only_for_a_known_grant_without_mail_reading(tmp_path, scope, missing):
    _token(tmp_path, scope)
    assert voice_config.resolve_email_read_missing({}, tmp_path, {}) is missing


def test_no_connection_is_not_read_missing(tmp_path):
    assert voice_config.resolve_email_read_missing({}, tmp_path, {}) is False
    (tmp_path / "google-token.json").write_text(json.dumps({"scope": G + "gmail.send"}),
                                                encoding="utf-8")
    assert voice_config.resolve_email_read_missing({}, tmp_path, {}) is False


@pytest.fixture()
def worker(tmp_path, monkeypatch):
    monkeypatch.setenv("CHIEF_OF_STAFF_HERMES_HOME", str(tmp_path / "standin-home"))
    monkeypatch.delenv("MWP_GOOGLE_TOKEN_PATH", raising=False)
    with VoiceBridge.sample(tmp_path / "ws") as bridge:
        server = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            make_handler(WorkspaceApiService(bridge, pin_configured=False), TOKEN),
        )
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield bridge, server.server_address[1]
        server.shutdown()
        server.server_close()


def test_settings_carries_the_flag_and_support_can_be_asked(worker):
    bridge, port = worker
    _token(bridge.root, G + "gmail.send")
    status, payload = _call(port, "GET", "/internal/settings")
    assert status == 200 and payload["settings"]["email_read_missing"] is True
    assert payload["settings"]["email_connected"] is False
    status, out = _call(port, "POST", "/internal/support/reconnect", body={"what": "email"})
    assert status == 200 and out["recorded"] == "email"
    assert [c["what"] for c in connect_cards.recent_notices(bridge.root)] == ["email"]


def test_a_grant_that_can_read_cannot_record_a_support_ask(worker):
    bridge, port = worker
    _token(bridge.root, G + "gmail.readonly")
    assert _call(port, "POST", "/internal/support/reconnect", body={"what": "email"})[0] == 409


UTC = ZoneInfo("UTC")


def _said(sources):
    problems = owner_brief.connection_problems({"sources": sources})
    line = owner_brief.spoken_connection_line(problems)
    brief = owner_brief.build(briefing={"sources": sources}, details={},
                              now=datetime(2026, 12, 15, 13, tzinfo=UTC), tz=UTC,
                              first_name="Ada", connection_line=line)
    return " ".join(brief["sentences"]), problems


def test_the_call_says_permission_not_stopped_working():
    said, problems = _said({"gmail": {"status": "unavailable", "items": [],
                                      "error": "SCOPE_NOT_GRANTED: the stored Google token does not include gmail.readonly"}})
    assert problems == {"email": "no_access"}
    assert "doesn't have permission to read your email yet" in said
    assert "stopped working" not in said and owner_brief.NOTHING not in said
    app_line = core_five.connection_alert_line({"email": core_five.NO_ACCESS})
    assert "permission to read your email" in app_line and "first item on Home" in app_line
    both = core_five.connection_alert_line({"email": core_five.NO_ACCESS, "calendar": core_five.NO_ACCESS})
    assert "email or calendar" in both and "left them out" in both
    told = owner_brief.spoken_connection_line({"email": "no_access"}, alerted=["email"])
    assert "support team has been told" in told


def test_a_revoked_sign_in_still_says_reconnect():
    _, problems = _said({"gmail": {"status": "unavailable", "items": [],
                                   "error": "NOT_AUTHENTICATED: invalid_grant"}})
    assert problems == {"email": "reconnect"}


def test_the_health_record_keeps_no_access(tmp_path):
    owner_brief.record_read_health(
        tmp_path, {"sources": {"gmail": {"status": "unavailable",
                                         "error": "SCOPE_NOT_GRANTED: Google reports x"}}},
        datetime(2026, 12, 15, tzinfo=UTC), {})
    health = core_five.read_connection_health(tmp_path) or {}
    assert (health.get("problems") or {}).get("email") == core_five.NO_ACCESS


def test_the_app_shows_one_row_with_the_way_back():
    assert "'Let WorkPal read your ' + naWhat" in APP
    assert "settings.email_read_missing === true" in APP
    assert "conn[k] === 'no_access'" in APP
    # The plain "Connect your email" row never shows beside it.
    assert "!reconnect.length && !noAccess.length && emailState(settings, scan) === 'missing'" in APP
    assert "Tap Reconnect and tick every box Google shows." in APP
    assert "We’re letting WorkPal read your " in APP
    assert "'Reconnect Google so WorkPal can read your '" in APP


def test_microsoft_permission_gaps_stay_reconnect():
    src = {"gmail": {"status": "unavailable",
                     "error": "SCOPE_NOT_GRANTED: the Microsoft app lacks a granted permission"}}
    assert owner_brief.connection_problems({"sources": src}) == {"email": "reconnect"}
    payload = {"sections": {"briefing": {"live": {"available": True, "sources": src}}}}
    assert core_five.connection_problems(payload) == {"email": core_five.RECONNECT}


def test_support_is_told_about_a_grant_that_cannot_read(tmp_path):
    from datetime import datetime, timezone
    from types import SimpleNamespace

    from mwp_voice import daily_loop

    sent, written = [], []
    core = SimpleNamespace(
        connection_problems=lambda payload: {"email": "no_access"},
        recorded_support_alerts=lambda root: [],
        send_reconnect_alert=lambda **kw: sent.append(kw["broken"]) or True,
        write_connection_health=lambda root, payload, now, support_alerted: written.append(
            support_alerted
        ),
    )
    now = datetime(2026, 12, 15, 9, tzinfo=timezone.utc)
    assert daily_loop._record_connection_health(core, tmp_path, {}, now) is True
    assert sent == [["email"]]
    assert written == [["email"]]


def test_a_told_grant_is_remembered_so_support_is_not_emailed_daily(tmp_path):
    from datetime import datetime, timezone

    payload = {"sections": {"briefing": {"live": {"available": True, "sources": {
        "gmail": {"status": "unavailable",
                  "error": "SCOPE_NOT_GRANTED: the stored Google token does not include gmail.readonly"},
    }}}}}
    now = datetime(2026, 12, 15, 9, tzinfo=timezone.utc)
    core_five.write_connection_health(tmp_path, payload, now=now, support_alerted=["email"])
    assert core_five.recorded_support_alerts(tmp_path) == ["email"]
