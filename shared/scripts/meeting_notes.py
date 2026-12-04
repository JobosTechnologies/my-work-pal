#!/usr/bin/env python3
"""Meeting transcript intake (WP34) — notes and queue items, no bot.

WP34's detection half (meeting_links.py) finds meetings on the
calendar. This is the other half: after a meeting, its transcript
shows up somewhere the worker can already read — no join-bot needed:

1. **Google Meet transcripts in Drive.** Meet saves the transcript as
   a Google Doc in the organizer's Drive. A Doc counts as a meeting's
   transcript when it was created after that meeting ended AND its
   title matches the meeting's title, or it follows the Meet
   transcript naming pattern (the meeting's title plus a
   "Transcript" suffix, created within a day of the meeting's end).
   The text is read with WP33's ``docs_read``.
2. **The workspace drop folder.** Any transcript file the owner — or
   another tool, e.g. a downloaded Zoom/Teams recording transcript —
   drops into the workspace ``meetings/`` directory (``.txt``,
   ``.vtt``, ``.srt``, ``.md``) is picked up as-is.
3. **Zoom cloud recordings.** A config-gated seam only
   (``providers/zoom_recordings.py``): it yields nothing until a Zoom
   connection exists, and reports that honestly.
4. **The meeting bot (WP37).** When a bot the meeting-bot driver
   dispatched finishes a call, the driver fetches its transcript and
   hands it to the intake as an extra candidate (key
   ``bot:<bot id>``, the meeting record attached) via
   ``run_intake(..., extra_candidates=[...])`` — the same note and
   queue path as every other source, no second pipeline.

For each new transcript the intake writes a meeting note to
``meetings/notes/<date>-<slug>.md`` (summary, decisions, action items,
then the full transcript text, preserved like the note-taker's raw
layer) and routes the action items:

* an item that implies an outbound action — email someone, schedule
  something — becomes a pending action in the review queue
  (``mail.send`` / ``calendar.create``, state ``requested``), drafted
  from the note and going nowhere until the owner approves it through
  the normal flow;
* a purely informational item stays in the note only.

Nothing sends, nothing is created on a calendar, from this module.

Summarization is a seam: ``run_intake(..., summarizer=fn)`` where
``fn(transcript_text, meeting)`` returns ``{"summary": str,
"decisions": [str], "action_items": [{"text", "kind", "recipient"}]}``
with kind one of ``email`` / ``schedule`` / ``info``. The foundation's
brief builders are deterministic renderers — there is no in-process
LLM summarizer to reuse — so the shipped default is a deterministic
extractive summarizer (opening lines for the summary, marker-matched
lines for decisions and action items). An LLM-backed summarizer can
be injected wherever one becomes available; the note and queue
contracts do not change.

Idempotency: ``meetings/.intake-state.json`` records every processed
source key (``drive:<file id>``, ``drop:<name>:<content hash>``,
``zoom:<recording id>``, ``bot:<bot id>``). A recorded transcript is
never reprocessed, so a second intake run over the same workspace is
a no-op.

Run it directly:

    python shared/scripts/meeting_notes.py intake [--config PATH] [--json]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import threading
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

from meeting_links import detect_meetings  # noqa: E402

GOOGLE_DOC_MIME = "application/vnd.google-apps.document"
DROP_SUFFIXES = frozenset({".txt", ".vtt", ".srt", ".md"})
STATE_FILENAME = ".intake-state.json"
MEET_LOOKBACK_DAYS = 7
MEET_PATTERN_WINDOW = timedelta(hours=24)

# A summarizer turns transcript text into the note's three sections.
Summarizer = Callable[[str, Mapping[str, Any]], Mapping[str, Any]]


# ─── small helpers ────────────────────────────────────────────────────


def _parse_dt(value: Any) -> datetime | None:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        parsed = value
    else:
        text = str(value).strip()
        if not text:
            return None
        if text.endswith("Z"):
            text = f"{text[:-1]}+00:00"
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            try:
                parsed = datetime.strptime(text[:10], "%Y-%m-%d")
            except ValueError:
                return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _slug(text: str, limit: int = 60) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-")
    return (slug[:limit].rstrip("-") or "meeting")


def _title_key(text: Any) -> str:
    """A title reduced to comparable words: lowercase alnum, single spaces."""
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", str(text or "").lower())).strip()


# ─── transcript text ──────────────────────────────────────────────────

_TIMING_RE = re.compile(r"^\d{2}:\d{2}(:\d{2})?[.,]\d{3}\s*-->")
_SPEAKER_RE = re.compile(r"^([A-Z][\w .'-]{0,40}):\s+(.*)$")


def plain_text_lines(raw: str) -> list[str]:
    """Transcript text as clean lines: VTT/SRT furniture removed.

    Cue timings, cue numbers, the WEBVTT header and blank lines go;
    speaker labels stay (they carry who committed to what). Repeated
    consecutive lines — the rolling-caption artifact in VTT exports —
    collapse to one.
    """
    out: list[str] = []
    for line in str(raw or "").splitlines():
        text = line.strip()
        if not text or text == "WEBVTT" or text.startswith("NOTE"):
            continue
        if _TIMING_RE.match(text) or text.isdigit():
            continue
        if out and out[-1] == text:
            continue
        out.append(text)
    return out


def _strip_speaker(line: str) -> str:
    match = _SPEAKER_RE.match(line)
    return match.group(2).strip() if match else line


# ─── the default (extractive) summarizer ─────────────────────────────

_DECISION_RE = re.compile(
    r"\b(decided|decision|agreed|we agreed|it was agreed|approved|"
    r"we'?ll go with|going with|confirmed that|signed off)\b",
    re.IGNORECASE,
)
_ACTION_MARKER_RE = re.compile(r"\b(action item|to[- ]do|follow[- ]up)\b", re.IGNORECASE)
_TASK_VERBS = (
    r"(?:send|e-?mail|share|forward|circulate|draft|prepare|schedule|book|"
    r"arrange|invite|create|update|write|deliver|finali[sz]e|review)"
)
_COMMITMENT_RE = re.compile(
    rf"\b(?:will|shall|should|needs? to|going to|please)\b[^.!?]*?\b{_TASK_VERBS}\b",
    re.IGNORECASE,
)
_EMAIL_VERB_RE = re.compile(r"\b(e-?mail|send|share|forward|circulate)\b", re.IGNORECASE)
_SCHEDULE_RE = re.compile(
    r"\b(schedule|book|arrange|set up|invite)\b[^.!?]*\b(meeting|call|session|review|demo|check[- ]?in)\b"
    r"|\b(schedule|book)\b[^.!?]*\b(next|another|follow[- ]up)\b",
    re.IGNORECASE,
)


def _resolve_recipient(text: str, attendees: list[str]) -> str:
    """The attendee email an action item names, or "" when it names none."""
    lowered = text.lower()
    for email in attendees:
        local = email.split("@")[0].lower()
        if email.lower() in lowered or local in lowered:
            return email
        first = re.split(r"[._-]+", local)[0]
        if len(first) >= 3 and re.search(rf"\b{re.escape(first)}\b", lowered):
            return email
    return ""


def default_summarizer(transcript_text: str, meeting: Mapping[str, Any]) -> dict[str, Any]:
    """Deterministic extractive summary — the seam's shipped default.

    Summary = the opening substantive lines; decisions and action
    items = marker-matched lines. Nothing is invented: every string
    in the output is a line of the transcript (speaker label removed).
    """
    lines = plain_text_lines(transcript_text)
    attendees = [str(a) for a in meeting.get("attendees") or []]

    substantive = [t for t in (_strip_speaker(line) for line in lines) if len(t) >= 30]
    summary_lines = (substantive or [_strip_speaker(line) for line in lines])[:3]
    summary = " ".join(summary_lines)
    if len(summary) > 700:
        summary = summary[:697].rstrip() + "..."

    decisions: list[str] = []
    action_items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for line in lines:
        text = _strip_speaker(line)
        key = text.lower()
        if key in seen:
            continue
        if _DECISION_RE.search(text) and len(decisions) < 5:
            decisions.append(text)
            seen.add(key)
            continue
        is_action = bool(_ACTION_MARKER_RE.search(text) or _COMMITMENT_RE.search(text))
        if not is_action or len(action_items) >= 8:
            continue
        recipient = _resolve_recipient(text, attendees)
        has_email = bool(_EMAIL_VERB_RE.search(text))
        has_schedule = bool(_SCHEDULE_RE.search(text))
        if has_schedule and not (has_email and recipient):
            kind = "schedule"
        elif has_email:
            kind = "email"
        elif _ACTION_MARKER_RE.search(text):
            kind = "info"
        else:
            continue  # a commitment to internal work only — stays out of the queue
        action_items.append({"text": text, "kind": kind, "recipient": recipient})
        seen.add(key)
    return {"summary": summary, "decisions": decisions, "action_items": action_items}


def summarize_transcript(
    transcript_text: str,
    meeting: Mapping[str, Any],
    summarizer: Summarizer | None = None,
) -> dict[str, Any]:
    """Run the summarizer seam and normalize its output shape."""
    fn = summarizer or default_summarizer
    out = fn(transcript_text, meeting) or {}
    # WP71: a recipient must be one of the meeting's attendees. The
    # transcript is untrusted (anyone in the call can say "email
    # evil@x.com"), so any other address is dropped, whatever the
    # summarizer returned. The item still only queues, unsent. A file
    # the owner dropped in by hand has no calendar entry and no
    # attendee list; there the recipient stands, for the owner's read-back.
    attendees = {str(a).strip().lower() for a in (meeting.get("attendees") or []) if str(a).strip()}
    on_calendar = bool(attendees) or bool(str(meeting.get("join_url") or "").strip())
    items: list[dict[str, Any]] = []
    for item in out.get("action_items") or []:
        if isinstance(item, Mapping):
            kind = str(item.get("kind") or "info")
            recipient = str(item.get("recipient") or "").strip()
            if on_calendar and recipient.lower() not in attendees:
                recipient = ""
            items.append({
                "text": str(item.get("text") or "").strip(),
                "kind": kind if kind in ("email", "schedule", "info") else "info",
                "recipient": recipient,
                # WP71: who does it, and the line it came from.
                "owner": str(item.get("owner") or "").strip()[:80],
                "quote": str(item.get("quote") or "").strip()[:240],
            })
        elif isinstance(item, str) and item.strip():
            items.append({"text": item.strip(), "kind": "info", "recipient": "",
                          "owner": "", "quote": ""})

    def _texts(name: str, cap: int) -> list[str]:
        return [str(x).strip() for x in out.get(name) or [] if str(x).strip()][:cap]

    meeting_type = str(out.get("meeting_type") or "").strip().lower()
    return {
        "summary": str(out.get("summary") or "").strip(),
        "decisions": [str(d).strip() for d in out.get("decisions") or [] if str(d).strip()],
        "action_items": [i for i in items if i["text"]],
        "open_questions": _texts("open_questions", 6),
        "risks": _texts("risks", 6),
        "meeting_type": meeting_type if meeting_type in MEETING_TYPES else "",
    }


# WP71: the meeting types the AI notes adjust their emphasis for.
MEETING_TYPES = {
    "sales": "sales call",
    "standup": "standup",
    "one_on_one": "one-on-one",
    "interview": "interview",
    "client": "client check-in",
    "general": "meeting",
}


# ─── sources ──────────────────────────────────────────────────────────


def _recent_past_meetings(client: Any, now: datetime) -> list[dict[str, Any]]:
    """Detected meetings that have already ended (7-day lookback)."""
    if client is None or not client.supports("calendar.list"):
        return []
    start = (now - timedelta(days=MEET_LOOKBACK_DAYS)).date().isoformat()
    end = (now + timedelta(days=1)).date().isoformat()
    try:
        events = client.calendar_list(start, end)
    except Exception:
        return []
    meetings = []
    for meeting in detect_meetings(events):
        end_dt = _parse_dt(meeting.get("end")) or _parse_dt(meeting.get("start"))
        if end_dt is not None and end_dt <= now:
            meetings.append(meeting)
    return meetings


def _doc_match(doc: Mapping[str, Any], meetings: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The meeting a Drive Doc is the transcript of, or None.

    Title route: the Doc's title contains the meeting's title (Meet
    names transcript Docs after the meeting). Pattern route: the Doc
    follows the Meet transcript naming pattern — "transcript" in the
    title — and was created within a day of the meeting's end. Either
    way the Doc must have been created after the meeting ended; among
    candidates the meeting that ended closest before creation wins.
    """
    created = _parse_dt(doc.get("createdTime")) or _parse_dt(doc.get("modifiedTime"))
    if created is None:
        return None
    doc_key = _title_key(doc.get("name"))
    best: tuple[timedelta, dict[str, Any]] | None = None
    for meeting in meetings:
        end_dt = _parse_dt(meeting.get("end")) or _parse_dt(meeting.get("start"))
        if end_dt is None or created < end_dt:
            continue
        meeting_key = _title_key(meeting.get("title"))
        title_hit = bool(meeting_key) and meeting_key in doc_key
        pattern_hit = (
            "transcript" in doc_key
            and created - end_dt <= MEET_PATTERN_WINDOW
        )
        if not (title_hit or pattern_hit):
            continue
        gap = created - end_dt
        if best is None or gap < best[0]:
            best = (gap, meeting)
    return best[1] if best else None


def _meet_drive_candidates(
    client: Any, meetings: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """New Meet transcripts in Drive, matched to their meetings."""
    if client is None or not meetings:
        return []
    if not (client.supports("files.search") and client.supports("docs.read")):
        return []
    try:
        files = client.files_search("trashed = false", max_results=50)
    except Exception:
        return []
    candidates: list[dict[str, Any]] = []
    for doc in files or []:
        if not isinstance(doc, Mapping):
            continue
        if str(doc.get("mimeType") or "") != GOOGLE_DOC_MIME:
            continue
        meeting = _doc_match(doc, meetings)
        if meeting is None:
            continue
        candidates.append({
            "key": f"drive:{doc.get('id')}",
            "source": "Google Meet transcript (Drive)",
            "meeting": meeting,
            "file_id": str(doc.get("id") or ""),
            "label": str(doc.get("name") or "Meet transcript"),
        })
    return candidates


def _drop_folder_candidates(meetings_dir: Path) -> list[dict[str, Any]]:
    """Transcript files dropped into the workspace meetings/ folder."""
    if not meetings_dir.is_dir():
        return []
    candidates: list[dict[str, Any]] = []
    for path in sorted(meetings_dir.iterdir()):
        if not path.is_file() or path.suffix.lower() not in DROP_SUFFIXES:
            continue
        try:
            raw = path.read_bytes()
        except OSError:
            continue
        digest = hashlib.sha256(raw).hexdigest()[:16]
        candidates.append({
            "key": f"drop:{path.name}:{digest}",
            "source": "workspace drop folder",
            "meeting": None,
            "path": path,
            "label": path.name,
            "raw": raw,
        })
    return candidates


# ─── the note + the queue ─────────────────────────────────────────────


def _note_text(
    meeting: Mapping[str, Any],
    candidate: Mapping[str, Any],
    sections: Mapping[str, Any],
    queued_texts: set[str],
    transcript_text: str,
    *,
    today: str,
) -> str:
    title = str(meeting.get("title") or candidate.get("label") or "Meeting")
    lines = [
        "---",
        "type: note",
        f"title: {title} — meeting note",
        f"created: {today}",
        f"source: {candidate.get('source', '')}",
        f"source_key: {candidate.get('key', '')}",
    ]
    if meeting.get("id"):
        lines.append(f"meeting_id: {meeting['id']}")
    if meeting.get("platform"):
        lines.append(f"platform: {meeting['platform']}")
    lines += ["---", "", f"# {title} — meeting note", ""]
    meta: list[str] = []
    if meeting.get("start"):
        meta.append(f"When: {meeting['start']}")
    if meeting.get("attendees"):
        meta.append("Attendees: " + ", ".join(str(a) for a in meeting["attendees"]))
    if sections.get("meeting_type"):
        meta.append("Type: " + MEETING_TYPES.get(str(sections["meeting_type"]), "meeting"))
    if meeting.get("joined_on_request"):
        meta.append("WorkPal joined this meeting at the owner's request.")
    if meta:
        lines += meta + [""]
    lines += ["## Summary", "", str(sections.get("summary") or "_(no summary)_"), ""]
    lines += ["## Decisions", ""]
    decisions = sections.get("decisions") or []
    lines += [f"- {d}" for d in decisions] or ["- None recorded."]
    lines += ["", "## Action items", ""]
    items = sections.get("action_items") or []
    if items:
        for item in items:
            marker = "queued for review" if item["text"] in queued_texts else "in this note only"
            who = f"{item['owner']}: " if item.get("owner") else ""
            lines.append(f"- {who}{item['text']} _({marker})_")
            if item.get("quote"):
                lines.append(f"  > {item['quote']}")
    else:
        lines.append("- None recorded.")
    for heading, key in (("Open questions", "open_questions"), ("Risks and blockers", "risks")):
        lines += ["", f"## {heading}", ""]
        lines += [f"- {x}" for x in sections.get(key) or []] or ["- None recorded."]
    lines += ["", "## Transcript", "", transcript_text.strip(), ""]
    return "\n".join(lines)


def _queue_action_items(
    config: Any,
    client: Any,
    meeting: Mapping[str, Any],
    sections: Mapping[str, Any],
    note_name: str,
) -> list[dict[str, Any]]:
    """Outbound action items -> pending review-queue actions ('requested').

    Email items become ``mail.send`` drafts and schedule items become
    ``calendar.create`` requests, both in the queue's normal pending
    state: visible, reviewable, and inert until the owner approves
    them through the standard flow. Informational items never reach
    here. Returns the subset of items that were queued.
    """
    items = [i for i in sections.get("action_items") or [] if i.get("kind") in ("email", "schedule")]
    if not items:
        return []
    from state_db import create_pending_action

    provider = getattr(client, "provider_name", None) or "meeting_notes"
    title = str(meeting.get("title") or "meeting")
    queued: list[dict[str, Any]] = []
    for item in items:
        text = item["text"][:400]
        if item["kind"] == "email":
            if client is not None and not client.supports("mail.send"):
                continue
            action = create_pending_action(
                config=config,
                action_type="mail.send",
                provider=provider,
                target=item.get("recipient") or title,
                payload={
                    "to": item.get("recipient") or "",
                    "subject": f"Follow-up: {title}",
                    "body": f"{text}\n\nDrafted from the meeting note {note_name}; "
                            "review and complete before sending.",
                    "cc": "",
                },
                summary=f"Meeting follow-up ({title}): {text}"[:300],
            )
        else:
            if client is not None and not client.supports("calendar.create"):
                continue
            action = create_pending_action(
                config=config,
                action_type="calendar.create",
                provider=provider,
                target=title,
                payload={
                    "summary": text,
                    "title": text,
                    "start": "",
                    "end": "",
                    "attendees": [str(a) for a in meeting.get("attendees") or []],
                },
                summary=f"Meeting follow-up ({title}): {text}"[:300],
            )
        if action is not None:
            queued.append(item)
    return queued


# ─── the intake run ───────────────────────────────────────────────────


RECENT_FILENAME = "recent.json"
RECENT_KEEP = 20


def record_recent(meetings_dir: Path, record: Mapping[str, Any]) -> None:
    """WP71: keep a short structured list of the latest notes for the
    app card, the brief's opening line and the owner's Slack DM. No
    transcript text: summary, decisions and action items only."""
    path = Path(meetings_dir) / "notes" / RECENT_FILENAME
    items = read_recent(meetings_dir)
    items = [i for i in items if i.get("key") != record.get("key")] + [dict(record)]
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump({"notes": items[-RECENT_KEEP:]}, handle)
    os.replace(tmp, path)


def read_recent(meetings_dir: Path) -> list[dict[str, Any]]:
    """The recent note records, oldest first; [] when none."""
    try:
        data = json.loads((Path(meetings_dir) / "notes" / RECENT_FILENAME).read_text(encoding="utf-8"))
    except Exception:
        return []
    notes = data.get("notes") if isinstance(data, Mapping) else None
    return [dict(n) for n in notes if isinstance(n, Mapping)] if isinstance(notes, list) else []


def _load_state(meetings_dir: Path) -> dict[str, Any]:
    try:
        data = json.loads((meetings_dir / STATE_FILENAME).read_text(encoding="utf-8"))
    except Exception:
        return {"processed": {}}
    if isinstance(data, dict) and isinstance(data.get("processed"), dict):
        return data
    return {"processed": {}}


def _save_state(meetings_dir: Path, state: Mapping[str, Any]) -> None:
    meetings_dir.mkdir(parents=True, exist_ok=True)
    (meetings_dir / STATE_FILENAME).write_text(
        json.dumps(state, indent=2, sort_keys=True), encoding="utf-8"
    )


def run_intake(
    config: Any,
    *,
    project_root: Path | str | None = None,
    client: Any = None,
    summarizer: Summarizer | None = None,
    now: datetime | None = None,
    extra_candidates: list[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Process every new transcript once. Returns counts, never content.

    ``client`` and ``summarizer`` are injectable seams (tests fake
    both). ``extra_candidates`` are caller-supplied candidates in the
    zoom candidate's shape (``key`` / ``source`` / ``meeting`` /
    ``label`` / ``text``) — WP37's meeting-bot driver feeds finished
    bots' transcripts through here so they take the identical note
    and queue path. Failures per candidate are reported by label
    only and leave the candidate unprocessed, so the next run
    retries it.
    """
    now = now or datetime.now(timezone.utc)
    if project_root is None:
        from config_loader import get_project_root

        resolved = get_project_root(config)
        if resolved is None:
            return {"processed": 0, "notes": [], "queued": 0,
                    "sources": {}, "errors": ["project_root unresolved"]}
        project_root = resolved
    root = Path(project_root)
    meetings_dir = root / "meetings"
    notes_dir = meetings_dir / "notes"

    if client is None:
        try:
            from workspace_client import get_workspace_client

            client = get_workspace_client(config)
        except Exception:
            client = None  # drop folder + zoom seam still run

    state = _load_state(meetings_dir)
    processed: dict[str, Any] = state["processed"]

    meetings = _recent_past_meetings(client, now)
    candidates = _meet_drive_candidates(client, meetings)
    candidates += _drop_folder_candidates(meetings_dir)

    from providers.zoom_recordings import ZoomRecordingsClient

    zoom = ZoomRecordingsClient(config)
    zoom_status = zoom.status()
    for recording in zoom.list_transcripts(since=now - timedelta(days=MEET_LOOKBACK_DAYS), until=now):
        candidates.append({
            "key": f"zoom:{recording.get('id')}",
            "source": "Zoom cloud recording",
            "meeting": recording.get("meeting"),
            "label": str(recording.get("title") or "Zoom recording"),
            "text": str(recording.get("text") or ""),
        })
    candidates += [dict(c) for c in extra_candidates or []]

    result: dict[str, Any] = {
        "processed": 0,
        "notes": [],
        "queued": 0,
        "sources": {
            "meet_drive": len([c for c in candidates if c["key"].startswith("drive:")]),
            "drop_folder": len([c for c in candidates if c["key"].startswith("drop:")]),
            "bot": len([c for c in candidates if c["key"].startswith("bot:")]),
            "zoom": zoom_status,
        },
        "errors": [],
    }

    for candidate in candidates:
        key = str(candidate["key"])
        if key in processed:
            continue
        try:
            if "raw" in candidate:  # drop folder
                transcript_text = candidate["raw"].decode("utf-8", "replace")
                meeting: Mapping[str, Any] = {
                    "title": Path(str(candidate["label"])).stem.replace("-", " ").replace("_", " "),
                    "attendees": [],
                }
            elif candidate.get("file_id"):  # Drive Doc
                doc = client.docs_read(str(candidate["file_id"]))
                transcript_text = str((doc or {}).get("text") or "")
                meeting = candidate["meeting"] or {}
            else:  # zoom seam shape (no candidates until configured)
                transcript_text = str(candidate.get("text") or "")
                meeting = candidate.get("meeting") or {}
            if not transcript_text.strip():
                result["errors"].append(f"{key}: empty transcript")
                continue
            sections = summarize_transcript(transcript_text, meeting, summarizer)
            when = _parse_dt(meeting.get("start")) if isinstance(meeting, Mapping) else None
            date_label = (when or now).strftime("%Y-%m-%d")
            note_name = f"{date_label}-{_slug(str(meeting.get('title') or candidate['label']))}.md"
            queued = _queue_action_items(config, client, meeting, sections, note_name)
            notes_dir.mkdir(parents=True, exist_ok=True)
            note_path = notes_dir / note_name
            note_path.write_text(
                _note_text(meeting, candidate, sections,
                           {i["text"] for i in queued}, transcript_text,
                           today=now.strftime("%Y-%m-%d")),
                encoding="utf-8",
            )
            processed[key] = {
                "note": f"notes/{note_name}",
                "at": now.isoformat(),
                "source": candidate.get("source", ""),
                "queued": len(queued),
            }
            _save_state(meetings_dir, state)
            record_recent(meetings_dir, {
                "key": key,
                "title": str(meeting.get("title") or candidate["label"])[:160],
                "start": str(meeting.get("start") or ""),
                "platform": str(meeting.get("platform") or ""),
                "summary": sections["summary"][:1200],
                "decisions": [d[:300] for d in sections["decisions"][:5]],
                "action_items": [
                    {"text": i["text"][:300], "kind": i["kind"],
                     "owner": i.get("owner", ""),
                     "queued": i["text"] in {q["text"] for q in queued}}
                    for i in sections["action_items"][:8]
                ],
                "open_questions": [q[:300] for q in sections.get("open_questions") or []][:4],
                "risks": [r[:300] for r in sections.get("risks") or []][:4],
                "meeting_type": sections.get("meeting_type", ""),
                "joined_on_request": bool(meeting.get("joined_on_request")),
                "captured": True,
                "queued": len(queued),
                "note": f"meetings/notes/{note_name}",
                "written_at": now.isoformat(),
            })
            result.setdefault("records", []).append(key)
            result["processed"] += 1
            result["notes"].append(f"meetings/notes/{note_name}")
            result["queued"] += len(queued)
        except Exception as exc:  # one bad transcript never blocks the rest
            result["errors"].append(f"{key}: {type(exc).__name__}")
    return result


# ─── CLI ──────────────────────────────────────────────────────────────


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Meeting transcript intake (WP34)")
    parser.add_argument("--config", help="Path to company.yaml")
    parser.add_argument("--json", action="store_true", help="Print the result as JSON")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("intake", help="Process new transcripts into notes + queue items")
    args = parser.parse_args(argv)

    from config_loader import load_config

    config = load_config(args.config)
    if config is None:
        print("Could not load config", file=sys.stderr)
        return 1
    result = run_intake(config)
    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False, default=str))
    else:
        zoom = (result.get("sources") or {}).get("zoom") or {}
        print(
            f"intake: {result['processed']} new note(s), {result['queued']} queue item(s); "
            f"zoom: {zoom.get('reason', 'unknown')}"
        )
        for error in result.get("errors") or []:
            print(f"  skipped: {error}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
