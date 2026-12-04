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
    # WP72: the "not done" words now come from the card's kind.
    assert "function reconnectText(notYet, told){" in html
    assert "Our support team has been told and will reconnect it within one business day." in html
    assert "Email support@jobos.us and we’ll reconnect it within one business day." in html
    assert "if (o.support) foot.appendChild(supportLink(o.support));" in html
    assert html.count("reconnectText(W.notYet, res.data.execution.support_told)") == 2
    assert "notYet: 'Not sent.'" in html and "notYet: 'Not booked.'" in html


# ---------------------------------------------------------------------------
# 2. Cards in the moment


def test_a_tool_card_is_stored_cleaned_and_never_doubled(tmp_path):
    from mwp_voice import connect_cards as cc

    cc.add_notice(tmp_path, "tool", tool="  Slack\n<b>x</b>  ")
    cc.add_notice(tmp_path, "tool", tool="slack <b>x</b>")
    cards = cc.recent_notices(tmp_path)
    assert len(cards) == 1 and cards[0]["tool"] == "slack <b>x</b>"
    assert cc.add_notice(tmp_path, "tool", tool="x" * 200)["tool"] == "x" * 40
    assert cc.add_notice(tmp_path, "tool", tool="   ") is None
    assert cc.add_notice(tmp_path, "nonsense") is None


def test_cards_are_capped_and_expire(tmp_path):
    from mwp_voice import connect_cards as cc

    old = datetime.now().astimezone() - timedelta(hours=3)
    cc.add_notice(tmp_path, "tool", tool="Old", now=old)
    for i in range(12):
        cc.add_notice(tmp_path, "tool", tool=f"T{i}")
    cards = cc.recent_notices(tmp_path)
    assert len(cards) == cc.MAX_NOTICES
    assert "Old" not in [c["tool"] for c in cards]


def test_a_broken_store_never_breaks_the_call(tmp_path):
    from mwp_voice import connect_cards as cc

    (tmp_path / cc.FILENAME).write_text("{not json", encoding="utf-8")
    assert cc.recent_notices(tmp_path) == []
    assert cc.add_notice(tmp_path / "missing" / "dir", "tool", tool="Slack") is None


def test_the_task_text_is_never_stored(workspace):
    from mwp_voice import connect_cards as cc

    workspace.note_tool_request("HubSpot", "add Dana as a lead, secret deal")
    raw = (workspace._root / cc.FILENAME).read_text(encoding="utf-8")
    assert "HubSpot" in raw and "secret deal" not in raw


@pytest.mark.parametrize("name", ["Gmail", "google calendar", "Email", " Calendar ", "my Gmail",
                                  "Gmail inbox", "Google Mail account", "my calendar"])
def test_google_is_never_called_not_connected(workspace, name):
    from mwp_voice import connect_cards as cc
    from mwp_voice.free_conversation import FreeCallState

    reply = FreeCallState(workspace, owner_name="Demo Owner").note_tool_request(name, "x")
    assert "IS connected" in reply
    assert cc.recent_notices(workspace._root) == []


def test_an_unconnected_tool_is_noted_and_said_plainly(workspace):
    from mwp_voice import connect_cards as cc
    from mwp_voice.free_conversation import FreeCallState

    reply = FreeCallState(workspace, owner_name="Demo Owner").note_tool_request("Slack", "post it")
    assert "I'm not connected to Slack yet" in reply
    assert "I've noted that you asked for it" in reply
    assert [c["tool"] for c in cc.recent_notices(workspace._root)] == ["Slack"]


def test_the_prompt_notes_straight_away():
    text = build_instructions(
        assistant_name="Pal", business_name="Sample Co", owner_name="Demo Owner"
    )
    assert "no need to ask first" in text and "offer to note" not in text


def test_a_reconnect_on_execute_puts_a_card_in_the_app(workspace, monkeypatch):
    from mwp_voice import connect_cards as cc

    monkeypatch.setattr(type(workspace), "support_told", lambda self, label: False)
    _failing_invite(workspace)
    cards = cc.recent_notices(workspace._root)
    assert cards[-1]["kind"] == "reconnect" and cards[-1]["what"] == "calendar"
    assert cards[-1]["support_told"] is False


def test_the_queue_carries_the_cards(workspace):
    from mwp_voice.workspace_api import WorkspaceApiService

    workspace.note_tool_request("Notion", "x")
    status, data = WorkspaceApiService(workspace).queue()
    assert status == 200 and [n["tool"] for n in data["notices"]] == ["Notion"]


def test_the_web_queue_passes_the_cards_through():
    src = (ROOT / "web_auth.py").read_text(encoding="utf-8")
    assert '"notices": payload.get("notices", []),' in src


def test_the_app_draws_cards_as_text_with_no_connect_button():
    html = APP.read_text(encoding="utf-8")
    start = html.index("function noticeCard(n){")
    card = html[start: html.index("function outcomeCard(o){", start)]
    assert "innerHTML" not in card
    assert "’ isn’t connected yet" not in card and "' isn’t connected yet'" in card
    assert "I’ve noted that you asked for it." in card
    assert "Connect" not in card.replace("connected", "").replace("reconnect", "")
    assert "'Got it'" in card
    assert "notices.forEach(function(n){ box.appendChild(noticeCard(n)); });" in html
    assert "callQueue.hidden = !(waiting || kept.length || notices.length);" in html


def test_the_apps_dialog_never_fakes_a_connect():
    html = APP.read_text(encoding="utf-8")
    assert "sign-in sitting" not in html
    # WP78b: Google tiles say "Connect Google" only when the real
    # connect (through its disclosure) can run; otherwise "Ask for".
    # WP79a: the owner's own apps (QuickBooks first) likewise say
    # "Connect" only when their real connect, through its notice, can run.
    assert "? 'Connect Google'\n" in html.replace("\r\n", "\n")
    assert "? 'Connect ' + appName : 'Ask for ' + appName;" in html
    assert "GOOGLE_KEYS[key] && window.mwpGoogleConnectAvailable && window.mwpGoogleConnectAvailable()" in html
    assert "mailto:support@jobos.us?subject=' + encodeURIComponent('Please connect ' + appName" in html


@pytest.mark.parametrize("name", ["Outlook mail", "Outlook calendar", "Google Drive",
                                  "Google Sheets", "Yahoo mail", "Slack", "HubSpot"])
def test_other_tools_are_not_mistaken_for_google(workspace, name):
    from mwp_voice import connect_cards as cc
    from mwp_voice.free_conversation import FreeCallState

    assert not cc.is_google(name)
    reply = FreeCallState(workspace, owner_name="Demo Owner").note_tool_request(name, "x")
    assert "I've noted that you asked for it" in reply
    assert [c["tool"] for c in cc.recent_notices(workspace._root)] == [name]


def test_each_process_writes_its_own_temp_file():
    src = (ROOT / "voice" / "mwp_voice" / "connect_cards.py").read_text(encoding="utf-8")
    assert 'f"{path.name}.{os.getpid()}.tmp"' in src


def test_the_owner_is_told_they_will_hear_when_it_is_ready(workspace):
    """WP65: the owner's decision. RoseDen reviews noted requests weekly and
    tells the owners who asked first when a tool goes live."""
    from mwp_voice.free_conversation import FreeCallState

    reply = FreeCallState(workspace, owner_name="Demo Owner").note_tool_request("Slack", "x")
    assert "we'll let you know when it's ready" in reply
    html = APP.read_text(encoding="utf-8")
    assert "I’ve noted that you asked for it. We’ll let you know when it’s ready." in html
