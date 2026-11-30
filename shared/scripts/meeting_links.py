#!/usr/bin/env python3
"""Meeting-link detection for calendar events (WP34).

The worker had no meeting layer: calendar events were listed as bare
titles and times, and the join link — the one fact that turns an event
into a *meeting* — was dropped on the floor (google_api's shape_event
did not even pass ``hangoutLink``/``conferenceData`` through).

This module is the detection half of WP34. It is pure and provider
neutral: it works on the shaped event dicts every WorkspaceClient
returns (google_api, m365, sample, agent-input envelopes) and answers
two questions:

* ``detect_join_link(event)`` — is there a video-meeting link on this
  event, on which platform, and what is the URL?
* ``detect_meeting(event)`` — the meeting record the brief and the
  transcript intake share: ``{id, title, start, end, platform,
  join_url, attendees}``, or None when the event carries no join link
  (an in-person appointment is not a meeting for this layer).

Where links hide, in the order they are checked:

1. ``conferenceData.entryPoints[]`` — Google Calendar's structured
   conference block; the ``video`` entry point wins, any URI entry
   point is the fallback.
2. ``hangoutLink`` — Google Calendar's flat Meet link.
3. ``conference_link`` — the m365 provider's normalized field
   (Graph ``onlineMeeting.joinUrl``, or the location when that is a
   link).
4. ``onlineMeeting.joinUrl`` — the raw Graph shape, for agent-fetched
   envelopes that were never normalized.
5. ``location`` and ``description`` — scanned for URLs; this is where
   Zoom and Teams links actually live on Google-calendar events,
   because Google only structures its own Meet data.

Platforms: ``zoom`` (zoom.us / zoomgov.com), ``google_meet``
(meet.google.com), ``teams`` (teams.microsoft.com / teams.live.com),
``other`` (a join-shaped URL on an unrecognized host — kept, because a
link the owner must click is a meeting even when we cannot name it).
"""
from __future__ import annotations

import re
from typing import Any, Mapping

PLATFORM_ZOOM = "zoom"
PLATFORM_GOOGLE_MEET = "google_meet"
PLATFORM_TEAMS = "teams"
PLATFORM_OTHER = "other"

PLATFORM_LABELS = {
    PLATFORM_ZOOM: "Zoom",
    PLATFORM_GOOGLE_MEET: "Google Meet",
    PLATFORM_TEAMS: "Teams",
    PLATFORM_OTHER: "video link",
}

# Host suffix -> platform. Matched against the URL's host, so
# "acme.zoom.us" and "zoom.us" both land on Zoom.
_HOST_PLATFORMS = (
    ("zoom.us", PLATFORM_ZOOM),
    ("zoomgov.com", PLATFORM_ZOOM),
    ("meet.google.com", PLATFORM_GOOGLE_MEET),
    ("teams.microsoft.com", PLATFORM_TEAMS),
    ("teams.live.com", PLATFORM_TEAMS),
)

_URL_RE = re.compile(r"https?://[^\s<>\"')\]]+")
_HOST_RE = re.compile(r"^https?://([^/?#]+)", re.IGNORECASE)


def platform_for_url(url: str) -> str:
    """The platform a join URL belongs to ('other' when unrecognized)."""
    match = _HOST_RE.match(str(url or "").strip())
    if not match:
        return PLATFORM_OTHER
    host = match.group(1).lower().split("@")[-1].split(":")[0]
    for suffix, platform in _HOST_PLATFORMS:
        if host == suffix or host.endswith("." + suffix):
            return platform
    return PLATFORM_OTHER


def _clean_url(url: str) -> str:
    """Trim punctuation prose wraps around a pasted URL."""
    return str(url).strip().rstrip(".,;!?")


def _urls_in(text: Any) -> list[str]:
    if not isinstance(text, str) or not text:
        return []
    return [_clean_url(m.group(0)) for m in _URL_RE.finditer(text)]


def _conference_entry_points(event: Mapping[str, Any]) -> list[str]:
    """URIs from a Google conferenceData block, video entry first."""
    conf = event.get("conferenceData")
    if not isinstance(conf, Mapping):
        return []
    points = conf.get("entryPoints")
    if not isinstance(points, list):
        return []
    video: list[str] = []
    rest: list[str] = []
    for point in points:
        if not isinstance(point, Mapping):
            continue
        uri = point.get("uri")
        if not isinstance(uri, str) or not uri:
            continue
        if point.get("entryPointType") == "video":
            video.append(uri)
        else:
            rest.append(uri)
    return video + rest


def detect_join_link(event: Mapping[str, Any]) -> tuple[str, str] | None:
    """(platform, join_url) for an event, or None when it has no link.

    Structured fields win over prose scanning: a Meet link in
    conferenceData is the meeting even when the description also
    mentions some other call. Within prose, the first URL that names
    a known platform wins; an unrecognized URL in the *location*
    still counts (locations hold one link when they hold any), while
    the description must name a known platform — descriptions are
    full of unrelated links.
    """
    if not isinstance(event, Mapping):
        return None
    for uri in _conference_entry_points(event):
        return platform_for_url(uri), uri
    hangout = event.get("hangoutLink")
    if isinstance(hangout, str) and hangout.strip():
        url = _clean_url(hangout)
        return platform_for_url(url), url
    conference_link = event.get("conference_link")
    if isinstance(conference_link, str) and conference_link.strip().startswith("http"):
        url = _clean_url(conference_link)
        return platform_for_url(url), url
    online = event.get("onlineMeeting")
    if isinstance(online, Mapping):
        join = online.get("joinUrl") or online.get("join_url")
        if isinstance(join, str) and join.strip():
            url = _clean_url(join)
            return platform_for_url(url), url
    for url in _urls_in(event.get("location")):
        return platform_for_url(url), url
    for url in _urls_in(event.get("description")):
        platform = platform_for_url(url)
        if platform != PLATFORM_OTHER:
            return platform, url
    return None


def _when(block: Any) -> str:
    if isinstance(block, Mapping):
        return str(block.get("dateTime") or block.get("date") or "")
    return str(block or "")


def _attendee_emails(event: Mapping[str, Any]) -> list[str]:
    out: list[str] = []
    for attendee in event.get("attendees") or []:
        if isinstance(attendee, str):
            email = attendee.strip()
        elif isinstance(attendee, Mapping):
            email = str(attendee.get("email") or "").strip()
        else:
            email = ""
        if email and email not in out:
            out.append(email)
    return out


def detect_meeting(event: Mapping[str, Any]) -> dict[str, Any] | None:
    """The meeting record for an event, or None when it has no join link.

    Shape: ``{id, title, start, end, platform, join_url, attendees}``
    — the record the daily brief's meetings source renders and the
    transcript intake matches recordings against.
    """
    found = detect_join_link(event)
    if found is None:
        return None
    platform, join_url = found
    title = str(event.get("title") or event.get("summary") or "").strip()
    organizer = event.get("organizer")
    if isinstance(organizer, Mapping):
        organizer = str(organizer.get("email") or "")
    return {
        "id": str(event.get("id") or ""),
        "title": title or "Untitled meeting",
        "start": _when(event.get("start")),
        "end": _when(event.get("end")),
        "platform": platform,
        "join_url": join_url,
        "attendees": _attendee_emails(event),
        "organizer": str(organizer or ""),
    }


def detect_meetings(events: Any) -> list[dict[str, Any]]:
    """All meeting records in a list of events, in input order."""
    if not isinstance(events, list):
        return []
    out: list[dict[str, Any]] = []
    for event in events:
        if isinstance(event, Mapping):
            meeting = detect_meeting(event)
            if meeting is not None:
                out.append(meeting)
    return out
