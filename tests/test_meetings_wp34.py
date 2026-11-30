#!/usr/bin/env python3
"""WP34 — the meeting layer: detection, prep, transcript intake.

Layers, mirroring how the WP33 tests fake the seams:

1. meeting_links: pure link parsing over shaped events — Zoom,
   Google Meet (hangoutLink and conferenceData), Teams (microsoft
   and live hosts), in location / description / structured fields;
   in-person events and unrelated description links are not meetings.
   Plus google_api.shape_event passing the conference fields through.
2. The daily loop's meetings source: today's/tomorrow's detected
   meetings enriched through meeting.gather (attendee mail threads +
   Drive files by title/attendee) with a fake workspace client.
3. The transcript intake with a fake client + fake summarizer:
   Meet Doc detection by title and by naming pattern (created after
   the meeting ended, never before), drop-folder processing writing
   a note and queueing ONLY the outbound action items, idempotency,
   and the Zoom seam staying silent while unconfigured.
4. The worker's daily loop: the intake rides a successful run and
   its failure never fails the run.
"""
from __future__ import annotations

import sys
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
for sub in ("shared/scripts", "skills/daily-briefing/scripts", "voice"):
    if str(PLUGIN_ROOT / sub) not in sys.path:
        sys.path.insert(0, str(PLUGIN_ROOT / sub))

import meeting_links  # noqa: E402
import meeting_notes  # noqa: E402
import state_db  # noqa: E402

NOW = datetime(2026, 11, 30, 15, 0, tzinfo=timezone.utc)


# ─── 1. Link parsing ──────────────────────────────────────────────────


def _event(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "id": "evt-1",
        "title": "Supplier call — Patel Gems",
        "start": "2026-11-30T13:30:00Z",
        "end": "2026-11-30T14:00:00Z",
        "attendees": ["orders@patelgems.example"],
        "organizer": "owner@test.com",
        "location": "",
        "description": "",
        "status": "confirmed",
    }
    base.update(overrides)
    return base


def test_zoom_link_in_location():
    meeting = meeting_links.detect_meeting(
        _event(location="https://us02web.zoom.us/j/123456789?pwd=abc")
    )
    assert meeting is not None
    assert meeting["platform"] == "zoom"
    assert meeting["join_url"].startswith("https://us02web.zoom.us/j/123456789")
    assert meeting["title"] == "Supplier call — Patel Gems"
    assert meeting["attendees"] == ["orders@patelgems.example"]


def test_zoom_link_in_description():
    meeting = meeting_links.detect_meeting(
        _event(description="Join us: https://zoom.us/j/987654321 (passcode 42)")
    )
    assert meeting is not None and meeting["platform"] == "zoom"
    assert meeting["join_url"] == "https://zoom.us/j/987654321"


def test_google_meet_via_hangout_link():
    meeting = meeting_links.detect_meeting(
        _event(hangoutLink="https://meet.google.com/abc-defg-hij")
    )
    assert meeting is not None and meeting["platform"] == "google_meet"
    assert meeting["join_url"] == "https://meet.google.com/abc-defg-hij"


def test_google_meet_via_conference_data_video_entry_wins():
    event = _event(conferenceData={"entryPoints": [
        {"entryPointType": "phone", "uri": "tel:+1-555-0100"},
        {"entryPointType": "video", "uri": "https://meet.google.com/xyz-abcd-efg"},
    ]})
    meeting = meeting_links.detect_meeting(event)
    assert meeting is not None and meeting["platform"] == "google_meet"
    assert meeting["join_url"] == "https://meet.google.com/xyz-abcd-efg"


def test_teams_links_both_hosts():
    for host in ("teams.microsoft.com", "teams.live.com"):
        meeting = meeting_links.detect_meeting(
            _event(description=f"Microsoft Teams meeting https://{host}/l/meetup-join/abc")
        )
        assert meeting is not None and meeting["platform"] == "teams", host


def test_non_meeting_events_have_no_meeting():
    assert meeting_links.detect_meeting(_event(location="Showroom")) is None
    assert meeting_links.detect_meeting(_event(location="Phone")) is None
    # An unrelated link in a description does not make a meeting.
    assert meeting_links.detect_meeting(
        _event(description="Agenda is in https://example.com/agenda")
    ) is None


def test_shape_event_passes_conference_fields_through():
    import google_api

    shaped = google_api.shape_event({
        "id": "e9", "summary": "Sync",
        "start": {"dateTime": "2026-11-30T10:00:00Z"},
        "end": {"dateTime": "2026-11-30T10:30:00Z"},
        "hangoutLink": "https://meet.google.com/abc-defg-hij",
        "conferenceData": {"entryPoints": [
            {"entryPointType": "video", "uri": "https://meet.google.com/abc-defg-hij", "label": "meet"},
        ]},
    })
    assert shaped["hangoutLink"] == "https://meet.google.com/abc-defg-hij"
    assert shaped["conferenceData"]["entryPoints"][0]["uri"].endswith("abc-defg-hij")
    meeting = meeting_links.detect_meeting(shaped)
    assert meeting is not None and meeting["platform"] == "google_meet"


# ─── 2. The brief's meetings source + prep ────────────────────────────


class FakeClient:
    """The workspace-client seam, faked (the WP33 pattern)."""

    provider_name = "fake"

    def __init__(self, *, events=(), messages=None, files=None, supported=None):
        self._events = list(events)
        self._messages = messages or {}
        self._files = files or {}
        self._supported = supported if supported is not None else {
            "calendar.list", "mail.search", "files.search", "docs.read",
            "mail.send", "calendar.create",
        }
        self.mail_queries: list[str] = []
        self.file_queries: list[str] = []

    def supports(self, action: str) -> bool:
        # workflow_supported() asks with legacy spellings (gmail.search).
        action = {"gmail.search": "mail.search", "drive.search": "files.search"}.get(action, action)
        return action in self._supported

    def calendar_list(self, start: str, end: str):
        return list(self._events)

    def mail_search(self, query: str, max_results: int = 10):
        self.mail_queries.append(query)
        for needle, found in self._messages.items():
            if needle in query:
                return list(found)
        return []

    def files_search(self, query: str, max_results: int = 10):
        self.file_queries.append(query)
        return list(self._files.get(query, []))

    def docs_read(self, document_id: str):
        doc = self._files.get(f"doc:{document_id}")
        if doc is None:
            raise RuntimeError(f"no fake doc {document_id}")
        return doc


def _brief_config(tmp_path: Path) -> dict[str, Any]:
    return {
        "integrations": {"workspace": {"provider": "fake"}},
        "google": {"delegate_email": "owner@test.com"},
        "user": {"email": "owner@test.com"},
        "paths": {"project_root": str(tmp_path)},
    }


def _today_at(hour: int, minute: int = 0) -> str:
    return datetime.combine(date.today(), time(hour, minute), tzinfo=timezone.utc).isoformat()


def test_meetings_source_enriches_with_threads_and_files(tmp_path, monkeypatch):
    import daily_briefing

    meeting_event = _event(
        id="evt-meet", title="Supplier call — Patel Gems",
        start=_today_at(13, 30), end=_today_at(14, 0),
        location="https://zoom.us/j/555111222",
    )
    in_person = _event(id="evt-room", title="Showroom viewing", location="Showroom")
    client = FakeClient(
        events=[meeting_event, in_person],
        messages={"orders@patelgems.example": [
            {"subject": "Loose stones — December parcel", "date": "2026-11-28"},
        ]},
        files={"Supplier call — Patel Gems": [
            {"id": "F1", "name": "Patel Gems — terms.pdf", "webViewLink": "https://drive.example/F1"},
        ]},
    )
    monkeypatch.setattr(daily_briefing, "_get_workspace_client", lambda _cfg: client)
    out = daily_briefing.collect_meetings(_brief_config(tmp_path), tmp_path)
    assert isinstance(out, list) and len(out) == 1  # the in-person event is not a meeting
    meeting = out[0]
    assert meeting["platform"] == "zoom"
    assert meeting["prep"]["threads"][0]["subject"] == "Loose stones — December parcel"
    assert meeting["prep"]["threads"][0]["attendee"] == "orders@patelgems.example"
    assert meeting["prep"]["files"][0]["name"] == "Patel Gems — terms.pdf"
    assert "meetings" in daily_briefing.SOURCE_NAMES


def test_meetings_source_without_gather_support_lists_bare_meetings(tmp_path, monkeypatch):
    import daily_briefing

    client = FakeClient(
        events=[_event(location="https://meet.google.com/abc-defg-hij")],
        supported={"calendar.list"},  # no mail/files -> meeting.gather unsupported
    )
    monkeypatch.setattr(daily_briefing, "_get_workspace_client", lambda _cfg: client)
    out = daily_briefing.collect_meetings(_brief_config(tmp_path), tmp_path)
    assert isinstance(out, list) and len(out) == 1
    assert out[0]["prep"] == {"threads": [], "files": []}


def test_meetings_source_unavailable_without_calendar(tmp_path, monkeypatch):
    import daily_briefing

    client = FakeClient(supported=set())
    monkeypatch.setattr(daily_briefing, "_get_workspace_client", lambda _cfg: client)
    out = daily_briefing.collect_meetings(_brief_config(tmp_path), tmp_path)
    assert isinstance(out, dict) and out["status"] == "unavailable" and out["items"] == []


# ─── 3. Transcript intake ─────────────────────────────────────────────


def _intake_config(tmp_path: Path) -> dict[str, Any]:
    return {
        "integrations": {"workspace": {"provider": "fake"}},
        "google": {"delegate_email": "owner@test.com"},
        "paths": {"project_root": str(tmp_path)},
    }


def _fake_summarizer(summary: str = "A summary.", decisions=(), items=()):
    def summarize(text: str, meeting: Any) -> dict[str, Any]:
        return {"summary": summary, "decisions": list(decisions),
                "action_items": list(items)}
    return summarize


def _past_meet_event(**overrides: Any) -> dict[str, Any]:
    base = _event(
        id="evt-past", title="Supplier call — Patel Gems",
        start="2026-11-29T13:30:00Z", end="2026-11-29T14:00:00Z",
        hangoutLink="https://meet.google.com/abc-defg-hij",
    )
    base.update(overrides)
    return base


def _doc(file_id: str, name: str, created: str, text: str = "") -> dict[str, Any]:
    return {
        "id": file_id, "name": name,
        "mimeType": meeting_notes.GOOGLE_DOC_MIME,
        "createdTime": created, "modifiedTime": created,
        "_text": text,
    }


class IntakeClient(FakeClient):
    """FakeClient whose files_search returns Drive records (WP33 shape)."""

    def __init__(self, *, events=(), docs=(), doc_texts=None, **kwargs):
        super().__init__(events=events, **kwargs)
        self._docs = list(docs)
        self._doc_texts = doc_texts or {}

    def files_search(self, query: str, max_results: int = 10):
        return [dict(d) for d in self._docs]

    def docs_read(self, document_id: str):
        return {"id": document_id, "title": "transcript",
                "text": self._doc_texts[document_id]}


def test_meet_doc_detected_by_title_after_meeting_end(tmp_path):
    docs = [
        _doc("D1", "Supplier call — Patel Gems - 2026-11-29 14:00 GMT - Transcript",
             "2026-11-29T14:05:00Z"),
        _doc("D2", "Supplier call — Patel Gems - early draft", "2026-11-29T13:00:00Z"),
        {**_doc("D3", "Supplier call — Patel Gems - sheet", "2026-11-29T15:00:00Z"),
         "mimeType": "application/vnd.google-apps.spreadsheet"},
    ]
    client = IntakeClient(
        events=[_past_meet_event()], docs=docs,
        doc_texts={"D1": "Owner: We discussed the December parcel of loose stones."},
    )
    result = meeting_notes.run_intake(
        _intake_config(tmp_path), project_root=tmp_path, client=client,
        summarizer=_fake_summarizer(), now=NOW,
    )
    # D1 only: D2 predates the meeting's end, D3 is not a Doc.
    assert result["processed"] == 1
    note = tmp_path / result["notes"][0]
    text = note.read_text()
    assert "Supplier call — Patel Gems" in text
    assert "December parcel" in text  # the transcript itself is preserved


def test_meet_doc_detected_by_transcript_naming_pattern(tmp_path):
    docs = [
        _doc("D9", "Meeting transcript - Nov 29", "2026-11-29T16:00:00Z"),
        _doc("D10", "Meeting transcript - Nov 29", "2026-12-03T16:00:00Z"),
    ]
    client = IntakeClient(
        events=[_past_meet_event()], docs=docs,
        doc_texts={"D9": "Owner: Notes from the call about loose stones and pricing."},
    )
    result = meeting_notes.run_intake(
        _intake_config(tmp_path), project_root=tmp_path, client=client,
        summarizer=_fake_summarizer(), now=NOW,
    )
    # D9 lands within a day of the meeting's end (pattern route);
    # D10 is the same name four days later — outside the window.
    assert result["processed"] == 1


DROP_VTT = """WEBVTT

1
00:00:01.000 --> 00:00:04.000
Owner: Thanks for joining the kickoff call today.

2
00:00:05.000 --> 00:00:09.000
Sarah: I will send the revised quote tomorrow.
"""


def test_drop_folder_note_and_queue_only_outbound_items(tmp_path):
    meetings_dir = tmp_path / "meetings"
    meetings_dir.mkdir()
    (meetings_dir / "kickoff-call.vtt").write_text(DROP_VTT)
    client = FakeClient()  # supports mail.send + calendar.create
    items = [
        {"text": "Sarah will email the revised quote", "kind": "email",
         "recipient": "sarah.linden@example.com"},
        {"text": "Schedule the follow-up call next week", "kind": "schedule",
         "recipient": ""},
        {"text": "The showroom opens at nine", "kind": "info", "recipient": ""},
    ]
    cfg = _intake_config(tmp_path)
    result = meeting_notes.run_intake(
        cfg, project_root=tmp_path, client=client,
        summarizer=_fake_summarizer(decisions=["Go with parcel B"], items=items),
        now=NOW,
    )
    assert result["processed"] == 1
    assert result["queued"] == 2  # email + schedule; the info item stays in the note
    note = next((tmp_path / "meetings" / "notes").glob("*.md"))
    text = note.read_text()
    assert "Go with parcel B" in text
    assert text.count("queued for review") == 2
    assert "in this note only" in text  # the info item
    requested = state_db.list_pending_actions(cfg, state="requested")
    by_type = {a["type"] for a in requested}
    assert by_type == {"mail.send", "calendar.create"}
    mail = next(a for a in requested if a["type"] == "mail.send")
    assert mail["payload"]["to"] == "sarah.linden@example.com"
    # Nothing executed: both actions sit in 'requested', unapproved.
    assert all(a["state"] == "requested" for a in requested)


def test_intake_is_idempotent(tmp_path):
    meetings_dir = tmp_path / "meetings"
    meetings_dir.mkdir()
    (meetings_dir / "kickoff-call.txt").write_text(
        "Owner: A short call about the December parcel and pricing.\n"
    )
    cfg = _intake_config(tmp_path)
    client = FakeClient()
    summarizer = _fake_summarizer(items=[
        {"text": "Email the quote", "kind": "email", "recipient": "a@b.example"},
    ])
    first = meeting_notes.run_intake(cfg, project_root=tmp_path, client=client,
                                     summarizer=summarizer, now=NOW)
    second = meeting_notes.run_intake(cfg, project_root=tmp_path, client=client,
                                      summarizer=summarizer, now=NOW)
    assert first["processed"] == 1 and first["queued"] == 1
    assert second["processed"] == 0 and second["queued"] == 0
    assert len(list((tmp_path / "meetings" / "notes").glob("*.md"))) == 1
    assert len(state_db.list_pending_actions(cfg, state="requested")) == 1


def test_zoom_source_is_silent_while_unconfigured(tmp_path):
    from providers.zoom_recordings import ZoomRecordingsClient

    client = ZoomRecordingsClient({})
    assert client.configured() is False
    status = client.status()
    assert status["connected"] is False and "not connected" in status["reason"]
    assert client.list_transcripts() == []

    result = meeting_notes.run_intake(
        _intake_config(tmp_path), project_root=tmp_path, client=FakeClient(),
        summarizer=_fake_summarizer(), now=NOW,
    )
    assert result["sources"]["zoom"]["connected"] is False
    assert result["processed"] == 0


def test_zoom_configured_still_reports_not_connected(monkeypatch):
    from providers.zoom_recordings import ZoomRecordingsClient

    monkeypatch.setenv("MWP_ZOOM_CLIENT_ID", "cid")
    monkeypatch.setenv("MWP_ZOOM_CLIENT_SECRET", "secret")
    cfg = {"connections": {"zoom": {
        "account_id": "acc-1",
        "client_id_env": "MWP_ZOOM_CLIENT_ID",
        "client_secret_env": "MWP_ZOOM_CLIENT_SECRET",
    }}}
    client = ZoomRecordingsClient(cfg)
    assert client.configured() is True
    # The seam is honest: declared config is not a live connection.
    assert client.status()["connected"] is False
    assert client.list_transcripts() == []


def test_default_summarizer_classifies_lines():
    meeting = {"title": "Supplier call", "attendees": ["sarah.linden@example.com"]}
    text = (
        "Owner: We are here to settle the December parcel pricing for the shop.\n"
        "Owner: We decided to go with parcel B at the quoted price.\n"
        "Sarah: Sarah will email the revised quote to the client tomorrow.\n"
        "Owner: Please schedule a follow-up meeting for next Tuesday.\n"
        "Owner: Action item: update the internal wiki with the new address.\n"
    )
    out = meeting_notes.default_summarizer(text, meeting)
    assert any("parcel B" in d for d in out["decisions"])
    by_kind = {i["kind"]: i for i in out["action_items"]}
    assert by_kind["email"]["recipient"] == "sarah.linden@example.com"
    assert "schedule" in by_kind
    assert "info" in by_kind


def test_plain_text_lines_strips_vtt_furniture():
    lines = meeting_notes.plain_text_lines(DROP_VTT)
    assert lines == [
        "Owner: Thanks for joining the kickoff call today.",
        "Sarah: I will send the revised quote tomorrow.",
    ]


# ─── 4. The worker's daily loop runs the intake ───────────────────────


def test_daily_loop_runs_intake_after_a_successful_run(tmp_path):
    from mwp_voice.daily_loop import STATUS_RAN, run_daily_once

    payload = {"sections": {"briefing": {}, "review_queue": {"total": 0}}}
    engine = SimpleNamespace(
        config_loader=SimpleNamespace(load_config=lambda _p: {"company": {}}),
        runtime_log=SimpleNamespace(
            init_run=lambda *a, **k: "run-1", finish_run=lambda _o: None),
        chief_of_staff=SimpleNamespace(
            build_daily_payload=lambda _c, _p: payload,
            collect_review_queue_panel=lambda _c: {"total": 0},
            _run_had_warnings=lambda: False,
        ),
    )
    calls: list[Any] = []

    def intake(root: Path, config: Any) -> dict[str, Any]:
        calls.append((root, config))
        return {"processed": 2, "notes": [], "queued": 1}

    result = run_daily_once(tmp_path, engine=engine, now=NOW, intake=intake)
    assert result.status == STATUS_RAN
    assert result.notes_new == 2
    assert result.intake_failure is None
    assert calls and calls[0][0] == tmp_path


def test_daily_loop_intake_failure_never_fails_the_run(tmp_path):
    from mwp_voice.daily_loop import STATUS_RAN, run_daily_once

    payload = {"sections": {"briefing": {}, "review_queue": {"total": 0}}}
    engine = SimpleNamespace(
        config_loader=SimpleNamespace(load_config=lambda _p: {"company": {}}),
        runtime_log=SimpleNamespace(
            init_run=lambda *a, **k: "run-1", finish_run=lambda _o: None),
        chief_of_staff=SimpleNamespace(
            build_daily_payload=lambda _c, _p: payload,
            collect_review_queue_panel=lambda _c: {"total": 0},
            _run_had_warnings=lambda: False,
        ),
    )

    def intake(root: Path, config: Any) -> dict[str, Any]:
        raise RuntimeError("stand-in intake failure")

    result = run_daily_once(tmp_path, engine=engine, now=NOW, intake=intake)
    assert result.status == STATUS_RAN
    assert result.notes_new is None
    assert result.intake_failure == "RuntimeError"
