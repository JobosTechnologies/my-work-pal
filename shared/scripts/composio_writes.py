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
WRITE_TYPES = (OUTLOOK_DRAFT, DEAL_UPDATE, SEND_INVOICE)
APP_OF = {OUTLOOK_DRAFT: "outlook", DEAL_UPDATE: "hubspot", SEND_INVOICE: "quickbooks"}

# The one Composio tool each write runs, at the version it was written against.
TOOLS = {
    OUTLOOK_DRAFT: ("OUTLOOK_CREATE_DRAFT", reads.OUTLOOK_VERSION),
    DEAL_UPDATE: ("HUBSPOT_UPDATE_DEAL", reads.HUBSPOT_VERSION),
    SEND_INVOICE: ("QUICKBOOKS_SEND_INVOICE", reads.QUICKBOOKS_VERSION),
}

# The exact payloads queued here; anything else is not ours to run.
_KEYS = {
    OUTLOOK_DRAFT: {"account", "to", "subject", "body"},
    DEAL_UPDATE: {"account", "deal_id", "deal_name", "changes", "currency"},
    SEND_INVOICE: {"account", "invoice_id", "number", "customer", "balance", "currency",
                   "due", "send_to"},
}

MAX_SUBJECT = 150
MAX_BODY = 1500          # read back in full on a call
MAX_NAME = 80
_EMAIL = re.compile(r"^[A-Za-z0-9._%+'-]{1,64}@[A-Za-z0-9.-]{1,190}\.[A-Za-z]{2,24}$")
_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

# HubSpot's default sales pipeline: internal id → the name the owner sees.
# A deal on any other stage is in the owner's own pipeline (a named gap).
STAGES = {
    "appointmentscheduled": "Appointment scheduled",
    "qualifiedtobuy": "Qualified to buy",
    "presentationscheduled": "Presentation scheduled",
    "decisionmakerboughtin": "Decision maker bought in",
    "contractsent": "Contract sent",
    "closedwon": "Closed won",
    "closedlost": "Closed lost",
}
_STAGE_WORDS = {"won": "closedwon", "lost": "closedlost"}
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
    names = {n.strip().lower() for n in str(env.get(FLAG, "") or "").split(",")}
    return frozenset(n for n in names if n in composio_apps.APPS)


def available(root: Path | None, action_type: str, env: Mapping[str, str] | None = None) -> bool:
    """Can this write be offered for this business right now?"""
    app = APP_OF.get(action_type)
    if root is None or app is None or app not in apps_on(env):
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
                "hs_is_closed"]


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


def _stage_id(words: Any) -> str:
    key = _norm(words)
    if not key:
        return ""
    if key in STAGES:
        return key
    if key in _STAGE_WORDS:
        return _STAGE_WORDS[key]
    for stage_id, label in STAGES.items():
        if _norm(label) == key:
            return stage_id
    raise WriteRefused(f"“{_one_line(words, 40)}” isn't one of HubSpot's stages. The stages are: "
                       + ", ".join(STAGES.values()) + ".")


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


def _say_value(field: str, raw: Any, currency: str = "") -> str:
    if raw in (None, ""):
        return "blank"
    if field == "dealstage":
        return STAGES.get(str(raw), str(raw))
    if field == "amount":
        try:
            return reads.say_money(Decimal(str(raw)), currency or "USD")
        except InvalidOperation:
            return str(raw)
    day = reads._hs_day(raw)
    return _long_day(day) if day else str(raw)


def find_deal(root: Path, name: Any, *, env: Mapping[str, str] | None = None,
              http: Any = None) -> tuple[str, Mapping[str, Any]]:
    """The one open deal the owner named, found in code."""
    wanted = _norm(reads.clean_words(str(name or "")))
    if len(wanted) < 2:
        raise WriteRefused("which deal? Tell me its name.")
    args = {"filterGroups": [{"filters": [
                {"propertyName": "hs_is_closed", "operator": "EQ", "value": "false"}]}],
            "properties": list(_DEAL_FIELDS), "limit": reads.MAX_ROWS}
    data = _read(root, "hubspot", "HUBSPOT_SEARCH_DEALS", reads.HUBSPOT_VERSION, args, env, http)
    rows = _deal_rows(data)
    exact = [r for r in rows if _norm(r[1].get("dealname")) == wanted]
    found = exact or [r for r in rows if wanted in _norm(r[1].get("dealname"))]
    if not found:
        more = reads._total_count(data)
        if more is not None and more > len(rows):
            raise WriteRefused(f"I couldn't find that deal among the first {len(rows)} open deals. "
                               "Say its full name.")
        raise WriteRefused("no open deal in HubSpot has that name.")
    if len(found) > 1:
        names = "; ".join(reads._plain(r[1].get("dealname")) for r in found[:5])
        raise WriteRefused(f"more than one open deal matches: {names}. Which one?")
    return found[0]


def plan_deal_update(root: Path, deal: Any, *, stage: Any = "", amount: Any = "",
                     close_date: Any = "", today: date, env: Mapping[str, str] | None = None,
                     http: Any = None) -> dict[str, Any]:
    record = _record(root, "hubspot")
    wanted = {"dealstage": _stage_id(stage), "amount": _amount(amount),
              "closedate": _close_date(close_date, today)}
    wanted = {k: v for k, v in wanted.items() if v}
    if not wanted:
        raise WriteRefused("what should change: the stage, the amount or the close date?")
    deal_id, props = find_deal(root, deal, env=env, http=http)
    if str(props.get("dealstage") or "") not in STAGES:
        raise WriteRefused("that deal uses your own stages; I can't move it yet.")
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
            "changes": changes, "currency": str(props.get("deal_currency_code") or "")}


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
    if action_type == OUTLOOK_DRAFT:
        return f"Save an Outlook draft to {payload['to']}"
    if action_type == DEAL_UPDATE:
        return f"Update the {payload['deal_name']} deal in HubSpot"
    return f"Email invoice {payload['number'] or ''} to {payload['customer']} again".replace("  ", " ")


def _changes_text(payload: Mapping[str, Any]) -> str:
    currency = str(payload.get("currency") or "")
    parts = [f"{_FIELD_WORDS[f]} from {_say_value(f, b, currency)} to {_say_value(f, a, currency)}"
             for f, (b, a) in payload["changes"].items()]
    return ", ".join(parts)


def _invoice_line(payload: Mapping[str, Any]) -> str:
    bits = [reads.say_money(Decimal(payload["balance"]), payload["currency"])]
    if payload.get("due"):
        bits.append(f"due {_long_day(date.fromisoformat(payload['due']))}")
    return ", ".join(bits)


def _spoken(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def readback(action_type: str, payload: Mapping[str, Any]) -> str:
    """The hard read-back, said before any yes."""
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
        currency = str(payload.get("currency") or "")
        return (payload["deal_name"],) + tuple(
            _say_value(f, a, currency) for f, (_, a) in payload["changes"].items())
    amount = reads.say_money(Decimal(payload["balance"]), payload["currency"])
    return tuple(x for x in (payload["number"], payload["send_to"], amount) if x)


def undo_line(action_type: str, payload: Mapping[str, Any]) -> str:
    if action_type == OUTLOOK_DRAFT:
        return "delete the draft in Outlook."
    if action_type == DEAL_UPDATE:
        currency = str(payload.get("currency") or "")
        return ("set " + ", ".join(
            f"the {_FIELD_WORDS[f]} back to {_say_value(f, b, currency)}"
            for f, (b, _) in payload["changes"].items()) + " in HubSpot.")
    return "can't be unsent once it goes."


def card_fields(action_type: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    """The fields the app's queue card shows (label, value) — never ids."""
    if action_type == OUTLOOK_DRAFT:
        rows = [["Outlook draft to", payload["to"]], ["Subject", payload["subject"]]]
    elif action_type == DEAL_UPDATE:
        currency = str(payload.get("currency") or "")
        rows = [["HubSpot deal", payload["deal_name"]]] + [
            [_FIELD_WORDS[f].capitalize(),
             f"from {_say_value(f, b, currency)} to {_say_value(f, a, currency)}"]
            for f, (b, a) in payload["changes"].items()]
    else:
        rows = [["QuickBooks invoice", payload["number"] or "no number"],
                ["Customer", payload["customer"]], ["Amount", _invoice_line(payload)],
                ["Emailed to", payload["send_to"]]]
    return {"kind": "app", "app_action": action_type, "rows": rows,
            "undo": undo_line(action_type, payload)}


def done_line(action_type: str, payload: Mapping[str, Any]) -> str:
    if action_type == OUTLOOK_DRAFT:
        return ("Saved in your Outlook drafts. It hasn't been sent. Send it from Outlook when "
                "you're ready.")
    if action_type == DEAL_UPDATE:
        stage = payload["changes"].get("dealstage")
        if stage and len(payload["changes"]) == 1:
            return f"Done. {payload['deal_name']} is now {STAGES.get(stage[1], stage[1])} in HubSpot."
        return f"Done. The {payload['deal_name']} deal is updated in HubSpot."
    number = f"invoice {payload['number']}" if payload["number"] else "the invoice"
    return f"Sent. QuickBooks emailed {number} to {payload['send_to']}."


def unconfirmed_line(action_type: str, payload: Mapping[str, Any]) -> str:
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
            SEND_INVOICE: "Nothing was sent."}[action_type]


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
        if "dealstage" in changes and changes["dealstage"][1] not in STAGES:
            return "its stage isn't one WorkPal can set"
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
        if APP_OF[action_type] not in apps_on(self._env):
            return f"Changes in {app.label} are switched off right now."
        record = composio_apps.read_record(self._root, app)
        if record is None:
            return f"{app.label} isn't connected any more."
        if str(record["connected_account_id"]) != str(payload["account"]):
            return f"{app.label} was reconnected since you approved this. Ask me again."
        try:
            if action_type == DEAL_UPDATE:
                return self._deal_moved(payload)
            if action_type == SEND_INVOICE:
                return self._invoice_moved(payload)
        except WriteRefused as exc:
            return str(exc)
        return None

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
        if (str(props.get("hs_is_closed") or "").lower() == "true"
                or str(props.get("dealstage") or "") not in STAGES):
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
        else:
            arguments = {"invoice_id": str(payload["invoice_id"]), "send_to": payload["send_to"]}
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
        return {"success": True, "data": {"id": _result_id(data)}}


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
    target = {OUTLOOK_DRAFT: "to", DEAL_UPDATE: "deal_id", SEND_INVOICE: "invoice_id"}[action_type]
    return Planned(action_type, str(payload[target]), payload)
