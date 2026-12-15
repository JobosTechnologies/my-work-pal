"""The owner's morning brief, in plain sentences (WP57a).

The call used to read the engine's 8-section report ("System health:
ok.", "4 mail, 2 calendar, 0 urgent", "email classified: 3"). That
is operator telemetry; an owner cannot act on it. This module builds
what an owner can act on, from the records the daily briefing already
collects, with fixed templates (no model, nothing invented):

    Good morning, Sam. Here's your Wednesday.
    At 2 PM you're meeting Dana Ruiz about the Q1 quote. Your latest
    thread with Dana: quote follow up.
    Two emails need a reply: Lee Park about the lease, and ...
    Patel Gems owes you $1,200, 15 days late.
    The sales tax filing is due Friday.
    Two things are waiting for your OK.
    If you do one thing today: chase Patel Gems for $1,200.

Order and caps follow the product review: a problem that makes the
brief incomplete comes right after the greeting; minor notices come
last; the spoken brief is capped near 110 words and the rest is "in
your app". Times and dates are in the owner's timezone. Email bodies
are never read; subjects are cleaned to a short topic.

``build`` is pure (inputs in, sentences out). ``build_for_workspace``
gathers the inputs: one ``daily_briefing.collect`` plus the core-five
local reads. ``write_today`` stores the result for the app (WP57b).
"""
from __future__ import annotations

import json
import logging
import os
import time
import re
from datetime import date, datetime, timezone
from email.utils import parseaddr
from pathlib import Path
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

logger = logging.getLogger("mwp_voice.owner_brief")

BRIEF_FILE = "brief_today.json"
DEFAULT_TZ = "America/New_York"
SPOKEN_WORD_CAP = 110
CAP_MEETINGS = 3
CAP_REPLIES = 3
CAP_INVOICES = 2
CAP_DEADLINES = 2
CAP_LEADS = 2
CAP_TASKS = 2
NOTHING = "Nothing needs you today. Enjoy it."
# WP84: when a read failed, "nothing needs you" would be a false clear
# plate; the brief says only what it could see.
NOTHING_PARTIAL = "Nothing else I could see needs you today."
UNAVAILABLE = (
    "I couldn't put your brief together this morning. Anything waiting "
    "for your OK is still in the app."
)

_NUMBER_WORDS = (
    "zero one two three four five six seven eight nine ten".split()
)
_AUTOMATED = re.compile(
    r"(no-?reply|do-?not-?reply|mailer-daemon|notifications?@|alerts?@|"
    r"postmaster@|bounce|news(letter)?s?@|hello@|team@|marketing@|"
    r"updates?@|promo(tions)?@|offers?@|deals@|digest@|info@)",
    re.IGNORECASE,
)
# Gmail's own sorting: mail filed under these tabs never needs a reply.
_BULK_LABELS = {
    "CATEGORY_PROMOTIONS", "CATEGORY_SOCIAL", "CATEGORY_UPDATES", "CATEGORY_FORUMS",
}
_EMPTY_SUBJECTS = {"(no subject)", "no subject", "(none)"}
_PREFIX = re.compile(r"^\s*((re|fw|fwd|aw|sv|tr)\s*:|\[[^\]]*\])\s*", re.IGNORECASE)


# -- speaking helpers -------------------------------------------------------------


def count_word(n: int) -> str:
    """Counts of ten or fewer as words, larger as digits."""
    return _NUMBER_WORDS[n] if 0 <= n <= 10 else str(n)


def _cap(text: str) -> str:
    return text[:1].upper() + text[1:] if text else text


def spoken_time(moment: datetime) -> str:
    """'2 PM', '2:30 PM'."""
    hour = moment.hour % 12 or 12
    suffix = "AM" if moment.hour < 12 else "PM"
    if moment.minute:
        return f"{hour}:{moment.minute:02d} {suffix}"
    return f"{hour} {suffix}"


def relative_day(day: date, today: date) -> str:
    """'today', 'tomorrow', 'yesterday', a weekday within six days,
    else 'December 12'."""
    delta = (day - today).days
    if delta == 0:
        return "today"
    if delta == 1:
        return "tomorrow"
    if delta == -1:
        return "yesterday"
    if 0 < delta <= 6:
        return day.strftime("%A")
    if -6 <= delta < 0:
        return f"last {day.strftime('%A')}"
    return f"{day.strftime('%B')} {day.day}"


def spoken_money(amount: Any, currency: str = "USD") -> str:
    """'$1,200'; cents only under $100; other currencies by code."""
    try:
        value = float(amount)
    except (TypeError, ValueError):
        return ""
    text = f"{value:,.2f}" if value < 100 and value != int(value) else f"{round(value):,}"
    code = (currency or "USD").upper()
    return f"${text}" if code == "USD" else f"{text} {code}"


def clean_topic(subject: Any, max_words: int = 6) -> str:
    """A subject as a short spoken topic: prefixes and ticket noise gone."""
    text = str(subject or "")
    if text.strip().lower() in _EMPTY_SUBJECTS:
        return ""
    previous = None
    while previous != text:
        previous = text
        text = _PREFIX.sub("", text)
    text = re.sub(r"[#_*<>|~`]+", " ", text)
    words = [
        w for w in text.split()
        if any(c.isalpha() for c in w) or "%" in w or "$" in w
    ]
    return " ".join(words[:max_words]).strip(" .,:;-")


def _join(items: Sequence[str]) -> str:
    items = [i for i in items if i]
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + ", and " + items[-1]


def soft_topic(topic: str, proper: set[str]) -> str:
    """Lowercase a topic's first word mid-sentence when it is a plain
    Title-case word ("Supplier call" -> "supplier call") and not a name
    the owner knows ("Patel invoice", "Q1 review" stay)."""
    if not topic:
        return topic
    first, _, rest = topic.partition(" ")
    plain = len(first) > 1 and first[0].isupper() and first[1:].islower() and first.isalpha()
    if not plain or first.lower() in proper:
        return topic
    return first.lower() + (" " + rest if rest else "")


def person_name(address: str, names: Mapping[str, str]) -> str:
    """A display name for an address: from mail headers seen, else a
    'first.last' local part, else empty (never an address read aloud)."""
    address = (address or "").strip().lower()
    if not address:
        return ""
    if names.get(address):
        return names[address]
    local = address.split("@", 1)[0]
    parts = [p for p in re.split(r"[._-]+", local) if p.isalpha()]
    if len(parts) >= 2:
        return " ".join(p.capitalize() for p in parts[:2])
    return ""


def sender_name(raw: Any) -> tuple[str, str]:
    """(display name, address) from a From header."""
    name, address = parseaddr(str(raw or ""))
    name = name.strip().strip('"')
    if "@" in name or name.lower() in ("unknown", "(unknown)"):
        name = ""
    address = address.strip().lower()
    if "@" not in address:
        address = ""  # "unknown" and the like: no sender to name or match
    return name, address


# -- inputs -----------------------------------------------------------------------


def owner_timezone(config: Any, env: Mapping[str, str] | None = None) -> ZoneInfo:
    """MWP_TIMEZONE (what the scheduler calls by), else config, else NY."""
    env = os.environ if env is None else env
    candidates = [(env.get("MWP_TIMEZONE") or "").strip()]
    delivery = config.get("delivery") if isinstance(config, Mapping) else None
    if isinstance(delivery, Mapping):
        candidates.append(str(delivery.get("timezone") or "").strip())
    candidates.append(DEFAULT_TZ)
    for name in candidates:
        if not name:
            continue
        try:
            return ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError):
            continue
    return ZoneInfo(DEFAULT_TZ)


def owner_first_name(config: Any, env: Mapping[str, str] | None = None) -> str:
    env = os.environ if env is None else env
    raw = (env.get("MWP_OWNER_NAME") or "").strip()
    if not raw and isinstance(config, Mapping):
        company = config.get("company")
        if isinstance(company, Mapping):
            raw = str(company.get("owner_name") or "").strip()
    return raw.split()[0] if raw else ""


def _parse_when(value: Any, tz: ZoneInfo) -> tuple[datetime | None, date | None]:
    """(local datetime, None) for a timed event; (None, day) all-day."""
    text = str(value or "").strip()
    if not text:
        return None, None
    if len(text) == 10:
        try:
            return None, date.fromisoformat(text)
        except ValueError:
            return None, None
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None, None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)  # Graph sends UTC
    return moment.astimezone(tz), None


def _source_items(briefing: Mapping[str, Any], name: str) -> list[Any]:
    sources = briefing.get("sources") if isinstance(briefing, Mapping) else None
    src = sources.get(name) if isinstance(sources, Mapping) else None
    if not isinstance(src, Mapping) or src.get("status") not in ("ok", "degraded"):
        return []
    items = src.get("items")
    return list(items) if isinstance(items, list) else []


def connection_problems(briefing: Mapping[str, Any]) -> dict[str, str]:
    """WP53 statuses straight from the briefing's sources."""
    sources = briefing.get("sources") if isinstance(briefing, Mapping) else None
    out: dict[str, str] = {}
    if not isinstance(sources, Mapping):
        return out
    for name, label in (("gmail", "email"), ("calendar", "calendar")):
        src = sources.get(name)
        status = src.get("status") if isinstance(src, Mapping) else None
        err = str((src.get("error") if isinstance(src, Mapping) else "") or "")
        if status == "unavailable" and "SCOPE_NOT_GRANTED" in err and "Google" in err:
            # WP84e: never granted, not "stopped working".
            out[label] = "no_access"
        elif status == "unavailable":
            out[label] = "reconnect"
        elif status == "failed":
            out[label] = "retry"
        elif isinstance(src, Mapping) and src.get("partial_failure"):
            # WP84: some searches failed: the brief may be missing items.
            out[label] = "partial"
    return out


# -- sections ---------------------------------------------------------------------


def _mail_messages(
    briefing: Mapping[str, Any], operator: str, sent_side: Any
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for entry in _source_items(briefing, "gmail"):
        if not isinstance(entry, Mapping):
            continue
        if sent_side(str(entry.get("name") or ""), str(entry.get("query") or ""), operator):
            continue
        for msg in entry.get("result") or []:
            if isinstance(msg, Mapping):
                out.append(dict(msg))
    return out


def _names_from_mail(messages: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    names: dict[str, str] = {}
    for msg in messages:
        name, address = sender_name(msg.get("sender") or msg.get("from"))
        if name and address and address not in names:
            names[address] = name
    return names


def replies_needed(
    messages: Sequence[Mapping[str, Any]], operator: str
) -> list[dict[str, str]]:
    """Inbound, human, one per thread, newest first."""
    seen: set[str] = set()
    out: list[tuple[str, dict[str, str]]] = []
    for msg in messages:
        name, address = sender_name(msg.get("sender") or msg.get("from"))
        if address == operator or (address and _AUTOMATED.search(address)):
            continue
        labels = {str(x) for x in (msg.get("labelIds") or msg.get("labels") or [])}
        if labels & _BULK_LABELS:
            continue
        if not address and not name:
            name = ""  # spoken as "someone"
        thread = str(msg.get("threadId") or msg.get("thread_id") or msg.get("id") or "")
        key = thread or f"{address}:{msg.get('subject')}"
        if key in seen:
            continue
        seen.add(key)
        # Never part of an address read aloud: no name is "someone".
        who = name or person_name(address, {}) or "someone"
        stamp = str(msg.get("date") or msg.get("messageTimestamp") or "")
        out.append(
            (stamp, {"name": who, "address": address, "topic": clean_topic(msg.get("subject"))})
        )
    out.sort(key=lambda pair: pair[0], reverse=True)
    return [item for _, item in out]


def meetings_today(
    briefing: Mapping[str, Any],
    tz: ZoneInfo,
    today: date,
    operator: str,
    names: Mapping[str, str],
) -> list[dict[str, Any]]:
    """Today's calendar, in the owner's timezone."""
    out: list[dict[str, Any]] = []
    for event in _source_items(briefing, "calendar"):
        if not isinstance(event, Mapping):
            continue
        if str(event.get("status") or "").lower() == "cancelled":
            continue
        start, all_day = _parse_when(event.get("start"), tz)
        day = start.date() if start else all_day
        if day != today:
            continue
        organizer = str(event.get("organizer") or "").lower()
        others = [
            str(a).lower() for a in event.get("attendees") or []
            if str(a).lower() not in (operator, "")
        ]
        if organizer and organizer != operator and organizer not in others:
            others.insert(0, organizer)
        people = [n for n in (person_name(a, names) for a in others) if n]
        named = [a for a in others if person_name(a, names)]
        out.append(
            {
                "start": start,
                "all_day": start is None,
                "title": clean_topic(event.get("title") or event.get("summary"), 8),
                "people": people,
                "addresses": named,
            }
        )
    out.sort(key=lambda m: (not m["all_day"], m["start"] or datetime.min.replace(tzinfo=tz)))
    return out


def _meeting_sentence(
    m: Mapping[str, Any],
    proper: set[str],
    owed: Mapping[str, Mapping[str, str]] | None = None,
) -> str:
    """'At 2 PM, Q1 quote review with Dana Ruiz.' plus, when a person in
    the meeting is owed a reply, 'You still owe Dana a reply about ...'."""
    who = m["people"][0] if m["people"] else ""
    if len(m["people"]) > 1:
        who = f"{who} and {count_word(len(m['people']) - 1)} more"
    topic = soft_topic(m["title"], proper)
    if m["all_day"]:
        head = f"All day today: {topic or 'an event'}"
        head += f", with {who}." if who else "."
    else:
        when = spoken_time(m["start"])
        if topic and who:
            head = f"At {when}, {topic} with {who}."
        elif who:
            head = f"At {when}, a meeting with {who}."
        else:
            head = f"At {when}, {topic or 'a meeting'}."
    for address in m.get("addresses") or []:
        reply = (owed or {}).get(address)
        if reply:
            first = reply["name"].split(" ")[0]
            about = soft_topic(reply["topic"], proper)
            head += f" You still owe {first} a reply" + (f" about {about}." if about else ".")
            break
    return head


def build(
    *,
    briefing: Mapping[str, Any] | None,
    details: Mapping[str, Any],
    now: datetime,
    tz: ZoneInfo,
    first_name: str = "",
    operator: str = "",
    connection_line: str | None = None,
    connection_spoken: str | None = None,
    minor_lines: Sequence[str] = (),
    sent_side: Any = None,
    meeting_lines: Sequence[str] = (),
    notes_offer: Mapping[str, Any] | None = None,
    app_lines: tuple[Sequence[str], Sequence[str]] = ((), ()),
) -> dict[str, Any]:
    """The brief as ordered sentences: spoken (capped) and full (app).

    WP71: ``meeting_lines`` (what came out of a meeting in the last
    day) open the brief, right after the greeting and any problem.
    """
    local = now.astimezone(tz)
    today = local.date()
    operator = (operator or "").lower()
    sent_side = sent_side or (lambda name, query, op: False)
    part = "morning" if local.hour < 12 else "afternoon" if local.hour < 17 else "evening"
    greeting = (
        f"Good {part}, {first_name}. Here's your {local.strftime('%A')}."
        if first_name
        else f"Good {part}. Here's your {local.strftime('%A')}."
    )
    if briefing is None:
        sentences = [greeting, UNAVAILABLE]
        return _result(local, tz, sentences, sentences)

    # WP67b: app lines that are for the screen only, never the call.
    app_only = [s for s in app_lines[1] if s not in set(app_lines[0])]
    details = _quickbooks_wins(details, getattr(app_lines, "covered", None))
    messages = _mail_messages(briefing, operator, sent_side)
    names = _names_from_mail(messages)
    sections: list[tuple[list[str], list[str]]] = []  # (spoken, full)
    section_capped: list[bool] = []  # a spoken list left items out

    proper = _proper_names(names, details)
    replies = replies_needed(messages, operator)
    by_address = {r["address"]: r for r in reversed(replies)}  # newest wins

    # WP71: what came out of yesterday's or today's meetings, first.
    if meeting_lines:
        sections.append((list(meeting_lines), list(meeting_lines)))

    # Meetings. A reply owed to someone you meet today rides that
    # meeting's line and leaves the replies list.
    meetings = meetings_today(briefing, tz, today, operator, names)
    # Only meetings that are spoken can carry a reply; a later one's
    # reply stays in the replies list so it is never lost.
    folded = {
        a for m in meetings[:CAP_MEETINGS] for a in (m.get("addresses") or [])[:1]
        if a in by_address
    }
    owed = {a: by_address[a] for a in folded}
    full = [_meeting_sentence(m, proper, owed) for m in meetings]
    spoken = [_meeting_sentence(m, proper, owed) for m in meetings[:CAP_MEETINGS]]
    section_capped.append(len(meetings) > CAP_MEETINGS)
    if len(meetings) > CAP_MEETINGS:
        more = len(meetings) - CAP_MEETINGS
        spoken.append(f"And {count_word(more)} more meeting{'s' if more > 1 else ''}.")
    # WP71: at most one offer a day to take notes in a meeting ahead.
    # Only the full brief carries it: the free-mode model (model_text)
    # and the app card can act on a yes. The scripted call cannot, so
    # it never hears the offer, and a yes there can't approve a queue
    # item by mistake.
    if notes_offer and (notes_offer.get("card") or notes_offer.get("sentence")):
        full.append(str(notes_offer.get("card") or notes_offer["sentence"]))
    sections.append((spoken, full))

    # Replies.
    replies = [r for r in replies if r["address"] not in folded]

    def _reply_line(items: Sequence[Mapping[str, str]], total: int) -> str:
        bits = [
            f"{r['name']} about {soft_topic(r['topic'], proper)}" if r["topic"] else r["name"]
            for r in items
        ]
        if total == 1:
            r = items[0]
            tail = f" about {soft_topic(r['topic'], proper)}" if r["topic"] else ""
            return f"{r['name']} is waiting on a reply{tail}."
        return f"{_cap(count_word(total))} emails need a reply: {_join(bits)}."

    if replies:
        section_capped.append(len(replies) > CAP_REPLIES)
        sections.append(
            ([_reply_line(replies[:CAP_REPLIES], len(replies))],
             [_reply_line(replies, len(replies))])
        )

    # Money: owed to the owner, then bills the owner owes.
    overdue = list((details.get("bookkeeper") or {}).get("overdue") or [])
    owed = sorted(
        (i for i in overdue if i.get("direction") != "received"),
        key=lambda i: -float(i.get("amount") or 0),
    )

    bills = sorted(
        (i for i in overdue if i.get("direction") == "received"),
        key=lambda i: -float(i.get("amount") or 0),
    )

    def _owed_line(items: Sequence[Mapping[str, Any]], total: int) -> str:
        def bit(i: Mapping[str, Any]) -> str:
            who = i.get("counterparty") or "A client"
            return f"{who}, {spoken_money(i.get('amount'), i.get('currency'))}, {_days(i.get('days_overdue'))} late"

        if total == 1:
            i = items[0]
            who = i.get("counterparty") or "A client"
            return (
                f"{who} owes you {spoken_money(i.get('amount'), i.get('currency'))}, "
                f"{_days(i.get('days_overdue'))} late."
            )
        return f"{_cap(count_word(total))} invoices are overdue: {_join([bit(i) for i in items])}."

    money_spoken: list[str] = []
    money_full: list[str] = []
    if owed:
        money_spoken.append(_owed_line(owed[:CAP_INVOICES], len(owed)))
        money_full.append(_owed_line(owed, len(owed)))
    for i, bill in enumerate(bills):
        line = (
            f"You owe {bill.get('counterparty') or 'a supplier'} "
            f"{spoken_money(bill.get('amount'), bill.get('currency'))}, "
            f"{_days(bill.get('days_overdue'))} late."
        )
        money_full.append(line)
        if i == 0:
            money_spoken.append(line)
    if money_full:
        section_capped.append(len(owed) > CAP_INVOICES or len(bills) > 1)
        sections.append((money_spoken, money_full))

    # WP67b: one line each from the owner's other apps (the reads the
    # business chose for the brief), after the inbox's own replies and
    # money, so they never push those off the call. Lines with nothing
    # to say, or that couldn't be trusted, are shown in the app only.
    if app_lines[0] or app_lines[1]:
        sections.append((list(app_lines[0]), list(app_lines[1])))

    # Leads that have gone quiet.
    stale = list((details.get("pipeline") or {}).get("stale") or [])
    # WP79a-2: when HubSpot named its quiet deals, a local quiet lead
    # whose client is in one of them isn't said again.
    hs_quiet = getattr(app_lines, "quiet_deals", None)
    if hs_quiet:
        stale = [d for d in stale if not any(
            str(d.get("client_name") or "").lower() in name
            for name in hs_quiet if str(d.get("client_name") or "").strip())]
    lead_lines = [
        f"{d.get('client_name')} hasn't heard from you in {_days(d.get('stale_days'))}."
        for d in stale
        if d.get("client_name") and isinstance(d.get("stale_days"), int)
    ]
    if lead_lines:
        section_capped.append(len(lead_lines) > CAP_LEADS)
        sections.append((lead_lines[:CAP_LEADS], lead_lines))

    # Deadlines: overdue, then due within seven days.
    dl = details.get("deadlines") or {}
    dl_lines: list[str] = []
    for d in dl.get("overdue") or []:
        due = _as_date(d.get("due_date"))
        when = relative_day(due, today) if due else "earlier"
        dl_lines.append(f"{_deadline_subject(d.get('name'), proper)} was due {when} and is still open.")
    for d in dl.get("due_soon") or []:
        due = _as_date(d.get("due_date"))
        if not due or (due - today).days > 7:
            continue
        dl_lines.append(f"{_deadline_subject(d.get('name'), proper)} is due {relative_day(due, today)}.")
    if dl_lines:
        section_capped.append(len(dl_lines) > CAP_DEADLINES)
        sections.append((dl_lines[:CAP_DEADLINES], dl_lines))

    # Tasks due today.
    tasks = [
        str(t.get("title") or "")
        for t in (details.get("todos") or {}).get("open") or []
        if t.get("due") == today.isoformat() and t.get("title")
    ]
    if tasks:
        def _task_line(items: Sequence[str]) -> str:
            return f"Due today: {_join(list(items))}."

        section_capped.append(len(tasks) > CAP_TASKS)
        sections.append(([_task_line(tasks[:CAP_TASKS])], [_task_line(tasks)]))

    # Approvals.
    waiting = len(details.get("queue") or [])
    line = None
    if waiting:
        line = (
            "One thing is waiting for your OK."
            if waiting == 1
            else f"{_cap(count_word(waiting))} things are waiting for your OK."
        )
        # The call walks the queue itself right after the brief, so
        # the count is for the app only.
        sections.append(([], [line]))
    waiting_line = line

    one, one_kind = one_thing_line(details, today)
    # A queue item as the one thing is what the call offers next
    # ("One thing needs you: ..."), so it is not said twice.
    spoken_one = one if one and one_kind != "queue" else None

    head = [greeting] + ([connection_line] if connection_line else [])
    # On the call there is nothing to tap: a spoken version may differ.
    spoken_head = [greeting] + (
        [connection_spoken or connection_line] if (connection_spoken or connection_line) else []
    )
    minor = [m for m in minor_lines if m]
    tail = ([spoken_one] if spoken_one else []) + minor
    full_sentences = head + [s for _, f in sections for s in f] + ([one] if one else []) + minor
    # A day whose only lines are app-only notes is still a quiet day.
    if not any(s not in app_only for _, f in sections for s in f) and not one:
        quiet = NOTHING_PARTIAL if connection_line else NOTHING
        return _result(local, tz, spoken_head + [quiet] + minor,
                       head + [quiet] + app_only + minor, app_only=app_only)
    extras = {"one_thing": one, "waiting_line": waiting_line, "app_only": app_only}
    if not any(s for s, _ in sections) and not spoken_one:
        # Only queue items need the owner; the call offers them next.
        return _result(local, tz, spoken_head + minor, full_sentences, **extras)

    spoken_sentences = list(spoken_head)
    budget = SPOKEN_WORD_CAP - _words(spoken_head) - _words(tail)
    trimmed = False
    for spoken, _full in sections:
        for sentence in spoken:
            if _words([sentence]) <= budget:
                spoken_sentences.append(sentence)
                budget -= _words([sentence])
            else:
                trimmed = True
    if trimmed or any(capped for capped in section_capped):
        spoken_sentences.append("The rest is in your app.")
    spoken_sentences.extend(tail)
    return _result(local, tz, spoken_sentences, full_sentences, **extras)


def _proper_names(names: Mapping[str, str], details: Mapping[str, Any]) -> set[str]:
    """Lowercased words the owner knows as names: people seen in mail,
    clients, suppliers, leads. Kept capitalized mid-sentence."""
    words: set[str] = set()
    sources = list(names.values())
    sources += [str(i.get("counterparty") or "") for i in (details.get("bookkeeper") or {}).get("overdue") or []]
    sources += [str(d.get("client_name") or "") for d in (details.get("pipeline") or {}).get("stale") or []]
    for text in sources:
        words.update(w.lower() for w in text.split() if w)
    return words


def _deadline_subject(name: Any, proper: set[str]) -> str:
    """'Your sales tax filing' — unless it starts with a known name."""
    text = str(name or "").strip()
    if not text:
        return "A deadline"
    first = text.split(" ", 1)[0]
    if first.lower() in proper or not (first[:1].isupper() and first[1:].islower()) and first[:1].isupper():
        return text
    return f"Your {soft_topic(text, proper)}"


def one_thing_line(
    details: Mapping[str, Any], today: date
) -> tuple[str | None, str | None]:
    """('If you do one thing today: ...', kind), from core_five's
    ONE_THING_RULE; (None, None) when nothing qualifies."""
    from .core_five import choose_one_thing

    bk = details.get("bookkeeper") or {}
    dl = details.get("deadlines") or {}
    todos = (details.get("todos") or {}).get("open") or []
    stale = (details.get("pipeline") or {}).get("stale") or []
    queue = details.get("queue") or []
    pick = choose_one_thing(
        deadlines_overdue=dl.get("overdue") or [],
        queue=queue,
        invoices_overdue=[i for i in bk.get("overdue") or [] if i.get("direction") != "received"],
        todos=todos,
        stale_deals=stale,
        deadlines_due_soon=dl.get("due_soon") or [],
    )
    if not pick:
        return None, None
    kind, ref = pick.get("kind"), str(pick.get("ref") or "")
    action = None
    if kind == "deadline":
        action = f"finish {soft_topic(ref, set())}" if ref else None
    elif kind == "queue":
        item = next((q for q in queue if str(q.get("id")) == ref), None)
        summary = clean_topic(item.get("summary"), 8) if item else ""
        action = f"give your OK or no on {summary}" if summary else "answer what's waiting for your OK"
    elif kind == "invoice":
        inv = next((i for i in bk.get("overdue") or [] if str(i.get("id")) == ref), None)
        if inv:
            who = inv.get("counterparty") or "your client"
            action = f"chase {who} for {spoken_money(inv.get('amount'), inv.get('currency'))}"
    elif kind == "todo":
        todo = next((t for t in todos if str(t.get("id")) == ref), None)
        action = str(todo.get("title")) if todo and todo.get("title") else None
    elif kind == "deal":
        deal = next((d for d in stale if str(d.get("id")) == ref), None)
        action = f"check in with {deal.get('client_name')}" if deal and deal.get("client_name") else None
    if not action:
        return None, None
    return f"If you do one thing today: {action}.", kind


def spoken_connection_line(
    problems: Mapping[str, str], alerted: Sequence[str] = ()
) -> str | None:
    """The WP53/58 alert for the ear: no address, nothing to tap."""
    reconnect = [k for k in ("email", "calendar") if problems.get(k) == "reconnect"]
    retry = [k for k in ("email", "calendar") if problems.get(k) == "retry"]
    partial = [k for k in ("email", "calendar") if problems.get(k) == "partial"]
    no_access = [k for k in ("email", "calendar") if problems.get(k) == "no_access"]
    parts: list[str] = []
    if no_access:
        them = "them" if len(no_access) > 1 else "it"
        told = all(k in alerted for k in no_access)
        parts.append(
            f"WorkPal doesn't have permission to read your {' or '.join(no_access)} "
            f"yet, so I've left {them} out. "
            + ("Our support team has been told." if told else "Open the app to let me in.")
        )
    if reconnect:
        what = " or ".join(reconnect)
        told = all(k in alerted for k in reconnect)
        parts.append(
            f"I couldn't read your {what} this morning, so this may be missing "
            "things. "
            + ("Our support team has been told." if told else "You can email support from the app.")
        )
    if retry:
        parts.append(
            f"I couldn't reach your {' or '.join(retry)} this morning, so this "
            "may be missing things. I'll try again tomorrow."
        )
    if partial:
        parts.append(
            f"I could only read part of your {' and '.join(partial)} this "
            "morning, so this may be missing things. I'll try again tomorrow."
        )
    return " ".join(parts) or None


def _days(n: Any) -> str:
    return f"{n} day" if str(n) == "1" else f"{n} days"


def _as_date(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def _words(sentences: Sequence[str]) -> int:
    return sum(len(s.split()) for s in sentences)


def _quickbooks_wins(details: Mapping[str, Any], covered: Any) -> Mapping[str, Any]:
    """WP79a: when QuickBooks answered, its figure wins for money owed to
    the owner. A local overdue invoice it covers (same number or same
    customer) is not said again, anywhere in the brief; one it doesn't is
    marked "not in QuickBooks yet". Bills the owner owes are untouched."""
    if covered is None:
        return details
    bk = details.get("bookkeeper") or {}

    def in_qb(i: Mapping[str, Any]) -> bool:
        number = str(i.get("number") or i.get("id") or "").lower()
        who = str(i.get("counterparty") or "").lower()
        return bool((number and number in covered.numbers) or (who and who in covered.customers))

    kept = []
    for i in bk.get("overdue") or []:
        if i.get("direction") == "received":
            kept.append(i)
        elif not in_qb(i):
            kept.append(dict(i, counterparty=f"{i.get('counterparty') or 'A client'} (not in QuickBooks yet)"))
    return dict(details, bookkeeper=dict(bk, overdue=kept))


def _result(
    local: datetime,
    tz: ZoneInfo,
    spoken: Sequence[str],
    full: Sequence[str],
    *,
    one_thing: str | None = None,
    waiting_line: str | None = None,
    app_only: Sequence[str] = (),
) -> dict[str, Any]:
    return {
        # WP67b: shown in the app, never said on a call (model_text).
        "app_only": list(app_only),
        "date": local.date().isoformat(),
        "built_at": local.isoformat(),
        "timezone": str(tz.key),
        "spoken": list(spoken),
        "sentences": list(full),
        # Structured for the app card (WP57b): its lead line, and the
        # waiting count its Needs you section already shows.
        "one_thing": one_thing,
        "waiting_line": waiting_line,
    }


def text(brief: Mapping[str, Any]) -> str:
    """The spoken brief as one paragraph for the scripted call."""
    return " ".join(brief.get("spoken") or [])


def model_text(brief: Mapping[str, Any]) -> str:
    """For the free-mode call model: the full brief, without the
    greeting (the model has already greeted the owner), including the
    waiting-approval count and the one thing, which the scripted call
    covers separately but the model must say itself."""
    app_only = set(brief.get("app_only") or [])
    sentences = [s for s in brief.get("sentences") or [] if s not in app_only]
    out = " ".join(sentences[1:] if sentences else [])
    offer = brief.get("notes_offer")
    if isinstance(offer, Mapping) and offer.get("meeting_id"):
        # WP71: for the model only, never to be read out.
        out += ("\n(Not to be read out: if the owner says yes to notes in "
                f"'{offer.get('title') or 'that meeting'}', call take_meeting_notes "
                f"with meeting id {offer['meeting_id']}. If they say no, call "
                "skip_meeting_notes with that id.)")
    return out


# -- the workspace ------------------------------------------------------------------


def enabled(env: Mapping[str, str] | None = None) -> bool:
    """MWP_OWNER_BRIEF=off switches the call back to the engine report."""
    env = os.environ if env is None else env
    return (env.get("MWP_OWNER_BRIEF") or "on").strip().lower() not in ("off", "0", "false", "no")


def record_read_health(
    root: str | Path, briefing: Mapping[str, Any], now: datetime, config: Any = None
) -> bool:
    """Record this read's mail and calendar outcome in the health record."""
    from . import daily_loop

    payload = {
        "sections": {
            "briefing": {
                "live": {"available": True, "sources": dict(briefing.get("sources") or {})}
            }
        }
    }
    return daily_loop._record_connection_health(
        daily_loop._load_core(), Path(root), payload, now, config
    )


def build_for_workspace(
    config: Any,
    config_path: str | Path,
    root: str | Path,
    *,
    now: datetime | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Collect once, read the local records, build. Never raises for a
    single failing source; a failed collect gives the plain fallback."""
    from . import core_five, hub_brief

    now = now or datetime.now(timezone.utc)
    tz = owner_timezone(config, env)
    today = now.astimezone(tz).date()
    root = Path(root)
    # WP67b: the reads for the brief start now and run while the rest
    # is collected; they get what time is left of their budget.
    started = time.monotonic()
    app_lines_result = hub_brief.start(config, root, now=now, tz=tz, env=env)

    briefing: Mapping[str, Any] | None
    sent_side = None
    operator = ""
    try:
        import daily_briefing

        briefing = daily_briefing.collect(str(config_path))
        sent_side = daily_briefing._is_sent_side_query
        operator = daily_briefing._operator_email(config) or ""
    except Exception as exc:
        # The type only: a provider message can carry paths or tokens.
        logger.warning("owner brief: collect failed (%s)", type(exc).__name__)
        briefing = None

    def _contained(fn: Any, fallback: Any) -> Any:
        try:
            return fn()
        except Exception as exc:
            logger.warning("owner brief: a local read failed (%s)", type(exc).__name__)
            return fallback

    details = {
        "bookkeeper": _contained(
            lambda: core_five.collect_bookkeeper_detail(config, root, today=today), {}
        ),
        "deadlines": _contained(
            lambda: core_five.collect_deadlines_detail(config, today=today), {}
        ),
        "pipeline": _contained(
            lambda: core_five.collect_pipeline_detail(config, today=today), {}
        ),
        "todos": _contained(lambda: core_five.collect_todos_detail(config, today=today), {}),
        "queue": _contained(lambda: core_five.collect_queue_candidates(config), []),
    }
    problems = connection_problems(briefing) if briefing else {}
    if briefing:
        # WP63: a read on a call is as real as the scheduled scan's. On
        # the first live call both reads failed, yet the health record
        # (and the app's reconnect prompt) still said all was well. The
        # call's outcome is recorded through the same path the daily
        # run uses: a failure is recorded (and support alerted once), a
        # good read clears a stale problem.
        _contained(lambda: record_read_health(root, briefing, now, config), None)
    alerted = _contained(lambda: core_five.recorded_support_alerts(root), [])
    connection_line = core_five.connection_alert_line(problems, alerted)
    connection_spoken = spoken_connection_line(problems, alerted)
    minor: list[str] = []
    pin_state = _contained(lambda: core_five._pin_store_state(root, now), "unreadable")
    if pin_state == "unreadable":
        # WP79e-1b-2b: not the lock's words; this doesn't clear on its own.
        from .pin_gate import STORE_PAUSED_SPOKEN

        minor.append(STORE_PAUSED_SPOKEN)
    elif pin_state == "locked":
        minor.append(
            "Call approvals are locked for now after several wrong PIN "
            "tries. The lock clears on its own."
        )
    from . import meeting_followup

    from providers.meeting_bot import meeting_notes_enabled

    meeting_lines = _contained(
        lambda: meeting_followup.brief_sentences(
            meeting_followup.recent_for_brief(root, now), tz)
        if meeting_notes_enabled() else [],
        [],
    )
    # WP79e-1: a routine's drafts still waiting open the brief too, so
    # the next call carries the run's notice.
    from . import routines

    if routines.on(env):
        meeting_lines = list(meeting_lines) + _contained(
            lambda: routines.brief_sentences(root, config, now, routines.business_tz(config)), [])
    notes_offer = _contained(
        lambda: meeting_followup.notes_offer(config, briefing, root, now, tz)
        if meeting_notes_enabled() and briefing else None,
        None,
    )
    app_lines = app_lines_result(hub_brief.BUDGET + 1.0 - (time.monotonic() - started))
    brief = build(
        meeting_lines=meeting_lines,
        notes_offer=notes_offer,
        app_lines=app_lines,
        briefing=briefing,
        details=details,
        now=now,
        tz=tz,
        first_name=owner_first_name(config, env),
        operator=operator,
        connection_line=connection_line,
        connection_spoken=connection_spoken,
        minor_lines=minor,
        sent_side=sent_side,
    )
    if notes_offer:
        brief["notes_offer"] = {"meeting_id": notes_offer["meeting_id"],
                                "title": notes_offer["title"]}
    return brief


def write_today(root: str | Path, brief: Mapping[str, Any]) -> None:
    """Store the brief for the app (owner's own data, worker volume),
    created owner-only and swapped in whole."""
    path = Path(root) / BRIEF_FILE
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    data = json.dumps(dict(brief), sort_keys=True).encode("utf-8")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def read_today(root: str | Path) -> dict[str, Any] | None:
    try:
        record = json.loads((Path(root) / BRIEF_FILE).read_text(encoding="utf-8"))
    except Exception:
        return None
    return record if isinstance(record, dict) else None


def app_view(
    record: Mapping[str, Any] | None,
    *,
    now: datetime | None = None,
    morning_time: str | None = None,
) -> dict[str, Any] | None:
    """What the app card shows (WP57b), judged in the brief's timezone.

    The greeting is left out (the card has its own heading). A brief
    from an earlier day is still shown, labelled with its day, with
    the next brief's time, so the app never passes old counts off as
    today's.
    """
    if not isinstance(record, Mapping):
        return None
    raw = record.get("sentences")
    if not isinstance(raw, (list, tuple)):
        return None
    # The call's "couldn't put your brief together" line is for the
    # ear; in the app it would read oddly, so it is not shown.
    sentences = [str(x) for x in raw if str(x).strip() and str(x) != UNAVAILABLE]
    if not sentences:
        return None
    try:
        tz = ZoneInfo(str(record.get("timezone") or DEFAULT_TZ))
    except (ZoneInfoNotFoundError, ValueError):
        tz = ZoneInfo(DEFAULT_TZ)
    try:
        built = datetime.fromisoformat(str(record.get("built_at"))).astimezone(tz)
    except (TypeError, ValueError):
        return None
    local_now = (now or datetime.now(timezone.utc)).astimezone(tz)
    today = local_now.date()
    # A clock running ahead never makes a brief "from tomorrow".
    if built > local_now:
        built = local_now
    is_today = built.date() == today
    when = spoken_time(built)
    label = (
        f"From your {when} call"
        if is_today
        else f"From {relative_day(built.date(), today)} at {when}"
    )
    next_brief = None
    if morning_time:
        try:
            hour, minute = (int(x) for x in str(morning_time).split(":", 1))
            at = local_now.replace(hour=hour, minute=minute, second=0, microsecond=0)
            day = "today" if at > local_now else "tomorrow"
            next_brief = f"{day} at {spoken_time(at)}"
        except ValueError:
            next_brief = None
    body = sentences[1:] if sentences[0].startswith("Good ") else sentences
    # The one thing leads the card; the waiting count is left to the
    # app's own Needs you section, which lists the items themselves.
    lead = record.get("one_thing")
    lead = str(lead) if isinstance(lead, str) and lead in body else None
    waiting = record.get("waiting_line")
    body = [b for b in body if b != lead and b != waiting]
    if not body and not lead:
        return None
    offer = record.get("notes_offer")
    return {
        "is_today": is_today,
        "label": label,
        "built_at": built.isoformat(),
        "lead": lead,
        "sentences": body,
        "next_brief": next_brief,
        "timezone": str(tz.key),
        # WP71: today's notes offer gets buttons on the card.
        "notes_offer": (
            {"meeting_id": str(offer.get("meeting_id")), "title": str(offer.get("title") or "")}
            if is_today and isinstance(offer, Mapping) and offer.get("meeting_id") else None
        ),
    }
