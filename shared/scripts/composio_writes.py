#!/usr/bin/env python3
"""WP79b: changes in the owner's connected apps, only after their yes.

Three writes, and nothing else ever runs (the reviewed list below):

- ``outlook.draft``: save an email draft in Outlook. It is not sent.
- ``hubspot.deal_update``: change one open deal's stage, amount or close
  date.
- ``quickbooks.send_invoice``: have QuickBooks email an unpaid invoice to
  the customer again. It reaches the customer, so it is high risk and
  needs the PIN.

Each one is planned here in code from the owner's words: the deal or
invoice is found by a read, never an id the model typed. It is then queued,
read back in full, and run only after the owner's yes, on the same gate
as an email (``foundation_bridge.execute`` → ``action_execution.run_approved``).

Before anything is claimed, the item is checked against the world again:
- the app is still connected on the account the approval names;
- the deal still has the values that were read back;
- the invoice is still unpaid, and still goes to the address that was
  read back.
If any of that changed, nothing runs. Inside the run, the guardrail's
single-use grant must allow the write. A failure after Composio was
called is never retried: the owner is asked to check the app first.

Off unless ``MWP_COMPOSIO_WRITES`` names the app (``outlook,hubspot,
quickbooks``), on top of ``MWP_COMPOSIO_APPS``.
"""
from __future__ import annotations

import logging
import os
import re
import sys
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Mapping

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

import composio_apps  # noqa: E402
import composio_reads as reads  # noqa: E402
from composio_bridge import _ID as _ACCOUNT_ID  # noqa: E402
from composio_bridge import ComposioClient, ComposioError  # noqa: E402

logger = logging.getLogger(__name__)

FLAG = "MWP_COMPOSIO_WRITES"
OUTLOOK_DRAFT = "outlook.draft"
DEAL_UPDATE = "hubspot.deal_update"
SEND_INVOICE = "quickbooks.send_invoice"
# WP79b-2: new records in HubSpot. Their own switch name, so they can stay
# off while deal changes are on (``MWP_COMPOSIO_WRITES=hubspot,hubspot_records``).
NOTE = "hubspot.note"
TASK = "hubspot.task"
NEW_CONTACT = "hubspot.contact_create"
NEW_DEAL = "hubspot.deal_create"
RECORD_TYPES = (NOTE, TASK, NEW_CONTACT, NEW_DEAL)
RECORDS_SWITCH = "hubspot_records"
WRITE_TYPES = (OUTLOOK_DRAFT, DEAL_UPDATE, SEND_INVOICE) + RECORD_TYPES
APP_OF = {OUTLOOK_DRAFT: "outlook", DEAL_UPDATE: "hubspot", SEND_INVOICE: "quickbooks",
          **{t: "hubspot" for t in RECORD_TYPES}}

# The one Composio tool each write runs, at the version it was written against.
TOOLS = {
    OUTLOOK_DRAFT: ("OUTLOOK_CREATE_DRAFT", reads.OUTLOOK_VERSION),
    DEAL_UPDATE: ("HUBSPOT_UPDATE_DEAL", reads.HUBSPOT_VERSION),
    SEND_INVOICE: ("QUICKBOOKS_SEND_INVOICE", reads.QUICKBOOKS_VERSION),
    NOTE: ("HUBSPOT_CREATE_NOTE", reads.HUBSPOT_VERSION),
    TASK: ("HUBSPOT_CREATE_TASK", reads.HUBSPOT_VERSION),
    NEW_CONTACT: ("HUBSPOT_CREATE_CONTACT", reads.HUBSPOT_VERSION),
    NEW_DEAL: ("HUBSPOT_CREATE_DEAL", reads.HUBSPOT_VERSION),
}
# A note or task is linked to its deal by a second call, under the same
# approval: Composio documents this tool's arguments, not the create
# tools' ``associations`` item shape.
LINK_TOOL = ("HUBSPOT_CREATE_DEFAULT_ASSOCIATION", reads.HUBSPOT_VERSION)
_LINK_FROM = {NOTE: "notes", TASK: "tasks"}

# The exact payloads queued here; anything else is not ours to run.
_KEYS = {
    OUTLOOK_DRAFT: {"account", "to", "subject", "body"},
    DEAL_UPDATE: {"account", "deal_id", "deal_name", "changes", "currency", "stage_names"},
    NOTE: {"account", "deal_id", "deal_name", "body"},
    TASK: {"account", "deal_id", "deal_name", "subject", "due", "due_at"},
    NEW_CONTACT: {"account", "email", "firstname", "lastname", "company", "phone"},
    NEW_DEAL: {"account", "dealname", "amount", "closedate", "pipeline", "dealstage",
               "stage_name"},
    SEND_INVOICE: {"account", "invoice_id", "number", "customer", "balance", "currency",
                   "due", "send_to"},
}

MAX_SUBJECT = 150
MAX_BODY = 1500          # read back in full on a call
MAX_NAME = 80
_EMAIL = re.compile(r"^[A-Za-z0-9._%+'-]{1,64}@[A-Za-z0-9.-]{1,190}\.[A-Za-z]{2,24}$")
_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

# HubSpot's default sales pipeline: internal id → the name the owner sees.
# Any other stage is read from the owner's own pipelines (WP79b-2).
STAGES = {
    "appointmentscheduled": "Appointment scheduled",
    "qualifiedtobuy": "Qualified to buy",
    "presentationscheduled": "Presentation scheduled",
    "decisionmakerboughtin": "Decision maker bought in",
    "contractsent": "Contract sent",
    "closedwon": "Closed won",
    "closedlost": "Closed lost",
}
_FIELD_WORDS = {"dealstage": "stage", "amount": "amount", "closedate": "close date"}


class WriteRefused(ValueError):
    """Nothing was queued (or run); the message is safe to say to the owner."""


# -- the switch -----------------------------------------------------------------------------


def apps_on(env: Mapping[str, str] | None = None) -> frozenset[str]:
    """The apps whose writes are switched on. Named one by one, so the
    customer-facing invoice email can stay off on its own."""
    env = os.environ if env is None else env
    if not composio_apps.enabled(env):
        return frozenset()
    return frozenset(n for n in _switch_names(env) if n in composio_apps.APPS)


def _switch_names(env: Mapping[str, str]) -> set[str]:
    return {n.strip().lower() for n in str(env.get(FLAG, "") or "").split(",")}


def type_on(action_type: str, env: Mapping[str, str] | None = None) -> bool:
    """Is this one write switched on? New HubSpot records need their own name too."""
    env = os.environ if env is None else env
    app = APP_OF.get(action_type)
    if app is None or app not in apps_on(env):
        return False
    return action_type not in RECORD_TYPES or RECORDS_SWITCH in _switch_names(env)


def available(root: Path | None, action_type: str, env: Mapping[str, str] | None = None) -> bool:
    """Can this write be offered for this business right now?"""
    app = APP_OF.get(action_type)
    if root is None or app is None or not type_on(action_type, env):
        return False
    return composio_apps.connected_account(Path(root), composio_apps.APPS[app]) is not None


def offered(root: Path | None, env: Mapping[str, str] | None = None) -> tuple[str, ...]:
    return tuple(t for t in WRITE_TYPES if available(root, t, env))


# -- small helpers --------------------------------------------------------------------------


def _one_line(text: Any, limit: int) -> str:
    clean = re.sub(r"\s+", " ", str(text or "")).strip()
    return "".join(ch for ch in clean if ch.isprintable())[:limit].strip()


def _long_day(d: date) -> str:
    return f"{d.strftime('%B')} {d.day}"


def _week_day(d: date) -> str:
    return f"{d.strftime('%A')}, {d.strftime('%B')} {d.day}"


def _norm(text: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(text or "").lower())


def _record(root: Path, app_key: str) -> dict[str, Any]:
    record = composio_apps.read_record(Path(root), composio_apps.APPS[app_key])
    if record is None:
        raise WriteRefused(f"{composio_apps.APPS[app_key].label} isn't connected.")
    return record


def _client(root: Path, app_key: str, env: Mapping[str, str] | None, http: Any,
            account: str | None = None) -> tuple[Any, Mapping[str, Any]]:
    """The client and this business's saved connection; nothing is sent yet.

    Any problem here (no key, no connection, a reconnect) happens before
    Composio is called, so it can be reported as "nothing happened"."""
    record = _record(root, app_key)
    if account is not None and str(record["connected_account_id"]) != account:
        raise WriteRefused(f"{composio_apps.APPS[app_key].label} was reconnected since this was "
                           "set up.")
    try:
        client = ComposioClient.from_env(os.environ if env is None else env, http=http)
    except ComposioError:
        raise WriteRefused("the connection service isn't set up on this service.") from None
    return client, record


def _tool(root: Path, app_key: str, slug: str, version: str, arguments: Mapping[str, Any],
          env: Mapping[str, str] | None, http: Any, account: str | None = None) -> Any:
    """One Composio call for this business, on its saved connection."""
    client, record = _client(root, app_key, env, http, account)
    return client.execute_tool(slug, str(record["connected_account_id"]),
                               str(record.get("user_id") or ""), arguments, version)


def _read(root: Path, app_key: str, slug: str, version: str, arguments: Mapping[str, Any],
          env: Mapping[str, str] | None, http: Any, account: str | None = None) -> Any:
    """A read made while planning or re-checking: any failure is a refusal."""
    label = composio_apps.APPS[app_key].label
    try:
        return _tool(root, app_key, slug, version, arguments, env, http, account)
    except ComposioError as exc:
        logger.warning("app writes: %s read failed (%s)", app_key, str(exc).split(":", 1)[0][:30])
        raise WriteRefused(f"I couldn't reach {label} just now.") from None


# -- Outlook: a draft -----------------------------------------------------------------------


def plan_outlook_draft(root: Path, to: Any, subject: Any, body: Any) -> dict[str, Any]:
    record = _record(root, "outlook")
    address = str(to or "").strip()
    if not _EMAIL.match(address):
        raise WriteRefused("I need one exact email address for the draft. Look the person up "
                           "first; never guess one.")
    clean_subject = _one_line(subject, MAX_SUBJECT)
    text = str(body or "").strip()
    if not clean_subject:
        raise WriteRefused("the draft needs a subject.")
    if not text:
        raise WriteRefused("the draft needs something in it.")
    if len(text) > MAX_BODY:
        raise WriteRefused("that is too long to read back on a call. Keep it short; you can add "
                           "more in Outlook.")
    return {"account": str(record["connected_account_id"]), "to": address,
            "subject": clean_subject, "body": text}


# -- HubSpot: a deal's stage, amount or close date --------------------------------------------

_DEAL_FIELDS = ["dealname", "amount", "dealstage", "closedate", "deal_currency_code",
                "hs_is_closed", "pipeline"]
_PIPELINES_TOOL = reads.PIPELINES_TOOL


def pipelines(root: Path, env: Mapping[str, str] | None = None, http: Any = None,
              account: str | None = None) -> dict[str, tuple[str, list[tuple[str, str]]]]:
    """The owner's deal pipelines: id → (name, [(stage id, stage name)] in order).

    HubSpot's own shape (results[] of {id, label, stages[]}); anything else
    is a refusal, logging key names only."""
    data = _read(root, "hubspot", _PIPELINES_TOOL, reads.HUBSPOT_VERSION,
                 {"objectType": "deals"}, env, http, account)
    try:
        return reads.parse_pipelines(data)   # a fresh read, never the reads' cache
    except reads.ReadFailed:
        raise WriteRefused("I couldn't read your HubSpot stages just now.") from None


def _stage_in(stages: list[tuple[str, str]], words: Any) -> tuple[str, str]:
    """The stage the owner named, by its name, among one pipeline's stages."""
    key = _norm(words)
    key = {"won": "closedwon", "lost": "closedlost"}.get(key, key)
    for sid, label in stages:
        if key in (_norm(label), _norm(sid)):
            return sid, label
    raise WriteRefused(f"“{_one_line(words, 40)}” isn't one of the stages there. They are: "
                       + ", ".join(label for _, label in stages) + ".")


def _deal_rows(data: Any) -> list[tuple[str, Mapping[str, Any]]]:
    rows = reads._find_rows(data, ("id", "properties"))
    if rows is None:
        if reads._no_rows(data) or reads._empty_results(data):
            return []
        reads._log_shape("hubspot", data)
        raise WriteRefused("HubSpot answered in a way I can't read.")
    out = []
    for r in rows:
        props = r.get("properties")
        if not isinstance(props, Mapping) or not _ID.match(str(r.get("id") or "")):
            raise WriteRefused("HubSpot answered in a way I can't read.")
        out.append((str(r["id"]), props))
    return out


def _amount(words: Any) -> str:
    text = re.sub(r"[,$£€\s]", "", str(words or ""))
    if not text:
        return ""
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise WriteRefused("I didn't catch the amount as a number.") from None
    if value < 0 or value != value.quantize(Decimal("0.01")) or value > Decimal("1000000000"):
        raise WriteRefused("I didn't catch the amount as a number.")
    return f"{value.normalize():f}"


def _close_date(words: Any, today: date) -> str:
    text = str(words or "").strip()
    if not text:
        return ""
    try:
        day = date.fromisoformat(text[:10])
    except ValueError:
        raise WriteRefused("I need the close date as a date.") from None
    if day.year < today.year - 1 or day.year > today.year + 5:
        raise WriteRefused("that close date looks wrong. Say it again with the year.")
    return day.isoformat()


def _say_value(field: str, raw: Any, currency: str = "",
               names: Mapping[str, str] | None = None) -> str:
    if raw in (None, ""):
        return "blank"
    if field == "dealstage":
        return (names or {}).get(str(raw)) or STAGES.get(str(raw), str(raw))
    if field == "amount":
        try:
            return reads.say_money(Decimal(str(raw)), currency or "USD")
        except InvalidOperation:
            return str(raw)
    day = reads._hs_day(raw)
    return _long_day(day) if day else str(raw)


_PICK_NUMBER = re.compile(r"\s*#\s*([0-9]{1,2})\s*$")
_PICK_AMOUNT = re.compile(r"\s*\$\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)\s*$")
_ORDINALS = ("One", "Two", "Three", "Four", "Five")


def _deal_details(props: Mapping[str, Any], stages: Mapping[str, str]) -> list[str]:
    """What tells two same-name deals apart: amount, stage, close date."""
    bits = []
    raw = props.get("amount")
    try:
        bits.append(reads.say_money(Decimal(str(raw)), str(props.get("deal_currency_code") or
                                                           "USD")) if raw not in (None, "")
                    else "no amount")
    except InvalidOperation:
        bits.append("no amount")
    stage = str(props.get("dealstage") or "")
    if stages.get(stage) or STAGES.get(stage):
        bits.append(stages.get(stage) or STAGES[stage])
    day = reads._hs_day(props.get("closedate"))
    bits.append(f"closes {_long_day(day)}" if day else "no close date")
    return bits


def _same_name_pick(root: Path, found: list[tuple[str, Mapping[str, Any]]], pick_number: int,
                    pick_amount: str, env: Mapping[str, str] | None,
                    http: Any) -> tuple[str, Mapping[str, Any]]:
    """WP79b-3: several open deals share the name. Pick by number or amount,
    else ask, telling them apart. The order is HubSpot's id order; the
    read-back names the chosen one's amount and stage as the backstop."""
    found = sorted(found, key=lambda r: (len(r[0]), r[0]))
    # Fresh, like every write: the label that names the deal never carries a
    # fallback stage name (WP79b-3a review note).
    stages = {sid: label for _, own in pipelines(root, env, http).values() for sid, label in own}
    chosen = None
    if pick_number and 1 <= pick_number <= min(len(found), len(_ORDINALS)):
        chosen = found[pick_number - 1]   # only one the owner heard described
    elif pick_amount:
        def same_amount(props: Mapping[str, Any]) -> bool:
            try:
                return Decimal(str(props.get("amount"))) == Decimal(pick_amount)
            except InvalidOperation:
                return False
        same = [r for r in found if same_amount(r[1])]
        chosen = same[0] if len(same) == 1 else None
    if chosen is not None:
        deal_id, props = chosen
        details = ", ".join(_deal_details(props, stages))
        room = max(10, MAX_NAME - len(details) - 3)
        label = f"{_one_line(reads._plain(props.get('dealname')), room)} ({details})"
        return deal_id, dict(props, dealname=label)
    name = _one_line(reads._plain(found[0][1].get("dealname")), MAX_NAME)
    shown = found[:len(_ORDINALS)]
    lines = [f"You have {len(found)} open deals called {name}."]
    lines += [f"{_ORDINALS[i]}: {', '.join(_deal_details(p, stages))}." for i, (_, p)
              in enumerate(shown)]
    if len(found) > len(shown):
        lines.append(f"…and {len(found) - len(shown)} more. Tell me the amount of the one you "
                     "mean.")
    else:
        lines.append("Which one?")
    raise WriteRefused(" ".join(lines))


def find_deal(root: Path, name: Any, *, env: Mapping[str, str] | None = None,
              http: Any = None) -> tuple[str, Mapping[str, Any]]:
    """The one open deal the owner named, found in code."""
    said = str(name or "")
    pick_number, pick_amount, base = 0, "", ""
    if (m := _PICK_NUMBER.search(said)) is not None:
        pick_number, base = int(m.group(1)), said[:m.start()]
    elif (m := _PICK_AMOUNT.search(said)) is not None:
        pick_amount, base = m.group(1).replace(",", ""), said[:m.start()]
    wanted = _norm(reads.clean_words(said))
    if len(wanted) < 2:
        raise WriteRefused("which deal? Tell me its name.")
    args = {"filterGroups": [{"filters": [
                {"propertyName": "hs_is_closed", "operator": "EQ", "value": "false"}]}],
            "properties": list(_DEAL_FIELDS), "limit": reads.MAX_ROWS}
    data = _read(root, "hubspot", "HUBSPOT_SEARCH_DEALS", reads.HUBSPOT_VERSION, args, env, http)
    rows = _deal_rows(data)
    exact = [r for r in rows if _norm(r[1].get("dealname")) == wanted]
    if not exact and base:
        # "Acme refit #2" is a pick only when no deal has that whole name and
        # several open deals share the name before it (WP79b-3a review).
        twins = [r for r in rows if _norm(r[1].get("dealname")) == _norm(reads.clean_words(base))]
        if len(twins) > 1:
            return _same_name_pick(root, twins, pick_number, pick_amount, env, http)
    pick_number, pick_amount = 0, ""
    found = exact or [r for r in rows if wanted in _norm(r[1].get("dealname"))]
    if not found:
        more = reads._total_count(data)
        if more is not None and more > len(rows):
            raise WriteRefused(f"I couldn't find that deal among the first {len(rows)} open deals. "
                               "Say its full name.")
        raise WriteRefused("no open deal in HubSpot has that name.")
    if len(exact) > 1:
        return _same_name_pick(root, exact, pick_number, pick_amount, env, http)
    if len(found) > 1:
        names = "; ".join(reads._plain(r[1].get("dealname")) for r in found[:5])
        raise WriteRefused(f"more than one open deal matches: {names}. Which one?")
    return found[0]


def deal_by_id(root: Path, deal_id: str, env: Mapping[str, str] | None = None,
               http: Any = None) -> tuple[str, Mapping[str, Any]]:
    """One open deal by its id (a revision stays on the deal read back)."""
    if not _ID.match(str(deal_id or "")):
        raise WriteRefused("that deal isn't open in HubSpot any more.")
    args = {"filterGroups": [{"filters": [
                {"propertyName": "hs_object_id", "operator": "EQ", "value": str(deal_id)}]}],
            "properties": list(_DEAL_FIELDS), "limit": 1}
    data = _read(root, "hubspot", "HUBSPOT_SEARCH_DEALS", reads.HUBSPOT_VERSION, args, env, http)
    rows = [r for r in _deal_rows(data) if r[0] == str(deal_id)]
    if len(rows) != 1 or str(rows[0][1].get("hs_is_closed") or "").lower() == "true":
        raise WriteRefused("that deal isn't open in HubSpot any more.")
    return rows[0]


def _the_deal(root: Path, deal: Any, deal_id: str | None, env: Mapping[str, str] | None,
              http: Any) -> tuple[str, Mapping[str, Any]]:
    return deal_by_id(root, deal_id, env, http) if deal_id else find_deal(root, deal, env=env,
                                                                         http=http)


def plan_deal_update(root: Path, deal: Any, *, stage: Any = "", amount: Any = "",
                     close_date: Any = "", today: date, env: Mapping[str, str] | None = None,
                     http: Any = None, deal_id: str | None = None) -> dict[str, Any]:
    record = _record(root, "hubspot")
    wanted = {"amount": _amount(amount), "closedate": _close_date(close_date, today)}
    wanted = {k: v for k, v in wanted.items() if v}
    if not wanted and not str(stage or "").strip():
        raise WriteRefused("what should change: the stage, the amount or the close date?")
    deal_id, props = _the_deal(root, deal, deal_id, env, http)
    current = str(props.get("dealstage") or "")
    pipeline = str(props.get("pipeline") or "default")
    names: dict[str, str] = {}
    if str(stage or "").strip():
        # The owner's own stage names, always (WP79b-3): a built-in stage the
        # owner renamed is said in their words. Only this deal's pipeline counts.
        own = pipelines(root, env, http).get(pipeline)
        if own is None:
            raise WriteRefused("I couldn't find that deal's pipeline in HubSpot.")
        wanted["dealstage"] = _stage_in(own[1], stage)[0]
        names = {sid: label for sid, label in own[1]
                 if sid in (current, wanted["dealstage"])}
        # The stage is said first, as the owner would.
        wanted = {"dealstage": wanted.pop("dealstage"), **wanted}
    changes = {}
    for field, after in wanted.items():
        before = str(props.get(field) or "")
        if field == "closedate":
            day = reads._hs_day(before)
            same = day is not None and day.isoformat() == after
        elif field == "amount" and before:
            try:
                same = Decimal(before) == Decimal(after)
            except InvalidOperation:
                same = False
        else:
            same = before == after
        if not same:
            changes[field] = [before, after]
    if not changes:
        raise WriteRefused("that deal already has those values in HubSpot. Nothing to change.")
    return {"account": str(record["connected_account_id"]), "deal_id": deal_id,
            "deal_name": _one_line(reads._plain(props.get("dealname")), MAX_NAME) or "the deal",
            "changes": changes, "currency": str(props.get("deal_currency_code") or ""),
            "stage_names": names}


# -- HubSpot: new records (WP79b-2) -----------------------------------------------------------

_PHONE = re.compile(r"^\+?[0-9][0-9 ().-]{5,22}$")


def _deal_name_of(props: Mapping[str, Any]) -> str:
    return _one_line(reads._plain(props.get("dealname")), MAX_NAME) or "the deal"


def plan_note(root: Path, deal: Any, body: Any, *, env: Mapping[str, str] | None = None,
              http: Any = None, deal_id: str | None = None) -> dict[str, Any]:
    record = _record(root, "hubspot")
    text = str(body or "").strip()
    if not text:
        raise WriteRefused("what should the note say?")
    if len(text) > MAX_BODY:
        raise WriteRefused("that is too long to read back on a call. Keep the note short.")
    deal_id, props = _the_deal(root, deal, deal_id, env, http)
    return {"account": str(record["connected_account_id"]), "deal_id": deal_id,
            "deal_name": _deal_name_of(props), "body": text}


def _noon_utc(day: date, tz: Any) -> str:
    """Noon on that day in the owner's own timezone, as HubSpot's UTC time.

    A due time in UTC would show at 7 AM for an East Coast owner."""
    from datetime import datetime, time, timezone
    from zoneinfo import ZoneInfo

    zone = ZoneInfo(tz) if isinstance(tz, str) else tz
    if zone is None:
        raise WriteRefused("I don't know your timezone, so I can't set a due time.")
    local = datetime.combine(day, time(12, 0), tzinfo=zone)
    return local.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def plan_task(root: Path, deal: Any, subject: Any, due: Any, *, today: date, tz: Any,
              env: Mapping[str, str] | None = None, http: Any = None,
              deal_id: str | None = None) -> dict[str, Any]:
    record = _record(root, "hubspot")
    clean = _one_line(subject, MAX_SUBJECT)
    if not clean:
        raise WriteRefused("what is the task?")
    if not str(due or "").strip():
        raise WriteRefused("when is it due?")   # never a silent default
    try:
        day = date.fromisoformat(str(due).strip()[:10])
    except ValueError:
        raise WriteRefused("I need the due date as a date.") from None
    if day < today or day.year > today.year + 2:
        raise WriteRefused("that due date looks wrong. Say it again.")
    deal_id, props = _the_deal(root, deal, deal_id, env, http)
    return {"account": str(record["connected_account_id"]), "deal_id": deal_id,
            "deal_name": _deal_name_of(props), "subject": clean, "due": day.isoformat(),
            "due_at": _noon_utc(day, tz)}


def _contact_name(p: Mapping[str, Any]) -> str:
    return " ".join(x for x in (p.get("firstname"), p.get("lastname")) if x) or p["email"]


def _contact_exists(root: Path, email: str, env: Mapping[str, str] | None, http: Any,
                    account: str | None = None) -> bool:
    """Is there a HubSpot contact with this email? Any doubt raises."""
    args = dict(reads._contact_args(email, date.today(), "UTC"), limit=reads.MAX_ROWS)
    data = _read(root, "hubspot", "HUBSPOT_SEARCH_CONTACTS_BY_CRITERIA", reads.HUBSPOT_VERSION,
                 args, env, http, account)
    try:
        rows = reads._hubspot_rows(data, "email") if data else []
    except reads.ReadFailed:
        raise WriteRefused("lookup") from None
    if any(str(p.get("email") or "").strip().lower() == email.lower() for p in rows):
        return True
    # The search is by words, so a full page (or a total past it) leaves doubt.
    total = reads._total_count(data)
    if len(rows) >= reads.MAX_ROWS or (total is not None and total > len(rows)):
        raise WriteRefused("lookup")
    return False


def plan_contact(root: Path, name: Any, email: Any, company: Any = "", phone: Any = "", *,
                 env: Mapping[str, str] | None = None, http: Any = None) -> dict[str, Any]:
    record = _record(root, "hubspot")
    full = _one_line(reads.clean_name(str(name or "")), MAX_NAME)
    address = str(email or "").strip()
    if not full:
        raise WriteRefused("what is the person's name?")
    if not _EMAIL.match(address):
        raise WriteRefused("I need their exact email address.")
    number = str(phone or "").strip()
    if number and not _PHONE.match(number):
        raise WriteRefused("I didn't catch the phone number.")
    first, _, last = full.partition(" ")
    try:
        exists = _contact_exists(root, address, env, http)
    except WriteRefused:
        raise WriteRefused(f"I couldn't check HubSpot for {full}, so I didn't add anyone. Try "
                           "again in a few minutes.") from None
    if exists:
        raise WriteRefused(f"{full} is already in HubSpot, so I didn't add them again.")
    return {"account": str(record["connected_account_id"]), "email": address,
            "firstname": first, "lastname": last.strip(),
            "company": _one_line(company, MAX_NAME), "phone": number}


def _open_deal_named(root: Path, name: str, env: Mapping[str, str] | None, http: Any,
                     account: str | None = None) -> bool:
    args = {"filterGroups": [{"filters": [
                {"propertyName": "hs_is_closed", "operator": "EQ", "value": "false"}]}],
            "properties": list(_DEAL_FIELDS), "limit": reads.MAX_ROWS}
    data = _read(root, "hubspot", "HUBSPOT_SEARCH_DEALS", reads.HUBSPOT_VERSION, args, env, http,
                 account)
    rows = _deal_rows(data)
    total = reads._total_count(data)
    if any(_norm(p.get("dealname")) == _norm(name) for _, p in rows):
        return True
    if (total is not None and total > len(rows)) or (total is None and
                                                     len(rows) >= reads.MAX_ROWS):
        raise WriteRefused("I couldn't check every open deal for that name.")
    return False


def plan_new_deal(root: Path, name: Any, *, amount: Any = "", close_date: Any = "",
                  stage: Any = "", today: date, env: Mapping[str, str] | None = None,
                  http: Any = None) -> dict[str, Any]:
    record = _record(root, "hubspot")
    clean = _one_line(reads.clean_words(str(name or "")), MAX_NAME)
    if len(_norm(clean)) < 2:
        raise WriteRefused("what should the deal be called?")
    money = _amount(amount)
    closing = _close_date(close_date, today)
    own = pipelines(root, env, http)
    if str(stage or "").strip():
        found = []
        for pid, (_, stages) in own.items():
            try:
                found.append((pid, *_stage_in(stages, stage)))
            except WriteRefused:
                continue
        if not found:
            every = sorted({label for _, st in own.values() for _, label in st})
            raise WriteRefused(f"“{_one_line(stage, 40)}” isn't one of your HubSpot stages. They "
                               "are: " + ", ".join(every) + ".")
        if len({f[0] for f in found}) > 1:
            raise WriteRefused("that stage is in more than one of your pipelines. Which pipeline?")
        pipeline, sid, label = found[0]
    else:
        pipeline = "default" if "default" in own else next(iter(own))
        if not own[pipeline][1]:
            raise WriteRefused("that pipeline has no stages.")
        sid, label = own[pipeline][1][0]
    if _open_deal_named(root, clean, env, http):
        raise WriteRefused(f"an open deal called {clean} is already in HubSpot.")
    return {"account": str(record["connected_account_id"]), "dealname": clean,
            "amount": money, "closedate": closing, "pipeline": pipeline, "dealstage": sid,
            "stage_name": label}


# -- QuickBooks: email an unpaid invoice again ------------------------------------------------


def _bill_email(row: Mapping[str, Any]) -> str:
    mail = row.get("BillEmail")
    address = str(mail.get("Address") or "").strip() if isinstance(mail, Mapping) else ""
    return address if _EMAIL.match(address) else ""


def _invoice_rows(data: Any) -> list[Mapping[str, Any]]:
    rows = reads._find_rows(data, ("Id", "Balance", "CustomerRef"))
    if rows is None:
        if reads._no_rows(data):
            return []
        reads._log_shape("quickbooks", data)
        raise WriteRefused("QuickBooks answered in a way I can't read.")
    return rows


def _invoice_fields(row: Mapping[str, Any]) -> dict[str, str]:
    ref = row.get("CustomerRef")
    cur = row.get("CurrencyRef")
    try:
        balance = Decimal(str(row.get("Balance")))
    except InvalidOperation:
        raise WriteRefused("QuickBooks answered in a way I can't read.") from None
    due = str(row.get("DueDate") or "")[:10]
    try:
        if due:
            date.fromisoformat(due)
    except ValueError:
        due = ""
    return {"invoice_id": str(row.get("Id") or ""),
            "number": _one_line(reads._plain(row.get("DocNumber") or ""), 30),
            "customer": _one_line(reads._plain(ref.get("name") if isinstance(ref, Mapping) else ""),
                                  MAX_NAME) or "the customer",
            "balance": f"{balance:f}",
            "currency": str(cur.get("value") if isinstance(cur, Mapping) else "").upper()[:3],
            "due": due}


def _read_invoice(root: Path, invoice_id: str, env: Mapping[str, str] | None, http: Any,
                  account: str | None = None) -> Mapping[str, Any]:
    data = _read(root, "quickbooks", "QUICKBOOKS_READ_INVOICE", reads.QUICKBOOKS_VERSION,
                 {"invoice_id": invoice_id}, env, http, account)
    rows = [r for r in _invoice_rows(data) if str(r.get("Id")) == invoice_id]
    if len(rows) != 1:
        raise WriteRefused("QuickBooks didn't give me that invoice.")
    return rows[0]


def plan_invoice_send(root: Path, customer: Any, number: Any = "", *,
                      env: Mapping[str, str] | None = None, http: Any = None) -> dict[str, Any]:
    record = _record(root, "quickbooks")
    wanted = _norm(reads.clean_name(str(customer or "")))
    if len(wanted) < 2:
        raise WriteRefused("which customer? Tell me their name.")
    data = _read(root, "quickbooks", "QUICKBOOKS_QUERY_INVOICES", reads.QUICKBOOKS_VERSION,
                 {"query": f"SELECT * FROM Invoice WHERE Balance > '0' MAXRESULTS {reads.MAX_ROWS}"},
                 env, http)
    rows = [r for r in _invoice_rows(data) if wanted in _norm(
        (r.get("CustomerRef") or {}).get("name") if isinstance(r.get("CustomerRef"), Mapping) else "")]
    rows = [r for r in rows if Decimal(_invoice_fields(r)["balance"]) > 0]
    want_number = _norm(number)
    if want_number:
        rows = [r for r in rows if _norm(r.get("DocNumber")) == want_number]
    if not rows:
        raise WriteRefused("QuickBooks shows no unpaid invoice for that customer"
                           + (" with that number." if want_number else "."))
    if len(rows) > 1:
        options = "; ".join(_invoice_choice(_invoice_fields(r)) for r in rows[:5])
        raise WriteRefused(f"they have more than one unpaid invoice: {options}. Which one?")
    fields = _invoice_fields(rows[0])
    if not _ID.match(fields["invoice_id"]):
        raise WriteRefused("QuickBooks answered in a way I can't read.")
    send_to = _bill_email(rows[0]) or _bill_email(_read_invoice(root, fields["invoice_id"], env, http))
    if not send_to:
        raise WriteRefused("that invoice has no billing email in QuickBooks. Add one in QuickBooks "
                           "first.")
    return {"account": str(record["connected_account_id"]), **fields, "send_to": send_to}


def _invoice_choice(f: Mapping[str, str]) -> str:
    bits = [f"invoice {f['number']}" if f["number"] else "an invoice with no number",
            reads.say_money(Decimal(f["balance"]), f["currency"])]
    if f["due"]:
        bits.append(f"due {_long_day(date.fromisoformat(f['due']))}")
    return ", ".join(bits)


# -- what the owner hears and sees ----------------------------------------------------------


def owns(action_type: str, payload: Any) -> bool:
    keys = _KEYS.get(action_type)
    return keys is not None and isinstance(payload, Mapping) and set(payload) == keys


def summary(action_type: str, payload: Mapping[str, Any]) -> str:
    if action_type == NOTE:
        return f"Add a note to the {payload['deal_name']} deal in HubSpot"
    if action_type == TASK:
        return f"Add a task to the {payload['deal_name']} deal in HubSpot"
    if action_type == NEW_CONTACT:
        return f"Add {_contact_name(payload)} to HubSpot"
    if action_type == NEW_DEAL:
        return f"Create the {payload['dealname']} deal in HubSpot"
    if action_type == OUTLOOK_DRAFT:
        return f"Save an Outlook draft to {payload['to']}"
    if action_type == DEAL_UPDATE:
        return f"Update the {payload['deal_name']} deal in HubSpot"
    return f"Email invoice {payload['number'] or ''} to {payload['customer']} again".replace("  ", " ")


def _names(payload: Mapping[str, Any]) -> Mapping[str, str]:
    return payload.get("stage_names") or {}


def _changes_text(payload: Mapping[str, Any]) -> str:
    currency, names = str(payload.get("currency") or ""), _names(payload)
    parts = [f"{_FIELD_WORDS[f]} from {_say_value(f, b, currency, names)} to "
             f"{_say_value(f, a, currency, names)}"
             for f, (b, a) in payload["changes"].items()]
    return ", ".join(parts)


def _invoice_line(payload: Mapping[str, Any]) -> str:
    bits = [reads.say_money(Decimal(payload["balance"]), payload["currency"])]
    if payload.get("due"):
        bits.append(f"due {_long_day(date.fromisoformat(payload['due']))}")
    return ", ".join(bits)


def _spoken(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _new_deal_bits(payload: Mapping[str, Any]) -> list[str]:
    bits = [payload["dealname"]]
    if payload["amount"]:
        bits.append(_say_value("amount", payload["amount"]))
    if payload["closedate"]:
        bits.append(f"closing {_long_day(date.fromisoformat(payload['closedate']))}")
    return bits


def _contact_bits(payload: Mapping[str, Any]) -> list[str]:
    return [x for x in (payload["email"], payload["company"], payload["phone"]) if x]


def readback(action_type: str, payload: Mapping[str, Any]) -> str:
    """The hard read-back, said before any yes."""
    if action_type == NOTE:
        return (f"To confirm: I'll add a note to the {payload['deal_name']} deal in HubSpot, "
                f"saying: {_spoken(payload['body'])}")
    if action_type == TASK:
        return (f"To confirm: I'll add a task to the {payload['deal_name']} deal in HubSpot: "
                f"{payload['subject']}, due {_week_day(date.fromisoformat(payload['due']))}.")
    if action_type == NEW_CONTACT:
        return (f"To confirm: I'll add {_contact_name(payload)} to HubSpot: "
                f"{', '.join(_contact_bits(payload))}.")
    if action_type == NEW_DEAL:
        return (f"To confirm: I'll create a deal in HubSpot: {', '.join(_new_deal_bits(payload))}, "
                f"at {payload['stage_name']}.")
    if action_type == OUTLOOK_DRAFT:
        return (f"To confirm: I'll save a draft in your Outlook to {payload['to']}, subject "
                f"'{payload['subject']}', saying: {_spoken(payload['body'])} It won't be sent.")
    if action_type == DEAL_UPDATE:
        return (f"To confirm: I'll change the {payload['deal_name']} deal in HubSpot: "
                f"{_changes_text(payload)}.")
    number = f"invoice {payload['number']}" if payload["number"] else "the invoice"
    return (f"To confirm: QuickBooks will email {number} again to {payload['send_to']}: "
            f"{_invoice_line(payload)}. This one reaches your customer.")


def readback_marks(action_type: str, payload: Mapping[str, Any]) -> tuple[str, ...]:
    """What a spoken turn must carry for the read-back to count."""
    if action_type == OUTLOOK_DRAFT:
        body = _spoken(payload["body"])
        return (payload["to"], payload["subject"], body[:40].strip(), body[-40:].strip())
    if action_type == DEAL_UPDATE:
        currency, names = str(payload.get("currency") or ""), _names(payload)
        return (payload["deal_name"],) + tuple(
            _say_value(f, a, currency, names) for f, (_, a) in payload["changes"].items())
    if action_type == NOTE:
        body = _spoken(payload["body"])
        return (payload["deal_name"], body[:40].strip(), body[-40:].strip())
    if action_type == TASK:
        return (payload["deal_name"], payload["subject"],
                _long_day(date.fromisoformat(payload["due"])))
    if action_type == NEW_CONTACT:
        return (_contact_name(payload), payload["email"])
    if action_type == NEW_DEAL:
        return tuple(_new_deal_bits(payload)) + (payload["stage_name"],)
    amount = reads.say_money(Decimal(payload["balance"]), payload["currency"])
    return tuple(x for x in (payload["number"], payload["send_to"], amount) if x)


def undo_line(action_type: str, payload: Mapping[str, Any]) -> str:
    if action_type in RECORD_TYPES:
        what = {NOTE: "note", TASK: "task", NEW_CONTACT: "contact", NEW_DEAL: "deal"}[action_type]
        return f"delete the {what} in HubSpot by hand."
    if action_type == OUTLOOK_DRAFT:
        return "delete the draft in Outlook."
    if action_type == DEAL_UPDATE:
        currency, names = str(payload.get("currency") or ""), _names(payload)
        return ("set " + ", ".join(
            f"the {_FIELD_WORDS[f]} back to {_say_value(f, b, currency, names)}"
            for f, (b, _) in payload["changes"].items()) + " in HubSpot.")
    return "can't be unsent once it goes."


def card_fields(action_type: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    """The fields the app's queue card shows (label, value) — never ids."""
    if action_type == OUTLOOK_DRAFT:
        rows = [["Outlook draft to", payload["to"]], ["Subject", payload["subject"]]]
    elif action_type == DEAL_UPDATE:
        currency, names = str(payload.get("currency") or ""), _names(payload)
        rows = [["HubSpot deal", payload["deal_name"]]] + [
            [_FIELD_WORDS[f].capitalize(),
             f"from {_say_value(f, b, currency, names)} to {_say_value(f, a, currency, names)}"]
            for f, (b, a) in payload["changes"].items()]
    elif action_type == NOTE:
        rows = [["HubSpot deal", payload["deal_name"]], ["Note", payload["body"]]]
    elif action_type == TASK:
        rows = [["HubSpot deal", payload["deal_name"]], ["Task", payload["subject"]],
                ["Due", _week_day(date.fromisoformat(payload["due"]))]]
    elif action_type == NEW_CONTACT:
        rows = [r for r in (["New contact", _contact_name(payload)], ["Email", payload["email"]],
                            ["Company", payload["company"]], ["Phone", payload["phone"]]) if r[1]]
    elif action_type == NEW_DEAL:
        bits = _new_deal_bits(payload)
        rows = [["New deal", payload["dealname"]]]
        if payload["amount"]:
            rows.append(["Amount", bits[1]])
        if payload["closedate"]:
            rows.append(["Closing", _long_day(date.fromisoformat(payload["closedate"]))])
        rows.append(["Stage", payload["stage_name"]])
    else:
        rows = [["QuickBooks invoice", payload["number"] or "no number"],
                ["Customer", payload["customer"]], ["Amount", _invoice_line(payload)],
                ["Emailed to", payload["send_to"]]]
    card = {"kind": "app", "app_action": action_type, "rows": rows,
            "undo": undo_line(action_type, payload)}
    if action_type in REVISABLE:
        card["edit"] = edit_values(action_type, payload)
        if action_type in _ON_DEAL:
            card["on_deal"] = payload["deal_name"]
    return card


# -- WP79b-3b: changing a waiting item in the app, before the yes ----------------------------

REVISABLE = (OUTLOOK_DRAFT, DEAL_UPDATE, NOTE, TASK, NEW_CONTACT, NEW_DEAL)
EDIT_FIELDS = {
    OUTLOOK_DRAFT: ("to", "subject", "body"),
    DEAL_UPDATE: ("stage", "amount", "close_date"),
    NOTE: ("body",),
    TASK: ("subject", "due"),
    NEW_CONTACT: ("name", "email", "company", "phone"),
    NEW_DEAL: ("name", "stage", "amount", "close_date"),
}
_ON_DEAL = (DEAL_UPDATE, NOTE, TASK)
MAX_FIELD = MAX_BODY + 100


def edit_values(action_type: str, payload: Mapping[str, Any]) -> dict[str, str]:
    """What the edit form opens with: the item's values as the owner would type them."""
    if action_type == OUTLOOK_DRAFT:
        return {"to": payload["to"], "subject": payload["subject"], "body": payload["body"]}
    if action_type == DEAL_UPDATE:
        changes, names = payload["changes"], _names(payload)
        out = {"stage": "", "amount": "", "close_date": ""}
        if "dealstage" in changes:
            after = str(changes["dealstage"][1])
            out["stage"] = names.get(after) or STAGES.get(after, after)
        if "amount" in changes:
            out["amount"] = str(changes["amount"][1])
        if "closedate" in changes:
            out["close_date"] = str(changes["closedate"][1])[:10]
        return out
    if action_type == NOTE:
        return {"body": payload["body"]}
    if action_type == TASK:
        return {"subject": payload["subject"], "due": payload["due"]}
    if action_type == NEW_CONTACT:
        return {"name": _contact_name(payload) if payload["firstname"] else "",
                "email": payload["email"], "company": payload["company"],
                "phone": payload["phone"]}
    if action_type == NEW_DEAL:
        return {"name": payload["dealname"], "stage": payload["stage_name"],
                "amount": payload["amount"], "close_date": payload["closedate"]}
    return {}


def revise(root: Path, action_type: str, payload: Mapping[str, Any],
           fields: Mapping[str, Any], *, today: date, tz: Any,
           env: Mapping[str, str] | None = None, http: Any = None) -> dict[str, Any]:
    """A new plan for a waiting item with the owner's edits, made in code with
    the same reads and checks as a new proposal. Nothing is stored or run.
    A note, task or deal change stays on the same deal (by id)."""
    if action_type not in REVISABLE:
        raise WriteRefused("this one can't be changed here. Reject it and ask again.")
    if not isinstance(fields, Mapping):
        raise WriteRefused("I didn't get the changes.")
    allowed = EDIT_FIELDS[action_type]
    if set(fields) - set(allowed) or not all(
            isinstance(v, str) and len(v) <= MAX_FIELD for v in fields.values()):
        raise WriteRefused("I didn't get the changes.")
    now = edit_values(action_type, payload)
    f = {k: str(fields.get(k, now.get(k, ""))) for k in allowed}
    if all(f[k].strip() == str(now.get(k, "")).strip() for k in allowed):
        raise WriteRefused("nothing was changed")
    deal = str(payload.get("deal_id") or "") if action_type in _ON_DEAL else None
    if action_type == OUTLOOK_DRAFT:
        new = plan_outlook_draft(root, f["to"], f["subject"], f["body"])
    elif action_type == DEAL_UPDATE:
        new = plan_deal_update(root, None, stage=f["stage"], amount=f["amount"],
                               close_date=f["close_date"], today=today, env=env, http=http,
                               deal_id=deal)
    elif action_type == NOTE:
        new = plan_note(root, None, f["body"], env=env, http=http, deal_id=deal)
    elif action_type == TASK:
        new = plan_task(root, None, f["subject"], f["due"], today=today, tz=tz, env=env,
                        http=http, deal_id=deal)
    elif action_type == NEW_CONTACT:
        new = plan_contact(root, f["name"], f["email"], f["company"], f["phone"], env=env,
                           http=http)
    else:
        new = plan_new_deal(root, f["name"], amount=f["amount"], close_date=f["close_date"],
                            stage=f["stage"], today=today, env=env, http=http)
    if deal is not None:
        if new["deal_id"] != deal:
            raise WriteRefused("that would be a different deal. Reject it and ask again.")
        new["deal_name"] = payload["deal_name"]   # the name the owner was shown
    return new


def done_line(action_type: str, payload: Mapping[str, Any]) -> str:
    if action_type == NOTE:
        return f"Done. The note is on the {payload['deal_name']} deal."
    if action_type == TASK:
        return (f"Done. The task is on the {payload['deal_name']} deal, due "
                f"{_week_day(date.fromisoformat(payload['due']))}.")
    if action_type == NEW_CONTACT:
        return f"Done. {_contact_name(payload)} is in HubSpot."
    if action_type == NEW_DEAL:
        return f"Done. {payload['dealname']} is in HubSpot at {payload['stage_name']}."
    if action_type == OUTLOOK_DRAFT:
        return ("Saved in your Outlook drafts. It hasn't been sent. Send it from Outlook when "
                "you're ready.")
    if action_type == DEAL_UPDATE:
        stage = payload["changes"].get("dealstage")
        if stage and len(payload["changes"]) == 1:
            return (f"Done. {payload['deal_name']} is now "
                    f"{_say_value('dealstage', stage[1], names=_names(payload))} in HubSpot.")
        return f"Done. The {payload['deal_name']} deal is updated in HubSpot."
    number = f"invoice {payload['number']}" if payload["number"] else "the invoice"
    return f"Sent. QuickBooks emailed {number} to {payload['send_to']}."


def unconfirmed_line(action_type: str, payload: Mapping[str, Any], created: bool = False) -> str:
    """What the owner hears once the app may have been reached. ``created``:
    the note or task was made, but its link to the deal is unconfirmed."""
    if action_type in (NOTE, TASK):
        what = "note" if action_type == NOTE else "task"
        if created:
            return (f"The {what} is in HubSpot, but I couldn't confirm it's on the "
                    f"{payload['deal_name']} deal. Please check there before asking again.")
        return (f"I couldn't confirm the {what} was added. Please check the "
                f"{payload['deal_name']} deal in HubSpot before asking again.")
    if action_type == NEW_CONTACT:
        return (f"I couldn't confirm {_contact_name(payload)} was added. Please search HubSpot "
                "before asking again, so there aren't two.")
    if action_type == NEW_DEAL:
        return ("I couldn't confirm the deal was created. Please check HubSpot before asking "
                "again, so there aren't two.")
    if action_type == OUTLOOK_DRAFT:
        return ("I couldn't confirm the draft was saved. Please check your Outlook drafts before "
                "asking again.")
    if action_type == DEAL_UPDATE:
        return (f"I couldn't confirm the change. Please check the {payload['deal_name']} deal in "
                "HubSpot before asking again.")
    number = f"invoice {payload['number']}" if payload["number"] else "the invoice"
    return (f"I couldn't confirm the invoice went out. Please check {number} in QuickBooks "
            f"before sending again, so {payload['customer']} doesn't get it twice.")


def nothing_line(action_type: str) -> str:
    return {OUTLOOK_DRAFT: "Nothing was saved.", DEAL_UPDATE: "Nothing was changed.",
            SEND_INVOICE: "Nothing was sent.", NOTE: "Nothing was added.",
            TASK: "Nothing was added.", NEW_CONTACT: "Nothing was added.",
            NEW_DEAL: "Nothing was created."}.get(action_type, "Nothing was changed.")


def payload_problem(action_type: str, payload: Any) -> str | None:
    """Checked before anything is claimed: a malformed item never runs."""
    if not owns(action_type, payload):
        return "it was not set up on a call, so it can't be read back here"
    if not _ACCOUNT_ID.match(str(payload.get("account") or "")):
        return "it names no connection"
    if action_type == OUTLOOK_DRAFT:
        if not _EMAIL.match(str(payload["to"])):
            return "it has no exact address"
        if not str(payload["body"]).strip() or len(str(payload["body"])) > MAX_BODY:
            return "its text can't be read back"
        return None
    if action_type == DEAL_UPDATE:
        changes = payload["changes"]
        if (not _ID.match(str(payload["deal_id"])) or not isinstance(changes, Mapping)
                or not changes or not set(changes) <= set(_FIELD_WORDS)
                or not all(isinstance(v, list) and len(v) == 2 for v in changes.values())):
            return "it names no change"
        names = payload.get("stage_names")
        if not isinstance(names, Mapping):
            return "it names no change"
        if "dealstage" in changes and changes["dealstage"][1] not in STAGES and \
                changes["dealstage"][1] not in names:
            return "its stage isn't one WorkPal can set"
        return None
    if action_type in (NOTE, TASK):
        if not _ID.match(str(payload["deal_id"])):
            return "it names no deal"
        if action_type == NOTE and not (0 < len(str(payload["body"]).strip()) <= MAX_BODY):
            return "its text can't be read back"
        if action_type == TASK:
            try:
                day = date.fromisoformat(str(payload["due"]))
                at = str(payload["due_at"])
                stamp = date.fromisoformat(at[:10])
            except ValueError:
                return "it has no due date"
            # Noon local is within a day of the date in UTC, and exactly this shape.
            if (not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:00Z", at)
                    or abs((stamp - day).days) > 1):
                return "it has no due date"
        return None
    if action_type == NEW_CONTACT:
        return None if _EMAIL.match(str(payload["email"])) else "it has no exact address"
    if action_type == NEW_DEAL:
        if not str(payload["dealname"]).strip() or not payload["dealstage"]:
            return "it names no deal or stage"
        return None
    if not _ID.match(str(payload["invoice_id"])) or not _EMAIL.match(str(payload["send_to"])):
        return "it names no invoice or no address"
    return None


# -- running an approved write --------------------------------------------------------------


class AppWriter:
    """The client ``run_approved`` hands each approved app write to.

    ``check`` runs before the claim (nothing can have happened yet);
    ``call`` runs inside the claim and the guardrail's grant."""

    def __init__(self, root: Path, config: Any, env: Mapping[str, str] | None = None,
                 http: Any = None) -> None:
        self._root = Path(root)
        self._config = config
        self._env = os.environ if env is None else env
        self._http = http

    def check(self, action: Mapping[str, Any]) -> str | None:
        """Why this approved item must not run now, or None. Re-reads the app."""
        action_type = str(action.get("type") or "")
        payload = action.get("payload") or {}
        problem = payload_problem(action_type, payload)
        if problem is not None:
            return f"This can't run because {problem}."
        app = composio_apps.APPS[APP_OF[action_type]]
        if not type_on(action_type, self._env):   # the records switch counts here too
            return f"Changes in {app.label} are switched off right now."
        record = composio_apps.read_record(self._root, app)
        if record is None:
            return f"{app.label} isn't connected any more."
        if str(record["connected_account_id"]) != str(payload["account"]):
            return f"{app.label} was reconnected since you approved this. Ask me again."
        account = str(payload["account"])
        try:
            if action_type == DEAL_UPDATE:
                return self._deal_moved(payload)
            if action_type == SEND_INVOICE:
                return self._invoice_moved(payload)
            if action_type in (NOTE, TASK):
                if self._open_deal(payload) is None:
                    return (f"The {payload['deal_name']} deal isn't open in HubSpot any more. "
                            "Ask me again.")
            if action_type == NEW_CONTACT:
                try:
                    exists = _contact_exists(self._root, payload["email"], self._env,
                                             self._http, account)
                except WriteRefused:
                    return "I couldn't check HubSpot for that contact just now."
                if exists:
                    return f"{_contact_name(payload)} is in HubSpot now."
            if action_type == NEW_DEAL:
                if _open_deal_named(self._root, payload["dealname"], self._env, self._http,
                                    account):
                    return f"An open deal called {payload['dealname']} is in HubSpot now."
        except WriteRefused as exc:
            return str(exc)
        except (InvalidOperation, ValueError, KeyError):
            return "I couldn't check this against the app just now."
        return None

    def _open_deal(self, payload: Mapping[str, Any]) -> Mapping[str, Any] | None:
        args = {"filterGroups": [{"filters": [
                    {"propertyName": "hs_object_id", "operator": "EQ",
                     "value": str(payload["deal_id"])}]}],
                "properties": list(_DEAL_FIELDS), "limit": 1}
        data = _read(self._root, "hubspot", "HUBSPOT_SEARCH_DEALS", reads.HUBSPOT_VERSION, args,
                     self._env, self._http, str(payload["account"]))
        rows = [p for i, p in _deal_rows(data) if i == str(payload["deal_id"])]
        if len(rows) != 1 or str(rows[0].get("hs_is_closed") or "").lower() == "true":
            return None
        return rows[0]

    def _deal_moved(self, payload: Mapping[str, Any]) -> str | None:
        args = {"filterGroups": [{"filters": [
                    {"propertyName": "hs_object_id", "operator": "EQ",
                     "value": str(payload["deal_id"])}]}],
                "properties": list(_DEAL_FIELDS), "limit": 1}
        data = _read(self._root, "hubspot", "HUBSPOT_SEARCH_DEALS", reads.HUBSPOT_VERSION, args,
                     self._env, self._http, str(payload["account"]))
        rows = [r for r in _deal_rows(data) if r[0] == str(payload["deal_id"])]
        if len(rows) != 1:
            return f"I couldn't find the {payload['deal_name']} deal in HubSpot any more."
        props = rows[0][1]
        if str(props.get("hs_is_closed") or "").lower() == "true":
            return (f"The {payload['deal_name']} deal changed in HubSpot since you approved "
                    "this. Ask me again.")
        for field, (before, _) in payload["changes"].items():
            now = str(props.get(field) or "")
            if field == "closedate":
                same = reads._hs_day(now) == reads._hs_day(before)
            elif field == "amount" and now and before:
                try:
                    same = Decimal(now) == Decimal(before)
                except InvalidOperation:
                    same = False
            else:
                same = now == before
            if not same:
                return (f"The {payload['deal_name']} deal changed in HubSpot since you approved "
                        "this. Ask me again.")
        return None

    def _invoice_moved(self, payload: Mapping[str, Any]) -> str | None:
        row = _read_invoice(self._root, str(payload["invoice_id"]), self._env, self._http,
                            str(payload["account"]))
        fields = _invoice_fields(row)
        number = f"Invoice {payload['number']}" if payload["number"] else "The invoice"
        if Decimal(fields["balance"]) <= 0:
            return f"{number} is paid now."
        # WP79b-3: the owner approved a number; a part payment since changes it.
        if Decimal(fields["balance"]) != Decimal(str(payload["balance"])):
            now = reads.say_money(Decimal(fields["balance"]), payload["currency"] or "USD")
            then = reads.say_money(Decimal(str(payload["balance"])), payload["currency"] or "USD")
            return (f"{number} now has {now} left to pay, not the {then} I read back. Ask me "
                    f"again to send it for {now}.")
        address = _bill_email(row)
        if address.lower() != str(payload["send_to"]).lower():
            return (f"{number}'s billing email changed in QuickBooks since you approved this. Ask "
                    "me again.")
        return None

    def call(self, client: Any, action: Mapping[str, Any]) -> dict[str, Any]:
        from action_execution import NotAttempted
        from workspace_guardrails import confirm_action

        action_type = str(action.get("type") or "")
        payload = action["payload"]
        if action_type not in TOOLS:
            raise NotAttempted("not an app write WorkPal runs")
        if not confirm_action(action_type, config=self._config,
                              target=str(action.get("target") or "")):
            raise NotAttempted("the approval gate did not allow it")
        slug, version = TOOLS[action_type]
        if action_type == OUTLOOK_DRAFT:
            arguments: dict[str, Any] = {"to_recipients": [payload["to"]],
                                         "subject": payload["subject"], "body": payload["body"],
                                         "is_html": False}
        elif action_type == DEAL_UPDATE:
            arguments = {"dealId": str(payload["deal_id"]),
                         "properties": {f: a for f, (_, a) in payload["changes"].items()}}
        elif action_type == SEND_INVOICE:
            arguments = {"invoice_id": str(payload["invoice_id"]), "send_to": payload["send_to"]}
        elif action_type == NOTE:
            from datetime import datetime, timezone

            arguments = {"hs_note_body": payload["body"],
                         "hs_timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
        elif action_type == TASK:
            arguments = {"hs_task_subject": payload["subject"],
                         "hs_timestamp": payload["due_at"],   # noon, owner's time
                         "hs_task_type": "TODO", "hs_task_status": "NOT_STARTED"}
        elif action_type == NEW_CONTACT:
            arguments = {k: payload[k] for k in ("email", "firstname", "lastname", "company",
                                                 "phone") if payload[k]}
        else:
            arguments = {k: payload[k] for k in ("dealname", "pipeline", "dealstage", "amount",
                                                 "closedate") if payload[k]}
        try:
            client, record = _client(self._root, APP_OF[action_type], self._env, self._http,
                                     str(payload["account"]))
        except WriteRefused as exc:
            raise NotAttempted(str(exc)) from None
        try:
            data = client.execute_tool(slug, str(record["connected_account_id"]),
                                       str(record.get("user_id") or ""), arguments, version)
        except ComposioError as exc:
            kind = str(exc).split(":", 1)[0]
            if kind in ("key_refused", "usage_limit", "not_active"):
                # Composio refused before running the tool: nothing happened.
                raise NotAttempted(kind) from None
            raise
        made = _result_id(data)
        if action_type not in _LINK_FROM:
            return {"success": True, "data": {"id": made}}
        # The note or task exists now. Whatever happens next is a real
        # attempt: never "nothing happened", never run again.
        if not made:
            return {"success": False, "error": "created, but no id came back; find it in HubSpot",
                    "created": True}
        try:
            client.execute_tool(LINK_TOOL[0], str(record["connected_account_id"]),
                                str(record.get("user_id") or ""),
                                {"fromObjectType": _LINK_FROM[action_type], "fromObjectId": made,
                                 "toObjectType": "deals", "toObjectId": str(payload["deal_id"])},
                                LINK_TOOL[1])
        except Exception as exc:  # noqa: BLE001 - recorded, with the record's id
            return {"success": False,
                    "error": f"created {made}; link to deal {payload['deal_id']} failed "
                             f"({type(exc).__name__})",
                    "created": True, "id": made}
        return {"success": True, "data": {"id": made, "linked_to": str(payload["deal_id"])}}


def _result_id(data: Any) -> str:
    """An id from the app's answer, if there is one; for the audit row only."""
    for _ in range(3):
        if not isinstance(data, Mapping):
            return ""
        for key in ("id", "Id"):
            if isinstance(data.get(key), (str, int)):
                return str(data[key])[:80]
        if len(data) == 1:
            data = next(iter(data.values()))
            continue
        return ""
    return ""


@dataclass(frozen=True)
class Planned:
    action_type: str
    target: str
    payload: dict[str, Any]

    @property
    def summary(self) -> str:
        return summary(self.action_type, self.payload)


def planned(action_type: str, payload: dict[str, Any]) -> Planned:
    target = {OUTLOOK_DRAFT: "to", DEAL_UPDATE: "deal_id", SEND_INVOICE: "invoice_id",
              NOTE: "deal_id", TASK: "deal_id", NEW_CONTACT: "email",
              NEW_DEAL: "dealname"}[action_type]
    return Planned(action_type, str(payload[target]), payload)
