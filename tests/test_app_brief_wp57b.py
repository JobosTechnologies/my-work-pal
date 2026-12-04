#!/usr/bin/env python3
"""WP57b — the morning brief on the app home, the same words as the call."""
from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
for sub in ("shared/scripts", "skills/daily-briefing/scripts", "voice"):
    if str(PLUGIN_ROOT / sub) not in sys.path:
        sys.path.insert(0, str(PLUGIN_ROOT / sub))

from mwp_voice import owner_brief as ob  # noqa: E402

RECORD = {
    "date": "2026-12-03",
    "built_at": "2026-12-03T07:31:00-05:00",
    "timezone": "America/New_York",
    "spoken": ["Good morning, Sam. Here's your Thursday.", "Short."],
    "sentences": [
        "Good morning, Sam. Here's your Thursday.",
        "At 2 PM, Q1 quote review with Dana Ruiz.",
        "One thing is waiting for your OK.",
        "If you do one thing today: chase Patel Gems for $1,200.",
    ],
    "one_thing": "If you do one thing today: chase Patel Gems for $1,200.",
    "waiting_line": "One thing is waiting for your OK.",
}


def test_same_day_view_leads_with_the_one_thing():
    view = ob.app_view(RECORD, now=datetime(2026, 12, 3, 18, 0, tzinfo=timezone.utc), morning_time="07:30")
    assert view == {
        "is_today": True,
        "label": "From your 7:31 AM call",
        "built_at": "2026-12-03T07:31:00-05:00",
        "lead": "If you do one thing today: chase Patel Gems for $1,200.",
        # No greeting (the card has a heading); no waiting count (Needs
        # you lists the items themselves).
        "sentences": ["At 2 PM, Q1 quote review with Dana Ruiz."],
        "next_brief": "tomorrow at 7:30 AM",
        "timezone": "America/New_York",
        "notes_offer": None,  # WP71: no offer in this brief
    }


def test_build_carries_the_structured_fields():
    import test_owner_brief_wp57 as golden

    brief = golden._build()
    assert brief["one_thing"] == "If you do one thing today: chase Patel Gems for $1,200."
    assert brief["waiting_line"] == "One thing is waiting for your OK."
    view = ob.app_view(brief, now=golden.NOW)
    assert view["lead"] == brief["one_thing"]
    assert "One thing is waiting for your OK." not in view["sentences"]


def test_today_is_judged_in_the_owners_timezone():
    # 03:00 UTC Dec 4 is still Dec 3 in New York: still today's brief.
    late = datetime(2026, 12, 4, 3, 0, tzinfo=timezone.utc)
    assert ob.app_view(RECORD, now=late)["is_today"] is True
    # The next New York morning it is labelled by its day.
    view = ob.app_view(RECORD, now=datetime(2026, 12, 4, 13, 0, tzinfo=timezone.utc), morning_time="07:30")
    assert view["is_today"] is False
    assert view["label"] == "From yesterday at 7:31 AM"
    assert view["next_brief"] == "tomorrow at 7:30 AM"  # 8 AM: today's call has passed
    early = ob.app_view(RECORD, now=datetime(2026, 12, 4, 11, 0, tzinfo=timezone.utc), morning_time="07:30")
    assert early["next_brief"] == "today at 7:30 AM"  # 6 AM New York


def test_odd_records_never_mislead():
    # A string, not a list: never one letter per line.
    assert ob.app_view({**RECORD, "sentences": "abc"}) is None
    # The call's fallback line alone is not shown in the app.
    assert ob.app_view({**RECORD, "sentences": ["Good morning.", ob.UNAVAILABLE],
                        "one_thing": None, "waiting_line": None}) is None
    # A clock ahead of time never says "from tomorrow".
    early = datetime(2026, 12, 3, 11, 0, tzinfo=timezone.utc)
    assert ob.app_view(RECORD, now=early)["is_today"] is True


def test_switched_off_hides_the_card(tmp_path, monkeypatch):
    from mwp_voice.foundation_bridge import VoiceBridge
    from mwp_voice.workspace_api import WorkspaceApiService

    monkeypatch.setenv("CHIEF_OF_STAFF_HERMES_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("MWP_OWNER_BRIEF", "off")
    with VoiceBridge.sample(tmp_path / "ws") as bridge:
        ob.write_today(bridge.root, RECORD)
        assert WorkspaceApiService(bridge, pin_configured=False).scan()[1]["owner_brief"] is None


def test_nothing_to_show():
    assert ob.app_view(None) is None
    assert ob.app_view({**RECORD, "sentences": []}) is None
    assert ob.app_view({**RECORD, "built_at": "garbage"}) is None
    assert ob.app_view(RECORD, morning_time="nope")["next_brief"] is None


def test_worker_scan_serves_the_view(tmp_path, monkeypatch):
    from mwp_voice.foundation_bridge import VoiceBridge
    from mwp_voice.workspace_api import WorkspaceApiService

    monkeypatch.setenv("CHIEF_OF_STAFF_HERMES_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("MWP_OWNER_BRIEF", raising=False)
    with VoiceBridge.sample(tmp_path / "ws") as bridge:
        service = WorkspaceApiService(bridge, pin_configured=False)
        status, payload = service.scan()
        assert status == 200 and payload["owner_brief"] is None  # no brief yet
        ob.write_today(bridge.root, RECORD)
        status, payload = service.scan()
        view = payload["owner_brief"]
        assert view["sentences"][0] == "At 2 PM, Q1 quote review with Dana Ruiz."
        assert view["label"].startswith("From")
        (bridge.root / ob.BRIEF_FILE).write_text("not json")
        assert service.scan()[1]["owner_brief"] is None


def test_app_card_is_wired_safely():
    html = (PLUGIN_ROOT / "ui" / "app" / "index.html").read_text(encoding="utf-8")
    assert 'id="brief-today-card"' in html and 'aria-labelledby="brief-today-title"' in html
    script = html[html.index("// WP57b: today's brief on the home view"):]
    script = script[: script.index("</script>")]
    assert "payload.owner_brief" in script
    assert "window.mwpScan()" in script  # one shared /api/scan
    assert "load today" in script and "Couldn" in script  # the failed-load line
    assert "innerHTML" not in script  # owner mail text is never parsed as HTML
    assert "me.email" in script  # signed-in owners only
    assert "Your next brief is at " in script
    # Needs you is the action; the brief is context below it.
    assert html.index('id="needs-you-section"') < html.index('id="brief-today-card"')
    assert html.index("window.mwpScan = function") < html.index("return window.mwpScan().then(function(scanPayload)")
