#!/usr/bin/env python3
"""WP58 — support hears about a broken connection once, by itself.

WP53 told the owner to email support when a connection broke. Now the
daily run emails support (through Resend, when RESEND_API_KEY is set)
the first time a connection needs reconnecting, remembers it until the
connection reads again, and the owner hears "our support team has
been told" instead of being asked to write in.
"""
from __future__ import annotations

import io
import json
import logging
import sys
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
for sub in ("shared/scripts", "skills/daily-briefing/scripts", "voice"):
    if str(PLUGIN_ROOT / sub) not in sys.path:
        sys.path.insert(0, str(PLUGIN_ROOT / sub))

from mwp_voice import core_five, support_alert  # noqa: E402
from mwp_voice.daily_loop import run_daily_once  # noqa: E402

NOW = datetime(2026, 12, 3, 8, 0, tzinfo=timezone.utc)
KEY = "re_test_not_a_real_key"


def _payload(gmail="ok", calendar="ok"):
    return {
        "sections": {
            "system_health": {"status": "ok", "warnings": [], "errors": []},
            "briefing": {
                "live": {
                    "available": True,
                    "sources": {
                        "gmail": {"status": gmail, "count": 0, "error": "NOT_AUTHENTICATED: token at /secret/path"},
                        "calendar": {"status": calendar, "count": 0},
                    },
                }
            },
        }
    }


# ─── the sender ────────────────────────────────────────────────────────


class _Response:
    def __init__(self, status):
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _Opener:
    def __init__(self, status=200, error=None):
        self.requests = []
        self.status = status
        self.error = error

    def __call__(self, request, timeout=None):
        self.requests.append((request, timeout))
        if self.error is not None:
            raise self.error
        return _Response(self.status)


def _send(opener, env=None, broken=("email",)):
    return support_alert.send_reconnect_alert(
        business="Sample Co",
        workspace="ws",
        broken=list(broken),
        checked_at=NOW.isoformat(),
        env={"RESEND_API_KEY": KEY} if env is None else env,
        opener=opener,
    )


def test_off_without_a_key():
    opener = _Opener()
    assert _send(opener, env={}) is False
    assert opener.requests == []
    assert support_alert.configured({}) is False
    assert support_alert.configured({"RESEND_API_KEY": KEY}) is True


def test_sends_to_support_with_facts_only():
    opener = _Opener()
    assert _send(opener) is True
    (request, timeout), = opener.requests
    assert request.full_url == "https://api.resend.com/emails"
    assert request.get_method() == "POST"
    assert request.get_header("Authorization") == f"Bearer {KEY}"
    assert timeout == support_alert.TIMEOUT_SECONDS
    body = json.loads(request.data)
    assert body["to"] == ["support@jobos.us"]
    assert body["from"] == "WorkPal <notifications@jobos.us>"
    assert body["subject"] == "Reconnect needed: Sample Co (email)"
    assert "Sample Co" in body["text"] and "ws" in body["text"]
    assert KEY not in json.dumps(body)


def test_sender_and_recipient_come_from_env():
    opener = _Opener()
    _send(opener, env={
        "RESEND_API_KEY": KEY,
        "MWP_ALERT_FROM": "Ops <ops@jobos.us>",
        "MWP_SUPPORT_EMAIL": "help@jobos.us",
    })
    body = json.loads(opener.requests[0][0].data)
    assert body["from"] == "Ops <ops@jobos.us>" and body["to"] == ["help@jobos.us"]


@pytest.mark.parametrize("error", [
    urllib.error.HTTPError("u", 403, "forbidden", {}, io.BytesIO(b"")),
    TimeoutError("slow"),
    OSError("down"),
])
def test_a_failed_send_returns_false_and_never_logs_the_key(error, caplog):
    caplog.set_level(logging.INFO)
    assert _send(_Opener(error=error)) is False
    assert KEY not in caplog.text


def test_non_2xx_is_a_failure():
    assert _send(_Opener(status=500)) is False


# ─── the daily run ─────────────────────────────────────────────────────


class _Engine:
    def __init__(self, payload):
        self.outcomes = []
        self.config_loader = SimpleNamespace(
            load_config=lambda path: {"company": {"name": "Sample Co"}}
        )
        self.runtime_log = SimpleNamespace(
            init_run=lambda command, config, quiet=False: "20261203T080000Z-abc123",
            finish_run=self.outcomes.append,
        )
        self.chief_of_staff = SimpleNamespace(
            build_daily_payload=lambda config, path: payload,
            collect_review_queue_panel=lambda config: {"total": 0},
            _run_had_warnings=lambda: False,
        )


def _core(sent, ok=True):
    def alert(**kwargs):
        sent.append(kwargs)
        return ok

    return SimpleNamespace(
        collect_deadlines_detail=lambda config: {"available": False},
        collect_queue_candidates=lambda config: [],
        connection_problems=core_five.connection_problems,
        write_connection_health=core_five.write_connection_health,
        recorded_support_alerts=core_five.recorded_support_alerts,
        connection_health_stamp=core_five.connection_health_stamp,
        send_reconnect_alert=alert,
    )


def _run(root, payload, sent, ok=True, now=NOW):
    engine = _Engine(payload)
    run_daily_once(root, engine=engine, now=now, core=_core(sent, ok))
    return engine.outcomes


def test_a_break_alerts_support_once(tmp_path):
    sent = []
    assert _run(tmp_path, _payload("unavailable"), sent) == ["degraded"]
    assert sent == [{
        "business": "Sample Co",
        "workspace": tmp_path.name,
        "broken": ["email"],
        "checked_at": NOW.isoformat(),
    }]
    assert core_five.read_connection_health(tmp_path)["support_alerted"] == ["email"]
    # The next day, still broken: no second email.
    _run(tmp_path, _payload("unavailable"), sent, now=NOW + timedelta(days=1))
    assert len(sent) == 1
    assert core_five.read_connection_health(tmp_path)["support_alerted"] == ["email"]


def test_a_new_break_after_recovery_alerts_again(tmp_path):
    sent = []
    _run(tmp_path, _payload("unavailable"), sent)
    _run(tmp_path, _payload(), sent)
    assert core_five.read_connection_health(tmp_path)["support_alerted"] == []
    _run(tmp_path, _payload("unavailable"), sent)
    assert len(sent) == 2


def test_a_second_connection_breaking_alerts_only_for_it(tmp_path):
    sent = []
    _run(tmp_path, _payload("unavailable"), sent)
    _run(tmp_path, _payload("unavailable", "unavailable"), sent)
    assert [s["broken"] for s in sent] == [["email"], ["calendar"]]
    assert core_five.read_connection_health(tmp_path)["support_alerted"] == ["calendar", "email"]


def test_a_passing_failure_does_not_alert(tmp_path):
    sent = []
    _run(tmp_path, _payload("failed"), sent)
    assert sent == []


def test_a_failed_send_is_retried_next_run(tmp_path):
    sent = []
    _run(tmp_path, _payload("unavailable"), sent, ok=False)
    assert core_five.read_connection_health(tmp_path)["support_alerted"] == []
    _run(tmp_path, _payload("unavailable"), sent, ok=True)
    assert len(sent) == 2
    assert core_five.read_connection_health(tmp_path)["support_alerted"] == ["email"]


def test_a_crashing_sender_never_breaks_the_run(tmp_path):
    def boom(**kwargs):
        raise RuntimeError("x")

    core = _core([])
    core.send_reconnect_alert = boom
    engine = _Engine(_payload("unavailable"))
    run_daily_once(tmp_path, engine=engine, now=NOW, core=core)
    assert engine.outcomes == ["degraded"]
    assert core_five.read_connection_health(tmp_path)["problems"] == {"email": "reconnect"}


def test_production_run_without_a_key_sends_nothing(tmp_path, monkeypatch):
    # The real sender, no key: off, and the record says nobody was told.
    from mwp_voice import daily_loop

    monkeypatch.delenv("RESEND_API_KEY", raising=False)
    calls = []
    monkeypatch.setattr(support_alert.urllib.request, "urlopen", lambda *a, **k: calls.append(a))
    engine = _Engine(_payload("unavailable"))
    run_daily_once(tmp_path, engine=engine, now=NOW, core=daily_loop._load_core())
    assert calls == []
    assert core_five.read_connection_health(tmp_path)["support_alerted"] == []


# ─── what the owner hears and sees ─────────────────────────────────────


def test_owner_hears_support_was_told(tmp_path):
    core_five.write_connection_health(
        tmp_path, _payload("unavailable"), now=NOW, support_alerted=["email"]
    )
    line = core_five.connection_alert_line({"email": "reconnect"}, ["email"])
    assert "Our support team has been told and will reconnect it within one business day." in line
    assert "tap Email support" not in line
    lines = core_five.build_section_lines({}, tmp_path, now=NOW)
    assert "Our support team has been told" in lines["health"]
    payload = _payload("unavailable")
    core_five.enrich_payload(payload, {}, tmp_path, now=NOW)
    assert "Our support team has been told" in payload["sections"]["system_health"]["warnings"][0]


def test_owner_still_asked_to_write_in_when_not_told(tmp_path):
    line = core_five.connection_alert_line({"email": "reconnect"}, [])
    assert "tap Email support" in line


def test_both_told_reads_plural():
    line = core_five.connection_alert_line(
        {"email": "reconnect", "calendar": "reconnect"}, ["email", "calendar"]
    )
    assert "your email or calendar" in line and "Both connections have" in line
    assert "reconnect them" in line


def test_record_never_keeps_an_alert_for_a_healthy_connection(tmp_path):
    core_five.write_connection_health(tmp_path, _payload(), now=NOW, support_alerted=["email"])
    assert core_five.read_connection_health(tmp_path)["support_alerted"] == []
    raw = (tmp_path / core_five.CONNECTION_HEALTH_FILE).read_text()
    assert "secret" not in raw and "NOT_AUTHENTICATED" not in raw


def test_app_says_support_was_told():
    html = (PLUGIN_ROOT / "ui" / "app" / "index.html").read_text(encoding="utf-8")
    assert "connections.support_alerted" in html
    assert "Our support team has been told" in html


def test_a_token_import_during_the_send_wins(tmp_path):
    # Support re-imports the token while the alert is in flight: the
    # run must not write its stale "reconnect" over the fresh record.
    sent = []
    core = _core(sent)

    def alert_and_import(**kwargs):
        sent.append(kwargs)
        core_five.clear_connection_health(tmp_path, now=NOW)
        return True

    core.send_reconnect_alert = alert_and_import
    engine = _Engine(_payload("unavailable"))
    run_daily_once(tmp_path, engine=engine, now=NOW, core=core)
    assert len(sent) == 1
    record = core_five.read_connection_health(tmp_path)
    assert record["problems"] == {} and record["support_alerted"] == []


def test_business_name_is_one_clean_line():
    message = support_alert.build_message(
        business="Evil\r\nBcc: x@y.com\x00" + "A" * 200,
        workspace="ws\n",
        broken=["email"],
        checked_at=NOW.isoformat(),
        sender="s",
        support="t",
    )
    assert "\r" not in message["subject"] and "\n" not in message["subject"]
    assert "\x00" not in message["text"]
    assert len(message["subject"]) < 140


def test_default_opener_refuses_redirects():
    handler = support_alert._NoRedirect()
    assert handler.redirect_request(None, None, 302, "Found", {}, "https://evil.example") is None
