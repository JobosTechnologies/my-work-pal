"""WP60: calendar invites as approved actions — the pure parts.

Everything here is deterministic and network-free, so the bridge, the
call and the app all read one invite the same way:

* :func:`plan_invite` turns what the model heard ("tomorrow at 2, 30
  minutes, with Dana") into a checked ``calendar.create`` payload, or
  a plain refusal the call can speak. Times are the owner's local
  time; a naive time is read in the owner's timezone.
* :func:`readback` is the hard read-back line the owner says yes to.
  Guest addresses are spelled out, because speech-to-text gets email
  addresses wrong and the invite goes out under the owner's name.
* :func:`when_label` / :func:`card_fields` are what the app card shows.
* :func:`find_guests` matches a spoken name against the people the
  owner has exchanged mail with (the CEO's call, 2026-12-03: look the
  address up and read the match back for a yes, never guess silently).

A ``calendar.create`` payload is only runnable when :func:`payload_problem`
returns None. Older items (meeting notes queued some with empty times)
are refused before anything is claimed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone, tzinfo
from email.utils import getaddresses
from typing import Any, Iterable, Mapping
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

CALENDAR_CREATE = "calendar.create"
DEFAULT_MINUTES = 30
MAX_GUESTS = 10
MAX_DAYS_AHEAD = 90
MAX_HOURS = 8
MAX_TITLE = 120
# The invite note is read aloud in full before any yes, so it stays short.
MAX_NOTE = 300

_ADDRESS = re.compile(r"^[A-Za-z0-9._%+'-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$")
_AUTOMATED = re.compile(
    r"(^|[._+-])(no-?reply|do-?not-?reply|notifications?|mailer-daemon|"
    r"bounces?|alerts?|support|billing|info|news(letter)?|updates?)([._+-]|@|$)",
    re.I,
)
_SPELL_WORDS = {".": "dot", "-": "dash", "_": "underscore", "+": "plus", "'": "apostrophe"}


class InviteRefused(ValueError):
    """A proposal the call must not queue; the message is spoken as is."""


@dataclass
class Guest:
    address: str
    name: str = ""

    def as_dict(self) -> dict[str, str]:
        return {"address": self.address, "name": self.name}


@dataclass
class GuestMatch:
    name: str
    address: str
    seen: int = 1


@dataclass
class InvitePlan:
    title: str
    start: datetime
    end: datetime
    timezone: str
    guests: list[Guest] = field(default_factory=list)
    location: str = ""
    description: str = ""
    vendor: str = "Google"
    video: bool = True

    @property
    def meet(self) -> bool:
        # A Meet link only on Google, only with guests, only when no
        # place was named (an on-site meeting must not carry one).
        return self.video and bool(self.guests) and not self.location

    def payload(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "timezone": self.timezone,
            "attendees": [g.address for g in self.guests],
            "guests": [g.as_dict() for g in self.guests],
            "location": self.location,
            "description": self.description,
            "meet": self.meet,
            "vendor": self.vendor,
        }

    def summary(self) -> str:
        if not self.guests:
            return f"Add to calendar: {self.title}"
        first = self.guests[0].name or self.guests[0].address
        more = f" and {len(self.guests) - 1} more" if len(self.guests) > 1 else ""
        return f"Invite {first}{more}: {self.title}"


# -- addresses --------------------------------------------------------------


def valid_address(value: Any) -> bool:
    return bool(_ADDRESS.match(str(value or "").strip()))


def spell_address(address: str) -> str:
    """'dana.r@ruizbuilders.com' -> 'd a n a dot r, at ruizbuilders dot com'.

    The part before the @ is spelled letter by letter (that is where a
    misheard address goes wrong); the domain is read as words.
    """
    address = (address or "").strip().lower()
    local, _, domain = address.partition("@")
    letters = " ".join(_SPELL_WORDS.get(ch, ch) for ch in local)
    spoken_domain = " dot ".join(part for part in domain.split(".") if part)
    return f"{letters}, at {spoken_domain}"


# -- time -------------------------------------------------------------------


def _zone(name: str | None, fallback: tzinfo) -> tzinfo:
    if name:
        try:
            return ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError):
            pass
    return fallback


def parse_local(value: Any, tz: tzinfo) -> datetime:
    """An ISO date-time; a naive one is the owner's local time."""
    text = str(value or "").strip()
    if not text or "T" not in text:
        raise InviteRefused(
            "I need a day and a time for the meeting, like tomorrow at 2 PM."
        )
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        moment = datetime.fromisoformat(text)
    except ValueError as exc:
        raise InviteRefused(
            "I didn't catch the time. Say the day and the time again."
        ) from exc
    if moment.tzinfo is None:
        local = moment.replace(tzinfo=tz)
        # A time skipped when the clocks go forward does not survive the
        # round trip through UTC; booking it would land an hour off.
        if local.astimezone(timezone.utc).astimezone(tz).replace(tzinfo=None) != moment:
            raise InviteRefused(
                "That time doesn't exist that day because the clocks change. "
                "Pick another time."
            )
        moment = local
    return moment.astimezone(tz)


def plan_invite(
    *,
    title: Any,
    start: Any,
    end: Any = None,
    minutes: Any = None,
    guests: Iterable[Any] = (),
    location: Any = "",
    description: Any = "",
    tz: tzinfo,
    now: datetime,
    vendor: str = "Google",
    video: bool = True,
) -> InvitePlan:
    """Check one proposed invite; raise :class:`InviteRefused` to speak."""
    clean_title = " ".join(str(title or "").split())[:MAX_TITLE]
    if not clean_title:
        raise InviteRefused("What should I call the meeting?")
    begins = parse_local(start, tz)
    if end not in (None, ""):
        ends = parse_local(end, tz)
    else:
        try:
            length = int(minutes) if minutes not in (None, "") else DEFAULT_MINUTES
        except (TypeError, ValueError):
            length = DEFAULT_MINUTES
        ends = begins + timedelta(minutes=length)
    if ends <= begins:
        raise InviteRefused("The meeting has to end after it starts.")
    if ends - begins > timedelta(hours=MAX_HOURS):
        raise InviteRefused("I can only book meetings up to eight hours long.")
    if begins <= now:
        raise InviteRefused("That time has already passed. Pick a time later than now.")
    if begins - now > timedelta(days=MAX_DAYS_AHEAD):
        raise InviteRefused("I can only book up to about three months ahead.")

    clean: list[Guest] = []
    seen: set[str] = set()
    for raw in guests or ():
        if isinstance(raw, Mapping):
            address = str(raw.get("address") or raw.get("email") or "").strip().lower()
            name = " ".join(str(raw.get("name") or "").split())
        else:
            address, name = str(raw or "").strip().lower(), ""
        if not address:
            continue
        if not valid_address(address):
            raise InviteRefused(
                "One of the guest addresses doesn't look right, so I haven't "
                "set anything up. Check it in the app."
            )
        if address in seen:
            continue
        seen.add(address)
        clean.append(Guest(address=address, name="" if "@" in name else name))
    if len(clean) > MAX_GUESTS:
        raise InviteRefused(f"I can invite at most {MAX_GUESTS} people to one meeting.")

    clean_note = " ".join(str(description or "").split())
    if len(clean_note) > MAX_NOTE:
        raise InviteRefused(
            "That note is too long to read back on a call. Keep it to a "
            "sentence or two, or add it in the app."
        )
    zone_name = getattr(tz, "key", None) or str(tz)
    return InvitePlan(
        title=clean_title,
        start=begins,
        end=ends,
        timezone=zone_name,
        guests=clean,
        location=" ".join(str(location or "").split())[:200],
        description=clean_note,
        vendor=vendor,
        video=video,
    )


def payload_problem(payload: Mapping[str, Any]) -> str | None:
    """Why a stored calendar.create payload cannot run, or None.

    Checked before anything is claimed: an item meeting notes queued
    with no time is refused here, never sent to the provider.
    """
    if not str(payload.get("title") or payload.get("summary") or "").strip():
        return "it has no title"
    for key in ("start", "end"):
        text = str(payload.get(key) or "").strip()
        if "T" not in text:
            return "it has no time set"
        try:
            moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return "its time could not be read"
        if moment.tzinfo is None:
            return "its time has no timezone"
    attendees = payload.get("attendees") or []
    if not isinstance(attendees, list) or not all(valid_address(a) for a in attendees):
        return "a guest address is not valid"
    if len(attendees) > MAX_GUESTS:
        return "it has too many guests"
    return None


# -- speaking and showing ---------------------------------------------------


def _spoken_clock(moment: datetime) -> str:
    hour = moment.hour % 12 or 12
    return f"{hour}:{moment.minute:02d}" if moment.minute else f"{hour}"


def _meridiem(moment: datetime) -> str:
    return "AM" if moment.hour < 12 else "PM"


def spoken_when(start: datetime, end: datetime, now: datetime) -> str:
    """'tomorrow, Thursday, December 4, from 2 to 2:30 PM'."""
    start_local = start
    end_local = end.astimezone(start.tzinfo)
    today = now.astimezone(start.tzinfo).date()
    delta = (start_local.date() - today).days
    date_words = f"{start_local.strftime('%A')}, {start_local.strftime('%B')} {start_local.day}"
    if delta == 0:
        day = f"today, {date_words}"
    elif delta == 1:
        day = f"tomorrow, {date_words}"
    else:
        # The full date always follows, so "this Tuesday" (ambiguous
        # on a Thursday) is never needed.
        day = date_words
    if _meridiem(start_local) == _meridiem(end_local) and start_local.date() == end_local.date():
        span = f"from {_spoken_clock(start_local)} to {_spoken_clock(end_local)} {_meridiem(end_local)}"
    else:
        span = (
            f"from {_spoken_clock(start_local)} {_meridiem(start_local)} "
            f"to {_spoken_clock(end_local)} {_meridiem(end_local)}"
        )
    return f"{day}, {span}"


def _stored_times(
    payload: Mapping[str, Any], tz: tzinfo | None = None
) -> tuple[datetime, datetime] | None:
    """The payload's times in its own zone, else the owner's zone the
    caller passes, else UTC (named as such on the card) — never the
    server's local zone."""
    if payload_problem(payload) is not None:
        return None
    tz = _zone(str(payload.get("timezone") or ""), tz or timezone.utc)
    start = datetime.fromisoformat(str(payload["start"]).replace("Z", "+00:00")).astimezone(tz)
    end = datetime.fromisoformat(str(payload["end"]).replace("Z", "+00:00")).astimezone(tz)
    return start, end


def _guests(payload: Mapping[str, Any]) -> list[Guest]:
    named = {
        str(g.get("address") or "").lower(): str(g.get("name") or "")
        for g in payload.get("guests") or []
        if isinstance(g, Mapping)
    }
    return [
        Guest(address=str(a).lower(), name=named.get(str(a).lower(), ""))
        for a in payload.get("attendees") or []
    ]


def _vendor(payload: Mapping[str, Any], vendor: str | None) -> str:
    return str(payload.get("vendor") or vendor or "Google")


def readback(
    payload: Mapping[str, Any],
    now: datetime,
    tz: tzinfo | None = None,
    vendor: str | None = None,
) -> str:
    """The hard read-back line for one calendar.create payload: title,
    day and time, place, video, the note in full, and every guest
    address spelled out. Nothing goes to a guest that was not said."""
    title = str(payload.get("title") or payload.get("summary") or "").strip()
    times = _stored_times(payload, tz)
    if times is None:
        problem = payload_problem(payload) or "it is incomplete"
        return (
            f"This calendar item, '{title or 'untitled'}', can't be booked "
            f"because {problem}. Cancel it and ask me to set it up again."
        )
    start, end = times
    location = str(payload.get("location") or "").strip()
    place = f", at {location}" if location else ""
    if payload.get("meet"):
        place += ", with a Google Meet link"
    line = (
        f"To confirm: I'll put '{title}' on your calendar "
        f"{spoken_when(start, end, now)}{place}."
    )
    note = str(payload.get("description") or "").strip()
    if note:
        line += f" The note on the invite says: {note}"
        if note[-1] not in ".!?":
            line += '.'
    guests = _guests(payload)
    if guests:
        spoken = [
            f"{g.name}: {spell_address(g.address)}" if g.name else spell_address(g.address)
            for g in guests
        ]
        line += f" {_vendor(payload, vendor)} will email an invite to " + "; and ".join(spoken) + "."
    else:
        line += " No one else is invited."
    return line + " Say yes to go ahead."


def _span(start: datetime, end: datetime) -> str:
    return spoken_when(start, end, start).split(", from ", 1)[-1]


def readback_marks(payload: Mapping[str, Any], tz: tzinfo | None = None) -> list[str]:
    """What a spoken turn must carry to count as this invite's read-back:
    the title, the date, the time span, the place, the note, and every
    guest address as spelled out. An item that cannot run has no marks,
    so it can never be approved on a call."""
    times = _stored_times(payload, tz)
    if times is None:
        return []
    title = str(payload.get("title") or payload.get("summary") or "").strip()
    start, end = times
    marks = [
        title,
        f"{start.strftime('%B')} {start.day},",
        "from " + _span(start, end),
        str(payload.get("location") or "").strip(),
        str(payload.get("description") or "").strip().rstrip(".!?"),
    ]
    marks.extend(spell_address(g.address) for g in _guests(payload))
    return [m for m in marks if m]


def marks_spoken(marks: Iterable[str], text: str) -> bool:
    """Every mark appears in the spoken text (case and spacing aside)."""
    marks = list(marks)
    if not marks:
        return False
    spoken = " ".join(str(text or "").lower().split())
    return all(" ".join(m.lower().split()) in spoken for m in marks)


def when_label(payload: Mapping[str, Any], tz: tzinfo | None = None) -> str:
    """'Thu, Dec 4 · 2:00–2:30 PM ET' for the app card, '' if unreadable."""
    times = _stored_times(payload, tz)
    if times is None:
        return ""
    start, end = times

    def clock(m: datetime) -> str:
        return f"{m.hour % 12 or 12}:{m.minute:02d}"

    if _meridiem(start) == _meridiem(end) and start.date() == end.date():
        span = f"{clock(start)}–{clock(end)} {_meridiem(end)}"
    else:
        span = f"{clock(start)} {_meridiem(start)}–{clock(end)} {_meridiem(end)}"
    zone = start.strftime("%Z")
    if zone in ("UTC", "+00", "-00"):
        zone = "UTC"
    elif zone[:1] in ("+", "-"):
        # Zones with no letter abbreviation (Asia/Singapore is "+08").
        sign, digits = zone[0], zone[1:]
        hours, minutes = int(digits[:2] or 0), digits[2:4]
        zone = f"UTC{sign}{hours}" + (f":{minutes}" if minutes and minutes != "00" else "")
    if len(zone) == 3 and zone[0] in "ECMP" and zone[1] in "SD" and zone[2] == "T":
        zone = zone[0] + "T"  # EST/EDT -> ET, like the rest of the app
    day = f"{start.strftime('%a')}, {start.strftime('%b')} {start.day}"
    return f"{day} · {span} {zone}".strip()


def card_fields(payload: Mapping[str, Any], tz: tzinfo | None = None) -> dict[str, Any]:
    """What the app's approval card shows for a calendar item."""
    problem = payload_problem(payload)
    return {
        "kind": "calendar",
        "when": when_label(payload, tz),
        "guests": [g.as_dict() for g in _guests(payload)],
        "location": str(payload.get("location") or ""),
        "description": str(payload.get("description") or ""),
        "video": "Google Meet" if payload.get("meet") and problem is None else "",
        "problem": problem or "",
    }


# -- looking a guest up from mail ------------------------------------------


def _name_tokens(name: str) -> list[str]:
    return [t for t in re.split(r"[^a-z']+", name.lower()) if len(t) >= 2]


def safe_query_name(name: Any) -> str:
    """Letters, spaces, apostrophes and hyphens only: no search operators."""
    cleaned = re.sub(r"[^A-Za-z' -]+", " ", str(name or ""))
    words = [w.strip("-'") for w in cleaned.split()]
    return " ".join(w for w in words if w)[:40]


def find_guests(
    name: str,
    messages: Iterable[Mapping[str, Any]],
    *,
    exclude: Iterable[str] = (),
) -> list[GuestMatch]:
    """People in these messages whose name matches every spoken token.

    Matches the display name first; an address only counts by its own
    local part ('dana.ruiz@'), never by domain. Automated senders and
    the owner's own addresses are skipped. Most-seen first.
    """
    tokens = _name_tokens(name)
    if not tokens:
        return []
    skip = {str(a).strip().lower() for a in exclude if a}
    found: dict[str, GuestMatch] = {}
    for message in messages:
        headers = []
        for key in ("from", "sender", "to", "cc"):
            value = message.get(key)
            if isinstance(value, (list, tuple)):
                headers.extend(str(v) for v in value)
            elif value:
                headers.append(str(value))
        for display, address in getaddresses(headers):
            address = address.strip().lower()
            if not valid_address(address) or address in skip or _AUTOMATED.search(address):
                continue
            display = " ".join(display.strip().strip('"').split())
            if "@" in display:
                display = ""
            haystack = _name_tokens(display) or _name_tokens(address.split("@", 1)[0])
            if not all(any(h.startswith(t) for h in haystack) for t in tokens):
                continue
            match = found.get(address)
            if match is None:
                found[address] = GuestMatch(name=display, address=address)
            else:
                match.seen += 1
                if display and not match.name:
                    match.name = display
    return sorted(found.values(), key=lambda m: (-m.seen, m.address))


__all__ = [
    "CALENDAR_CREATE",
    "Guest",
    "GuestMatch",
    "InvitePlan",
    "InviteRefused",
    "card_fields",
    "find_guests",
    "payload_problem",
    "plan_invite",
    "marks_spoken",
    "readback",
    "readback_marks",
    "safe_query_name",
    "spell_address",
    "spoken_when",
    "valid_address",
    "when_label",
]
