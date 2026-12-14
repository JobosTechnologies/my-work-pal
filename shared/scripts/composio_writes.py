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

WP79d-1a adds two QuickBooks records under their own switch name,
``quickbooks_records``: create an invoice (sends nothing) and record a
payment on one unpaid invoice (never charges a card; high risk, the PIN).
"""
from __future__ import annotations

import json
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

import app_switches  # noqa: E402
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
# WP79d-1a: new QuickBooks records. Their own switch name too
# (``MWP_COMPOSIO_WRITES=quickbooks,quickbooks_records``).
NEW_INVOICE = "quickbooks.create_invoice"
PAYMENT = "quickbooks.record_payment"
NEW_CUSTOMER = "quickbooks.customer_create"     # WP79d-1b
QB_RECORD_TYPES = (NEW_INVOICE, PAYMENT, NEW_CUSTOMER)
QB_RECORDS_SWITCH = "quickbooks_records"
# WP79d-1d: after an invoice went to an address the owner typed, saving it
# as the customer's email in QuickBooks: its own approval, its own switch
# name. It has no entry in TOOLS until WP79d-1d-2 names the QuickBooks
# tool that changes a customer, so no switch can turn it on before then.
BILLING_EMAIL = "quickbooks.customer_email"
CUSTOMERS_SWITCH = "quickbooks_customers"
# WP79d-1c-3a: the owner's message on an existing invoice, which the
# customer sees. Its own switch, so it can stay dark while records are on.
INVOICE_MESSAGE = "quickbooks.invoice_message"
MESSAGES_SWITCH = "quickbooks_messages"
# WP79d-2b-1: cancelling one Calendly booking. Calendly emails the guest
# and it can't be undone, so the PIN. The app's own switch name
# (``MWP_COMPOSIO_WRITES=calendly``) is this kind; links get their own.
CANCEL = "calendly.cancel"
# WP79d-2b-2: email someone a one-time Calendly booking link from the
# owner's Gmail. ONE approval, two writes in a fixed order (the link, then
# the email to the approved address), each once: workspace_guardrails'
# _GRANT_STEPS. Its own switch name, off until the proof
# (``MWP_COMPOSIO_WRITES=calendly,calendly_links``).
LINK_EMAIL = "calendly.link_email"
LINKS_SWITCH = "calendly_links"
# Each record type's own switch name, on top of its app's.
OWN_SWITCH = {**{t: RECORDS_SWITCH for t in RECORD_TYPES},
              **{t: QB_RECORDS_SWITCH for t in QB_RECORD_TYPES},
              BILLING_EMAIL: CUSTOMERS_SWITCH, INVOICE_MESSAGE: MESSAGES_SWITCH,
              LINK_EMAIL: LINKS_SWITCH}
WRITE_TYPES = ((OUTLOOK_DRAFT, DEAL_UPDATE, SEND_INVOICE) + RECORD_TYPES + QB_RECORD_TYPES
               + (BILLING_EMAIL, INVOICE_MESSAGE, CANCEL, LINK_EMAIL))
APP_OF = {OUTLOOK_DRAFT: "outlook", DEAL_UPDATE: "hubspot", SEND_INVOICE: "quickbooks",
          **{t: "hubspot" for t in RECORD_TYPES},
          **{t: "quickbooks" for t in QB_RECORD_TYPES},
          BILLING_EMAIL: "quickbooks", INVOICE_MESSAGE: "quickbooks", CANCEL: "calendly",
          LINK_EMAIL: "calendly"}
# The QuickBooks toolkit version the WP79d-1a tools were checked against.
QB_RECORDS_VERSION = "20261207_00"

# The one Composio tool each write runs, at the version it was written against.
TOOLS = {
    OUTLOOK_DRAFT: ("OUTLOOK_CREATE_DRAFT", reads.OUTLOOK_VERSION),
    DEAL_UPDATE: ("HUBSPOT_UPDATE_DEAL", reads.HUBSPOT_VERSION),
    SEND_INVOICE: ("QUICKBOOKS_SEND_INVOICE", reads.QUICKBOOKS_VERSION),
    NOTE: ("HUBSPOT_CREATE_NOTE", reads.HUBSPOT_VERSION),
    TASK: ("HUBSPOT_CREATE_TASK", reads.HUBSPOT_VERSION),
    NEW_CONTACT: ("HUBSPOT_CREATE_CONTACT", reads.HUBSPOT_VERSION),
    NEW_DEAL: ("HUBSPOT_CREATE_DEAL", reads.HUBSPOT_VERSION),
    NEW_INVOICE: ("QUICKBOOKS_CREATE_INVOICE", QB_RECORDS_VERSION),
    PAYMENT: ("QUICKBOOKS_CREATE_PAYMENT", QB_RECORDS_VERSION),
    NEW_CUSTOMER: ("QUICKBOOKS_CREATE_CUSTOMER", QB_RECORDS_VERSION),
    # Proven in the QuickBooks sandbox through Composio (RoseDen, 2026-12-12).
    INVOICE_MESSAGE: ("QUICKBOOKS_UPDATE_SPARSE_INVOICE", QB_RECORDS_VERSION),
    # Arguments from Composio's published toolkit (event_uuid, reason); the
    # reply's shape is checked by the probe before the switch is set.
    CANCEL: ("CALENDLY_CANCEL_SCHEDULED_EVENT", reads.CALENDLY_VERSION),
    # Arguments from Composio's published toolkit (owner, owner_type,
    # max_event_count); its reply is not documented, so the booking address
    # is taken only from ``booking_url`` (Calendly's own name for it) and
    # only as an https calendly.com address. The probe checks it first.
    LINK_EMAIL: ("CALENDLY_CREATE_SINGLE_USE_SCHEDULING_LINK", reads.CALENDLY_VERSION),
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
    NEW_INVOICE: {"account", "customer_id", "customer", "item_id", "item", "amount", "currency",
                  "description", "due", "memo", "bill_email", "seen", "today_numbers"},
    PAYMENT: {"account", "invoice_id", "number", "customer_id", "customer", "amount", "balance",
              "currency", "paid_on", "method"},
    NEW_CUSTOMER: {"account", "display_name", "email", "company", "phone"},
    BILLING_EMAIL: {"account", "customer_id", "customer", "current_email", "proposed_email",
                    "sync_token", "source_action_id"},
    INVOICE_MESSAGE: {"account", "invoice_id", "number", "customer", "balance", "currency",
                      "sync_token", "current_message", "message", "emailed"},
    CANCEL: {"account", "uuid", "kind", "start", "guest", "guest_email", "reason"},
    LINK_EMAIL: {"account", "event_type", "kind", "minutes", "to", "guest", "sender", "note",
                 "subject", "body", "source_action_id"},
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


def ceiling_on(action_type: str, env: Mapping[str, str] | None = None) -> bool:
    """WorkPal's ceiling: is this write built, checked and switched on here?
    New HubSpot and QuickBooks records need their own name too."""
    env = os.environ if env is None else env
    app = APP_OF.get(action_type)
    if app is None or app not in apps_on(env) or action_type not in TOOLS:
        return False
    return action_type not in OWN_SWITCH or OWN_SWITCH[action_type] in _switch_names(env)


def kind_of(action_type: str) -> str:
    """The kind of change the owner switches (WP79g): the ceiling's own name."""
    return OWN_SWITCH.get(action_type) or APP_OF.get(action_type, "")


def types_of(kind: str) -> tuple[str, ...]:
    return tuple(t for t in WRITE_TYPES if kind_of(t) == kind)


def type_on(action_type: str, env: Mapping[str, str] | None = None,
            root: Path | None = None) -> bool:
    """Is this one write on: WorkPal's ceiling and, given the business root,
    the owner's own choice (WP79g; the ceiling alone while that layer is off)."""
    if not ceiling_on(action_type, env):
        return False
    return root is None or app_switches.owner_on(root, kind_of(action_type), env)


def owner_off(root: Path | None, action_type: str, env: Mapping[str, str] | None = None) -> bool:
    """WorkPal allows this write, but the owner switched it off (WP79g)."""
    return (root is not None and ceiling_on(action_type, env)
            and not app_switches.owner_on(root, kind_of(action_type), env))


OWNER_OFF = ("You switched that off in Settings, so I won't do it. To turn it back on, "
             "open the app and go to Settings, then Connected apps.")
OWNER_OFF_CHECK = "Nothing was changed. You switched this off in Settings after you approved it."


def allowed_kinds(env: Mapping[str, str] | None = None) -> tuple[str, ...]:
    """The kinds WorkPal's ceiling allows here now."""
    return tuple(k for k in app_switches.KINDS if any(ceiling_on(t, env) for t in types_of(k)))


def blocked(kind: str) -> str:
    """Why WorkPal's ceiling stops a kind: "not_ready" (not built or not yet
    checked) or "paused" (the emergency stop)."""
    if kind in app_switches.NOT_READY_UNTIL or not any(t in TOOLS for t in types_of(kind)):
        return "not_ready"
    return "paused"


def switches(root: Path, env: Mapping[str, str] | None = None) -> dict[str, list[dict[str, Any]]]:
    """Per app, each kind of change and its state for the owner's Settings:
    "on", "off", "not_ready" (with the week it is due) or "paused" (WorkPal's
    emergency stop; the owner's choice is kept). Never ids."""
    allowed = set(allowed_kinds(env))
    mine = app_switches.choices(Path(root))
    out: dict[str, list[dict[str, Any]]] = {}
    for kind, app in app_switches.KINDS.items():
        if kind in allowed:
            entry: dict[str, Any] = {"kind": kind, "state": "on" if mine[kind] else "off"}
        elif blocked(kind) == "not_ready":
            entry = {"kind": kind, "state": "not_ready",
                     "ready_week": app_switches.NOT_READY_UNTIL.get(kind, "")}
        else:
            entry = {"kind": kind, "state": "paused", "chosen": mine[kind]}
        out.setdefault(app, []).append(entry)
    return out


class SwitchBlocked(ValueError):
    """The owner's choice was not saved. ``code`` is one of unknown_kind,
    on_must_be_true_or_false, not_ready, paused or refused."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(detail or code)
        self.code = code


def waiting_of(config: Any, kind: str) -> list[dict[str, Any]] | None:
    """This business's items of one kind still waiting for a decision, or
    None when they can't be listed."""
    import state_db

    types = types_of(kind)
    try:
        waiting = state_db.list_pending_actions(config, state="requested")
    except Exception:  # noqa: BLE001
        logger.exception("app switches: waiting items not listed")
        return None
    return [a for a in waiting if a.get("type") in types]


# What a cancelled item says, by where the owner switched its kind off.
CANCEL_REASONS: dict[str, str] = {
    "app": "Cancelled: you switched this kind of change off.",
    "call": "Cancelled: you switched this kind of change off on a call.",
    "slack": "Cancelled: you switched this kind of change off in Slack.",
}


def switch_kind(root: Path, config: Any, kind: Any, on: Any, actor: str,
                env: Mapping[str, str] | None = None, via: str = "app") -> dict[str, Any]:
    """WP79g: save the owner's on/off for one kind, from the app, a call or
    Slack. "On" only means WorkPal may propose it; every change still waits
    for the owner's yes. Turning on a kind WorkPal hasn't checked here is
    refused (a stored "on" would switch it on later without the owner
    choosing again). Turning off always saves, then cancels this business's
    waiting items of that kind; anything already approved is refused by the
    check before the claim. Raises SwitchBlocked."""
    import state_db

    if kind not in app_switches.KINDS:
        raise SwitchBlocked("unknown_kind")
    if not isinstance(on, bool):
        raise SwitchBlocked("on_must_be_true_or_false")
    if on and kind not in allowed_kinds(env):
        raise SwitchBlocked(blocked(kind))
    try:
        app_switches.set_choice(Path(root), kind, on, actor, via=via)
    except app_switches.SwitchRefused as exc:
        raise SwitchBlocked("refused", str(exc)) from exc
    out: dict[str, Any] = {"kind": kind, "on": on}
    if on:
        return out
    waiting = waiting_of(config, kind) if config is not None else None
    if waiting is None:
        out.update(cancelled=0, cancel_failed=True, list_failed=True)
        return out
    reason = CANCEL_REASONS.get(via, CANCEL_REASONS["app"])
    cancelled, failed = 0, False
    for action in waiting:
        try:
            if state_db.cancel_waiting_action(config, str(action["id"]), reason=reason) is not None:
                cancelled += 1
        except Exception:  # noqa: BLE001 - the choice is saved; the check is the backstop
            failed = True
    out["cancelled"] = cancelled
    if failed:
        out["cancel_failed"] = True
    return out


def records_on(app_key: str, env: Mapping[str, str] | None = None,
               root: Path | None = None) -> bool:
    """Are this app's new records switched on (for the app's status card)?"""
    return any(type_on(t, env, root) for t, app in APP_OF.items()
               if app == app_key and t in OWN_SWITCH)


def available(root: Path | None, action_type: str, env: Mapping[str, str] | None = None) -> bool:
    """Can this write be offered for this business right now?"""
    app = APP_OF.get(action_type)
    if root is None or app is None or not type_on(action_type, env, root):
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


def _one_unpaid(root: Path, customer: Any, number: Any, env: Mapping[str, str] | None,
                http: Any) -> Mapping[str, Any]:
    """The one unpaid invoice the owner named, by customer (and number)."""
    wanted = _norm(reads.clean_name(str(customer or "")))
    if len(wanted) < 2:
        raise WriteRefused("which customer? Tell me their name.")
    data = _read(root, "quickbooks", "QUICKBOOKS_QUERY_INVOICES", reads.QUICKBOOKS_VERSION,
                 {"query": f"SELECT * FROM Invoice WHERE Balance > '0' MAXRESULTS {MAX_UNPAID}"},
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
    if not _ID.match(_invoice_fields(rows[0])["invoice_id"]):
        raise WriteRefused("QuickBooks answered in a way I can't read.")
    return rows[0]


def plan_invoice_send(root: Path, customer: Any, number: Any = "", *,
                      env: Mapping[str, str] | None = None, http: Any = None) -> dict[str, Any]:
    record = _record(root, "quickbooks")
    row = _one_unpaid(root, customer, number, env, http)
    fields = _invoice_fields(row)
    send_to = _bill_email(row) or _bill_email(_read_invoice(root, fields["invoice_id"], env, http))
    if not send_to:
        raise WriteRefused("that invoice has no billing email in QuickBooks. Add one in QuickBooks "
                           "first.")
    return {"account": str(record["connected_account_id"]), **fields, "send_to": send_to}


_SYNC = re.compile(r"^\d{1,10}$")   # QuickBooks' version number on a record
MAX_SAID_OLD = 120       # an old message longer than this isn't read aloud (it's on the card)


def _lines_kept(text: Any) -> str:
    """A message as QuickBooks keeps it: its line breaks too (code review:
    putting an old message back must not flatten it)."""
    lines = str(text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return "\n".join(re.sub(r"[ \t]+", " ", x).strip() for x in lines).strip("\n").strip()


def _printable(text: str) -> bool:
    return all(ch.isprintable() or ch == "\n" for ch in text)


def _memo_of(row: Mapping[str, Any]) -> str:
    memo = row.get("CustomerMemo")
    return _lines_kept(memo.get("value") if isinstance(memo, Mapping) else "")


def plan_invoice_message(root: Path, customer: Any, number: Any = "", message: Any = "", *,
                         env: Mapping[str, str] | None = None, http: Any = None
                         ) -> dict[str, Any]:
    """WP79d-1c-3a: the owner's message on one unpaid invoice, the one the
    customer sees on it (QuickBooks invoices have no private note). Read
    fresh; nothing is changed or emailed here."""
    record = _record(root, "quickbooks")
    text = _lines_kept(message)
    if not text:
        raise WriteRefused("what should the message on the invoice say?")
    if len(text) > MAX_MEMO:
        raise WriteRefused(f"that message is {len(text)} characters; QuickBooks takes "
                           f"{MAX_MEMO}. Can you make it shorter?")
    if not _printable(text):
        raise WriteRefused("that message has characters I can't put on an invoice.")
    found = _invoice_fields(_one_unpaid(root, customer, number, env, http))
    account = str(record["connected_account_id"])
    row = _read_invoice(root, found["invoice_id"], env, http, account)
    fields = _invoice_fields(row)
    if Decimal(fields["balance"]) <= 0:
        raise WriteRefused(f"{_invoice_name(fields['number'])} is paid now.")
    sync = str(row.get("SyncToken") or "")
    if not _SYNC.match(sync):
        raise WriteRefused("QuickBooks answered in a way I can't read.")
    current = _memo_of(row)
    if current == text:
        raise WriteRefused(f"{_invoice_name(fields['number'])} already says that. Nothing to "
                           "change.")
    return {"account": account, "invoice_id": fields["invoice_id"], "number": fields["number"],
            "customer": fields["customer"], "balance": fields["balance"],
            "currency": fields["currency"], "sync_token": sync,
            "current_message": current[:MAX_MEMO], "message": text,
            "emailed": str(row.get("EmailStatus") or "") == "EmailSent"}


# -- WP79d-2b-1: Calendly, cancelling one booking --------------------------------------------

CALENDLY_EVENT_TOOL = "CALENDLY_GET_EVENT"     # one booking, read fresh before the claim
MAX_REASON = 300          # said back in full on a call
MAX_LOOKUPS = 10          # bookings whose guests are read to find a name
_BOOKING = re.compile(r"^[A-Za-z0-9-]{6,64}$")
_CLOCK = re.compile(r"^([01]?[0-9]|2[0-3]):([0-5][0-9])$")


def _calendly(root: Path, env: Mapping[str, str] | None, http: Any,
              account: str | None = None) -> tuple[Any, Mapping[str, Any]]:
    return _client(root, "calendly", env, http, account)


def _bookings(root: Path, today: date, tz: str, env: Mapping[str, str] | None, http: Any,
              account: str | None = None, on_day: date | None = None) -> list[Any]:
    """Active and cancelled bookings in the next 30 days, or on the one day
    the owner named (so a busy month never stops a cancel), as parsed."""
    client, record = _calendly(root, env, http, account)
    try:
        user = reads._calendly_user(root, record, client)
        arguments = (reads._week_args("", on_day, tz, 1) if on_day is not None
                     else reads._week_args("", today, tz, reads.BRIEF_DAYS))
        arguments["user"] = user
        data = client.execute_tool(reads.READS["calendly.week"].tool,
                                   str(record["connected_account_id"]),
                                   str(record.get("user_id") or ""), arguments,
                                   reads.CALENDLY_VERSION)
        events = reads.calendly_events(data, tz)
    except ComposioError as exc:
        logger.warning("app writes: calendly read failed (%s)", str(exc).split(":", 1)[0][:30])
        raise WriteRefused("I couldn't reach Calendly just now.") from None
    except reads.ReadFailed:
        raise WriteRefused("Calendly answered in a way I can't read.") from None
    if reads._has_next(data):
        raise WriteRefused("you have more bookings than I can read at once. Tell me the day "
                           "as well.")
    return events


def _guests(root: Path, uuid: str, env: Mapping[str, str] | None, http: Any,
            account: str | None = None) -> list[dict[str, Any]]:
    """A booking's guests (name kept to a name, email, active, paid), read fresh."""
    data = _read(root, "calendly", reads.CALENDLY_INVITEES_TOOL, reads.CALENDLY_VERSION,
                 {"uuid": uuid, "count": 10}, env, http, account)
    try:
        rows = reads._find_rows(data, ("email", "status"))
    except reads.ReadFailed:
        rows = None
    if rows is None:
        if reads._empty_collection(data):
            return []
        reads._log_shape("calendly", data)
        raise WriteRefused("Calendly answered in a way I can't read.")
    out = []
    for r in rows:
        email = str(r.get("email") or "").strip()
        out.append({"name": reads.guest_name(r.get("name")), "email": email,
                    "active": str(r.get("status") or "") == "active",
                    "paid": bool(r.get("payment")),
                    # Calendly records a reschedule as this booking cancelled
                    # and a new one made: the old guest row says so.
                    "rescheduled": r.get("rescheduled") is True})
    return out


def _who(guest: Mapping[str, Any]) -> str:
    return guest["name"] or guest["email"]


def _when_words(start: Any) -> str:
    return f"{_week_day(start.date())} at {reads.say_clock(start)}"


def plan_booking_cancel(root: Path, guest: Any = "", day: Any = "", time: Any = "",
                        reason: Any = "", *, now: Any, tz: str,
                        env: Mapping[str, str] | None = None, http: Any = None
                        ) -> dict[str, Any]:
    """WP79d-2b-1: one upcoming one-to-one Calendly booking, found in code by
    the guest's name or email and/or the day (and time). Read fresh;
    nothing is cancelled here."""
    from zoneinfo import ZoneInfo

    record = _record(root, "calendly")
    account = str(record["connected_account_id"])
    words = reads.clean_name(str(guest or ""))[:MAX_NAME]
    wanted = _norm(words)
    day_text, time_text = str(day or "").strip(), str(time or "").strip()
    try:
        on_day = date.fromisoformat(day_text) if day_text else None
    except ValueError:
        raise WriteRefused("which day? Give me the date, like December 18.") from None
    at = _CLOCK.match(time_text) if time_text else None
    if time_text and at is None:
        raise WriteRefused("what time is the booking?")
    if len(wanted) < 3 and on_day is None:
        raise WriteRefused("whose booking, or which day?")
    if 0 < len(wanted) < 3:
        wanted = ""        # "an" would match Dana, Ann and Brian: the day decides
    note = _one_line(reason, MAX_REASON + 1)
    if len(note) > MAX_REASON:
        raise WriteRefused(f"that reason is {len(note)} characters; keep it under "
                           f"{MAX_REASON}. Can you make it shorter?")
    local = now.astimezone(ZoneInfo(tz))
    found = [b for b in _bookings(root, local.date(), tz, env, http, account, on_day)
             if b.active and b.start > local
             and (on_day is None or b.start.date() == on_day)
             and (at is None or (b.start.hour, b.start.minute) == (int(at[1]), int(at[2])))]
    who = {}
    if wanted:
        if len(found) > MAX_LOOKUPS:
            raise WriteRefused("you have a lot of bookings coming up. Tell me the day as well.")
        matched = []
        for b in found:
            guests = [g for g in _guests(root, b.uuid, env, http, account) if g["active"]]
            hit = [g for g in guests if wanted in _norm(g["name"])
                   or wanted == _norm(g["email"])]
            if hit:
                matched.append(b)
                who[b.uuid] = guests
        found = matched
    if not found:
        what = f"for {words}" if words else ""
        when = f"on {_long_day(on_day)}" if on_day else "in the next 30 days"
        raise WriteRefused(" ".join(x for x in ("I can't find an upcoming Calendly booking",
                                                what, when) if x) + ", so nothing was cancelled.")
    if len(found) > 1:
        listed = "; ".join(f"{_when_words(b.start)}, {b.kind}" for b in found[:4])
        more = f", and {len(found) - 4} more" if len(found) > 4 else ""
        raise WriteRefused(f"{len(found)} bookings match: {listed}{more}. Which one? Tell me the "
                           "day and time.")
    booking = found[0]
    guests = who.get(booking.uuid)
    if guests is None:
        guests = [g for g in _guests(root, booking.uuid, env, http, account) if g["active"]]
    if booking.guests > 1 or len(guests) > 1:
        raise WriteRefused(f"the {booking.kind} {_when_words(booking.start)} has more than one "
                           "guest. I can't cancel group bookings yet; cancel it in Calendly.")
    if not guests or not _EMAIL.match(guests[0]["email"]):
        raise WriteRefused("I can't read who booked that one, so nothing was cancelled.")
    if guests[0]["paid"]:
        raise WriteRefused(f"{_who(guests[0])} paid for the {booking.kind}. I can't cancel paid "
                           "bookings yet; cancel it in Calendly so the refund is handled there.")
    if not _printable(note):
        raise WriteRefused("that reason has characters I can't send.")
    return {"account": account, "uuid": booking.uuid, "kind": booking.kind,
            "start": booking.start.isoformat(), "guest": guests[0]["name"],
            "guest_email": guests[0]["email"], "reason": note}


def _start_of(payload: Mapping[str, Any]) -> Any:
    from datetime import datetime as _dt

    return _dt.fromisoformat(str(payload["start"]))


def _guest_of(payload: Mapping[str, Any]) -> str:
    return payload["guest"] or payload["guest_email"]


# -- WP79d-2b-2: Calendly, emailing a one-time booking link ----------------------------------

CALENDLY_TYPES_TOOL = "CALENDLY_LIST_EVENT_TYPES"
LINK_SUBJECT = "A link to book a time"
LINK_SLOT = "[one-time booking link]"   # replaced, exactly once, by the link Calendly makes
MAX_NOTE = 300            # said back in full on a call
MAX_TYPES = 100           # event types read in one go
_EVENT_TYPE = re.compile(r"^https://api\.calendly\.com/event_types/[A-Za-z0-9-]{6,64}$")
# The only address a link may have: Calendly's own site, a plain path.
_BOOKING_URL = re.compile(r"^https://calendly\.com/[A-Za-z0-9._~/-]{1,300}$")


@dataclass(frozen=True)
class EventType:
    uri: str
    name: str
    minutes: int
    active: bool
    solo: bool


def calendly_event_types(data: Any) -> list[EventType]:
    """The owner's event types from a CALENDLY_LIST_EVENT_TYPES reply."""
    rows = reads._find_rows(data, ("uri", "name"))
    if rows is None:
        if reads._empty_collection(data):
            return []
        reads._log_shape("calendly", data)
        raise WriteRefused("Calendly answered in a way I can't read.")
    out = []
    for r in rows:
        uri = str(r.get("uri") or "")
        if not _EVENT_TYPE.fullmatch(uri):
            raise WriteRefused("Calendly answered in a way I can't read.")
        try:
            minutes = int(r.get("duration") or 0)
        except (TypeError, ValueError):
            minutes = 0
        out.append(EventType(uri, reads._plain(r.get("name"))[:60], minutes,
                             r.get("active") is True,
                             # One host, one guest a time. Group, round-robin
                             # and collective types are refused for now.
                             str(r.get("kind") or "solo") == "solo"
                             and not r.get("pooling_type")))
    return out


def _event_types(root: Path, env: Mapping[str, str] | None, http: Any,
                 account: str) -> tuple[list[EventType], bool]:
    client, record = _calendly(root, env, http, account)
    try:
        user = reads._calendly_user(root, record, client)
        data = client.execute_tool(CALENDLY_TYPES_TOOL, str(record["connected_account_id"]),
                                   str(record.get("user_id") or ""),
                                   {"user": user, "count": MAX_TYPES}, reads.CALENDLY_VERSION)
    except ComposioError as exc:
        logger.warning("app writes: calendly read failed (%s)", str(exc).split(":", 1)[0][:30])
        raise WriteRefused("I couldn't reach Calendly just now.") from None
    except reads.ReadFailed:
        raise WriteRefused("Calendly answered in a way I can't read.") from None
    return calendly_event_types(data), reads._has_next(data)


def _kind_words(t: EventType | Mapping[str, Any]) -> str:
    name, minutes = ((t.name, t.minutes) if isinstance(t, EventType)
                     else (t["kind"], t["minutes"]))
    return f"{name} ({minutes} min)" if minutes else name


def _a(word: str) -> str:
    return ("an " if word[:1].lower() in "aeiou" else "a ") + word


def _first(name: str) -> str:
    return name.split()[0] if name.strip() else ""


def link_body(guest: str, note: str, kind: str, owner: str) -> str:
    """The email, with the link's place held by LINK_SLOT (filled after the yes)."""
    parts = [f"Hi {_first(guest) or 'there'},"]
    if note:
        parts.append(note)
    parts.append(f"Here's a link to book {_a(kind)} with me. It works for one booking:\n"
                 f"{LINK_SLOT}")
    if owner:
        parts.append(owner)
    return "\n\n".join(parts)


def plan_booking_link(root: Path, event_type: Any = "", to: Any = "", note: Any = "",
                      guest: Any = "", *, sender: str = "", owner: str = "",
                      source_action_id: str = "",
                      env: Mapping[str, str] | None = None, http: Any = None
                      ) -> dict[str, Any]:
    """WP79d-2b-2: one active one-to-one event type, found in code, and one
    exact address. Read fresh; no link is made and nothing is sent here."""
    record = _record(root, "calendly")
    account = str(record["connected_account_id"])
    address = str(to or "").strip()
    if not _EMAIL.match(address):
        raise WriteRefused("I need the exact email address to send the link to. Do you have "
                           "it, or shall I look them up?")
    text = _lines_kept(note)
    if len(text) > MAX_NOTE:
        raise WriteRefused("that note is too long to send. Can you make it a sentence or two?")
    if not _printable(text) or LINK_SLOT in text:
        raise WriteRefused("that note has characters I can't send.")
    words = reads.clean_name(str(event_type or ""))[:MAX_NAME]
    wanted = _norm(words)
    types, more = _event_types(root, env, http, account)
    live = [t for t in types if t.active]
    if wanted:
        hit = [t for t in live if wanted in _norm(t.name)]
        exact = [t for t in hit if _norm(t.name) == wanted]
        hit = exact or hit
        if not hit:
            off = [t for t in types if not t.active and wanted in _norm(t.name)]
            if off:
                raise WriteRefused(f"your {off[0].name} is turned off in Calendly, so I can't "
                                   "make a link for it.")
            if more:
                raise WriteRefused("you have more Calendly events than I can read at once. "
                                   "Tell me the event's exact name.")
            names = ", ".join(t.name for t in live[:5])
            raise WriteRefused(f"I can't find a Calendly event called {words}."
                               + (f" Yours are: {names}." if names else ""))
    elif len(live) == 1 and not more:
        hit = live
    elif not live:
        raise WriteRefused("you have no Calendly events turned on, so I can't make a link.")
    else:
        hit = live
    if len(hit) > 1:
        listed = " and ".join(_kind_words(t) for t in hit[:2]) if len(hit) == 2 else (
            ", ".join(_kind_words(t) for t in hit[:4])
            + (f", and {len(hit) - 4} more" if len(hit) > 4 else ""))
        raise WriteRefused(f"you have {len(hit)} that match: {listed}. Which one?")
    chosen = hit[0]
    if not chosen.solo:
        raise WriteRefused(f"your {chosen.name} is a group or shared event. I can only make "
                           "links for one-to-one events for now.")
    if not chosen.name.strip():
        raise WriteRefused("Calendly answered in a way I can't read.")
    name = reads.guest_name(guest)
    return {"account": account, "event_type": chosen.uri, "kind": chosen.name,
            "minutes": chosen.minutes, "to": address, "guest": name,
            "sender": sender if _EMAIL.match(sender or "") else "",
            "note": text, "subject": LINK_SUBJECT,
            "body": link_body(name, text, chosen.name, _one_line(owner, 40)),
            "source_action_id": str(source_action_id or "")}


def relink_source_problem(source: Mapping[str, Any] | None) -> str | None:
    """WP79d-2b-2: may this action be the reason for a new link? Only a
    Calendly cancel that went through, to a guest with an email."""
    if source is None:
        return "I can't find that cancelled booking."
    payload = source.get("payload") or {}
    if (str(source.get("type") or "") != CANCEL
            or payload_problem(CANCEL, payload) is not None):
        return "I can only offer a new link after cancelling a Calendly booking."
    if str(source.get("state") or "") != "executed":
        return "that booking wasn't cancelled, so there's no new time to book."
    return None


def _link_who(payload: Mapping[str, Any]) -> str:
    return _first(payload["guest"]) or payload["to"]


def booking_url(data: Any) -> str:
    """The new link from Calendly's reply: ``booking_url`` only, and only an
    https calendly.com address. "" when there is none."""
    for _ in range(4):
        if not isinstance(data, Mapping):
            return ""
        value = data.get("booking_url")
        if isinstance(value, str):
            return value if _BOOKING_URL.fullmatch(value) else ""
        inner = [v for k, v in data.items() if k in ("resource", "data", "response_data")]
        if len(inner) != 1:
            return ""
        data = inner[0]
    return ""


def filled_body(payload: Mapping[str, Any], url: str) -> str:
    """The approved email with the new link in its one place. Refuses
    (ValueError) anything but one https calendly.com link in one slot."""
    body = str(payload["body"])
    if not _BOOKING_URL.fullmatch(url or "") or body.count(LINK_SLOT) != 1:
        raise ValueError("no single place for one Calendly link")
    return body.replace(LINK_SLOT, url)


class LinkUnconfirmed(RuntimeError):
    """Calendly was reached but no usable link came back: it may exist, unsent."""


def _invoice_choice(f: Mapping[str, str]) -> str:
    bits = [f"invoice {f['number']}" if f["number"] else "an invoice with no number",
            reads.say_money(Decimal(f["balance"]), f["currency"])]
    if f["due"]:
        bits.append(f"due {_long_day(date.fromisoformat(f['due']))}")
    return ", ".join(bits)


# -- WP79d-1a: QuickBooks records (a new invoice; a payment on one invoice) ------------------

MAX_MEMO = 1000          # QuickBooks' own limit for the message on an invoice
MAX_DESCRIPTION = 200
MAX_METHOD = 40
MAX_UNPAID = 1000        # one customer's unpaid invoices: QuickBooks' most in one read
_BILLABLE = ("Service", "NonInventory")   # never stock items: billing those moves inventory


def _quoted_list(names: list[str]) -> str:
    """"A", "A or B", "A, B or C"."""
    if len(names) < 2:
        return "".join(names)
    return ", ".join(names[:-1]) + " or " + names[-1]


def _money_of(value: Any, currency: str) -> str:
    return reads.say_money(Decimal(str(value)), currency or "USD")


def _ref_value(row: Mapping[str, Any], key: str) -> str:
    ref = row.get(key)
    return str(ref.get("value") or "") if isinstance(ref, Mapping) else ""


def _customer_rows(data: Any) -> list[Mapping[str, Any]]:
    rows = reads._find_rows(data, ("Id", "DisplayName"))
    if rows is None:
        if reads._no_rows(data):
            return []
        reads._log_shape("quickbooks", data)
        raise WriteRefused("QuickBooks answered in a way I can't read.")
    return [r for r in rows if r.get("Active") is not False]


def _find_customer(root: Path, customer: Any, env: Mapping[str, str] | None,
                   http: Any, nothing: str = "made",
                   offer_add: bool = False) -> Mapping[str, Any]:
    """One active QuickBooks customer, by the owner's words for the name."""
    name = reads.clean_name(str(customer or ""))
    wanted = _norm(name)
    if len(wanted) < 2:
        raise WriteRefused("which customer? Tell me their name.")
    data = _read(root, "quickbooks", "QUICKBOOKS_QUERY_CUSTOMERS", reads.QUICKBOOKS_VERSION,
                 {"query": f"SELECT * FROM Customer WHERE DisplayName LIKE '%{name}%' "
                           "MAXRESULTS 10"}, env, http)
    rows = _customer_rows(data)
    exact = [r for r in rows if _norm(r.get("DisplayName")) == wanted]
    found = exact or [r for r in rows if wanted in _norm(r.get("DisplayName"))]
    if not found:
        offer = " If they're new, want me to add them first?" if offer_add else ""
        raise WriteRefused(f"I can't find {name} in QuickBooks, so nothing was {nothing}. If "
                           f"they're under another name, tell me.{offer}")
    if len(found) > 1:
        names = [_one_line(reads._plain(r.get("DisplayName")), MAX_NAME) for r in found[:3]]
        raise WriteRefused(f"QuickBooks has more than one customer like that: "
                           f"{_quoted_list(names)}. Which one?")
    if not _ID.match(str(found[0].get("Id") or "")):
        raise WriteRefused("QuickBooks answered in a way I can't read.")
    return found[0]


def _customer_invoices(root: Path, customer_id: str, env: Mapping[str, str] | None, http: Any,
                       account: str | None = None) -> list[Mapping[str, Any]]:
    data = _read(root, "quickbooks", "QUICKBOOKS_QUERY_INVOICES", reads.QUICKBOOKS_VERSION,
                 # Newest first: the double-invoice guard needs the latest ones.
                 {"query": f"SELECT * FROM Invoice WHERE CustomerRef = '{customer_id}' "
                           f"ORDERBY MetaData.CreateTime DESC MAXRESULTS {reads.MAX_ROWS}"},
                 env, http, account)
    return [r for r in _invoice_rows(data) if _ref_value(r, "CustomerRef") == customer_id]


def _line_total(row: Mapping[str, Any]) -> Decimal | None:
    """The invoice's lines before tax, or None if they can't be read."""
    lines = row.get("Line")
    if not isinstance(lines, list):
        return None
    total = Decimal(0)
    try:
        for line in lines:
            if isinstance(line, Mapping) and line.get("DetailType") == "SalesItemLineDetail":
                total += Decimal(str(line.get("Amount")))
    except InvalidOperation:
        return None
    return total


def _same_amount(row: Mapping[str, Any], amount: Decimal) -> bool:
    """Is this invoice for the amount (before tax, or in all)?"""
    if _line_total(row) == amount:
        return True
    try:
        return Decimal(str(row.get("TotalAmt"))) == amount
    except InvalidOperation:
        return False


def _last_item_id(rows: list[Mapping[str, Any]]) -> str:
    """The item on this customer's most recent invoice, if any."""
    def order(r: Mapping[str, Any]) -> tuple[str, int]:
        num = str(r.get("Id") or "")
        return (str(r.get("TxnDate") or ""), int(num) if num.isdigit() else 0)

    for row in sorted(rows, key=order, reverse=True)[:1]:
        for line in row.get("Line") or []:
            if isinstance(line, Mapping) and line.get("DetailType") == "SalesItemLineDetail":
                detail = line.get("SalesItemLineDetail")
                if isinstance(detail, Mapping):
                    return _ref_value(detail, "ItemRef")
    return ""


def _items(root: Path, env: Mapping[str, str] | None, http: Any) -> list[tuple[str, str]]:
    """The owner's active service and non-stock items, (id, name), by name."""
    data = _read(root, "quickbooks", "QUICKBOOKS_QUERY_ITEMS", QB_RECORDS_VERSION,
                 {"query": "SELECT * FROM Item WHERE Active = true MAXRESULTS 1000"}, env, http)
    rows = reads._find_rows(data, ("Id", "Name"))
    if rows is None:
        if reads._no_rows(data):
            return []
        reads._log_shape("quickbooks", data)
        raise WriteRefused("QuickBooks answered in a way I can't read.")
    out = [(str(r["Id"]), _one_line(reads._plain(r.get("Name")), MAX_NAME)) for r in rows
           if r.get("Active") is not False and r.get("Type") in _BILLABLE
           and _ID.match(str(r.get("Id") or ""))]
    return sorted(((i, n) for i, n in out if n), key=lambda x: x[1].lower())


def _which_item(items: list[tuple[str, str]], last_id: str) -> str:
    last = next((n for i, n in items if i == last_id), "")
    others = [n for _, n in items if n != last]
    more = " Or say another." if len(items) > 3 else ""
    if last:
        rest = others[:2]
        tail = (" Or " + ", or ".join(rest) + "?") if rest else ""
        return f"Which QuickBooks item: {last}, like last time?{tail}{more}"
    return f"Which QuickBooks item: {_quoted_list(others[:3])}?{more}"


def _pick_item(items: list[tuple[str, str]], words: Any, last_id: str) -> tuple[str, str]:
    if not items:
        raise WriteRefused("your QuickBooks has no items to bill with. Add one there, then ask "
                           "me again. Nothing was made.")
    wanted = _norm(words)
    if wanted:
        exact = [x for x in items if _norm(x[1]) == wanted]
        near = exact or [x for x in items if wanted in _norm(x[1])]
        if len(near) == 1:
            return near[0]
        raise WriteRefused(("I can't find that item in QuickBooks. " if not near else "")
                           + _which_item(near if near else items, last_id))
    if len(items) == 1:
        return items[0]
    raise WriteRefused(_which_item(items, last_id))


def _due_day(words: Any, today: date) -> str:
    text = str(words or "").strip()
    if not text:
        raise WriteRefused("when is it due? Tell me the date.")
    try:
        day = date.fromisoformat(text[:10])
    except ValueError:
        raise WriteRefused("I need the due date as a date.") from None
    if day < today:
        raise WriteRefused("that due date has passed. Tell me the date it's due.")
    if (day - today).days > 366:
        raise WriteRefused("that due date looks wrong. Say it again with the year.")
    return day.isoformat()


def _customer_by_id(root: Path, customer_id: str, env: Mapping[str, str] | None,
                    http: Any) -> Mapping[str, Any]:
    if not _ID.match(str(customer_id or "")):
        raise WriteRefused("QuickBooks answered in a way I can't read.")
    data = _read(root, "quickbooks", "QUICKBOOKS_QUERY_CUSTOMERS", reads.QUICKBOOKS_VERSION,
                 {"query": f"SELECT * FROM Customer WHERE Id = '{customer_id}'"}, env, http)
    rows = [r for r in _customer_rows(data) if str(r.get("Id")) == str(customer_id)]
    if len(rows) != 1:
        raise WriteRefused("that customer isn't in QuickBooks any more. Reject it and ask again.")
    return rows[0]


_SOURCE_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,80}$")


def _customer_now(root: Path, customer_id: str, env: Mapping[str, str] | None, http: Any,
                  account: str | None = None) -> Mapping[str, Any]:
    """One customer, read fresh by id (the query WP79d-1a already runs)."""
    if not _ID.match(str(customer_id or "")):
        raise WriteRefused("QuickBooks answered in a way I can't read.")
    data = _read(root, "quickbooks", "QUICKBOOKS_QUERY_CUSTOMERS", reads.QUICKBOOKS_VERSION,
                 {"query": f"SELECT * FROM Customer WHERE Id = '{customer_id}'"}, env, http,
                 account)
    rows = [r for r in _customer_rows(data) if str(r.get("Id")) == str(customer_id)]
    if len(rows) != 1 or str(rows[0].get("Active", True)).lower() == "false":
        raise WriteRefused("that customer isn't active in QuickBooks any more.")
    return rows[0]


def _primary_email(row: Mapping[str, Any]) -> str:
    mail = row.get("PrimaryEmailAddr")
    address = str(mail.get("Address") or "").strip() if isinstance(mail, Mapping) else ""
    return address if _EMAIL.match(address) else ""


def billing_source_problem(source: Mapping[str, Any] | None) -> str | None:
    """WP79d-1d: may this action be the reason to save an address? Only an
    invoice email that went out to an address the owner typed."""
    if source is None:
        return "I can't find that invoice email."
    payload = source.get("payload") or {}
    if (str(source.get("type") or "") != SEND_INVOICE or not _typed(payload)
            or payload_problem(SEND_INVOICE, payload) is not None):
        return "I can only save an address you typed when sending an invoice."
    if str(source.get("state") or "") != "executed":
        return "that invoice email hasn't gone out, so there's nothing to save yet."
    return None


def plan_billing_email(root: Path, source: Mapping[str, Any], *,
                       env: Mapping[str, str] | None = None, http: Any = None) -> dict[str, Any]:
    """WP79d-1d: save the typed address an invoice went to as that customer's
    email in QuickBooks. The customer and their email now are read fresh;
    nothing is stored or changed here."""
    problem = billing_source_problem(source)
    if problem is not None:
        raise WriteRefused(problem)
    sent = source["payload"]
    account = str(sent["account"])
    record = _record(root, "quickbooks")
    if str(record["connected_account_id"]) != account:
        raise WriteRefused("QuickBooks was reconnected since that invoice went out, so I "
                           "won't change the customer.")
    row = _read_invoice(root, str(sent["invoice_id"]), env, http, account)
    customer_id = _ref_value(row, "CustomerRef")
    ref = row.get("CustomerRef")
    on_invoice = str(ref.get("name") or "").strip() if isinstance(ref, Mapping) else ""
    if on_invoice and on_invoice.lower() != str(sent["customer"]).strip().lower():
        # code review: the invoice moved to another customer since it went out.
        raise WriteRefused(f"that invoice belongs to {_one_line(on_invoice, MAX_NAME)} in "
                           "QuickBooks now, not the customer it was sent for. Nothing was "
                           "changed.")
    customer = _customer_now(root, customer_id, env, http, account)
    name = _one_line(customer.get("DisplayName") or sent["customer"], MAX_NAME)
    current, proposed = _primary_email(customer), str(sent["send_to"])
    if current.lower() == proposed.lower():
        raise WriteRefused(f"{proposed} is already {name}'s email in QuickBooks. Nothing to "
                           "change.")
    sync = str(customer.get("SyncToken") or "")
    if not _SYNC.match(sync):
        raise WriteRefused("QuickBooks answered in a way I can't read.")
    return {"account": account, "customer_id": customer_id, "customer": name,
            "current_email": current, "proposed_email": proposed, "sync_token": sync,
            "source_action_id": str(source.get("id") or "")}


def billing_offer_line(payload: Mapping[str, Any]) -> str:
    """Said once after an invoice went to a typed address; queues nothing."""
    return (f" Save {payload['send_to']} as {payload['customer']}'s billing email in "
            "QuickBooks? That needs its own yes. If not, their record stays as it is.")


MAX_LINES = 10          # lines on one invoice: each is read back


def _said_line(text: Any, n: int) -> dict[str, str]:
    """One extra line as the model passes it: "amount | item | what it's for"."""
    parts = [p.strip() for p in str(text or "").split("|", 2)]   # a description may hold "|"
    if not parts[0]:
        raise WriteRefused(f"I didn't catch line {n}. Say it as the amount, the item, then what "
                           "it's for.")
    parts += [""] * (3 - len(parts))
    return {"amount": parts[0], "item": parts[1], "description": parts[2]}


def _invoice_lines(amount: Any, item: Any, description: Any, more_lines: Any,
                   lines: Any) -> list[dict[str, str]]:
    """The lines as said (first line + ``more_lines``) or as edited (``lines``),
    amounts checked; items are matched later, against QuickBooks."""
    if lines is not None:
        raw = [{"amount": str(x.get("amount") or ""), "item": str(x.get("item") or ""),
                "item_id": str(x.get("item_id") or ""),
                "description": str(x.get("description") or "")} for x in lines]
    else:
        raw = [{"amount": str(amount or ""), "item": str(item or ""),
                "description": str(description or "")}]
        if more_lines:
            if isinstance(more_lines, str) or not isinstance(more_lines, (list, tuple)):
                raise WriteRefused("I didn't catch the other lines. Say each as the amount, the "
                                   "item, then what it's for.")
            raw += [_said_line(t, i + 2) for i, t in enumerate(more_lines)]
    if not raw:
        raise WriteRefused("how much is the invoice for?")
    if len(raw) > MAX_LINES:
        raise WriteRefused("an invoice here can have up to 10 lines. Nothing was made. Split "
                           "it into two invoices, or combine some lines.")
    out = []
    for n, line in enumerate(raw, start=1):
        minus = str(line["amount"]).strip().lower().startswith(("-", "minus", "less"))
        value = "" if minus else _amount(line["amount"])
        if (minus or (value and Decimal(value) <= 0)) and len(raw) > 1:
            raise WriteRefused(f"line {n} has to be more than zero. I can't put a discount or "
                               "credit on an invoice yet. Nothing was made.")
        if not value or Decimal(value) <= 0:
            raise WriteRefused("how much is the invoice for?" if len(raw) == 1 else
                               f"how much is line {n}?")
        what = (_one_line(reads._plain(line["description"]), MAX_DESCRIPTION)
                if line["description"].strip() else "")
        out.append({"amount": value, "item": line["item"], "description": what,
                    "item_id": line.get("item_id", "")})
    return out


def _line_item(items: list[tuple[str, str]], line: Mapping[str, str], last_id: str,
               n: int, count: int, currency: str) -> tuple[str, str]:
    if line.get("item_id"):
        # Picked in the app's list: it must still be one of the owner's
        # active service items, read fresh (never a name match).
        hit = [x for x in items if x[0] == line["item_id"]]
        if not hit:
            raise WriteRefused(f"the item on line {n} isn't active in QuickBooks any more. Pick "
                               "another. Nothing was changed.")
        return hit[0]
    try:
        return _pick_item(items, line["item"], last_id if n == 1 else "")
    except WriteRefused as exc:
        if count == 1:
            raise
        where = f"for line {n}, the {_money_of(line['amount'], currency)} one"
        raise WriteRefused(str(exc).replace("Which QuickBooks item", f"Which QuickBooks item "
                                            f"{where}", 1)) from None


def plan_invoice_create(root: Path, customer: Any, amount: Any, due_date: Any, *,
                        description: Any = "", item: Any = "", memo: Any = "", today: date,
                        env: Mapping[str, str] | None = None, http: Any = None,
                        customer_id: str | None = None, more_lines: Any = None,
                        lines: Any = None) -> dict[str, Any]:
    """A new invoice for one customer: one line, or (WP79d-1c-2a) up to 10.
    Nothing is sent: emailing it is the separate ``quickbooks.send_invoice``,
    with its own yes and PIN. ``lines``: every line as edited in the app."""
    record = _record(root, "quickbooks")
    said = _invoice_lines(amount, item, description, more_lines, lines)
    total = sum((Decimal(x["amount"]) for x in said), Decimal(0))
    if total > Decimal("1000000000"):
        raise WriteRefused("I didn't catch the amount as a number.")
    value = f"{total.normalize():f}"
    due = _due_day(due_date, today)
    note = re.sub(r"\s+", " ", str(memo or "")).strip()
    if len(note) > MAX_MEMO:
        raise WriteRefused("that note is too long for QuickBooks. Keep it under 1,000 "
                           "characters.")
    note = _one_line(note, MAX_MEMO)
    found = (_customer_by_id(root, customer_id, env, http) if customer_id is not None else
             _find_customer(root, customer, env, http, offer_add=type_on(NEW_CUSTOMER, env, root)))
    customer_id = str(found["Id"])
    invoices = _customer_invoices(root, customer_id, env, http)
    currency = _ref_value(found, "CurrencyRef").upper()[:3] or "USD"
    items, last_id = _items(root, env, http), _last_item_id(invoices)
    made = []
    for n, line in enumerate(said, start=1):
        item_id, item_name = _line_item(items, line, last_id, n, len(said), currency)
        made.append({"item_id": item_id, "item": item_name, "amount": line["amount"],
                     "description": line["description"]})
    mail = found.get("PrimaryEmailAddr")
    address = str(mail.get("Address") or "").strip() if isinstance(mail, Mapping) else ""
    same = [r for r in invoices if _same_amount(r, Decimal(value))]
    first = made[0]
    shape = ({"item_id": first["item_id"], "item": first["item"],
              "description": first["description"]} if len(made) == 1 else {"lines": made})
    return {"account": str(record["connected_account_id"]), "customer_id": customer_id,
            "customer": _one_line(reads._plain(found.get("DisplayName")), MAX_NAME),
            **shape, "amount": value, "currency": currency,
            "due": due, "memo": note,
            "bill_email": address if _EMAIL.match(address) else "",
            # The invoices this customer already has for this amount: one
            # made after the read-back stops this one (no double invoice).
            "seen": sorted({str(r.get("Id")) for r in same}),
            # Said in the read-back: one for this amount is already dated today.
            "today_numbers": sorted({_one_line(reads._plain(r.get("DocNumber") or ""), 30)
                                     for r in same
                                     if str(r.get("TxnDate") or "")[:10] == today.isoformat()
                                     } - {""})[:5]}


def _paid_day(words: Any, today: date) -> str:
    text = str(words or "").strip().lower()
    if text in ("", "today"):
        return today.isoformat()
    if text == "yesterday":
        return date.fromordinal(today.toordinal() - 1).isoformat()
    try:
        day = date.fromisoformat(text[:10])
    except ValueError:
        raise WriteRefused("which day did they pay? Tell me the date.") from None
    if day > today:
        raise WriteRefused("that day hasn't come yet. Which day did they pay?")
    if (today - day).days > 366:
        raise WriteRefused("that date looks wrong. Say it again with the year.")
    return day.isoformat()


def _unpaid_for(root: Path, customer_id: str, env: Mapping[str, str] | None,
                http: Any) -> list[Mapping[str, Any]]:
    """This one customer's unpaid invoices (found by id, not by a name match),
    newest first, so a pick list's first rows really are the newest."""
    data = _read(root, "quickbooks", "QUICKBOOKS_QUERY_INVOICES", reads.QUICKBOOKS_VERSION,
                 {"query": f"SELECT * FROM Invoice WHERE CustomerRef = '{customer_id}' AND "
                           f"Balance > '0' ORDERBY TxnDate DESC MAXRESULTS {MAX_UNPAID}"},
                 env, http)
    return [r for r in _invoice_rows(data) if _ref_value(r, "CustomerRef") == customer_id
            and Decimal(_invoice_fields(r)["balance"]) > 0]


MAX_SPLITS = 10         # invoices one payment may be spread across
_SPLIT_KEYS = {"invoice_id", "number", "balance", "amount"}
_SEPARATORS = re.compile(r"(?i)\s*(?:,|;|&|\+|\band\b)\s*")


# What an invoice number may carry into a query: no quote or backslash, so
# nothing can break out of the quoted value. QuickBooks numbers like
# "2024/15" or "A.7" keep their marks.
_DOC_SAFE = re.compile(r"[^A-Za-z0-9 ./_-]")
_DIGIT_RUNS = re.compile(r"^\d+(?:\s+\d+)+$")


def _doc(words: Any) -> str:
    return re.sub(r"\s+", " ", _DOC_SAFE.sub("", str(words or ""))).strip()[:21]


def _numbers(words: Any) -> list[str]:
    """The invoice numbers the owner said: "1050", "1050 and 1051", "#1050, #1051",
    "1050 1051" (numbers apart by spaces only when each is all digits)."""
    text = re.sub(r"(?i)\binvoices?\b|\bnumbers?\b|#", " ", str(words or ""))
    out: list[str] = []
    for part in _SEPARATORS.split(text):
        part = part.strip()
        pieces = part.split() if _DIGIT_RUNS.match(part) else [part]
        for piece in pieces:
            doc = _doc(piece)
            if doc and doc not in out:
                out.append(doc)
    return out


def _invoices_numbered(root: Path, customer_id: str, doc: str, env: Mapping[str, str] | None,
                       http: Any) -> list[Mapping[str, Any]]:
    """This customer's invoices with this number, paid or not, read directly
    (not looked for among a list, so no limit on how many they have)."""
    doc = _doc(doc)
    if not doc or not _ID.match(customer_id):
        return []
    data = _read(root, "quickbooks", "QUICKBOOKS_QUERY_INVOICES", reads.QUICKBOOKS_VERSION,
                 {"query": f"SELECT * FROM Invoice WHERE DocNumber = '{doc}' AND "
                           f"CustomerRef = '{customer_id}' MAXRESULTS 10"}, env, http)
    hits = [r for r in _invoice_rows(data) if _norm(r.get("DocNumber")) == _norm(doc)
            and _ref_value(r, "CustomerRef") == customer_id]
    if hits:
        return hits
    # Said a little differently ("2024 15" for "2024/15"): look among their
    # unpaid invoices the way WP79d-1a did, ignoring marks on both sides.
    return [r for r in _unpaid_for(root, customer_id, env, http)
            if _norm(r.get("DocNumber")) == _norm(doc)]


def _pay_order(row: Mapping[str, Any]) -> tuple[str, str, int, str]:
    """Oldest due first; no due date counts from the invoice date; then the
    invoice date, then the id, so the order never depends on how QuickBooks
    answered."""
    f = _invoice_fields(row)
    made = str(row.get("TxnDate") or "")[:10]
    return (f["due"] or made, made, int(f["invoice_id"]) if f["invoice_id"].isdigit() else 0,
            f["invoice_id"])


def _covered(out: list[Mapping[str, str]]) -> str:
    names = [s["number"] for s in out]
    if len(names) == 1:
        return f"invoice {names[0]}"
    return "invoices " + ", ".join(names[:-1]) + " and " + names[-1]


def _split(value: str, rows: list[Mapping[str, Any]], customer: str,
           app: bool = False) -> list[dict[str, str]]:
    """The payment spread over these invoices, oldest due first: each paid in
    full until the money runs out, so only the last may be part paid."""
    left = Decimal(value)
    out: list[dict[str, str]] = []
    for row in sorted(rows, key=_pay_order):
        f = _invoice_fields(row)
        if left <= 0:
            nxt = ("Reject it and ask again." if app else
                   "Tell me just the invoices it's for.")
            raise WriteRefused(f"{_money_of(value, f['currency'])} covers {_covered(out)} and "
                               f"leaves nothing for invoice {f['number']}. Nothing was "
                               f"recorded. {nxt}")
        take = min(Decimal(f["balance"]), left).quantize(Decimal("0.01"))
        out.append({"invoice_id": f["invoice_id"], "number": f["number"],
                    "balance": f["balance"], "amount": f"{take.normalize():f}"})
        left -= take
    if left > 0:
        total = sum((Decimal(s["balance"]) for s in out), Decimal(0))
        cur = _invoice_fields(rows[0])["currency"]
        raise WriteRefused(f"those invoices only have {_money_of(total, cur)} left together, so "
                           f"I can't record {_money_of(value, cur)}. Nothing was recorded. Is "
                           "another invoice part of it? Tell me its number, or record the "
                           f"extra {_money_of(left, cur)} in QuickBooks yourself.")
    return out


def _which_invoice(customer: str, rows: list[Mapping[str, Any]]) -> str:
    parts = []
    for r in rows[:5]:
        f = _invoice_fields(r)
        bits = [f["number"] or "one with no number", _money_of(f["balance"], f["currency"])]
        if f["due"]:
            bits.append(f"due {_long_day(date.fromisoformat(f['due']))}")
        parts.append(", ".join(bits))
    listed = parts[0] if len(parts) == 1 else "; ".join(parts[:-1]) + "; and " + parts[-1]
    return (f"{customer} has {len(rows)} unpaid invoices: {listed}. Which one did they pay? "
            "If it covers more than one, tell me each number.")


def _invoice_name(number: str) -> str:
    return f"Invoice {number}" if number else "That invoice"


def plan_payment(root: Path, customer: Any, amount: Any, number: Any = "", paid_on: Any = "",
                 method: Any = "", *, today: date, env: Mapping[str, str] | None = None,
                 http: Any = None, invoice_id: str | None = None,
                 invoice_ids: list[str] | None = None) -> dict[str, Any]:
    """A payment the customer already made, recorded on one unpaid invoice,
    or (WP79d-1c) spread over several of the same customer's, oldest due
    first. Never a charge: ``process_payment`` is always false (see
    ``AppWriter.call``). ``invoice_id`` / ``invoice_ids``: a change made in
    the app stays on the same invoice, or the same invoices."""
    record = _record(root, "quickbooks")
    if invoice_ids is not None:
        return _plan_split_edit(root, record, amount, paid_on, method, invoice_ids,
                                today=today, env=env, http=http)
    if invoice_id is None and len(_norm(reads.clean_name(str(customer or "")))) < 2:
        raise WriteRefused("which customer paid? Tell me their name.")
    value = _amount(amount)
    if not value or Decimal(value) <= 0:
        raise WriteRefused("how much did they pay?")
    day = _paid_day(paid_on, today)
    how = _one_line(reads._plain(method), MAX_METHOD).lower()
    if invoice_id is not None:
        row = _read_invoice(root, str(invoice_id), env, http)
        fields = _invoice_fields(row)
        customer_id = _ref_value(row, "CustomerRef")
        if Decimal(fields["balance"]) <= 0:
            raise WriteRefused(f"{_invoice_name(fields['number'])} is already paid in full. "
                               "Nothing was recorded.")
        if not _ID.match(customer_id):
            raise WriteRefused("QuickBooks answered in a way I can't read.")
        rows = [row]
    else:
        found = _find_customer(root, customer, env, http, nothing="recorded")
        customer_id = str(found["Id"])
        name = _one_line(reads._plain(found.get("DisplayName")), MAX_NAME)
        wanted = _numbers(number)
        if len(wanted) > MAX_SPLITS:
            raise WriteRefused(_TOO_MANY)
        if wanted:
            rows = []
            for doc in wanted:
                hits = _invoices_numbered(root, customer_id, doc, env, http)
                if not hits:
                    raise WriteRefused(f"QuickBooks shows no invoice {doc} for {name}. Nothing "
                                       "was recorded.")
                if len(hits) > 1:
                    raise WriteRefused(f"{name} has more than one invoice numbered {doc} in "
                                       "QuickBooks. Nothing was recorded. Record this one in "
                                       "QuickBooks itself.")
                if Decimal(_invoice_fields(hits[0])["balance"]) <= 0:
                    raise WriteRefused(f"Invoice {doc} is already paid in full. Nothing was "
                                       "recorded.")
                rows.append(hits[0])
        else:
            rows = _unpaid_for(root, customer_id, env, http)
            if not rows:
                raise WriteRefused("QuickBooks shows no unpaid invoice for that customer. "
                                   "Nothing was recorded.")
            if len(rows) > 1:
                total = sum((Decimal(_invoice_fields(r)["balance"]) for r in rows), Decimal(0))
                if len(rows) > MAX_SPLITS:
                    # The read stops at 1,000, so never say a count.
                    raise WriteRefused(f"{name} has more than 10 unpaid invoices. Which ones "
                                       "did they pay? Tell me the invoice numbers.")
                if Decimal(value) != total:
                    raise WriteRefused(_which_invoice(name, rows))
                # The amount is exactly everything they owe: it pays them all.
        if len(rows) > 1:
            return _split_payment(record, customer_id, name, value, rows, day, how)
        fields = _invoice_fields(rows[0])
        fields["customer"] = name
    if not _ID.match(fields["invoice_id"]):
        raise WriteRefused("QuickBooks answered in a way I can't read.")
    balance = Decimal(fields["balance"])
    if Decimal(value) > balance:
        left = _money_of(balance, fields["currency"])
        raise WriteRefused(f"{_invoice_name(fields['number'])} only has {left} left, so I can't "
                           f"record {_money_of(value, fields['currency'])}. Nothing was "
                           f"recorded. Record {left} instead?")
    return {"account": str(record["connected_account_id"]), "invoice_id": fields["invoice_id"],
            "number": fields["number"], "customer_id": customer_id,
            "customer": fields["customer"], "amount": value, "balance": fields["balance"],
            "currency": fields["currency"] or "USD", "paid_on": day, "method": how}


_TOO_MANY = ("One payment can cover up to 10 invoices. Tell me the first 10 and what was paid "
             "on them, then the rest. Nothing was recorded.")


def _split_payment(record: Mapping[str, Any], customer_id: str, name: str, value: str,
                   rows: list[Mapping[str, Any]], day: str, how: str,
                   app: bool = False) -> dict[str, Any]:
    """WP79d-1c: one payment over several of one customer's invoices."""
    if not 2 <= len(rows) <= MAX_SPLITS:
        raise WriteRefused(_TOO_MANY)
    if any(not _invoice_fields(r)["number"] for r in rows):
        # Read back, two of them would sound the same.
        raise WriteRefused(f"one of {name}'s unpaid invoices has no number in QuickBooks, so I "
                           "can't tell them apart when I read it back. Record this payment in "
                           "QuickBooks itself. Nothing was recorded.")
    if len({str(r.get("Id")) for r in rows}) != len(rows):
        raise WriteRefused("you named the same invoice twice. Tell me each invoice once.")
    if any(_ref_value(r, "CustomerRef") != customer_id or
           not _ID.match(_invoice_fields(r)["invoice_id"]) for r in rows):
        raise WriteRefused(f"those invoices aren't all {name}'s. Nothing was recorded.")
    currencies = {(_invoice_fields(r)["currency"] or "USD").upper() for r in rows}
    if len(currencies) > 1:
        raise WriteRefused("those invoices are in different currencies. Record each one on its "
                           "own. Nothing was recorded.")
    splits = _split(value, rows, name, app)
    return {"account": str(record["connected_account_id"]), "customer_id": customer_id,
            "customer": name, "amount": value, "currency": currencies.pop(),
            "paid_on": day, "method": how, "splits": splits}


def _plan_split_edit(root: Path, record: Mapping[str, Any], amount: Any, paid_on: Any,
                     method: Any, invoice_ids: list[str], *, today: date,
                     env: Mapping[str, str] | None, http: Any) -> dict[str, Any]:
    """An app edit of a payment over several invoices: the same invoices,
    re-read and re-split. Adding or swapping invoices means reject and ask."""
    value = _amount(amount)
    if not value or Decimal(value) <= 0:
        raise WriteRefused("how much did they pay?")
    day = _paid_day(paid_on, today)
    how = _one_line(reads._plain(method), MAX_METHOD).lower()
    if not all(_ID.match(str(i)) for i in invoice_ids):
        raise WriteRefused("QuickBooks answered in a way I can't read.")
    rows = [_read_invoice(root, str(i), env, http) for i in invoice_ids]
    customer_id = _ref_value(rows[0], "CustomerRef")
    if not _ID.match(customer_id):
        raise WriteRefused("QuickBooks answered in a way I can't read.")
    for row in rows:
        f = _invoice_fields(row)
        if Decimal(f["balance"]) <= 0:
            raise WriteRefused(f"{_invoice_name(f['number'])} is already paid in full. Reject "
                               "it and ask again.")
    return _split_payment(record, customer_id, _invoice_fields(rows[0])["customer"], value,
                          rows, day, how, app=True)


_BAD_NAME = re.compile(r"[:\t\n]")    # QuickBooks refuses these in a display name


def _customer_named(root: Path, name: str, env: Mapping[str, str] | None, http: Any,
                    account: str | None = None) -> str:
    """"active" or "inactive" if a QuickBooks customer has exactly this display
    name, else ""."""
    safe = reads.clean_name(name)
    # QuickBooks lists only active customers unless asked; inactive names count too.
    for active, which in (("", "active"), ("Active = false AND ", "inactive")):
        data = _read(root, "quickbooks", "QUICKBOOKS_QUERY_CUSTOMERS", reads.QUICKBOOKS_VERSION,
                     {"query": f"SELECT * FROM Customer WHERE {active}DisplayName LIKE "
                               f"'%{safe}%' MAXRESULTS 1000"}, env, http, account)
        rows = reads._find_rows(data, ("Id", "DisplayName"))
        if rows is None:
            if reads._no_rows(data):
                continue
            reads._log_shape("quickbooks", data)
            raise WriteRefused("QuickBooks answered in a way I can't read.")
        if any(_norm(r.get("DisplayName")) == _norm(name) for r in rows):
            return which
    return ""


def plan_customer(root: Path, name: Any, email: Any = "", company: Any = "", phone: Any = "",
                  *, today: date | None = None, env: Mapping[str, str] | None = None,
                  http: Any = None) -> dict[str, Any]:
    """WP79d-1b: a new QuickBooks customer, so an invoice can follow. It
    reaches nobody. A name already in QuickBooks is refused (it must be unique)."""
    record = _record(root, "quickbooks")
    display = _one_line(reads._plain(name), MAX_NAME)
    if len(_norm(display)) < 2 or _BAD_NAME.search(str(name or "")):
        raise WriteRefused("what is the customer's name, as it should show in QuickBooks?")
    address = str(email or "").strip()
    if address and not _EMAIL.match(address):
        raise WriteRefused("that doesn't look like an email address.")
    number = str(phone or "").strip()
    if number and not _PHONE.match(number):
        raise WriteRefused("I didn't catch the phone number.")
    which = _customer_named(root, display, env, http)
    if which == "inactive":
        raise WriteRefused(f"{display} is already in QuickBooks but marked inactive. Turn them "
                           "back on in QuickBooks, then ask me again.")
    if which:
        raise WriteRefused(f"{display} is already in QuickBooks, so I didn't add a second one. "
                           "Want me to make their invoice?")
    return {"account": str(record["connected_account_id"]), "display_name": display,
            "email": address, "company": _one_line(reads._plain(company), MAX_NAME),
            "phone": number}


def _customer_bits(payload: Mapping[str, Any]) -> list[str]:
    return [x for x in (payload["email"], payload["company"], payload["phone"]) if x]


def _created_invoice(data: Any) -> dict[str, str]:
    """The new invoice's id, number and total from QuickBooks' answer, if
    they are there; for the done line and the audit row only."""
    rows = reads._find_rows(data, ("Id", "TotalAmt")) or []
    if not rows:
        return {"id": _result_id(data)}
    row = rows[0]
    out = {"id": str(row.get("Id") or "")[:80],
           "number": _one_line(reads._plain(row.get("DocNumber") or ""), 30)}
    try:
        out["total"] = f"{Decimal(str(row.get('TotalAmt'))):f}"
    except InvalidOperation:
        pass
    return out


# -- WP79d-1b-2: another invoice or address on the invoice email card -------------------------

MAX_OPTIONS = 50


def invoice_label(f: Mapping[str, Any]) -> str:
    """"1042 · $1,200 · due Dec 1": an unpaid invoice in a pick list."""
    bits = [str(f.get("number") or "") or "No number",
            _money_of(f["balance"], str(f.get("currency") or ""))]
    if f.get("due"):
        d = date.fromisoformat(str(f["due"]))
        bits.append(f"due {d.strftime('%b')} {d.day}")
    return " · ".join(bits)


def _record_addresses(root: Path, row: Mapping[str, Any], env: Mapping[str, str] | None,
                      http: Any, account: str | None = None) -> list[str]:
    """The addresses on the customer's record for this invoice: its billing
    email, then the customer's own email (read fresh)."""
    out = [a for a in (_bill_email(row),) if a]
    customer_id = _ref_value(row, "CustomerRef")
    if _ID.match(customer_id):
        data = _read(root, "quickbooks", "QUICKBOOKS_QUERY_CUSTOMERS", reads.QUICKBOOKS_VERSION,
                     {"query": f"SELECT * FROM Customer WHERE Id = '{customer_id}'"}, env, http,
                     account)
        for r in _customer_rows(data):
            mail = r.get("PrimaryEmailAddr") if str(r.get("Id")) == customer_id else None
            address = str(mail.get("Address") or "").strip() if isinstance(mail, Mapping) else ""
            if _EMAIL.match(address) and address.lower() not in {a.lower() for a in out}:
                out.append(address)
    return out


def _same_customer(row: Mapping[str, Any], old: Mapping[str, Any]) -> None:
    """The invoice must still be on the customer the owner saw. If it was
    moved to another customer in QuickBooks, don't offer that one's
    invoices and addresses under the old name."""
    now = _invoice_fields(row)["customer"]
    if now != str(old["customer"]):
        raise WriteRefused(f"that invoice is on {now} in QuickBooks now, not {old['customer']}. "
                           "Reject it and ask again.")


def edit_options(root: Path, action_type: str, payload: Mapping[str, Any], *,
                 env: Mapping[str, str] | None = None, http: Any = None) -> dict[str, Any]:
    """What the Edit form's pick lists offer, read fresh when the owner opens
    it: this customer's unpaid invoices and the addresses on their record.
    Read only; nothing is stored. WP79d-1c-2a: an invoice's item list."""
    if action_type == NEW_INVOICE:
        return {"item": [{"value": i, "label": name} for i, name in _items(root, env, http)]}
    if action_type != SEND_INVOICE:
        return {}
    row = _read_invoice(root, str(payload["invoice_id"]), env, http, str(payload["account"]))
    customer_id = _ref_value(row, "CustomerRef")
    if not _ID.match(customer_id):
        raise WriteRefused("QuickBooks answered in a way I can't read.")
    _same_customer(row, payload)
    unpaid = _unpaid_for(root, customer_id, env, http)
    invoices = []
    for r in unpaid[:MAX_OPTIONS]:
        f = _invoice_fields(r)
        if _ID.match(f["invoice_id"]):
            invoices.append({"value": f["invoice_id"], "label": invoice_label(f)})
    return {"customer": payload["customer"], "invoice": invoices,
            "send_to": _record_addresses(root, row, env, http, str(payload["account"]))}


def plan_invoice_resend(root: Path, old: Mapping[str, Any], invoice_id: Any, send_to: Any, *,
                        env: Mapping[str, str] | None = None, http: Any = None,
                        number: Any = "") -> dict[str, Any]:
    """A changed invoice email: another of the same customer's unpaid
    invoices, and/or another address. The customer is the old invoice's
    (read fresh), never one the form names. Whether the address is on the
    customer's record is worked out here from a fresh read, never taken
    from the form."""
    record = _record(root, "quickbooks")
    if str(record["connected_account_id"]) != str(old["account"]):
        raise WriteRefused("QuickBooks was reconnected since this was set up. Reject it and ask "
                           "again.")
    wanted = str(invoice_id or "").strip() or str(old["invoice_id"])
    if not _ID.match(wanted):
        raise WriteRefused("I didn't get the invoice.")
    before = _read_invoice(root, str(old["invoice_id"]), env, http)
    _same_customer(before, old)
    customer_id = _ref_value(before, "CustomerRef")
    if str(number or "").strip():
        # WP79d-1c: an invoice past the pick list, by its number, among this
        # customer's invoices only (read directly, so any of them).
        doc = _doc(number)
        hits = _invoices_numbered(root, customer_id, doc, env, http) if doc else []
        if len(hits) != 1:
            raise WriteRefused(f"{old['customer']} has no invoice {_one_line(number, 30)} in "
                               "QuickBooks. Check the number." if not hits else
                               f"{old['customer']} has more than one invoice numbered {doc}. "
                               "Send it from QuickBooks itself.")
        wanted = str(hits[0].get("Id") or "")
        if not _ID.match(wanted):
            raise WriteRefused("QuickBooks answered in a way I can't read.")
    row = before if wanted == str(old["invoice_id"]) else _read_invoice(root, wanted, env, http)
    if not _ID.match(customer_id) or _ref_value(row, "CustomerRef") != customer_id:
        raise WriteRefused(f"that invoice isn't {old['customer']}'s. Pick one of theirs.")
    fields = _invoice_fields(row)
    if Decimal(fields["balance"]) <= 0:
        raise WriteRefused(f"{_invoice_name(fields['number'])} is paid now. Pick another.")
    on_record = _record_addresses(root, row, env, http)
    address = str(send_to or "").strip() or (on_record[0] if on_record else "")
    if not address:
        raise WriteRefused("that invoice has no billing email in QuickBooks. Pick Another "
                           "address and type it.")
    if not _EMAIL.match(address):
        raise WriteRefused("that doesn't look like an email address.")
    new = {"account": str(record["connected_account_id"]), **fields,
           "customer": old["customer"], "send_to": address}
    if address.lower() not in {a.lower() for a in on_record}:
        new["on_record"] = False
    return new


# -- what the owner hears and sees ----------------------------------------------------------


# WP79d-1b-2: an invoice email to an address the owner typed in the app
# carries ``on_record: False``; one to an address on the customer's record
# keeps the WP79d-1a shape, so items queued before the deploy still run.
_ALT_KEYS = {SEND_INVOICE: _KEYS[SEND_INVOICE] | {"on_record"},
             # WP79d-1c: one payment over several invoices.
             PAYMENT: {"account", "customer_id", "customer", "amount", "currency", "paid_on",
                       "method", "splits"},
             # WP79d-1c-2a: an invoice with several lines.
             NEW_INVOICE: (_KEYS[NEW_INVOICE] - {"item_id", "item", "description"}) | {"lines"}}
_LINE_KEYS = {"item_id", "item", "amount", "description"}


def _lines_of(payload: Mapping[str, Any]) -> list[Mapping[str, Any]] | None:
    """An invoice's lines, or None for the one-line shape."""
    lines = payload.get("lines")
    return lines if isinstance(lines, list) else None


def _line_text(payload: Mapping[str, Any], line: Mapping[str, Any]) -> str:
    text = f"{line['item']}, {_money_of(line['amount'], payload['currency'])}"
    return text + (f", for {line['description']}" if line["description"] else "")


def _split_of(payload: Mapping[str, Any]) -> list[Mapping[str, Any]] | None:
    """The invoices a payment is spread over, or None for one invoice."""
    splits = payload.get("splits")
    return splits if isinstance(splits, list) else None


def _split_names(payload: Mapping[str, Any]) -> str:
    names = [_invoice_name(s["number"]).lower().replace("invoice ", "") for s in payload["splits"]]
    return "invoices " + (" and ".join(names) if len(names) < 3
                          else ", ".join(names[:-1]) + " and " + names[-1])


def _split_left(s: Mapping[str, Any]) -> Decimal:
    return Decimal(str(s["balance"])) - Decimal(str(s["amount"]))


def _split_bit(payload: Mapping[str, Any], s: Mapping[str, Any]) -> str:
    left = _split_left(s)
    tail = ("paying it in full" if left <= 0 else
            f"leaving {_money_of(left, payload['currency'])} owed")
    return (f"{_money_of(s['amount'], payload['currency'])} on "
            f"{_invoice_name(s['number']).lower()}, {tail}")


def _split_spoken(payload: Mapping[str, Any]) -> str:
    """Each part; with 4 or more, the ones paid in full are named once, so a
    call doesn't run on (the card still shows every row)."""
    splits = payload["splits"]
    if len(splits) < 4:
        return "; ".join(_split_bit(payload, s) for s in splits)
    full = [s["number"] for s in splits if _split_left(s) <= 0]
    part = [s for s in splits if _split_left(s) > 0]
    listed = full[0] if len(full) == 1 else ", ".join(full[:-1]) + " and " + full[-1]
    if not part:
        return f"{listed}, all paid in full"
    return f"{listed} paid in full, and {_split_bit(payload, part[0])}"


def owns(action_type: str, payload: Any) -> bool:
    keys = _KEYS.get(action_type)
    if keys is None or not isinstance(payload, Mapping):
        return False
    return set(payload) == keys or set(payload) == _ALT_KEYS.get(action_type)


def _typed(payload: Mapping[str, Any]) -> bool:
    """Is this invoice email going to an address the owner typed (not on record)?"""
    return payload.get("on_record", True) is False


def summary(action_type: str, payload: Mapping[str, Any]) -> str:
    if action_type == LINK_EMAIL:
        return (f"Email {payload['to']} a one-time link to book your {payload['kind']} "
                "(from your Gmail)")
    if action_type == CANCEL:
        return (f"Cancel {_guest_of(payload)}'s {payload['kind']} on "
                f"{_when_words(_start_of(payload))} in Calendly")
    if action_type == INVOICE_MESSAGE:
        return (f"Add a message for {payload['customer']} on "
                f"{_invoice_name(payload['number']).lower()} in QuickBooks")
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
    if action_type == NEW_INVOICE:
        return (f"Create a {_money_of(payload['amount'], payload['currency'])} invoice for "
                f"{payload['customer']} in QuickBooks")
    if action_type == NEW_CUSTOMER:
        return f"Add {payload['display_name']} to QuickBooks as a customer"
    if action_type == BILLING_EMAIL:
        verb = "Change" if payload["current_email"] else "Add"
        return f"{verb} {payload['customer']}'s billing email in QuickBooks"
    if action_type == PAYMENT and _split_of(payload) is not None:
        return (f"Record {_money_of(payload['amount'], payload['currency'])} from "
                f"{payload['customer']} on {len(payload['splits'])} invoices")
    if action_type == PAYMENT:
        return (f"Record {_money_of(payload['amount'], payload['currency'])} from "
                f"{payload['customer']} on {_invoice_name(payload['number']).lower()}")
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


def _new_invoice_line(payload: Mapping[str, Any]) -> str:
    if _lines_of(payload) is not None:
        said = "; ".join(_line_text(payload, x) for x in payload["lines"])
        return (f"{said}. {_money_of(payload['amount'], payload['currency'])} plus any tax "
                f"QuickBooks adds, due {_long_day(date.fromisoformat(payload['due']))}")
    line = (f"{payload['item']}, {_money_of(payload['amount'], payload['currency'])} plus any "
            "tax QuickBooks adds")
    if payload["description"]:
        line += f", for {payload['description']}"
    return line + f", due {_long_day(date.fromisoformat(payload['due']))}"


def _left_after(payload: Mapping[str, Any]) -> Decimal:
    return Decimal(str(payload["balance"])) - Decimal(str(payload["amount"]))


def _paid_how(payload: Mapping[str, Any]) -> str:
    how = f" by {payload['method']}" if payload["method"] else ""
    return f"paid{how} on {_long_day(date.fromisoformat(payload['paid_on']))}"


def readback(action_type: str, payload: Mapping[str, Any]) -> str:
    """The hard read-back, said before any yes."""
    if action_type == LINK_EMAIL:
        said = (f" Your note says: \"{_spoken(payload['note'])}\"." if payload["note"] else "")
        first = _first(payload["guest"])
        who = f"{first}, at {payload['to']}," if first else payload["to"]
        return (f"Email {who} a one-time link to book your {payload['kind']}? It goes from your "
                f"Gmail.{said} Send it?")
    if action_type == CANCEL:
        who = _guest_of(payload)
        why = (f", with your reason: \"{_spoken(payload['reason'])}\"" if payload["reason"]
               else "")
        return (f"Cancel {who}'s {payload['kind']} on {_when_words(_start_of(payload))}? "
                f"Calendly emails {who} that it's cancelled{why}. Calendly also takes it off "
                "your linked calendar. It can't be undone; they'd have to book again. "
                "Cancel it?")
    if action_type == INVOICE_MESSAGE:
        name, who = _invoice_name(payload["number"]), payload["customer"]
        bits = [f"{name} for {who}. {who} will see this message on it: "
                f"\"{_spoken(payload['message'])}\"."]
        old = _spoken(payload["current_message"])
        if old and len(old) <= MAX_SAID_OLD:
            bits.append(f"It replaces: \"{old}\".")
        elif old:
            bits.append("It replaces the message on it now.")
        if payload["emailed"]:
            bits.append("They already got this invoice by email, so they can see the change "
                        "from their link right away. I won't email them. Put it on?")
        else:
            bits.append("They'll see it when the invoice is sent. I won't email them now. "
                        "Put it on?")
        return " ".join(bits)
    if action_type == NEW_INVOICE:
        many = _lines_of(payload)
        head = (f"Invoice for {payload['customer']}, {len(many)} lines: " if many is not None
                else f"Invoice for {payload['customer']}: ")
        bits = [head + _new_invoice_line(payload) + "."]
        if payload["today_numbers"]:
            bits.insert(0, f"{payload['customer']} already has a "
                           f"{_money_of(payload['amount'], payload['currency'])} invoice dated "
                           f"today: {', '.join(payload['today_numbers'])}. This makes another.")
        if payload["memo"]:
            stop = "" if payload["memo"][-1:] in ".!?" else "."
            bits.append(f"Your note on it: '{payload['memo']}'{stop}")
        bits.append(f"Billing email: {payload['bill_email']}." if payload["bill_email"]
                    else f"{payload['customer']} has no billing email in QuickBooks.")
        bits.append("I'll create it in QuickBooks and send nothing. Create it?")
        return " ".join(bits)
    if action_type == NEW_CUSTOMER:
        bits = _customer_bits(payload)
        labelled = [f"{word} {payload[key]}" for word, key in
                    (("email", "email"), ("company", "company"), ("phone", "phone"))
                    if payload[key]]
        if labelled:
            return (f"Add {payload['display_name']} to QuickBooks as a new customer: "
                    f"{', '.join(labelled)}. Nothing goes to them. Add them?")
        return (f"Add {payload['display_name']} to QuickBooks as a customer. Nothing goes to "
                "them. Add them?")
    if action_type == BILLING_EMAIL:
        tail = ("New invoices, statements and receipts go there; old invoices keep theirs. "
                "Nothing is sent.")
        if payload["current_email"]:
            return (f"Change {payload['customer']}'s billing email in QuickBooks from "
                    f"{payload['current_email']} to {payload['proposed_email']}? {tail} "
                    "Change it?")
        return (f"Add {payload['proposed_email']} as {payload['customer']}'s billing email in "
                f"QuickBooks? They have none today. {tail} Add it?")
    if action_type == PAYMENT and _split_of(payload) is not None:
        return (f"Recording {_money_of(payload['amount'], payload['currency'])} from "
                f"{payload['customer']}, {_paid_how(payload)}, over "
                f"{len(payload['splits'])} invoices, oldest due first: "
                f"{_split_spoken(payload)}. No card is charged and nothing goes to "
                f"{payload['customer']}. Record it?")
    if action_type == PAYMENT:
        left = _left_after(payload)
        after = (f"That leaves {_money_of(left, payload['currency'])} owed." if left > 0
                 else "That pays it in full.")
        return (f"Recording {_money_of(payload['amount'], payload['currency'])} from "
                f"{payload['customer']} on {_invoice_name(payload['number']).lower()}, "
                f"{_paid_how(payload)}. {after} No card is charged and nothing goes to "
                f"{payload['customer']}. Record it?")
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
    where = (f"{payload['send_to']}, an address that isn't on {payload['customer']}'s record"
             if _typed(payload) else payload["send_to"])
    # No "again": an invoice picked in Edit may never have been emailed.
    ending = ("Only this invoice goes there. Their record isn't changed. Check that address "
              "before your PIN." if _typed(payload) else "This one reaches your customer.")
    return (f"To confirm: QuickBooks will email {number} to {where}: "
            f"{_invoice_line(payload)}. {ending}")


def readback_marks(action_type: str, payload: Mapping[str, Any]) -> tuple[str, ...]:
    """What a spoken turn must carry for the read-back to count."""
    if action_type == LINK_EMAIL:
        said = _spoken(payload["note"])
        return tuple(x for x in (payload["to"], payload["kind"], "Gmail",
                                 said[:40].strip(), said[-40:].strip()) if x)
    if action_type == CANCEL:
        start, why = _start_of(payload), _spoken(payload["reason"])
        return tuple(x for x in (_guest_of(payload), payload["kind"], start.strftime("%A"),
                                 reads.say_clock(start), why[:40].strip(),
                                 why[-40:].strip()) if x)
    if action_type == INVOICE_MESSAGE:
        body = _spoken(payload["message"])
        mid = len(body) // 2
        return tuple(x for x in (payload["number"], payload["customer"], body[:40].strip(),
                                 body[max(0, mid - 20):mid + 20].strip(),
                                 body[-40:].strip()) if x)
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
    if action_type == NEW_INVOICE:
        # Each line's item and amount together, so a swapped split with the
        # same total is never accepted on the phone.
        items = ([f"{x['item']}, {_money_of(x['amount'], payload['currency'])}"
                  for x in payload["lines"]] if _lines_of(payload) is not None
                 else [payload["item"]])
        return (payload["customer"], *items, _money_of(payload["amount"], payload["currency"]),
                _long_day(date.fromisoformat(payload["due"])))
    if action_type == NEW_CUSTOMER:
        return tuple(x for x in (payload["display_name"], payload["email"]) if x)
    if action_type == BILLING_EMAIL:
        return tuple(x for x in (payload["customer"], payload["proposed_email"],
                                 payload["current_email"]) if x)
    if action_type == PAYMENT and _split_of(payload) is not None:
        part = [s for s in payload["splits"] if _split_left(s) > 0]
        return (payload["customer"], _money_of(payload["amount"], payload["currency"])) + tuple(
            _money_of(s["amount"], payload["currency"]) for s in part)
    if action_type == PAYMENT:
        return tuple(x for x in (payload["customer"], payload["number"],
                                 _money_of(payload["amount"], payload["currency"])) if x)
    amount = reads.say_money(Decimal(payload["balance"]), payload["currency"])
    return tuple(x for x in (payload["number"], payload["send_to"], amount) if x)


def undo_line(action_type: str, payload: Mapping[str, Any]) -> str:
    if action_type == LINK_EMAIL:
        return ("can't be unsent. The link works for one booking; if one comes in you don't "
                "want, cancel it in Calendly.")
    if action_type == CANCEL:
        return (f"can't be undone. {_guest_of(payload)} would have to book again from your "
                "Calendly link.")
    if action_type == INVOICE_MESSAGE:
        if payload["current_message"]:
            return ("ask me to put the old message back (that needs your yes again). If they "
                    "already opened the invoice, they may have seen the new one.")
        return ("remove the message from the invoice in QuickBooks yourself. If they already "
                "opened it, they may have seen it.")
    if action_type in RECORD_TYPES:
        what = {NOTE: "note", TASK: "task", NEW_CONTACT: "contact", NEW_DEAL: "deal"}[action_type]
        return f"delete the {what} in HubSpot by hand."
    if action_type == OUTLOOK_DRAFT:
        return "delete the draft in Outlook."
    if action_type == NEW_CUSTOMER:
        return "make the customer inactive in QuickBooks (QuickBooks can't delete customers)."
    if action_type == BILLING_EMAIL:
        if payload["current_email"]:
            return (f"set {payload['customer']}'s email back to {payload['current_email']} in "
                    "QuickBooks.")
        return f"remove the email from {payload['customer']} in QuickBooks."
    if action_type == NEW_INVOICE:
        return "void or delete the invoice in QuickBooks."
    if action_type == PAYMENT and _split_of(payload) is not None:
        return "delete the payment in QuickBooks; every invoice's balance goes back."
    if action_type == PAYMENT:
        return "delete the payment in QuickBooks; the invoice's balance goes back."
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
    elif action_type == LINK_EMAIL:
        rows = [["From", f"Your Gmail ({payload['sender']})" if payload["sender"]
                 else "Your Gmail"],
                ["To", f"{payload['guest']} ({payload['to']})" if payload["guest"]
                 else payload["to"]],
                ["Calendly event", _kind_words(payload)],
                ["Link", "Made after your yes; works for one booking"],
                ["Subject", payload["subject"]],
                ["Message", payload["body"]]]
    elif action_type == CANCEL:
        guest = (f"{payload['guest']} ({payload['guest_email']})" if payload["guest"]
                 else payload["guest_email"])
        rows = [["Calendly booking", payload["kind"]],
                ["When", _when_words(_start_of(payload))],
                ["Guest", guest],
                ["Reason sent to them", payload["reason"] or "None"],
                ["Calendly emails them", "Yes"]]
    elif action_type == INVOICE_MESSAGE:
        rows = [["Invoice", f"{_invoice_name(payload['number'])} for {payload['customer']}"],
                ["New message", payload["message"]],
                ["Current message", payload["current_message"] or "none"],
                ["Who sees it", f"{payload['customer']}, on the invoice"
                                + (" (they already have it, so right away)"
                                   if payload["emailed"] else "")],
                ["Sends an email", "No"]]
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
    elif action_type == NEW_INVOICE and _lines_of(payload) is not None:
        amount = _money_of(payload["amount"], payload["currency"]) + " plus any tax"
        rows = [["New invoice for", payload["customer"]]]
        rows += [[f"Line {n}", _line_text(payload, x)]
                 for n, x in enumerate(payload["lines"], start=1)]
        rows += [r for r in (
            ["Total", amount], ["Due", _long_day(date.fromisoformat(payload["due"]))],
            ["Note the customer sees", payload["memo"]],
            ["Billing email", payload["bill_email"] or "none in QuickBooks"],
            ["Sent to customer", "No"]) if r[1]]
    elif action_type == NEW_INVOICE:
        amount = _money_of(payload["amount"], payload["currency"]) + " plus any tax"
        rows = [r for r in (
            ["New invoice for", payload["customer"]], ["Item", payload["item"]],
            ["Amount", amount], ["Description", payload["description"]],
            ["Due", _long_day(date.fromisoformat(payload["due"]))],
            ["Note the customer sees", payload["memo"]],
            ["Billing email", payload["bill_email"] or "none in QuickBooks"],
            ["Sent to customer", "No"]) if r[1]]
    elif action_type == BILLING_EMAIL:
        rows = [["Customer", payload["customer"]],
                ["Current email", payload["current_email"] or "none in QuickBooks"],
                ["New email", payload["proposed_email"]],
                ["Applies to", f"New invoices, statements and receipts for "
                               f"{payload['customer']} go to this address; invoices already "
                               "made keep theirs."],
                ["Sent to customer", "No"]]
    elif action_type == NEW_CUSTOMER:
        rows = [r for r in (["New customer", payload["display_name"]],
                            ["Email", payload["email"]], ["Company", payload["company"]],
                            ["Phone", payload["phone"]]) if r[1]]
    elif action_type == PAYMENT and _split_of(payload) is not None:
        paid = _long_day(date.fromisoformat(payload["paid_on"]))
        rows = [["Payment from", payload["customer"]],
                ["Amount", _money_of(payload["amount"], payload["currency"])],
                ["Paid", f"{paid}, by {payload['method']}" if payload["method"] else paid]]
        for s in payload["splits"]:
            left = Decimal(str(s["balance"])) - Decimal(str(s["amount"]))
            rows.append([_invoice_name(s["number"]) if s["number"] else "Invoice (no number)",
                         f"{_money_of(s['amount'], payload['currency'])}" +
                         (", paid in full" if left <= 0 else
                          f" paid, {_money_of(left, payload['currency'])} still owed")])
        rows.append(["Card charged", "No"])
    elif action_type == PAYMENT:
        paid = _long_day(date.fromisoformat(payload["paid_on"]))
        rows = [["Payment on invoice", payload["number"] or "has no number"],
                ["From", payload["customer"]],
                ["Amount", _money_of(payload["amount"], payload["currency"])],
                ["Paid", f"{paid}, by {payload['method']}" if payload["method"] else paid],
                ["Still owed", _money_of(_left_after(payload), payload["currency"])],
                ["Card charged", "No"]]
    else:
        rows = [["QuickBooks invoice", payload["number"] or "has no number"],
                ["Customer", payload["customer"]], ["Amount", _invoice_line(payload)],
                ["Send to", payload["send_to"]]]
        if _typed(payload):
            rows.append(["Check", f"Not on {payload['customer']}'s record. Check the spelling. "
                                  "Only this invoice goes there. Their record isn't changed."])
    card = {"kind": "app", "app_action": action_type, "rows": rows,
            "undo": undo_line(action_type, payload)}
    if action_type in REVISABLE:
        card["edit"] = edit_values(action_type, payload)
        if action_type in _ON_DEAL:
            card["on_deal"] = payload["deal_name"]
        elif action_type == NEW_INVOICE:
            card["edit_note"] = (f"For {payload['customer']}. Wrong customer? Tap Reject and "
                                 "ask again.")
        elif action_type == SEND_INVOICE:
            card["edit_labels"] = {"invoice": invoice_label(payload)}
        elif action_type == PAYMENT and _split_of(payload) is not None:
            card["edit_note"] = (f"Over {_split_names(payload)} for {payload['customer']}, "
                                 "oldest due first. Other invoices? Tap Reject and ask again.")
        elif action_type == PAYMENT:
            card["edit_note"] = (f"On {_invoice_name(payload['number']).lower()} for "
                                 f"{payload['customer']}. Wrong invoice? Tap Reject and ask "
                                 "again.")
    return card


# -- WP79b-3b: changing a waiting item in the app, before the yes ----------------------------

REVISABLE = (OUTLOOK_DRAFT, DEAL_UPDATE, NOTE, TASK, NEW_CONTACT, NEW_DEAL,
             NEW_INVOICE, PAYMENT, NEW_CUSTOMER, SEND_INVOICE)
EDIT_FIELDS = {
    OUTLOOK_DRAFT: ("to", "subject", "body"),
    DEAL_UPDATE: ("stage", "amount", "close_date"),
    NOTE: ("body",),
    TASK: ("subject", "due"),
    NEW_CONTACT: ("name", "email", "company", "phone"),
    NEW_DEAL: ("name", "stage", "amount", "close_date"),
    # WP79d-1b: QuickBooks records. An invoice stays on its customer and a
    # payment on its invoice; another one means reject and ask again.
    # WP79d-1c-2a: or every line at once, as JSON, from the app's line list.
    NEW_INVOICE: ("amount", "due", "description", "note", "item", "lines"),
    PAYMENT: ("amount", "paid_on", "method"),
    NEW_CUSTOMER: ("name", "email", "company", "phone"),
    # WP79d-1b-2: another of the same customer's unpaid invoices, and the
    # address: one on their record, or one the owner types in the app.
    # WP79d-1c: or an invoice past the list, by its number.
    SEND_INVOICE: ("invoice", "send_to", "invoice_number"),
}
_ON_DEAL = (DEAL_UPDATE, NOTE, TASK)
MAX_FIELD = MAX_BODY + 100
MAX_LINES_FIELD = 8000   # ten lines of item, amount and what it's for, as JSON


def _lines_json(lines: list[Mapping[str, Any]]) -> str:
    """Lines as the app's form holds them, written one way only, so "nothing
    was changed" compares the same words, not the same spacing."""
    return json.dumps([{"item_id": str(x.get("item_id") or ""), "item": str(x["item"]),
                        "amount": str(x["amount"]), "description": str(x["description"])}
                       for x in lines], separators=(",", ":"), ensure_ascii=False)


_LINES_UNREAD = "I couldn't read those lines. Reload the page and try again. Nothing was changed."


def _edited_lines(text: str) -> list[dict[str, str]]:
    """The app's line list, parsed and bounded; never trusted beyond its words."""
    try:
        data = json.loads(text)
    except ValueError:
        raise WriteRefused(_LINES_UNREAD) from None
    if not isinstance(data, list) or not 1 <= len(data) <= MAX_LINES or not all(
            isinstance(x, dict) and set(x) <= {"item_id", "item", "amount", "description"}
            and all(isinstance(v, str) and len(v) <= MAX_DESCRIPTION + 100 for v in x.values())
            and (not x.get("item_id") or _ID.match(x["item_id"]))
            for x in data):
        raise WriteRefused(_LINES_UNREAD if not (isinstance(data, list)
                                                 and len(data) > MAX_LINES)
                           else "an invoice here can have up to 10 lines. Remove one, then "
                                "save. Nothing was changed.")
    return [{"item_id": x.get("item_id", ""), "item": x.get("item", ""),
             "amount": x.get("amount", ""), "description": x.get("description", "")}
            for x in data]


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
    if action_type == NEW_INVOICE and _lines_of(payload) is not None:
        return {"amount": payload["amount"], "due": payload["due"], "description": "",
                "note": payload["memo"], "item": "", "lines": _lines_json(payload["lines"])}
    if action_type == NEW_INVOICE:
        return {"amount": payload["amount"], "due": payload["due"],
                "description": payload["description"], "note": payload["memo"],
                "item": payload["item"], "lines": _lines_json([payload])}
    if action_type == PAYMENT:
        return {"amount": payload["amount"], "paid_on": payload["paid_on"],
                "method": payload["method"]}
    if action_type == NEW_CUSTOMER:
        return {"name": payload["display_name"], "email": payload["email"],
                "company": payload["company"], "phone": payload["phone"]}
    if action_type == SEND_INVOICE:
        return {"invoice": str(payload["invoice_id"]), "send_to": payload["send_to"],
                "invoice_number": ""}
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
            isinstance(v, str) and len(v) <= (MAX_LINES_FIELD if k == "lines" else MAX_FIELD)
            for k, v in fields.items()):
        raise WriteRefused("I didn't get the changes.")
    edited = None
    if action_type == NEW_INVOICE and "lines" in fields:
        edited = _edited_lines(fields["lines"])
        fields = {**fields, "lines": _lines_json(edited)}   # compared as written by us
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
    elif action_type == NEW_INVOICE and edited is not None and f["lines"] != now["lines"]:
        new = plan_invoice_create(root, None, "", f["due"], memo=f["note"], today=today,
                                  env=env, http=http, customer_id=str(payload["customer_id"]),
                                  lines=edited)
    elif action_type == NEW_INVOICE and _lines_of(payload) is not None:
        if edited is None:
            # An older page posts one line's fields: never fold the lines into one.
            raise WriteRefused("this page is out of date. Reload it to change this invoice. "
                               "Nothing was changed.")
        new = plan_invoice_create(root, None, "", f["due"], memo=f["note"], today=today,
                                  env=env, http=http, customer_id=str(payload["customer_id"]),
                                  lines=json.loads(now["lines"]))
    elif action_type == NEW_INVOICE:
        new = plan_invoice_create(root, None, f["amount"], f["due"],
                                  description=f["description"], item=f["item"], memo=f["note"],
                                  today=today, env=env, http=http,
                                  customer_id=str(payload["customer_id"]))
    elif action_type == PAYMENT and _split_of(payload) is not None:
        new = plan_payment(root, None, f["amount"], paid_on=f["paid_on"], method=f["method"],
                           today=today, env=env, http=http,
                           invoice_ids=[str(s["invoice_id"]) for s in payload["splits"]])
        new["customer"] = payload["customer"]   # the name the owner was shown
        if new["customer_id"] != payload["customer_id"]:
            raise WriteRefused("those invoices belong to someone else now. Reject it and ask "
                               "again.")
    elif action_type == PAYMENT:
        new = plan_payment(root, None, f["amount"], paid_on=f["paid_on"], method=f["method"],
                           today=today, env=env, http=http,
                           invoice_id=str(payload["invoice_id"]))
        new["customer"] = payload["customer"]   # the name the owner was shown
        if new["customer_id"] != payload["customer_id"]:
            raise WriteRefused("that invoice belongs to someone else now. Reject it and ask "
                               "again.")
    elif action_type == NEW_CUSTOMER:
        new = plan_customer(root, f["name"], f["email"], f["company"], f["phone"], env=env,
                            http=http)
    elif action_type == SEND_INVOICE:
        new = plan_invoice_resend(root, payload, f["invoice"], f["send_to"], env=env, http=http,
                                  number=f["invoice_number"])
    else:
        new = plan_new_deal(root, f["name"], amount=f["amount"], close_date=f["close_date"],
                            stage=f["stage"], today=today, env=env, http=http)
    if deal is not None:
        if new["deal_id"] != deal:
            raise WriteRefused("that would be a different deal. Reject it and ask again.")
        new["deal_name"] = payload["deal_name"]   # the name the owner was shown
    return new


def done_line(action_type: str, payload: Mapping[str, Any],
              made: Mapping[str, Any] | None = None) -> str:
    """``made``: what the app gave back (a new invoice's number and total)."""
    made = made or {}
    if action_type == LINK_EMAIL:
        return (f"Sent from your Gmail. {_link_who(payload)} can book {_a(payload['kind'])} "
                "with the link; it works once.")
    if action_type == CANCEL:
        return (f"Cancelled. Calendly is emailing {_guest_of(payload)} that the "
                f"{payload['kind']} is off.")
    if action_type == INVOICE_MESSAGE:
        return (f"Done. {_invoice_name(payload['number'])} for {payload['customer']} shows your "
                "message now.")
    if action_type == NEW_INVOICE:
        number = str(made.get("number") or "")
        line = f"Invoice {number} is in QuickBooks" if number else "The invoice is in QuickBooks"
        try:
            total = Decimal(str(made.get("total")))
        except InvalidOperation:
            total = None
        if total is not None and total > Decimal(payload["amount"]):
            line += f", {_money_of(total, payload['currency'])} with tax"
        elif total is not None and total < Decimal(payload["amount"]):
            line += f", {_money_of(total, payload['currency'])} in all"
        if payload["bill_email"]:
            return line + f". Want me to email it to {payload['customer']}? That needs your PIN."
        return (line + f". {payload['customer']} has no billing email in QuickBooks. Add one "
                "there before I can email it.")
    if action_type == NEW_CUSTOMER:
        return (f"{payload['display_name']} is in QuickBooks. Want me to make their invoice "
                "now?")
    if action_type == BILLING_EMAIL:
        return (f"Done. {payload['customer']}'s billing email in QuickBooks is "
                f"{payload['proposed_email']} now.")
    if action_type == PAYMENT and _split_of(payload) is not None:
        owed = [(s, Decimal(str(s["balance"])) - Decimal(str(s["amount"])))
                for s in payload["splits"]]
        part = [(s, left) for s, left in owed if left > 0]
        if part:
            s, left = part[0]
            return (f"Recorded over {len(owed)} invoices. {_money_of(left, payload['currency'])} "
                    f"is still owed on {_invoice_name(s['number']).lower()}.")
        if len(owed) == 2:
            return "Recorded. Both invoices are paid in full."
        return f"Recorded. All {len(owed)} invoices are paid in full."
    if action_type == PAYMENT:
        left = _left_after(payload)
        name = _invoice_name(payload["number"]).lower()
        if left > 0:
            return (f"Recorded. {_money_of(left, payload['currency'])} is still owed on "
                    f"{name}.")
        return f"Recorded. {name[0].upper() + name[1:]} is paid in full."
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
    the note or task was made, but its link to the deal is unconfirmed.
    For a booking link, ``created`` is the link made; the email unconfirmed."""
    if action_type == LINK_EMAIL:
        if created:
            return ("I made the link, but I couldn't confirm the email went. Please check Sent "
                    "in your Gmail before asking again.")
        return (f"I couldn't confirm Calendly made the link, so nothing was emailed to "
                f"{_link_who(payload)}.")
    if action_type == CANCEL:
        return (f"I couldn't confirm {_guest_of(payload)}'s {payload['kind']} was cancelled. "
                "Please check Calendly before asking again.")
    if action_type == INVOICE_MESSAGE:
        return (f"I couldn't confirm the message was saved. Please check "
                f"{_invoice_name(payload['number']).lower()} in QuickBooks before asking again.")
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
    if action_type == NEW_INVOICE:
        return (f"I couldn't confirm the invoice was made. Please check {payload['customer']}'s "
                "invoices in QuickBooks before asking again, so there aren't two.")
    if action_type == NEW_CUSTOMER:
        return (f"I couldn't confirm {payload['display_name']} was added. Please search "
                "QuickBooks before asking again, so there aren't two.")
    if action_type == BILLING_EMAIL:
        return (f"I couldn't confirm the email was saved. Please check {payload['customer']} in "
                "QuickBooks before asking again.")
    if action_type == PAYMENT and _split_of(payload) is not None:
        return (f"I couldn't confirm the payment was recorded. Please check "
                f"{_split_names(payload)} in QuickBooks before asking again, so it isn't "
                "recorded twice.")
    if action_type == PAYMENT:
        return (f"I couldn't confirm the payment was recorded. Please check "
                f"{_invoice_name(payload['number']).lower()} in QuickBooks before asking again, "
                "so it isn't recorded twice.")
    if action_type == OUTLOOK_DRAFT:
        return ("I couldn't confirm the draft was saved. Please check your Outlook drafts before "
                "asking again.")
    if action_type == DEAL_UPDATE:
        return (f"I couldn't confirm the change. Please check the {payload['deal_name']} deal in "
                "HubSpot before asking again.")
    number = f"invoice {payload['number']}" if payload["number"] else "the invoice"
    return (f"I couldn't confirm the invoice went out. Please check {number} in QuickBooks "
            f"before sending again, so {payload['customer']} doesn't get it twice.")


def duplicate_line(payload: Mapping[str, Any]) -> str:
    return (f"Nothing was added. QuickBooks already uses the name {payload['display_name']}, "
            "maybe for a supplier, an employee or an old customer. Want to add them under a "
            "slightly different name?")


def nothing_line(action_type: str) -> str:
    return {OUTLOOK_DRAFT: "Nothing was saved.", DEAL_UPDATE: "Nothing was changed.",
            SEND_INVOICE: "Nothing was sent.", NOTE: "Nothing was added.",
            TASK: "Nothing was added.", NEW_CONTACT: "Nothing was added.",
            NEW_DEAL: "Nothing was created.", NEW_INVOICE: "Nothing was made.",
            PAYMENT: "Nothing was recorded.",
            NEW_CUSTOMER: "Nothing was added.",
            INVOICE_MESSAGE: "Nothing was changed.",
            CANCEL: "Nothing was cancelled.",
            LINK_EMAIL: "Nothing was sent."}.get(action_type, "Nothing was changed.")


def link_not_sent_line(payload: Mapping[str, Any]) -> str:
    """WP79d-2b-2: the link exists, but the email was refused before it went."""
    return f"I made the link, but the email didn't go. Nothing reached {_link_who(payload)}."


def link_not_made_line(payload: Mapping[str, Any]) -> str:
    return f"Calendly wouldn't make the link, so nothing was sent to {_link_who(payload)}."


def relink_offer_line(payload: Mapping[str, Any]) -> str:
    """Said once after a cancel went through; queues nothing."""
    who = _guest_of(payload)
    return f" Want me to email {who} a link to book a new time?"


def payload_problem(action_type: str, payload: Any) -> str | None:
    """Checked before anything is claimed: a malformed item never runs."""
    if not owns(action_type, payload):
        return "it was not set up on a call, so it can't be read back here"
    if not _ACCOUNT_ID.match(str(payload.get("account") or "")):
        return "it names no connection"
    if action_type == LINK_EMAIL:
        if not _EVENT_TYPE.fullmatch(str(payload["event_type"])):
            return "it names no Calendly event"
        if not _EMAIL.match(str(payload["to"])):
            return "it names no one to email"
        if payload["sender"] and not _EMAIL.match(str(payload["sender"])):
            return "it can't be read back"
        if payload["subject"] != LINK_SUBJECT:
            return "it can't be read back"
        if not isinstance(payload["minutes"], int) or isinstance(payload["minutes"], bool):
            return "it can't be read back"
        for key, limit in (("kind", 60), ("guest", MAX_NAME), ("note", MAX_NOTE),
                           ("body", MAX_BODY)):
            value = payload[key]
            if not isinstance(value, str) or len(value) > limit or not _printable(value):
                return "it can't be read back"
        if not payload["kind"].strip() or payload["body"].count(LINK_SLOT) != 1:
            return "it can't be read back"
        if payload["note"] and payload["note"] not in payload["body"]:
            return "it can't be read back"
        if not isinstance(payload["source_action_id"], str) or len(payload["source_action_id"]) > 80:
            return "it can't be read back"
        return None
    if action_type == CANCEL:
        if not _BOOKING.match(str(payload["uuid"])):
            return "it names no booking"
        try:
            start = _start_of(payload)
        except (TypeError, ValueError):
            return "it has no time"
        if start.tzinfo is None:
            return "it has no time"
        if not _EMAIL.match(str(payload["guest_email"])):
            return "it names no guest"
        for key, limit in (("kind", 60), ("guest", MAX_NAME), ("reason", MAX_REASON)):
            value = payload[key]
            if not isinstance(value, str) or len(value) > limit or not _printable(value):
                return "it can't be read back"
        if not payload["kind"].strip():
            return "it can't be read back"
        return None
    if action_type == INVOICE_MESSAGE:
        text, current = payload["message"], payload["current_message"]
        if not _ID.match(str(payload["invoice_id"])):
            return "it names no invoice"
        if (not isinstance(text, str) or not text.strip() or len(text) > MAX_MEMO
                or text != _lines_kept(text) or not _printable(text)):
            return "its message can't be read back"
        if (not isinstance(current, str) or len(current) > MAX_MEMO or current == text
                or not _printable(current)):
            return "it changes nothing"
        if not _SYNC.match(str(payload["sync_token"])) or not isinstance(payload["emailed"], bool):
            return "it can't be checked against QuickBooks"
        try:
            Decimal(str(payload["balance"]))
        except InvalidOperation:
            return "it can't be checked against QuickBooks"
        return None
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
    if action_type in QB_RECORD_TYPES:
        return _qb_record_problem(action_type, payload)
    if action_type == BILLING_EMAIL:
        if not _ID.match(str(payload["customer_id"])) or not str(payload["customer"]).strip() \
                or len(str(payload["customer"])) > MAX_NAME:
            return "it names no customer"
        proposed, current = str(payload["proposed_email"]), str(payload["current_email"])
        if not _EMAIL.match(proposed) or (current and not _EMAIL.match(current)):
            return "it has no exact address"
        if proposed.lower() == current.lower():
            return "it changes nothing"
        if not _SYNC.match(str(payload["sync_token"])) or \
                not _SOURCE_ID.match(str(payload["source_action_id"])):
            return "it can't be checked against QuickBooks"
        return None
    if not _ID.match(str(payload["invoice_id"])) or not _EMAIL.match(str(payload["send_to"])):
        return "it names no invoice or no address"
    if "on_record" in payload and payload["on_record"] is not False:
        return "it names no address"
    return None


def _qb_record_problem(action_type: str, payload: Mapping[str, Any]) -> str | None:
    if action_type == NEW_CUSTOMER:
        name = str(payload["display_name"])
        if len(_norm(name)) < 2 or len(name) > MAX_NAME or _BAD_NAME.search(name):
            return "it names no customer"
        if payload["email"] and not _EMAIL.match(str(payload["email"])):
            return "it has no exact address"
        if payload["phone"] and not _PHONE.match(str(payload["phone"])):
            return "its phone number can't be read"
        if len(str(payload["company"])) > MAX_NAME:
            return "its text is too long for QuickBooks"
        return None
    try:
        amount = Decimal(str(payload["amount"]))
    except InvalidOperation:
        return "it names no amount"
    if not amount.is_finite():
        return "it names no amount"
    if not (Decimal(0) < amount <= Decimal("1000000000")) or amount != amount.quantize(
            Decimal("0.01")):
        return "it names no amount"
    if not _ID.match(str(payload["customer_id"])):
        return "it names no customer"
    if action_type == NEW_INVOICE:
        if "lines" in payload:
            problem = _lines_problem(payload, amount)
            if problem is not None:
                return problem
        elif not _ID.match(str(payload["item_id"])) or not str(payload["item"]).strip():
            return "it names no item"
        try:
            date.fromisoformat(str(payload["due"]))
        except ValueError:
            return "it has no due date"
        if len(str(payload["memo"])) > MAX_MEMO or \
                len(str(payload.get("description") or "")) > MAX_DESCRIPTION:
            return "its text is too long for QuickBooks"
        if payload["bill_email"] and not _EMAIL.match(str(payload["bill_email"])):
            return "it has no exact address"
        seen, today = payload["seen"], payload["today_numbers"]
        if not isinstance(seen, list) or len(seen) > reads.MAX_ROWS or not all(
                isinstance(s, str) and _ID.match(s) for s in seen):
            return "it can't be checked for a second invoice"
        if not isinstance(today, list) or len(today) > 5 or not all(
                isinstance(s, str) and 0 < len(s) <= 30 for s in today):
            return "it can't be checked for a second invoice"
        return None
    if _split_of(payload) is not None or "splits" in payload:
        return _splits_problem(payload, amount)
    if not _ID.match(str(payload["invoice_id"])):
        return "it names no invoice"
    try:
        balance = Decimal(str(payload["balance"]))
        date.fromisoformat(str(payload["paid_on"]))
    except (InvalidOperation, ValueError):
        return "it has no balance or no date"
    if amount > balance:
        return "it is more than the invoice has left"
    if len(str(payload["method"])) > MAX_METHOD:
        return "its text is too long for QuickBooks"
    return None


def _lines_problem(payload: Mapping[str, Any], amount: Decimal) -> str | None:
    """WP79d-1c-2a: an invoice with several lines, checked exactly."""
    lines = payload["lines"]
    if not isinstance(lines, list) or not 2 <= len(lines) <= MAX_LINES:
        return "it names no item"
    total = Decimal(0)
    for x in lines:
        if not isinstance(x, Mapping) or set(x) != _LINE_KEYS:
            return "it names no item"
        if not _ID.match(str(x["item_id"])) or not str(x["item"]).strip() or \
                len(str(x["item"])) > MAX_NAME:
            return "it names no item"
        if not isinstance(x["description"], str) or len(x["description"]) > MAX_DESCRIPTION:
            return "its text is too long for QuickBooks"
        if not isinstance(x["amount"], str):
            return "it names no amount"
        try:
            part = Decimal(x["amount"])
        except InvalidOperation:
            return "it names no amount"
        if not part.is_finite() or part <= 0 or part != part.quantize(Decimal("0.01")):
            return "it names no amount"
        total += part
    if total != amount:
        return "its lines don't add up to the invoice"
    return None


def _splits_problem(payload: Mapping[str, Any], amount: Decimal) -> str | None:
    """WP79d-1c: a payment over several invoices, checked exactly."""
    splits = payload["splits"]
    if not isinstance(splits, list) or not 2 <= len(splits) <= MAX_SPLITS:
        return "it names no invoice"
    seen: set[str] = set()
    total = Decimal(0)
    for s in splits:
        if not isinstance(s, Mapping) or set(s) != _SPLIT_KEYS:
            return "it names no invoice"
        invoice_id = str(s["invoice_id"])
        if not _ID.match(invoice_id) or invoice_id in seen:
            return "it names no invoice"
        seen.add(invoice_id)
        if not isinstance(s["number"], str) or len(s["number"]) > 30:
            return "it names no invoice"
        try:
            part, balance = Decimal(str(s["amount"])), Decimal(str(s["balance"]))
        except InvalidOperation:
            return "it has no balance or no date"
        if not (part.is_finite() and balance.is_finite()):
            return "it has no balance or no date"
        if part <= 0 or part != part.quantize(Decimal("0.01")):
            return "it names no amount"
        if part > balance:
            return "it is more than the invoice has left"
        total += part
    if total != amount:
        return "its parts don't add up to the payment"
    if not re.fullmatch(r"[A-Z]{3}", str(payload["currency"])):
        return "it names no currency"
    try:
        date.fromisoformat(str(payload["paid_on"]))
    except ValueError:
        return "it has no balance or no date"
    if len(str(payload["method"])) > MAX_METHOD:
        return "its text is too long for QuickBooks"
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
        if action_type not in TOOLS:
            # WP79d-1d-1: queued, read back and approved like any other, but
            # never run until WP79d-1d-2 names the QuickBooks tool.
            return "Changing QuickBooks customers isn't on yet. Nothing was changed."
        app = composio_apps.APPS[APP_OF[action_type]]
        if not ceiling_on(action_type, self._env):   # the records switch counts here too
            return f"Changes in {app.label} are switched off right now."
        if not app_switches.owner_on(self._root, kind_of(action_type), self._env):
            return OWNER_OFF_CHECK   # WP79g: the owner's own switch, checked before the claim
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
            if action_type == INVOICE_MESSAGE:
                return self._message_moved(payload)
            if action_type == CANCEL:
                return self._booking_moved(payload)
            if action_type == LINK_EMAIL:
                return self._event_type_moved(payload)
            if action_type == NEW_INVOICE:
                return self._invoice_twice(payload)
            if action_type == PAYMENT:
                return self._payment_moved(payload)
            if action_type == BILLING_EMAIL:
                return self._customer_moved(payload)
            if action_type == NEW_CUSTOMER:
                if _customer_named(self._root, str(payload["display_name"]), self._env,
                                   self._http, account):
                    return (f"{payload['display_name']} showed up in QuickBooks after your "
                            "yes, so I didn't add a second one.")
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
        if _typed(payload):
            return None      # the owner's own typed choice, approved with the PIN
        send_to = str(payload["send_to"]).lower()
        if send_to == _bill_email(row).lower():
            return None
        # Picked from the customer's own email in the app: read it fresh.
        on_record = {a.lower() for a in _record_addresses(
            self._root, row, self._env, self._http, str(payload["account"]))}
        if send_to not in on_record:
            return (f"{number}'s billing email changed in QuickBooks since you approved this. Ask "
                    "me again.")
        return None

    def _customer_moved(self, payload: Mapping[str, Any]) -> str | None:
        """WP79d-1d: the customer must be exactly as read back: same email,
        same version. Any change in QuickBooks since stops it."""
        row = _customer_now(self._root, str(payload["customer_id"]), self._env, self._http,
                            str(payload["account"]))
        if (str(row.get("SyncToken") or "") != str(payload["sync_token"])
                or _primary_email(row).lower() != str(payload["current_email"]).lower()):
            return (f"{payload['customer']} changed in QuickBooks since I read this back. Ask me "
                    "again.")
        return None

    def _message_moved(self, payload: Mapping[str, Any]) -> str | None:
        """WP79d-1c-3a: the invoice must be exactly as read back: unpaid, the
        same version, the same message on it now."""
        row = _read_invoice(self._root, str(payload["invoice_id"]), self._env, self._http,
                            str(payload["account"]))
        name = _invoice_name(payload["number"])
        if Decimal(_invoice_fields(row)["balance"]) <= 0:
            return f"{name} is paid now, so I left it as it is."
        if (str(row.get("SyncToken") or "") != str(payload["sync_token"])
                or _memo_of(row) != str(payload["current_message"])):
            return f"{name} changed in QuickBooks since I read this back. Ask me again."
        return None

    def _booking_moved(self, payload: Mapping[str, Any]) -> str | None:
        """WP79d-2b-1: the booking must be exactly as read back: still active,
        still upcoming, at the same time (a reschedule is a new booking in
        Calendly), with the same one guest, unpaid."""
        from datetime import datetime as _dt, timezone as _tz

        account, uuid = str(payload["account"]), str(payload["uuid"])
        start = _start_of(payload)
        who = f"{_guest_of(payload)}'s {payload['kind']}"
        data = _read(self._root, "calendly", CALENDLY_EVENT_TOOL, reads.CALENDLY_VERSION,
                     {"uuid": uuid}, self._env, self._http, account)
        try:
            # Aware times compare across zones, so UTC reads it exactly.
            now = [b for b in reads.calendly_events(data, "UTC") if b.uuid == uuid]
        except reads.ReadFailed:
            return "Calendly answered in a way I can't read. Nothing was cancelled."
        if len(now) != 1:
            return f"I couldn't find {who} in Calendly any more. Nothing was cancelled."
        if not now[0].active:
            if any(g["rescheduled"] for g in _guests(self._root, uuid, self._env, self._http,
                                                       account)):
                return (f"{who} was rescheduled in Calendly; it's a new booking now. Ask me "
                        "again with the new time.")
            return f"{who} is already cancelled in Calendly."
        if now[0].start != start:
            return f"{who} moved in Calendly since I read this back. Ask me again."
        if start <= _dt.now(_tz.utc):
            return f"{who} has already started, so I didn't cancel it."
        guests = [g for g in _guests(self._root, uuid, self._env, self._http, account)
                  if g["active"]]
        if len(guests) != 1 or guests[0]["email"].lower() != str(payload["guest_email"]).lower():
            return f"The guests on {who} changed since I read this back. Ask me again."
        if guests[0]["paid"]:
            return f"{who} is paid, so cancel it in Calendly. Nothing was cancelled."
        return None

    def _event_type_moved(self, payload: Mapping[str, Any]) -> str | None:
        """WP79d-2b-2: the event type must still be there, on, one-to-one and
        named as read back."""
        types, _ = _event_types(self._root, self._env, self._http, str(payload["account"]))
        now = [t for t in types if t.uri == payload["event_type"]]
        if len(now) != 1:
            return (f"I couldn't find your {payload['kind']} in Calendly any more. "
                    "Nothing was sent.")
        if not now[0].active:
            return f"Your {payload['kind']} is turned off in Calendly now. Nothing was sent."
        if not now[0].solo or now[0].name != payload["kind"]:
            return f"Your {payload['kind']} changed in Calendly since I read this back. Ask me again."
        return None

    def make_link(self, action: Mapping[str, Any]) -> str:
        """WP79d-2b-2, step one of two under one approval: the one-time link.

        NotAttempted when nothing reached Calendly (the gate, the connection,
        Composio refusing before the tool ran); LinkUnconfirmed when Calendly
        was reached but no usable link came back. Other errors propagate."""
        from action_execution import NotAttempted
        from workspace_guardrails import confirm_action

        payload = action["payload"]
        if str(action.get("type") or "") != LINK_EMAIL:
            raise NotAttempted("not a booking link")
        if not confirm_action(LINK_EMAIL, config=self._config,
                              target=str(payload["event_type"])):
            raise NotAttempted("the approval gate did not allow it")
        slug, version = TOOLS[LINK_EMAIL]
        try:
            client, record = _calendly(self._root, self._env, self._http, str(payload["account"]))
        except WriteRefused as exc:
            raise NotAttempted(str(exc)) from None
        try:
            data = client.execute_tool(slug, str(record["connected_account_id"]),
                                       str(record.get("user_id") or ""),
                                       {"owner": str(payload["event_type"]),
                                        "owner_type": "EventType", "max_event_count": 1},
                                       version)
        except ComposioError as exc:
            kind = str(exc).split(":", 1)[0]
            if kind in ("key_refused", "usage_limit", "not_active"):
                raise NotAttempted(kind) from None
            raise LinkUnconfirmed(kind[:40]) from None
        url = booking_url(data)
        if not url:
            reads._log_shape("calendly", data)
            raise LinkUnconfirmed("no calendly.com booking address came back")
        return url

    def _invoice_twice(self, payload: Mapping[str, Any]) -> str | None:
        """No double invoice: a new one for this customer and amount since the
        read-back means this one must not be made too."""
        rows = _customer_invoices(self._root, str(payload["customer_id"]), self._env, self._http,
                                  str(payload["account"]))
        amount, seen = Decimal(str(payload["amount"])), set(payload["seen"])
        if any(str(r.get("Id")) not in seen and _same_amount(r, amount) for r in rows):
            return (f"A new {_money_of(amount, payload['currency'])} invoice for "
                    f"{payload['customer']} appeared in QuickBooks after I read this back. "
                    "Check QuickBooks before asking again.")
        return None

    def _payment_moved(self, payload: Mapping[str, Any]) -> str | None:
        if _split_of(payload) is not None:
            # Every invoice is read again; any that moved stops the whole payment.
            for s in payload["splits"]:
                moved = self._one_payment_moved(payload, s)
                if moved:
                    return moved
            return None
        return self._one_payment_moved(payload, payload)

    def _one_payment_moved(self, payload: Mapping[str, Any],
                           part: Mapping[str, Any]) -> str | None:
        row = _read_invoice(self._root, str(part["invoice_id"]), self._env, self._http,
                            str(payload["account"]))
        fields = _invoice_fields(row)
        name = _invoice_name(part["number"])
        if _ref_value(row, "CustomerRef") != str(payload["customer_id"]):
            return f"{name} changed in QuickBooks since I read it back. Ask me again."
        if fields["currency"] and fields["currency"].upper() != str(payload["currency"]).upper():
            return f"{name} changed in QuickBooks since I read it back. Ask me again."
        now = Decimal(fields["balance"])
        if now <= 0:
            return f"{name} is already paid in full."
        if now != Decimal(str(part["balance"])):
            return (f"{name} changed since I read it back. It now has "
                    f"{_money_of(now, payload['currency'])} left. Tell me the amount again.")
        return None

    def call(self, client: Any, action: Mapping[str, Any]) -> dict[str, Any]:
        from action_execution import NotAttempted
        from workspace_guardrails import confirm_action

        action_type = str(action.get("type") or "")
        payload = action["payload"]
        if action_type not in TOOLS or action_type in (BILLING_EMAIL, LINK_EMAIL):
            # WP79d-1d-1: the customer change itself is WP79d-1d-2's. A
            # booking link runs only as make_link + the Gmail send, in the bridge.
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
        elif action_type == CANCEL:
            arguments = {"event_uuid": str(payload["uuid"])}
            if payload["reason"]:
                arguments["reason"] = payload["reason"]
        elif action_type == INVOICE_MESSAGE:
            # Sparse, with the version read back: only the message changes, and
            # QuickBooks itself refuses it if the invoice moved since.
            arguments = {"invoice": {"Id": str(payload["invoice_id"]),
                                     "SyncToken": str(payload["sync_token"]), "sparse": True,
                                     "CustomerMemo": {"value": payload["message"]}}}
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
        elif action_type == NEW_INVOICE:
            lines = []
            for x in (_lines_of(payload) or [payload]):
                line: dict[str, Any] = {
                    "DetailType": "SalesItemLineDetail",
                    "Amount": float(Decimal(str(x["amount"])).quantize(Decimal("0.01"))),
                    "SalesItemLineDetail": {"ItemRef": {"value": str(x["item_id"])}}}
                if x["description"]:
                    line["Description"] = x["description"]
                lines.append(line)
            arguments = {"customer_id": str(payload["customer_id"]), "lines": lines,
                         "due_date": payload["due"]}
            if payload["memo"]:
                arguments["customer_memo"] = {"value": payload["memo"]}
            if payload["bill_email"]:
                arguments["bill_email"] = {"Address": payload["bill_email"]}
        elif action_type == NEW_CUSTOMER:
            arguments = {"display_name": payload["display_name"]}
            if payload["email"]:
                arguments["PrimaryEmailAddr"] = {"Address": payload["email"]}
            if payload["company"]:
                arguments["CompanyName"] = payload["company"]
            if payload["phone"]:
                arguments["PrimaryPhone"] = {"FreeFormNumber": payload["phone"]}
        elif action_type == PAYMENT:
            note = "Recorded by WorkPal" + (f": {payload['method']}" if payload["method"] else "")
            # Each line and the total from the same rounded Decimals: a total
            # above the lines would leave credit in QuickBooks nobody approved.
            parts = [(str(s["invoice_id"]), Decimal(str(s["amount"])).quantize(Decimal("0.01")))
                     for s in (_split_of(payload) or [payload])]
            total = sum((p for _, p in parts), Decimal(0))
            if total != Decimal(str(payload["amount"])).quantize(Decimal("0.01")):
                raise NotAttempted("its parts don't add up to the payment")
            arguments = {"customer_id": str(payload["customer_id"]), "total_amt": float(total),
                         "lines": [{"Amount": float(p), "LinkedTxn": [
                             {"TxnId": i, "TxnType": "Invoice"}]} for i, p in parts],
                         "txn_date": payload["paid_on"], "private_note": note,
                         # Never a charge through QuickBooks Payments: this
                         # records money the customer already paid.
                         "process_payment": False}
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
            if (action_type == NEW_CUSTOMER and kind == "tool_failed"
                    and "duplicate name exists" in str(exc).lower()):
                # QuickBooks' own refusal: the name is taken by a vendor or
                # employee (or someone added since). Nothing was made.
                return {"success": False, "error": "QuickBooks refused a duplicate name",
                        "duplicate": True}
            raise
        if action_type == NEW_INVOICE:
            return {"success": True, "data": _created_invoice(data)}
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
              NEW_DEAL: "dealname", NEW_INVOICE: "customer_id",
              PAYMENT: "invoice_id", NEW_CUSTOMER: "display_name",
              BILLING_EMAIL: "customer_id",
              INVOICE_MESSAGE: "invoice_id", CANCEL: "uuid", LINK_EMAIL: "to"}[action_type]
    if action_type == PAYMENT and _split_of(payload) is not None:
        target = "customer_id"
    return Planned(action_type, str(payload[target]), payload)
