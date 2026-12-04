"""WP64: connect card in the moment (finding 6 of the first live call).

Part 1 corrects a WP63 line that told the owner to "Reconnect Google in
Connected Apps": there is no self-serve reconnect, support renews the
access. The owner hears and sees who acts and by when, and which of the
two cases holds (support already told, or not yet).
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "voice"))

from mwp_voice.foundation_bridge import reconnect_help  # noqa: E402
from mwp_voice.free_conversation import build_instructions  # noqa: E402
from mwp_voice.item_watch import settled_line  # noqa: E402

APP = ROOT / "ui" / "app" / "index.html"
OLD = "Reconnect Google in Connected Apps"


@pytest.fixture()
def workspace(tmp_path, monkeypatch):
    from mwp_voice.foundation_bridge import VoiceBridge

    monkeypatch.setenv("CHIEF_OF_STAFF_HERMES_HOME", str(tmp_path / "standin-home"))
    with VoiceBridge.sample(tmp_path / "ws") as bridge:
        yield bridge


# ---------------------------------------------------------------------------
# 1. No self-serve reconnect is ever promised


def test_the_old_line_is_gone_everywhere():
    for path in (
        APP,
        ROOT / "voice" / "mwp_voice" / "foundation_bridge.py",
        ROOT / "voice" / "mwp_voice" / "item_watch.py",
        ROOT / "voice" / "mwp_voice" / "free_conversation.py",
    ):
        assert OLD not in path.read_text(encoding="utf-8"), path


def test_spoken_help_names_who_acts_and_reads_no_address():
    told = reconnect_help(True)
    assert "support team has been told" in told and "one business day" in told
    not_told = reconnect_help(False)
    assert "Tap Email support in your app" in not_told
    assert "one business day" in not_told
    for line in (told, not_told):
        assert "@" not in line and "Connected Apps" not in line
        assert "try again" in line


def test_the_prompt_never_sends_the_owner_to_reconnect_themselves():
    text = build_instructions(
        assistant_name="Pal", business_name="Sample Co", owner_name="Demo Owner"
    )
    assert "support team reconnects it" in text
    assert "Never tell the owner to reconnect it themselves" in text


def test_the_watch_line_follows_whether_support_was_told():
    error = "NOT_AUTHENTICATED: Google refused to refresh the stored token (invalid_grant)."
    base = {"state": "failed", "type": "calendar.create", "error": error}
    told = settled_line({**base, "support_told": "yes"})
    assert "nothing was booked" in told and "has been told" in told
    not_told = settled_line({**base, "support_told": ""})
    assert "Tap Email support" in not_told


def _failing_invite(workspace):
    from mwp_voice.free_conversation import FreeCallState

    state = FreeCallState(workspace, owner_name="Demo Owner")
    day = (datetime.now(workspace.owner_timezone()) + timedelta(days=1)).date()
    state.propose_calendar_invite("Q", f"{day.isoformat()}T14:00", 30, "dana@x.example")
    action_id = state.pending_readback_id
    workspace.gateway.confirm(action_id, "clear_yes", "owner")

    def refused(*a, **k):
        raise RuntimeError("NOT_AUTHENTICATED: Google refused to refresh (invalid_grant).")

    with patch.object(workspace._mailbox, "calendar_create", side_effect=refused):
        return action_id, workspace.execute(action_id)


def test_execute_says_email_support_when_support_was_not_told(workspace, monkeypatch):
    monkeypatch.setattr(type(workspace), "support_told", lambda self, label: False)
    action_id, outcome = _failing_invite(workspace)
    assert outcome.stage == "reconnect" and outcome.support_told is False
    assert "Tap Email support" in outcome.message
    assert workspace.action_status(action_id)["support_told"] == ""


def test_execute_says_support_was_told_when_it_was(workspace, monkeypatch):
    monkeypatch.setattr(type(workspace), "support_told", lambda self, label: True)
    action_id, outcome = _failing_invite(workspace)
    assert outcome.support_told is True
    assert "has been told" in outcome.message
    assert workspace.action_status(action_id)["support_told"] == "yes"


def test_support_told_reads_the_health_record(workspace):
    from mwp_voice import core_five

    assert workspace.support_told("calendar") is False
    payload = {"sections": {"briefing": {"live": {"available": True, "sources": {
        "calendar": {"status": "unavailable"}}}}}}
    core_five.write_connection_health(
        workspace._root, payload, now=datetime.now().astimezone(), support_alerted=["calendar"]
    )
    assert workspace.support_told("calendar") is True
    assert workspace.support_told("email") is False


def test_the_app_api_carries_whether_support_was_told():
    src = (ROOT / "voice" / "mwp_voice" / "workspace_api.py").read_text(encoding="utf-8")
    assert '"support_told": outcome.support_told,' in src


def test_the_app_shows_the_support_path_with_a_button():
    html = APP.read_text(encoding="utf-8")
    assert "function reconnectText(isCal, told){" in html
    assert "Our support team has been told and will reconnect it within one business day." in html
    assert "Email support@jobos.us and we’ll reconnect it within one business day." in html
    assert "if (o.support) foot.appendChild(supportLink(o.support));" in html
    assert "reconnectText(true, res.data.execution.support_told)" in html
    assert "reconnectText(false, res.data.execution.support_told)" in html
