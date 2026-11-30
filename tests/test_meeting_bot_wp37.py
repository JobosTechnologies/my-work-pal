"""WP37 — the agent joins calls live: meeting-bot seam, driver, intake.

Layers, mirroring how the WP34/WP35 tests fake the seams:

1. providers/meeting_bot: the Recall implementation over a fake
   HTTP seam — create with Token auth, status-code normalization,
   transcript rendering with speaker labels, the consent chat
   endpoint — and the honest unconfigured state (no key, no calls,
   nothing fabricated). Plus join_decision, the one gate the driver
   and the brief share.
2. The meeting bot driver with a fake provider + fake calendar
   client + fake intake: dispatch inside the join window only when
   configured AND auto-join is on; never twice for one meeting,
   across ticks or restarts; the consent line posted once when the
   bot enters the call; completion feeding the intake exactly once
   (and, end-to-end through the real intake, a note + queue items);
   a failed bot retried once, then terminal; an empty-transcript
   completion recorded as no_transcript with no note.
3. The brief: collect_meetings annotates each meeting with the same
   join decision the driver dispatches on.
"""
from __future__ import annotations

import json
import sys
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
for sub in ("shared/scripts", "skills/daily-briefing/scripts", "voice"):
    if str(PLUGIN_ROOT / sub) not in sys.path:
        sys.path.insert(0, str(PLUGIN_ROOT / sub))

import meeting_notes  # noqa: E402
import state_db  # noqa: E402
from providers import meeting_bot  # noqa: E402
from providers.meeting_bot import (  # noqa: E402
    MeetingBotNotConfiguredError,
    RecallMeetingBotProvider,
    get_meeting_bot_provider,
    join_decision,
)

NOW = datetime(2026, 11, 30, 15, 0, tzinfo=timezone.utc)


# ─── 1. The Recall provider over a fake HTTP seam ─────────────────────


class FakeRecallHttp:
    """Routes by (method, url fragment); payloads are replaceable."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.routes: dict[tuple[str, str], tuple[int, Any]] = {}

    def add(self, method: str, fragment: str, payload: Any, status: int = 200) -> None:
        self.routes[(method, fragment)] = (status, payload)

    def request(self, method, url, *, params=None, json_body=None, data=None,
                headers=None, timeout=45):
        self.calls.append({
            "method": method, "url": url, "json_body": json_body,
            "headers": headers or {},
        })
        for (m, fragment), response in self.routes.items():
            if m == method and fragment in url:
                return response
        return 404, {"detail": "no fake route"}


def _recall_config(**section: Any) -> dict[str, Any]:
    base: dict[str, Any] = {"provider": "recall", "api_key_env": "RECALL_API_KEY"}
    base.update(section)
    return {"connections": {"meeting_bot": base}}


def _recall(http: FakeRecallHttp, env: dict[str, str] | None = None) -> RecallMeetingBotProvider:
    return RecallMeetingBotProvider(
        _recall_config(), env=env if env is not None else {"RECALL_API_KEY": "key-123"},
        http=http,
    )


def test_recall_create_bot_posts_with_token_auth():
    http = FakeRecallHttp()
    http.add("POST", "/api/v1/bot/", {"id": "bot-1"}, status=201)
    provider = _recall(http)
    bot_id = provider.create_bot(
        "https://zoom.us/j/123", "Pal · WorkPal Notes", metadata={"source": "my-work-pal"}
    )
    assert bot_id == "bot-1"
    call = http.calls[0]
    assert call["url"] == "https://us-east-1.recall.ai/api/v1/bot/"
    assert call["headers"]["Authorization"] == "Token key-123"
    assert call["json_body"]["meeting_url"] == "https://zoom.us/j/123"
    assert call["json_body"]["bot_name"] == "Pal · WorkPal Notes"
    assert call["json_body"]["metadata"] == {"source": "my-work-pal"}


def test_recall_status_codes_normalize():
    http = FakeRecallHttp()
    provider = _recall(http)
    cases = [
        ("ready", "scheduled"), ("joining_call", "joining"),
        ("in_waiting_room", "joining"), ("in_call_not_recording", "in_call"),
        ("in_call_recording", "in_call"), ("call_ended", "processing"),
        ("done", "done"), ("fatal", "failed"),
    ]
    for code, expected in cases:
        http.add("GET", "/api/v1/bot/b1/", {
            "id": "b1", "meeting_url": "https://zoom.us/j/1",
            "status_changes": [{"code": "ready"}, {"code": code, "message": f"m-{code}"}],
        })
        bot = provider.get_bot("b1")
        assert bot["status"] == expected, code
        assert bot["code"] == code and bot["message"] == f"m-{code}"


def test_recall_transcript_renders_speaker_lines():
    http = FakeRecallHttp()
    http.add("GET", "/api/v1/bot/b1/transcript/", [
        {"speaker": "Sarah Linden", "words": [{"text": "Hello"}, {"text": "there."}]},
        {"speaker": "Owner", "words": [{"text": "We"}, {"text": "agreed."}]},
        {"speaker": "Nobody", "words": []},
    ])
    provider = _recall(http)
    assert provider.get_transcript("b1") == "Sarah Linden: Hello there.\nOwner: We agreed."


def test_recall_transcript_missing_is_empty_not_an_error():
    http = FakeRecallHttp()  # no route -> the seam answers 404
    provider = _recall(http)
    assert provider.get_transcript("gone") == ""


def test_recall_send_chat_message():
    http = FakeRecallHttp()
    http.add("POST", "/api/v1/bot/b1/send_chat_message/", {})
    provider = _recall(http)
    assert provider.send_chat_message("b1", "Hi, I'm Pal.") is True
    call = http.calls[0]
    assert call["json_body"] == {"message": "Hi, I'm Pal.", "to": "everyone"}


def test_unconfigured_provider_is_honest_and_silent():
    http = FakeRecallHttp()
    provider = _recall(http, env={})
    assert provider.configured() is False
    status = provider.status()
    assert status["connected"] is False and "RECALL_API_KEY" in status["reason"]
    with pytest.raises(MeetingBotNotConfiguredError):
        provider.create_bot("https://zoom.us/j/1", "Pal · WorkPal Notes")
    assert http.calls == []  # nothing was even attempted


def test_unknown_provider_name_is_honest():
    provider = get_meeting_bot_provider(
        {"connections": {"meeting_bot": {"provider": "acme"}}}, env={}
    )
    assert provider.configured() is False
    assert "acme" in provider.status()["reason"]


# ─── 2. join_decision — the shared gate ───────────────────────────────


class FakeBotProvider:
    """The provider seam, faked (the WP34 FakeClient pattern)."""

    provider_name = "fake"
    supports_chat_message = True

    def __init__(self, *, configured: bool = True) -> None:
        self._configured = configured
        self.bots: dict[str, dict[str, Any]] = {}
        self.created: list[dict[str, Any]] = []
        self.chat: list[tuple[str, str]] = []
        self.create_error: Exception | None = None
        self._seq = 0

    def configured(self) -> bool:
        return self._configured

    def status(self) -> dict[str, Any]:
        return {"connected": self._configured, "configured": self._configured,
                "provider": "fake", "reason": "fake"}

    def create_bot(self, meeting_url, bot_name, *, metadata=None) -> str:
        if self.create_error is not None:
            raise self.create_error
        self._seq += 1
        bot_id = f"bot-{self._seq}"
        self.bots[bot_id] = {"status": "scheduled", "transcript": "", "message": ""}
        self.created.append({"id": bot_id, "meeting_url": meeting_url,
                             "bot_name": bot_name, "metadata": metadata})
        return bot_id

    def get_bot(self, bot_id: str) -> dict[str, Any]:
        bot = self.bots[bot_id]
        return {"id": bot_id, "status": bot["status"], "code": "",
                "message": bot["message"], "meeting_url": ""}

    def get_transcript(self, bot_id: str) -> str:
        return self.bots[bot_id]["transcript"]

    def send_chat_message(self, bot_id: str, message: str) -> bool:
        self.chat.append((bot_id, message))
        return True


_MEETING = {"platform": "zoom", "join_url": "https://zoom.us/j/123"}


def test_join_decision_matrix():
    configured = FakeBotProvider(configured=True)
    unconfigured = FakeBotProvider(configured=False)
    on = {"meetings": {"auto_join": True}}
    off = {"meetings": {"auto_join": False}}

    assert join_decision(off, _MEETING, provider=configured)["will_join"] is False
    assert join_decision({}, _MEETING, provider=configured)["reason"] == "auto-join is off"
    decision = join_decision(on, _MEETING, provider=unconfigured)
    assert decision["will_join"] is False and "not connected" in decision["reason"]
    filtered = {"meetings": {"auto_join": True, "join_platforms": ["google_meet"]}}
    assert join_decision(filtered, _MEETING, provider=configured)["will_join"] is False
    assert join_decision(on, {"platform": "zoom", "join_url": ""},
                         provider=configured)["will_join"] is False
    assert join_decision(on, _MEETING, provider=configured)["will_join"] is True


# ─── 3. The driver ────────────────────────────────────────────────────


def _driver_config(tmp_path: Path, **overrides: Any) -> dict[str, Any]:
    config: dict[str, Any] = {
        "meetings": {"auto_join": True},
        "assistant": {"name": "Pal"},
        "company": {"name": "Patel Gems"},
        "user": {"email": "owner@test.com"},
        "integrations": {"workspace": {"provider": "fake"}},
        "paths": {"project_root": str(tmp_path)},
        "connections": {"meeting_bot": {"provider": "recall"}},
    }
    config.update(overrides)
    return config


def _event(*, start: datetime, end: datetime, **overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "id": "evt-1",
        "title": "Supplier call — Patel Gems",
        "start": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "end": end.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "attendees": ["orders@patelgems.example"],
        "organizer": "owner@test.com",
        "location": "https://zoom.us/j/555111222",
        "description": "",
        "status": "confirmed",
    }
    base.update(overrides)
    return base


def _soon_event(**overrides: Any) -> dict[str, Any]:
    """A meeting starting one minute from NOW — inside the join window."""
    return _event(start=NOW + timedelta(minutes=1), end=NOW + timedelta(minutes=31),
                  **overrides)


class FakeCalendarClient:
    provider_name = "fake"

    def __init__(self, events=()) -> None:
        self._events = list(events)

    def supports(self, action: str) -> bool:
        return action == "calendar.list"

    def calendar_list(self, start: str, end: str):
        return list(self._events)


def _driver(tmp_path: Path, *, provider: FakeBotProvider, events=(),
            config: dict[str, Any] | None = None, intake=None):
    from mwp_voice.meeting_bot_driver import MeetingBotDriver

    cfg = config if config is not None else _driver_config(tmp_path)
    client = FakeCalendarClient(events)
    return MeetingBotDriver(
        tmp_path,
        provider_factory=lambda _cfg: provider,
        client_factory=lambda _cfg: client,
        config_loader=lambda _root: cfg,
        intake=intake or (lambda _cfg, _cand: {"processed": 1, "notes": [], "queued": 0}),
        env={},
        now_fn=lambda: NOW,
    )


def _state(tmp_path: Path) -> dict[str, Any]:
    return json.loads((tmp_path / "meetings" / ".bot-state.json").read_text())


def test_dispatch_inside_the_join_window(tmp_path):
    provider = FakeBotProvider()
    driver = _driver(tmp_path, provider=provider, events=[_soon_event()])
    summary = driver.tick(NOW)
    assert summary["dispatched"] == 1
    created = provider.created[0]
    assert created["meeting_url"] == "https://zoom.us/j/555111222"
    assert created["bot_name"] == "Pal · WorkPal Notes"
    entry = _state(tmp_path)["meetings"]["evt-1"]
    assert entry["bot_id"] == "bot-1" and entry["status"] == "dispatched"
    assert entry["attempts"] == 1


def test_no_dispatch_when_auto_join_is_off(tmp_path):
    provider = FakeBotProvider()
    config = _driver_config(tmp_path, meetings={"auto_join": False})
    driver = _driver(tmp_path, provider=provider, events=[_soon_event()], config=config)
    driver.tick(NOW)
    assert provider.created == []


def test_no_dispatch_when_provider_unconfigured(tmp_path):
    provider = FakeBotProvider(configured=False)
    driver = _driver(tmp_path, provider=provider, events=[_soon_event()])
    driver.tick(NOW)
    assert provider.created == []


def test_no_dispatch_without_a_join_link(tmp_path):
    provider = FakeBotProvider()
    in_person = _soon_event(location="Showroom", id="evt-room")
    driver = _driver(tmp_path, provider=provider, events=[in_person])
    driver.tick(NOW)
    assert provider.created == []


def test_no_dispatch_before_the_window(tmp_path):
    provider = FakeBotProvider()
    later = _event(start=NOW + timedelta(minutes=30), end=NOW + timedelta(minutes=60))
    driver = _driver(tmp_path, provider=provider, events=[later])
    driver.tick(NOW)
    assert provider.created == []


def test_never_dispatched_twice_across_ticks_or_restarts(tmp_path):
    provider = FakeBotProvider()
    driver = _driver(tmp_path, provider=provider, events=[_soon_event()])
    driver.tick(NOW)
    driver.tick(NOW)
    restarted = _driver(tmp_path, provider=provider, events=[_soon_event()])
    restarted.tick(NOW)
    assert len(provider.created) == 1


def test_consent_message_posted_once_when_the_bot_enters(tmp_path):
    provider = FakeBotProvider()
    driver = _driver(tmp_path, provider=provider, events=[_soon_event()])
    driver.tick(NOW)
    provider.bots["bot-1"]["status"] = "in_call"
    driver.tick(NOW)
    driver.tick(NOW)
    assert len(provider.chat) == 1
    message = provider.chat[0][1]
    assert "I'm Pal" in message and "Patel Gems" in message
    assert "recording this meeting" in message and "like me to leave" in message
    assert _state(tmp_path)["meetings"]["evt-1"]["chat_sent"] is True


def test_completion_feeds_the_intake_exactly_once(tmp_path):
    provider = FakeBotProvider()
    calls: list[dict[str, Any]] = []

    def intake(_cfg, candidate):
        calls.append(candidate)
        return {"processed": 1, "notes": ["meetings/notes/2026-11-30-supplier-call.md"],
                "queued": 0}

    driver = _driver(tmp_path, provider=provider, events=[_soon_event()], intake=intake)
    driver.tick(NOW)
    provider.bots["bot-1"]["status"] = "done"
    provider.bots["bot-1"]["transcript"] = "Sarah: We agreed the December price."
    driver.tick(NOW)
    driver.tick(NOW)
    assert len(calls) == 1
    candidate = calls[0]
    assert candidate["key"] == "bot:bot-1"
    assert candidate["meeting"]["title"] == "Supplier call — Patel Gems"
    assert "December price" in candidate["text"]
    entry = _state(tmp_path)["meetings"]["evt-1"]
    assert entry["status"] == "done"
    assert entry["note"] == "meetings/notes/2026-11-30-supplier-call.md"


def test_completion_writes_a_real_note_and_queue_items(tmp_path):
    provider = FakeBotProvider()
    cfg = _driver_config(tmp_path)

    def summarizer(text: str, meeting: Any) -> dict[str, Any]:
        return {
            "summary": "The December parcel was discussed.",
            "decisions": ["Go with parcel B"],
            "action_items": [
                {"text": "Sarah will email the revised quote", "kind": "email",
                 "recipient": "orders@patelgems.example"},
                {"text": "The showroom opens at nine", "kind": "info", "recipient": ""},
            ],
        }

    def intake_with_client(config, candidate):
        return meeting_notes.run_intake(
            config, project_root=tmp_path,
            client=_QueueClient(), summarizer=summarizer, now=NOW,
            extra_candidates=[candidate],
        )

    driver = _driver(tmp_path, provider=provider, events=[_soon_event()],
                     config=cfg, intake=intake_with_client)
    driver.tick(NOW)
    provider.bots["bot-1"]["status"] = "done"
    provider.bots["bot-1"]["transcript"] = (
        "Sarah: We agreed the December price for parcel B.\n"
        "Sarah: I will email the revised quote tomorrow."
    )
    driver.tick(NOW)
    entry = _state(tmp_path)["meetings"]["evt-1"]
    assert entry["status"] == "done" and entry["note"]
    note = (tmp_path / entry["note"]).read_text()
    assert "Go with parcel B" in note and "December price" in note
    requested = state_db.list_pending_actions(cfg, state="requested")
    assert [a["type"] for a in requested] == ["mail.send"]  # info item stays in the note


class _QueueClient:
    """The intake's client seam for the end-to-end test: no calendar,
    no Drive — just the write capabilities the queue gating checks."""

    provider_name = "fake"

    def supports(self, action: str) -> bool:
        return action in {"mail.send", "calendar.create"}


def test_failed_bot_is_retried_once_then_stops(tmp_path):
    provider = FakeBotProvider()
    driver = _driver(tmp_path, provider=provider, events=[_soon_event()])
    driver.tick(NOW)
    provider.bots["bot-1"]["status"] = "failed"
    provider.bots["bot-1"]["message"] = "join timed out"
    driver.tick(NOW)
    assert len(provider.created) == 2  # the one retry
    entry = _state(tmp_path)["meetings"]["evt-1"]
    assert entry["bot_id"] == "bot-2" and entry["attempts"] == 2
    provider.bots["bot-2"]["status"] = "failed"
    provider.bots["bot-2"]["message"] = "join timed out again"
    driver.tick(NOW)
    driver.tick(NOW)
    assert len(provider.created) == 2  # no third bot, ever
    entry = _state(tmp_path)["meetings"]["evt-1"]
    assert entry["status"] == "failed" and "timed out again" in entry["failure"]


def test_create_failure_gets_one_retry_then_fails(tmp_path):
    provider = FakeBotProvider()
    provider.create_error = RuntimeError("service down")
    driver = _driver(tmp_path, provider=provider, events=[_soon_event()])
    driver.tick(NOW)
    entry = _state(tmp_path)["meetings"]["evt-1"]
    assert entry["status"] == "create_failed" and entry["attempts"] == 1
    driver.tick(NOW)
    entry = _state(tmp_path)["meetings"]["evt-1"]
    assert entry["status"] == "failed" and entry["attempts"] == 2


def test_empty_transcript_completion_records_no_transcript(tmp_path):
    provider = FakeBotProvider()
    calls: list[Any] = []

    def intake(_cfg, candidate):
        calls.append(candidate)
        return {"processed": 1, "notes": [], "queued": 0}

    driver = _driver(tmp_path, provider=provider, events=[_soon_event()], intake=intake)
    driver.tick(NOW)
    provider.bots["bot-1"]["status"] = "done"
    provider.bots["bot-1"]["message"] = "bot removed by the host"
    provider.bots["bot-1"]["transcript"] = ""
    driver.tick(NOW)
    assert calls == []  # no transcript, no intake, no note
    entry = _state(tmp_path)["meetings"]["evt-1"]
    assert entry["status"] == "no_transcript"
    assert entry["failure"] == "bot removed by the host"


# ─── 4. The brief carries the same decision ───────────────────────────


def _today_at(hour: int, minute: int = 0) -> str:
    return datetime.combine(date.today(), time(hour, minute), tzinfo=timezone.utc).isoformat()


def _brief_bot_annotation(tmp_path, monkeypatch, *, config_extra, env_key: bool):
    import daily_briefing

    if env_key:
        monkeypatch.setenv("RECALL_API_KEY", "key-123")
    else:
        monkeypatch.delenv("RECALL_API_KEY", raising=False)
    event = _event(id="evt-brief", location="https://zoom.us/j/555111222",
                   start=NOW, end=NOW + timedelta(minutes=30))
    event["start"] = _today_at(13, 30)
    event["end"] = _today_at(14, 0)
    monkeypatch.setattr(
        daily_briefing, "_get_workspace_client", lambda _cfg: FakeCalendarClient([event])
    )
    config = _driver_config(tmp_path)
    config.update(config_extra)
    out = daily_briefing.collect_meetings(config, tmp_path)
    assert isinstance(out, list) and len(out) == 1
    return out[0]["bot"]


def test_brief_says_the_bot_will_join_when_it_will(tmp_path, monkeypatch):
    bot = _brief_bot_annotation(
        tmp_path, monkeypatch,
        config_extra={"meetings": {"auto_join": True}}, env_key=True,
    )
    assert bot is not None and bot["will_join"] is True


def test_brief_says_no_bot_when_auto_join_is_off(tmp_path, monkeypatch):
    bot = _brief_bot_annotation(
        tmp_path, monkeypatch,
        config_extra={"meetings": {"auto_join": False}}, env_key=True,
    )
    assert bot is not None and bot["will_join"] is False
    assert bot["reason"] == "auto-join is off"


def test_brief_says_no_bot_when_the_service_is_not_connected(tmp_path, monkeypatch):
    bot = _brief_bot_annotation(
        tmp_path, monkeypatch,
        config_extra={"meetings": {"auto_join": True}}, env_key=False,
    )
    assert bot is not None and bot["will_join"] is False
    assert "not connected" in bot["reason"]


# ─── 5. The driver's own switches ─────────────────────────────────────


def test_driver_switches(tmp_path):
    from mwp_voice.meeting_bot_driver import build_meeting_bot_driver
    from mwp_voice.voice_config import resolve_meeting_bot_settings

    assert resolve_meeting_bot_settings({}).enabled is True
    assert resolve_meeting_bot_settings({"MWP_MEETING_BOT": "off"}).enabled is False
    assert build_meeting_bot_driver({}) is None  # no workspace: sample mode
    assert build_meeting_bot_driver(
        {"MWP_WORKSPACE_DIR": str(tmp_path), "MWP_MEETING_BOT": "off"}
    ) is None
    driver = build_meeting_bot_driver({"MWP_WORKSPACE_DIR": str(tmp_path)})
    assert driver is not None and driver.workspace_root == tmp_path
