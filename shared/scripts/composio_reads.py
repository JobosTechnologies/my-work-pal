#!/usr/bin/env python3
"""WP79a: what WorkPal may read from an app the owner connected.

A reviewed list, in code: each read names one Composio tool, the exact
version it was written against, and the arguments WorkPal sends. The
model never chooses a Composio tool or writes its arguments: it picks a
read id from this list, and at most passes the owner's words, which are
cleaned before they reach the app. Everything else is refused, and
nothing here writes (writes are WP79b, behind the owner's yes).

Answers are turned into plain lines **in code**: totals, counts and
days late are computed here from the app's own rows, so a figure the
owner hears was never made up by a model. A shape we don't recognise
is a failure ("couldn't get a clear answer"), never a guess.

QuickBooks first; HubSpot and Outlook follow in WP79a-2 (a gap, the
week of 2026-12-14).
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
from typing import Any, Callable, Mapping

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

import composio_apps  # noqa: E402
from composio_bridge import ComposioClient, ComposioError  # noqa: E402

logger = logging.getLogger(__name__)

SOURCE_PREFIX = "app:"
MAX_ROWS = 100           # invoices asked for in one read
MAX_SPOKEN_ITEMS = 5     # items named in one answer
MAX_NAME = 80
QUICKBOOKS_VERSION = "20261120_00"   # the toolkit version these reads were written against


class ReadFailed(Exception):
    """The app couldn't give a clear answer. ``kind`` is safe to log."""

    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind


@dataclass(frozen=True)
class AppRead:
    id: str                    # "quickbooks.overdue"
    app: str                   # composio_apps key
    about: str                 # what the owner hears it called
    tool: str                  # Composio tool slug
    version: str
    arguments: Callable[[str, date, str], dict[str, Any]]   # (query, today, tz name)
    answer: Callable[..., str]   # (data, query, today, quiet_after, tz)
    query_hint: str = ""       # what the query is, when the read takes one

    @property
    def takes_query(self) -> bool:
        return bool(self.query_hint)


# -- cleaning ------------------------------------------------------------------------------

_SAFE_NAME = re.compile(r"[^\w &.,'-]|_", re.UNICODE)


def clean_name(text: str) -> str:
    """The owner's words for a name, safe inside a QuickBooks query:
    letters, digits, spaces and & . , - only; quotes and wildcards go."""
    out = _SAFE_NAME.sub(" ", str(text or "")).replace("'", " ")
    return " ".join(out.split())[:60]


def _plain(text: Any) -> str:
    """An app's text as one short line that can't open or close a fence."""
    out = " ".join(str(text or "").split()).replace("<", "‹").replace(">", "›")
    return out[:MAX_NAME]


# -- QuickBooks rows -----------------------------------------------------------------------


def _find_rows(data: Any, must: tuple[str, ...], depth: int = 0) -> list[Mapping[str, Any]] | None:
    """The first list of records that all carry ``must`` keys, wherever
    Composio placed it (QueryResponse.Invoice, items, ...). None if none."""
    if depth > 6:
        return None
    if isinstance(data, list):
        if data and all(isinstance(r, Mapping) for r in data):
            if all(all(k in r for k in must) for r in data):
                return list(data)
            if any(any(k in r for k in must) for r in data):
                # Some rows lack what a total needs: never a quietly low total.
                raise ReadFailed("partial_rows")
        for item in data:
            found = _find_rows(item, must, depth + 1)
            if found is not None:
                return found
        return None
    if isinstance(data, Mapping):
        if all(k in data for k in must):
            return [data]
        for value in data.values():
            found = _find_rows(value, must, depth + 1)
            if found is not None:
                return found
    return None


_PAGING = {"startPosition", "maxResults", "totalCount"}


def _no_rows(data: Any) -> bool:
    """Did the app answer with an empty result? Only these count: nothing
    at all, or QuickBooks' QueryResponse holding paging fields only. Any
    other shape (an error object, a Fault) is a failure, never "nothing
    owed"."""
    if data is None or data == {} or data == []:
        return True
    for _ in range(3):  # QueryResponse, possibly under response_data / data
        if not isinstance(data, Mapping):
            return False
        if set(data) == {"QueryResponse"} or "QueryResponse" in data and set(data) <= {"QueryResponse", "time"}:
            qr = data["QueryResponse"]
            return isinstance(qr, Mapping) and set(qr) <= _PAGING
        if len(data) == 1 and next(iter(data)) in ("response_data", "data"):
            data = next(iter(data.values()))
            continue
        return False
    return False


def _money(value: Any) -> Decimal:
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ReadFailed("bad_amount") from None


_SYMBOLS = {"USD": "$", "GBP": "£", "EUR": "€"}


def say_money(amount: Decimal, currency: str, whole: bool = False) -> str:
    """$1,200.50; with ``whole``, $1,201 (cents are noise on a call)."""
    if whole:
        amount = amount.quantize(Decimal(1), rounding="ROUND_HALF_UP")
    text = f"{amount:,.2f}"
    if text.endswith(".00"):
        text = text[:-3]
    symbol = _SYMBOLS.get(currency)
    return f"{symbol}{text}" if symbol else f"{text} {currency}".strip()


@dataclass(frozen=True)
class Invoice:
    customer: str
    number: str
    balance: Decimal
    currency: str
    due: date | None


def _invoices(data: Any) -> list[Invoice]:
    rows = _find_rows(data, ("Balance", "CustomerRef"))
    if rows is None:
        if _no_rows(data):
            return []
        _log_shape("quickbooks", data)
        raise ReadFailed("unknown_shape")
    out = []
    for row in rows[:MAX_ROWS]:
        ref = row.get("CustomerRef")
        customer = _plain(ref.get("name") if isinstance(ref, Mapping) else "") or "a customer"
        cur = row.get("CurrencyRef")
        currency = str(cur.get("value") if isinstance(cur, Mapping) else "") or ""
        due = None
        if row.get("DueDate"):
            try:
                due = date.fromisoformat(str(row["DueDate"])[:10])
            except ValueError:
                raise ReadFailed("bad_date") from None
        out.append(Invoice(customer, _plain(row.get("DocNumber") or ""),
                           _money(row.get("Balance")), currency.upper()[:3], due))
    return [i for i in out if i.balance > 0]


def _totals(invoices: list[Invoice], whole: bool = False) -> str:
    sums: dict[str, Decimal] = {}
    for inv in invoices:
        sums[inv.currency] = sums.get(inv.currency, Decimal(0)) + inv.balance
    text = " and ".join(say_money(v, k, whole) for k, v in sorted(sums.items()))
    # A full page may not be everything: never a quietly low total.
    return ("at least " + text) if len(invoices) >= MAX_ROWS else text


def _day(d: date) -> str:
    return f"{d.strftime('%b')} {d.day}"


def _item(inv: Invoice, today: date, whole: bool = False) -> str:
    bits = [inv.customer]
    if inv.number:
        bits.append(f"invoice {inv.number}")
    bits.append(say_money(inv.balance, inv.currency, whole))
    if inv.due is not None:
        late = (today - inv.due).days
        bits.append(f"{late} day{'s' if late != 1 else ''} late" if late > 0
                    else f"due {_day(inv.due)}")
    return ", ".join(bits)


def overdue(invoices: list[Invoice], today: date) -> list[Invoice]:
    late = [i for i in invoices if i.due is not None and i.due < today]
    return sorted(late, key=lambda i: (i.due, -i.balance))


def _owed_answer(data: Any, query: str, today: date, quiet_after: int = 14,
                 tz: str = "UTC") -> str:
    invoices = _invoices(data)
    if not invoices:
        return "Nobody owes you money. QuickBooks shows no unpaid invoices."
    late = overdue(invoices, today)
    lines = [f"{len(invoices)} unpaid invoice{'s' if len(invoices) != 1 else ''}, "
             f"{_totals(invoices)} in all."]
    if late:
        lines.append(f"{len(late)} of them overdue, {_totals(late)}.")
    shown = (late or sorted(invoices, key=lambda i: -i.balance))[:MAX_SPOKEN_ITEMS]
    lines += ["- " + _item(i, today) for i in shown]
    if len(late or invoices) > len(shown):
        lines.append(f"(and {len(late or invoices) - len(shown)} more)")
    return "\n".join(lines)


def _overdue_answer(data: Any, query: str, today: date, quiet_after: int = 14,
                    tz: str = "UTC") -> str:
    late = overdue(_invoices(data), today)
    if not late:
        return "Nothing is overdue in QuickBooks."
    lines = [f"{len(late)} overdue invoice{'s' if len(late) != 1 else ''}, {_totals(late)} in all."]
    lines += ["- " + _item(i, today) for i in late[:MAX_SPOKEN_ITEMS]]
    if len(late) > MAX_SPOKEN_ITEMS:
        lines.append(f"(and {len(late) - MAX_SPOKEN_ITEMS} more)")
    return "\n".join(lines)


def _customer_args(query: str, today: date, tz: str) -> dict[str, Any]:
    name = clean_name(query)
    if not name:
        raise ReadFailed("no_name")
    return {"query": f"SELECT * FROM Customer WHERE DisplayName LIKE '%{name}%' MAXRESULTS 10"}


def _customer_answer(data: Any, query: str, today: date, quiet_after: int = 14,
                     tz: str = "UTC") -> str:
    rows = _find_rows(data, ("DisplayName",))
    if rows is None:
        if _no_rows(data):
            return f"No customer in QuickBooks matches “{clean_name(query)}”."
        raise ReadFailed("unknown_shape")
    lines = []
    for row in rows[:MAX_SPOKEN_ITEMS]:
        bits = [_plain(row.get("DisplayName"))]
        if row.get("CompanyName") and _plain(row["CompanyName"]) != bits[0]:
            bits.append(_plain(row["CompanyName"]))
        cur = row.get("CurrencyRef")
        currency = str(cur.get("value") if isinstance(cur, Mapping) else "") or ""
        if row.get("Balance") is not None:
            balance = _money(row["Balance"])
            bits.append(f"owes {say_money(balance, currency.upper()[:3])}" if balance > 0
                        else "owes nothing")
        mail = row.get("PrimaryEmailAddr")
        if isinstance(mail, Mapping) and mail.get("Address"):
            bits.append(_plain(mail["Address"]))
        lines.append("- " + ", ".join(bits))
    return "\n".join(lines)


# -- HubSpot (WP79a-2) ----------------------------------------------------------------------
# HubSpot's own CRM search shape: results[] of {id, properties{...}}. Composio
# documents only {data, successful, error}, so anything else is a failure.

HUBSPOT_VERSION = "20261116_01"
QUIET_AFTER = 14     # the business's stale_threshold_days, as the local pipeline uses it
# "Quiet" means no contact: HubSpot's last-contacted date, then its last
# logged activity. Never the last edit: any edit (a workflow's, WorkPal's
# own) changes that, so a deal could look active when nobody has spoken
# to the customer. A deal with neither is measured from the day it was
# created, and says "no contact logged since it was created" (WP79b-2).
_CONTACT_PROPS = ("notes_last_contacted", "notes_last_updated")
_DEAL_PROPS = ["dealname", "amount", "dealstage", "closedate", *_CONTACT_PROPS,
               "createdate", "deal_currency_code"]
_STAGES = {
    "appointmentscheduled": "appointment scheduled", "qualifiedtobuy": "qualified to buy",
    "presentationscheduled": "presentation scheduled",
    "decisionmakerboughtin": "decision maker bought in", "contractsent": "contract sent",
}


PIPELINES_TOOL = "HUBSPOT_RETRIEVE_ALL_PIPELINES_FOR_SPECIFIED_OBJECT_TYPE"
STAGES_CACHE_SECONDS = 600
_stages_cache: dict[tuple[str, str], tuple[float, dict[str, str]]] = {}


def parse_pipelines(data: Any) -> dict[str, tuple[str, list[tuple[str, str]]]]:
    """HubSpot's deal pipelines: id → (name, [(stage id, stage name)] in order).

    Only HubSpot's own shape (results[] of {id, label, stages[]}); anything
    else raises, logging key names only."""
    try:
        rows = _find_rows(data, ("id", "label", "stages"))
    except ReadFailed:
        rows = None
    if not rows:
        _log_shape("hubspot", data)
        raise ReadFailed("unknown_shape")
    out: dict[str, tuple[str, list[tuple[str, str]]]] = {}
    for r in rows:
        stages = r.get("stages")
        if not isinstance(stages, list) or not all(
                isinstance(s, Mapping) and s.get("id") and s.get("label") for s in stages):
            _log_shape("hubspot", data)
            raise ReadFailed("partial_rows")
        def order(s: Mapping[str, Any]) -> tuple[int, float]:
            try:
                return (0, float(s.get("displayOrder")))
            except (TypeError, ValueError):
                return (1, 0.0)
        ordered = sorted(stages, key=order)
        out[str(r["id"])] = (" ".join(_plain(r.get("label")).split())[:80],
                             [(str(s["id"]), " ".join(_plain(s["label"]).split())[:80])
                              for s in ordered])
    return out


def stage_names(root: Path | None, env: Mapping[str, str] | None = None,
                http: Any = None) -> dict[str, str]:
    """The owner's own stage names (id → name), for what WorkPal says.

    Cached per connection for 10 minutes so a read doesn't cost a second
    app call each time. Any failure gives {} and the built-in names are
    used: this only changes words, never what runs (writes read fresh)."""
    import time

    if root is None:
        return {}
    record = composio_apps.read_record(Path(root), composio_apps.APPS["hubspot"])
    if record is None:
        return {}
    key = (str(root), str(record.get("connected_account_id") or ""))
    hit = _stages_cache.get(key)
    if hit is not None and hit[0] > time.monotonic():
        return hit[1]
    try:
        client = ComposioClient.from_env(env, http=http)
        data = client.execute_tool(PIPELINES_TOOL, key[1], str(record.get("user_id") or ""),
                                   {"objectType": "deals"}, HUBSPOT_VERSION)
        names = {sid: label for _, stages in parse_pipelines(data).values()
                 for sid, label in stages}
    except Exception as exc:  # noqa: BLE001 - words only; never fail the read for this
        kind = getattr(exc, "kind", None) or (str(exc).split(":", 1)[0][:30]
                                              if isinstance(exc, ComposioError)
                                              else type(exc).__name__)
        logger.warning("app reads: hubspot stage names unavailable (%s)", kind)
        return {}
    _stages_cache[key] = (time.monotonic() + STAGES_CACHE_SECONDS, names)
    return names


@dataclass(frozen=True)
class Deal:
    name: str
    amount: Decimal | None
    currency: str
    stage: str
    quiet_days: int | None
    never_contacted: bool = False   # no contact logged: quiet_days counts from creation


def _hubspot_rows(data: Any, must: str) -> list[Mapping[str, Any]]:
    rows = _find_rows(data, ("properties",))
    if rows is None:
        if _no_rows(data) or _empty_results(data):
            return []
        _log_shape("hubspot", data)
        raise ReadFailed("unknown_shape")
    props = [r.get("properties") for r in rows]
    if not all(isinstance(p, Mapping) and must in p for p in props):
        raise ReadFailed("partial_rows")
    return props


def _empty_results(data: Any) -> bool:
    """HubSpot's own empty answer: results [] (with total / paging)."""
    for _ in range(3):
        if not isinstance(data, Mapping):
            return False
        if "results" in data and data["results"] == [] and set(data) <= {"results", "total", "paging"}:
            return True
        if len(data) == 1 and next(iter(data)) in ("response_data", "data"):
            data = next(iter(data.values()))
            continue
        return False
    return False


def _total_count(data: Any) -> int | None:
    """HubSpot's own count of matches, when the reply carries it."""
    for _ in range(3):
        if not isinstance(data, Mapping):
            return None
        if isinstance(data.get("total"), int) and "results" in data:
            return data["total"]
        if len(data) == 1 and next(iter(data)) in ("response_data", "data"):
            data = next(iter(data.values()))
            continue
        return None
    return None


def _hs_day(value: Any) -> date | None:
    text = str(value or "")[:10]
    if not text:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise ReadFailed("bad_date") from None


def _deals(data: Any, today: date, stages: Mapping[str, str] | None = None) -> list[Deal]:
    out = []
    for p in _hubspot_rows(data, "dealname"):
        raw = p.get("amount")
        amount = _money(raw) if raw not in (None, "") else None
        touched = next((d for d in (_hs_day(p.get(k)) for k in _CONTACT_PROPS) if d), None)
        never = touched is None
        if never:
            touched = _hs_day(p.get("createdate"))
        stage = str(p.get("dealstage") or "")
        out.append(Deal(_plain(p.get("dealname")) or "a deal", amount,
                        str(p.get("deal_currency_code") or "").upper()[:3],
                        (stages or {}).get(stage) or _STAGES.get(stage, ""),
                        (today - touched).days if touched else None, never))
    return out


def span(days: int) -> str:
    """Days as an owner says them: "9 days", "3 weeks"."""
    if days >= 14 and days % 7 == 0:
        return f"{days // 7} weeks"
    if days >= 21:
        return f"{round(days / 7)} weeks"
    return f"{days} day{'s' if days != 1 else ''}"


def _quiet(d: "Deal", quiet_after: int) -> bool:
    """The local pipeline's rule: quiet when strictly more than the threshold."""
    return d.quiet_days is not None and d.quiet_days > quiet_after


def _deal_item(d: Deal, quiet_after: int = QUIET_AFTER) -> str:
    bits = [d.name]
    if d.amount is not None:
        bits.append(say_money(d.amount, d.currency))
    if d.stage:
        bits.append(d.stage)
    if d.never_contacted:
        bits.append("no contact logged in HubSpot"
                    + (f" since it was created {span(d.quiet_days)} ago" if d.quiet_days else ""))
    elif _quiet(d, quiet_after):
        bits.append(f"quiet for {span(d.quiet_days)}")
    return ", ".join(bits)


def _deal_total(deals: list[Deal]) -> str:
    priced = [d for d in deals if d.amount is not None]
    if not priced:
        return ""
    sums: dict[str, Decimal] = {}
    for d in priced:
        sums[d.currency] = sums.get(d.currency, Decimal(0)) + d.amount
    text = " and ".join(say_money(v, k) for k, v in sorted(sums.items()))
    if len(deals) >= MAX_ROWS:
        text = "at least " + text
    return text


def _open_deals_args(query: str, today: date, tz: str) -> dict[str, Any]:
    return {
        "filterGroups": [{"filters": [
            {"propertyName": "hs_is_closed", "operator": "EQ", "value": "false"}]}],
        "properties": list(_DEAL_PROPS),
        "sorts": [{"propertyName": "notes_last_contacted", "direction": "ASCENDING"}],
        "limit": MAX_ROWS,
    }


def _open_deals_answer(data: Any, query: str, today: date, quiet_after: int = 14,
                       tz: str = "UTC", stages: Mapping[str, str] | None = None) -> str:
    deals = _deals(data, today, stages)
    if not deals:
        return "There are no open deals in HubSpot."
    n = len(deals)
    total_count = _total_count(data)
    if total_count is not None and total_count > n:
        lead = f"{total_count} open deal{'s' if total_count != 1 else ''} (the first {n} read)"
    else:
        lead = f"{'at least ' if n >= MAX_ROWS else ''}{n} open deal{'s' if n != 1 else ''}"
    total = _deal_total(deals)
    unpriced = sum(1 for d in deals if d.amount is None)
    note = f" ({unpriced} with no amount)" if total and unpriced else ""
    lines = [lead + (f", {total} in all{note}." if total else ".")]
    quiet = [d for d in deals if _quiet(d, quiet_after)]
    if quiet:
        lines.append(f"{len(quiet)} of them {'have' if len(quiet) != 1 else 'has'} gone "
                     f"quiet for more than {span(quiet_after)}.")
    never = [d for d in quiet if d.never_contacted]
    if never:
        lines.append(f"({len(never)} of those {'have' if len(never) != 1 else 'has'} no contact "
                     "logged at all.)")
    # The quietest first, then the rest.
    shown = sorted(deals, key=lambda d: (0 if _quiet(d, quiet_after) else 1,
                                         -(d.quiet_days or 0)))[:MAX_SPOKEN_ITEMS]
    lines += ["- " + _deal_item(d, quiet_after) for d in shown]
    if n > len(shown):
        lines.append(f"(and {n - len(shown)} more)")
    return "\n".join(lines)


_SAFE_WORDS = re.compile(r"[^\w &.@'-]|_", re.UNICODE)


def clean_words(text: str) -> str:
    """The owner's words for a search: letters, digits, spaces and
    & . @ - only; quotes, colons and brackets (search operators) go."""
    out = _SAFE_WORDS.sub(" ", str(text or "")).replace("'", " ")
    return " ".join(out.split())[:80]


def _contact_args(query: str, today: date, tz: str) -> dict[str, Any]:
    words = clean_words(query)
    if not words:
        raise ReadFailed("no_name")
    return {"query": words, "properties": ["firstname", "lastname", "email", "company"],
            "limit": MAX_SPOKEN_ITEMS}


def _contact_answer(data: Any, query: str, today: date, quiet_after: int = 14,
                    tz: str = "UTC") -> str:
    rows = _hubspot_rows(data, "email") if data else []
    if not rows:
        return f"No contact in HubSpot matches “{clean_words(query)}”."
    lines = []
    for p in rows[:MAX_SPOKEN_ITEMS]:
        name = " ".join(x for x in (_plain(p.get("firstname")), _plain(p.get("lastname"))) if x)
        bits = [name or _plain(p.get("email")) or "a contact"]
        if p.get("company"):
            bits.append(_plain(p["company"]))
        if p.get("email") and name:
            bits.append(_plain(p["email"]))
        lines.append("- " + ", ".join(bits))
    return "\n".join(lines)


# -- Outlook (WP79a-2) ----------------------------------------------------------------------
# Microsoft Graph's own shapes: search hits (value[].hitsContainers[].hits[]
# .resource) and calendar events (value[] of {subject, start, end, isAllDay}).

OUTLOOK_VERSION = "20261204_00"


def _mail_args(query: str, today: date, tz: str) -> dict[str, Any]:
    words = clean_words(query)
    if not words:
        raise ReadFailed("no_name")
    return {"query": words, "size": 10}


def _mail_rows(data: Any) -> list[Mapping[str, Any]]:
    hits = _find_rows(data, ("resource",))
    if hits is not None:
        rows = [h.get("resource") for h in hits]
    else:
        rows = _find_rows(data, ("subject", "receivedDateTime"))
    if rows is None:
        if _no_rows(data) or _empty_hits(data):
            return []
        _log_shape("outlook", data)
        raise ReadFailed("unknown_shape")
    if not all(isinstance(r, Mapping) and "subject" in r for r in rows):
        raise ReadFailed("partial_rows")
    return rows


def _empty_hits(data: Any) -> bool:
    """Graph's own empty search: hitsContainers with no hits, or value []."""
    for _ in range(3):
        if not isinstance(data, Mapping):
            return False
        value = data.get("value")
        if set(data) <= {"value", "@odata.context"} and isinstance(value, list):
            if value == []:
                return True
            containers = [c for v in value if isinstance(v, Mapping)
                          for c in (v.get("hitsContainers") or [])]
            return bool(containers) and all(
                isinstance(c, Mapping) and not c.get("hits") and c.get("total", 0) == 0
                for c in containers)
        if len(data) == 1 and next(iter(data)) in ("response_data", "data"):
            data = next(iter(data.values()))
            continue
        return False
    return False


def _sender(r: Mapping[str, Any]) -> str:
    who = r.get("from") or r.get("sender") or {}
    addr = who.get("emailAddress") if isinstance(who, Mapping) else None
    if isinstance(addr, Mapping):
        return _plain(addr.get("name") or addr.get("address"))
    return ""


def _mail_answer(data: Any, query: str, today: date, quiet_after: int = 14,
                 tz: str = "UTC") -> str:
    rows = _mail_rows(data)
    if not rows:
        return f"No Outlook email matches “{clean_words(query)}”."
    lines = []
    for r in rows[:MAX_SPOKEN_ITEMS]:
        bits = [_plain(r.get("subject")) or "(no subject)"]
        who = _sender(r)
        if who:
            bits.append(f"from {who}")
        received = str(r.get("receivedDateTime") or "")
        if received:
            from datetime import datetime as _dt
            from zoneinfo import ZoneInfo

            try:
                when = _dt.fromisoformat(received.replace("Z", "+00:00"))
            except ValueError:
                raise ReadFailed("bad_date") from None
            if when.tzinfo is not None:
                when = when.astimezone(ZoneInfo(tz))
            bits.append(_day(when.date()))
        lines.append("- " + ", ".join(bits))
    return "\n".join(lines)


def _today_args(query: str, today: date, tz: str) -> dict[str, Any]:
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    zone = ZoneInfo(tz)
    start = datetime(today.year, today.month, today.day, tzinfo=zone)
    end = start + timedelta(days=1)
    return {"start_datetime": start.isoformat(), "end_datetime": end.isoformat(),
            "timezone": tz, "top": 25, "orderby": "start/dateTime asc"}


def _clock(value: Any, tz: str = "UTC") -> str:
    """Graph's dateTime as said aloud in the owner's zone: "2 pm", "9:30 am".

    Accepted as-is only when Graph says it is already in the owner's
    zone; converted when it says UTC; anything else is a failure, so a
    UTC time is never read out as local."""
    from datetime import datetime as _dt
    from zoneinfo import ZoneInfo

    if not isinstance(value, Mapping):
        raise ReadFailed("bad_date")
    text = str(value.get("dateTime") or "")
    zone = str(value.get("timeZone") or "")
    try:
        when = _dt.fromisoformat(text[:19])
    except ValueError:
        raise ReadFailed("bad_date") from None
    if zone in ("UTC", "Etc/UTC", "Coordinated Universal Time"):
        when = when.replace(tzinfo=ZoneInfo("UTC")).astimezone(ZoneInfo(tz))
    elif zone != tz:
        raise ReadFailed("bad_timezone")
    hour, minute = when.hour, when.minute
    half = "am" if hour < 12 else "pm"
    hour = hour % 12 or 12
    return f"{hour}:{minute:02d} {half}" if minute else f"{hour} {half}"


def _today_answer(data: Any, query: str, today: date, quiet_after: int = 14,
                  tz: str = "UTC") -> str:
    rows = _find_rows(data, ("subject", "start"))
    if rows is None:
        if _no_rows(data) or _empty_hits(data):
            return "Nothing is on the Outlook calendar today."
        _log_shape("outlook", data)
        raise ReadFailed("unknown_shape")
    if not rows:
        return "Nothing is on the Outlook calendar today."
    n = len(rows)
    more = _has_next(data)   # a further page: never a count said as complete
    lines = [f"{'At least ' if more else ''}{n} event{'s' if n != 1 else ''} on the Outlook "
             "calendar today."]
    for r in rows[:MAX_SPOKEN_ITEMS * 2]:
        when = ("all day" if r.get("isAllDay")
                else f"{_clock(r.get('start'), tz)} to {_clock(r.get('end'), tz)}")
        lines.append(f"- {when}, {_plain(r.get('subject')) or '(no title)'}")
    if n > MAX_SPOKEN_ITEMS * 2:
        lines.append(f"(and {n - MAX_SPOKEN_ITEMS * 2} more)")
    return "\n".join(lines)


def _has_next(data: Any, depth: int = 0) -> bool:
    """Does the reply say there is a further page (Graph's nextLink, or a
    next page token)?"""
    if depth > 4:
        return False
    if isinstance(data, Mapping):
        if data.get("@odata.nextLink") or data.get("next_page_token") or data.get("nextLink"):
            return True
        return any(_has_next(v, depth + 1) for v in data.values() if isinstance(v, (Mapping, list)))
    if isinstance(data, list):
        return any(_has_next(v, depth + 1) for v in data[:3])
    return False


def _log_shape(app: str, data: Any) -> None:
    """For the operator: the reply's key structure only, never values."""
    def skeleton(x: Any, depth: int = 0) -> Any:
        if depth > 3:
            return "…"
        if isinstance(x, Mapping):
            return {str(k)[:40]: skeleton(v, depth + 1) for k, v in list(x.items())[:12]}
        if isinstance(x, list):
            return [skeleton(x[0], depth + 1)] if x else []
        return type(x).__name__
    logger.warning("app reads: %s answered in a shape WorkPal doesn't read: %s", app, skeleton(data))



# -- Calendly (WP79d-2a): bookings, read only ----------------------------------------------
#
# Inputs from Composio's published Calendly toolkit (version below):
# CALENDLY_LIST_SCHEDULED_EVENTS needs ``user`` as the full user URI ("me"
# is not accepted), so the connected user is read first with
# CALENDLY_GET_USER (uuid defaults to "me"). The reply shapes are checked
# by probe_calendly_wp79d2.py on the worker before the auth config is set;
# a shape WorkPal doesn't recognise is a failure, never a guess.

CALENDLY_VERSION = "20261210_00"
CALENDLY_USER_TOOL = "CALENDLY_GET_USER"
CALENDLY_INVITEES_TOOL = "CALENDLY_LIST_EVENT_INVITEES"
CALENDLY_USER = "{calendly_user}"     # replaced by the connected user's URI before the call
LOOKAHEAD_DAYS = 7
BRIEF_DAYS = 30                       # the brief's new bookings: up to a month out
MAX_NAMED = 5                         # invitee names looked up for one answer
_USER_URI = re.compile(r"^https://api\.calendly\.com/users/[A-Za-z0-9-]{6,64}$")
_EVENT_URI = re.compile(r"^https://api\.calendly\.com/scheduled_events/([A-Za-z0-9-]{6,64})$")
_USER_CACHE: dict[str, tuple[float, str]] = {}
USER_CACHE_SECONDS = 3600


def calendly_user_uri(data: Any, depth: int = 0) -> str | None:
    """The connected user's URI in a CALENDLY_GET_USER reply, or None."""
    if depth > 5:
        return None
    if isinstance(data, Mapping):
        uri = data.get("uri")
        if isinstance(uri, str) and _USER_URI.match(uri):
            return uri
        for v in data.values():
            if isinstance(v, (Mapping, list)):
                found = calendly_user_uri(v, depth + 1)
                if found:
                    return found
    elif isinstance(data, list):
        for v in data[:3]:
            found = calendly_user_uri(v, depth + 1)
            if found:
                return found
    return None


@dataclass(frozen=True)
class Booking:
    uuid: str
    kind: str              # the event type's name ("Consultation")
    start: Any             # aware datetime in the owner's zone
    active: bool
    created: Any           # aware datetime, or None
    cancelled_at: Any      # aware datetime, or None
    guests: int            # active invitees, when Calendly says


def _when(value: Any, tz: str) -> Any:
    from datetime import datetime as _dt
    from zoneinfo import ZoneInfo

    text = str(value or "")
    if not text:
        return None
    try:
        moment = _dt.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise ReadFailed("bad_date") from None
    if moment.tzinfo is None:
        raise ReadFailed("bad_timezone")    # never read a zoneless time as local
    return moment.astimezone(ZoneInfo(tz))


def _empty_collection(data: Any) -> bool:
    """Calendly's own empty answer: ``collection`` is an empty list, beside
    paging only (possibly under data / response_data). Nothing else counts."""
    for _ in range(3):
        if not isinstance(data, Mapping):
            return False
        if "collection" in data:
            return data["collection"] == [] and set(data) <= {"collection", "pagination"}
        if len(data) == 1 and next(iter(data)) in ("response_data", "data"):
            data = next(iter(data.values()))
            continue
        return False
    return False


def calendly_events(data: Any, tz: str) -> list[Booking]:
    """Bookings from a CALENDLY_LIST_SCHEDULED_EVENTS reply, soonest first."""
    rows = _find_rows(data, ("start_time", "status"))
    if rows is None:
        if _no_rows(data) or _empty_hits(data) or _empty_collection(data):
            return []
        _log_shape("calendly", data)
        raise ReadFailed("unknown_shape")
    out = []
    for r in rows:
        match = _EVENT_URI.match(str(r.get("uri") or ""))
        status = str(r.get("status") or "")
        if match is None or status not in ("active", "canceled"):
            raise ReadFailed("unknown_shape")
        cancel = r.get("cancellation") if isinstance(r.get("cancellation"), Mapping) else {}
        counter = r.get("invitees_counter") if isinstance(r.get("invitees_counter"), Mapping) else {}
        try:
            guests = int(counter.get("active", counter.get("total", 1)))
        except (TypeError, ValueError):
            guests = 1
        start = _when(r.get("start_time"), tz)
        if start is None:
            raise ReadFailed("bad_date")
        out.append(Booking(match.group(1), _plain(r.get("name"))[:60] or "booking", start,
                           status == "active", _when(r.get("created_at"), tz),
                           _when(cancel.get("created_at") or (r.get("updated_at") if status == "canceled" else None), tz),
                           guests))
    return sorted(out, key=lambda b: b.start)


_NOT_NAME = re.compile(r"[^\w\s'’.-]|[\d_]")
NAME_WORDS = 4
NAME_CHARS = 40


def guest_name(value: Any) -> str:
    """A guest's name as typed on the public booking page, kept to a name:
    letters, spaces, apostrophes, hyphens and dots; at most 4 words and 40
    characters. Anyone with the link types it, so nothing else is said."""
    words = _NOT_NAME.sub(" ", _plain(value)).split()[:NAME_WORDS]
    return " ".join(words)[:NAME_CHARS].strip()


def calendly_invitee_name(data: Any) -> str:
    """The first invitee's name in a CALENDLY_LIST_EVENT_INVITEES reply ("" if none)."""
    rows = _find_rows(data, ("name",)) or []
    for r in rows:
        name = guest_name(r.get("name"))
        if name:
            return name
    return ""


def _week_args(query: str, today: date, tz: str, days: int = LOOKAHEAD_DAYS) -> dict[str, Any]:
    from datetime import datetime as _dt, timedelta, timezone as _tz
    from zoneinfo import ZoneInfo

    start = _dt(today.year, today.month, today.day, tzinfo=ZoneInfo(tz))
    end = start + timedelta(days=days)

    def utc(moment: Any) -> str:
        return moment.astimezone(_tz.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    return {"user": CALENDLY_USER, "min_start_time": utc(start), "max_start_time": utc(end),
            "count": MAX_ROWS, "sort": "start_time:asc"}


def say_clock(moment: Any) -> str:
    """'10 AM', '2:30 PM'."""
    hour = moment.hour % 12 or 12
    half = "AM" if moment.hour < 12 else "PM"
    return f"{hour}:{moment.minute:02d} {half}" if moment.minute else f"{hour} {half}"


def _article(word: str) -> str:
    return "an" if word[:1].lower() in "aeiou" else "a"


def say_day(moment: Any, today: date) -> str:
    """'today', 'tomorrow', 'Thursday' within the week, else 'December 21'."""
    delta = (moment.date() - today).days
    if delta == 0:
        return "today"
    if delta == 1:
        return "tomorrow"
    if 1 < delta < 7:
        return moment.strftime("%A")
    return f"{moment.strftime('%B')} {moment.day}"


def _week_answer(data: Any, query: str, today: date, quiet_after: int = 14, tz: str = "UTC",
                 names: Callable[[str], str] | None = None) -> str:
    booked = [b for b in calendly_events(data, tz) if b.active]
    if not booked and _has_next(data):
        raise ReadFailed("more_pages")      # never "nothing" from part of the list
    if not booked:
        return "Nothing is booked on Calendly in the next 7 days."
    n = len(booked)
    more = _has_next(data)
    lines = [f"{'At least ' if more else ''}{n} booking{'s' if n != 1 else ''} on Calendly in "
             "the next 7 days."]
    for i, b in enumerate(booked[:MAX_SPOKEN_ITEMS * 2]):
        who = names(b.uuid) if names is not None and i < MAX_NAMED and b.guests <= 1 else ""
        bits = [f"{say_day(b.start, today).capitalize()} at {say_clock(b.start)}", b.kind]
        if b.guests > 1:
            bits.append(f"{b.guests} people")
        elif who:
            bits.append(f"with {who}")
        lines.append("- " + ", ".join(bits))
    if n > MAX_SPOKEN_ITEMS * 2:
        lines.append(f"(and {n - MAX_SPOKEN_ITEMS * 2} more)")
    return "\n".join(lines)


def _calendly_user(root: Path, record: Mapping[str, Any], client: Any) -> str:
    """The connected user's URI, read once an hour per connection."""
    import time

    account = str(record["connected_account_id"])
    cached = _USER_CACHE.get(account)
    if cached and time.monotonic() - cached[0] < USER_CACHE_SECONDS:
        return cached[1]
    data = client.execute_tool(CALENDLY_USER_TOOL, account, str(record.get("user_id") or ""),
                               {}, CALENDLY_VERSION)
    uri = calendly_user_uri(data)
    if not uri:
        _log_shape("calendly", data)
        raise ReadFailed("unknown_shape")
    _USER_CACHE[account] = (time.monotonic(), uri)
    return uri


NAME_TIMEOUT = 5          # seconds for one invitee read
NAME_BUDGET = 10          # seconds for all of one answer's names


def _name_lookup(root: Path, env: Mapping[str, str] | None, http: Any = None) -> Callable[[str], str]:
    """A booking's first invitee's name, by its uuid ("" when it can't be
    read, or when this answer has spent its time on names already). A
    name is never worth losing the counts for."""
    import time

    record = composio_apps.read_record(Path(root), composio_apps.APPS["calendly"])
    deadline = time.monotonic() + NAME_BUDGET

    def lookup(uuid: str) -> str:
        left = deadline - time.monotonic()
        if record is None or left <= 0:
            return ""
        try:
            client = ComposioClient.from_env(env, http=http)
            data = client.execute_tool(CALENDLY_INVITEES_TOOL, str(record["connected_account_id"]),
                                       str(record.get("user_id") or ""),
                                       {"uuid": uuid, "count": 5}, CALENDLY_VERSION,
                                       timeout=max(1, min(NAME_TIMEOUT, int(left))))
            return calendly_invitee_name(data)
        except (ComposioError, ReadFailed):
            return ""

    return lookup

# -- Square (WP79d-3): payments and invoices, read only ------------------------------------
#
# Inputs from Composio's published Square toolkit (version below):
# SQUARE_LIST_LOCATIONS takes no inputs; SQUARE_LIST_INVOICES needs
# ``location_id`` (limit 1-200, cursor); SQUARE_LIST_PAYMENTS takes
# begin_time / end_time (RFC 3339), location_id (else the main location
# only), limit (1-100), cursor and sort_order. So every Square read lists the
# locations first, then reads each one. Square gives money in the smallest
# unit (cents). No refunds-list tool is published (a gap row, WP79d-3b).
# The reply shapes are checked by probe_square_wp79d3.py on the worker before
# the auth config is set; a shape WorkPal doesn't recognise is a failure.

SQUARE_VERSION = "20261203_00"
SQUARE_LOCATIONS_TOOL = "SQUARE_LIST_LOCATIONS"
MAX_LOCATIONS = 5          # locations read in one answer
MAX_PAYMENT_PAGES = 3      # pages of 100 payments per location
MAX_INVOICE_PAGES = 2      # pages of 200 invoices per location
MAX_NAMED_SQUARE = 3       # customers named in one Square answer
_SQUARE_OWED = ("UNPAID", "PARTIALLY_PAID")   # never DRAFT, SCHEDULED or PAYMENT_PENDING
_ZERO_DECIMAL = {"JPY", "KRW", "VND", "CLP", "ISK", "UGX", "XAF", "XOF", "PYG", "RWF"}
_SQUARE_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_SQUARE_LOCATIONS = AppRead("square.locations", "square", "locations (Square)",
                            SQUARE_LOCATIONS_TOOL, SQUARE_VERSION,
                            lambda q, today, tz: {}, lambda *a, **k: "")


def _square_money(value: Any) -> tuple[Decimal, str]:
    """Square's {amount: 125000, currency: "USD"} as (1250.00, "USD")."""
    if not isinstance(value, Mapping) or "amount" not in value:
        raise ReadFailed("bad_amount")
    currency = str(value.get("currency") or "").upper()[:3]
    if not re.fullmatch(r"[A-Z]{3}", currency):
        raise ReadFailed("bad_amount")
    raw = value.get("amount")
    if isinstance(raw, bool) or not isinstance(raw, (int, str)) or not str(raw).lstrip("-").isdigit():
        raise ReadFailed("bad_amount")
    amount = Decimal(int(raw))
    return (amount if currency in _ZERO_DECIMAL else amount / 100), currency


def square_locations(data: Any, active_only: bool = True) -> tuple[list[str], bool]:
    """(location ids, up to MAX_LOCATIONS; were there more?). Payments are
    read at active locations; invoices at every location, since a closed
    shop's customers can still owe."""
    rows = _find_rows(data, ("id", "status"))
    if rows is None:
        _log_shape("square", data)
        raise ReadFailed("unknown_shape")
    ids = [str(r["id"]) for r in rows
           if not active_only or str(r.get("status") or "").upper() == "ACTIVE"]
    if any(not _SQUARE_ID.match(i) for i in ids):
        raise ReadFailed("bad_location")
    if not ids:
        raise ReadFailed("no_locations")
    return ids[:MAX_LOCATIONS], len(ids) > MAX_LOCATIONS


def _square_cursor(data: Any) -> str:
    """The reply's next-page cursor ("" when it is the last page)."""
    for _ in range(3):
        if not isinstance(data, Mapping):
            return ""
        if data.get("cursor"):
            return str(data["cursor"])[:512]
        inner = data.get("data") if isinstance(data.get("data"), Mapping) else data.get("response_data")
        data = inner
    return ""


def _square_empty(data: Any, key: str) -> bool:
    """Square's own empty list: nothing at all, or the list key absent or
    empty (Square leaves empty lists out), with no other keys but a cursor."""
    for _ in range(3):
        if data is None or data == {} or data == []:
            return True
        if not isinstance(data, Mapping):
            return False
        if set(data) <= {key, "cursor"} and data.get(key) in (None, []):
            return True
        if len(data) == 1 and next(iter(data)) in ("response_data", "data"):
            data = next(iter(data.values()))
            continue
        return False
    return False


def _square_pages(root: Path, read: AppRead, base: Mapping[str, Any], *, pages: int,
                  env: Mapping[str, str] | None, http: Any, active_only: bool = True,
                  places: Any = None) -> tuple[list[Any], bool]:
    """(every location's replies, was anything left unread?). Locations
    first (``places``: a locations reply already read), then each
    location's pages, following Square's cursor."""
    if places is None:
        places = _execute(root, _SQUARE_LOCATIONS, "", env=env, http=http)
    locations, more = square_locations(places, active_only)
    replies: list[Any] = []
    for location in locations:
        cursor = ""
        for _page in range(pages):
            args = {**base, "location_id": location, **({"cursor": cursor} if cursor else {})}
            data = _execute(root, read, "", env=env, http=http, arguments=args)
            replies.append(data)
            cursor = _square_cursor(data)
            if not cursor:
                break
        if cursor:
            more = True
    return replies, more


@dataclass(frozen=True)
class SquareInvoice:
    customer: str
    number: str
    balance: Decimal
    currency: str
    due: date | None


def _recipient(row: Mapping[str, Any]) -> str:
    who = row.get("primary_recipient")
    if not isinstance(who, Mapping):
        return "a customer"
    name = who.get("company_name") or " ".join(
        str(who.get(k) or "").strip() for k in ("given_name", "family_name")).strip()
    return _plain(name)[:NAME_CHARS].strip() or "a customer"


def square_invoices(replies: list[Any]) -> list[SquareInvoice]:
    """Unpaid and partly paid invoices, with what is still owed on each."""
    out: list[SquareInvoice] = []
    for data in replies:
        rows = _find_rows(data, ("status", "payment_requests"))
        if rows is None:
            if _square_empty(data, "invoices"):
                continue
            _log_shape("square", data)
            raise ReadFailed("unknown_shape")
        for row in rows:
            if str(row.get("status") or "").upper() not in _SQUARE_OWED:
                continue
            requests = row.get("payment_requests")
            if not isinstance(requests, list) or not requests:
                raise ReadFailed("partial_rows")
            owed: dict[str, Decimal] = {}
            due = None
            for req in requests:
                if not isinstance(req, Mapping) or "computed_amount_money" not in req:
                    raise ReadFailed("partial_rows")
                total, cur = _square_money(req["computed_amount_money"])
                paid = Decimal(0)
                if req.get("total_completed_amount_money") is not None:
                    paid, paid_cur = _square_money(req["total_completed_amount_money"])
                    if paid_cur != cur:
                        raise ReadFailed("bad_amount")
                left = total - paid
                if left <= 0:
                    continue
                owed[cur] = owed.get(cur, Decimal(0)) + left
                if req.get("due_date"):
                    try:
                        d = date.fromisoformat(str(req["due_date"])[:10])
                    except ValueError:
                        raise ReadFailed("bad_date") from None
                    due = d if due is None else min(due, d)
            if len(owed) > 1:
                raise ReadFailed("bad_amount")     # one invoice, one currency
            for cur, left in owed.items():
                out.append(SquareInvoice(_recipient(row), _plain(row.get("invoice_number") or ""),
                                         left, cur, due))
    return out


def _square_totals(invoices: list[Any], more: bool, whole: bool = False) -> str:
    sums: dict[str, Decimal] = {}
    for inv in invoices:
        sums[inv.currency] = sums.get(inv.currency, Decimal(0)) + inv.balance
    text = " and ".join(say_money(v, k, whole) for k, v in sorted(sums.items()))
    return ("at least " + text) if more else text   # never a quietly low total


def _late_by(inv: Any, today: date) -> str:
    late = (today - inv.due).days
    return f"{late} day{'s' if late != 1 else ''} late"


def _whose(inv: Any, today: date, whole: bool) -> str:
    """"Juniper Cafe's, $500, 22 days late"."""
    who = f"{inv.customer}'s" if inv.customer != "a customer" else "one from a customer"
    bits = [who, say_money(inv.balance, inv.currency, whole)]
    if inv.due is not None:
        bits.append(_late_by(inv, today) if inv.due < today else f"due {_day(inv.due)}")
    return ", ".join(bits)


def _square_owed_answer(data: Any, query: str, today: date, quiet_after: int = 14,
                        tz: str = "UTC") -> str:
    replies, more = data
    invoices = square_invoices(replies)
    least = "at least " if more else ""
    if not invoices:
        if more:
            raise ReadFailed("more_pages")        # never "nobody" from part of the list
        return "Nobody owes you on Square right now."
    late = overdue(invoices, today)
    n = len(invoices)
    lines = [f"{least}{n} unpaid invoice{'s' if n != 1 else ''} on Square, "
             f"{_square_totals(invoices, more)} in all."]
    if late:
        lines.append(f"{least}{len(late)} {'are' if len(late) != 1 else 'is'} overdue, "
                     f"{_square_totals(late, more)}.")
        named = late[:MAX_NAMED_SQUARE]
        lines.append(f"The oldest{' I saw' if more else ''} is {_whose(named[0], today, False)}.")
    else:
        named = sorted(invoices, key=lambda i: -i.balance)[:MAX_NAMED_SQUARE]
        lines.append(f"The biggest is {_whose(named[0], today, False)}.")
    if len(named) > 1:
        rest = [f"{i.customer} {say_money(i.balance, i.currency)}" for i in named[2:]]
        first = named[1]
        lines.append(f"{first.customer} also owes {say_money(first.balance, first.currency)}"
                     + (", and " + " and ".join(rest) if rest else "") + ".")
    return "\n".join(line[:1].upper() + line[1:] for line in lines)


@dataclass(frozen=True)
class Takings:
    sums: dict
    count: int
    more: bool
    counts: dict | None = None      # payments per currency (the most is said first)


def square_takings(replies: list[Any], more: bool) -> Takings:
    """Completed payments only, per currency (never added across currencies).
    A refund Square records on a payment (``refunded_money``) is taken off
    that payment; there is no refunds-list tool to read refunds by day."""
    sums: dict[str, Decimal] = {}
    counts: dict[str, int] = {}
    count = 0
    for data in replies:
        rows = _find_rows(data, ("id", "status", "amount_money"))
        if rows is None:
            if _square_empty(data, "payments"):
                continue
            _log_shape("square", data)
            raise ReadFailed("unknown_shape")
        for row in rows:
            if str(row.get("status") or "").upper() != "COMPLETED":
                continue
            amount, cur = _square_money(row.get("total_money") or row["amount_money"])
            if row.get("refunded_money") is not None:
                back, back_cur = _square_money(row["refunded_money"])
                if back_cur != cur or back < 0 or back > amount:
                    raise ReadFailed("bad_amount")
                amount -= back
                if amount == 0:
                    continue                 # fully refunded: not a payment taken
            sums[cur] = sums.get(cur, Decimal(0)) + amount
            counts[cur] = counts.get(cur, 0) + 1
            count += 1
    return Takings(sums, count, more, counts)


def _took(t: Takings, whole: bool = False) -> str:
    """"$1,240 from 23 payments"; "$645, plus £10 and 1,500 JPY, from 5
    payments" (the currency with the most payments first); "at least ..."
    when part was unread."""
    least = "at least " if t.more else ""
    counts = t.counts or {}
    order = sorted(t.sums, key=lambda k: (-counts.get(k, 0), k))
    said = [say_money(t.sums[k], k, whole) for k in order]
    money = said[0] if len(said) == 1 else f"{said[0]}, plus {' and '.join(said[1:])},"
    return (f"{least}{money} from {least}{t.count} payment{'s' if t.count != 1 else ''}")


def _square_span(query: str, today: date, tz: str) -> tuple[str, date, date]:
    """(how it is said, first day, day after the last) in the owner's zone.
    "today", "last week" and "week" are the owner's words; anything else
    is yesterday (the answer always names its period)."""
    from datetime import timedelta

    words = str(query or "").lower()
    monday = today - timedelta(days=today.weekday())
    if "today" in words:
        return "So far today", today, today + timedelta(days=1)
    if "last week" in words:
        return "Last week", monday - timedelta(days=7), monday
    if "week" in words:
        return "This week so far", today - timedelta(days=today.weekday()), today + timedelta(days=1)
    return "Yesterday", today - timedelta(days=1), today


def _rfc3339(day: date, tz: str) -> str:
    from datetime import datetime as _dt, timezone as _tz
    from zoneinfo import ZoneInfo

    local = _dt(day.year, day.month, day.day, tzinfo=ZoneInfo(tz))
    return local.astimezone(_tz.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _payments_args(first: date, end: date, tz: str) -> dict[str, Any]:
    return {"begin_time": _rfc3339(first, tz), "end_time": _rfc3339(end, tz),
            "limit": 100, "sort_order": "ASC"}


def _square_sales_args(query: str, today: date, tz: str) -> dict[str, Any]:
    _said, first, end = _square_span(query, today, tz)
    return _payments_args(first, end, tz)


def _square_sales_answer(data: Any, query: str, today: date, quiet_after: int = 14,
                         tz: str = "UTC") -> str:
    replies, more = data
    said, _first, _end = _square_span(query, today, tz)
    t = square_takings(replies, more)
    if not t.count:
        if more:
            raise ReadFailed("more_pages")
        return {"Yesterday": "No payments on Square yesterday.",
                "So far today": "No payments on Square so far today.",
                "Last week": "No payments on Square last week.",
                "This week so far": "No payments on Square this week so far."}[said]
    on = " on Square" if said in ("Yesterday", "Last week") else ""
    return f"{said}{on}: {_took(t)}."


def _square_fetch(root: Path, read: AppRead, query: str, *, today: date, tz: str,
                  env: Mapping[str, str] | None, http: Any = None,
                  arguments: Mapping[str, Any] | None = None,
                  places: Any = None) -> tuple[list[Any], bool]:
    if read.id == "square.owed":
        return _square_pages(root, read, {"limit": 200}, pages=MAX_INVOICE_PAGES,
                             env=env, http=http, active_only=False, places=places)
    base = dict(arguments) if arguments is not None else read.arguments(query, today, tz)
    return _square_pages(root, read, base, pages=MAX_PAYMENT_PAGES,
                         env=env, http=http, places=places)


READS: dict[str, AppRead] = {r.id: r for r in (
    AppRead(
        "quickbooks.owed", "quickbooks", "who owes you money (QuickBooks)",
        "QUICKBOOKS_QUERY_INVOICES", QUICKBOOKS_VERSION,
        lambda q, today, tz: {"query": f"SELECT * FROM Invoice WHERE Balance > '0' MAXRESULTS {MAX_ROWS}"},
        _owed_answer),
    AppRead(
        "quickbooks.overdue", "quickbooks", "overdue invoices (QuickBooks)",
        "QUICKBOOKS_QUERY_INVOICES", QUICKBOOKS_VERSION,
        lambda q, today, tz: {"status": "Overdue", "max_results": MAX_ROWS},
        _overdue_answer),
    AppRead(
        "quickbooks.customer", "quickbooks", "a customer, by name (QuickBooks)",
        "QUICKBOOKS_QUERY_CUSTOMERS", QUICKBOOKS_VERSION,
        _customer_args, _customer_answer, query_hint="the customer's name"),
    AppRead(
        "hubspot.deals", "hubspot", "open deals and which have gone quiet (HubSpot)",
        "HUBSPOT_SEARCH_DEALS", HUBSPOT_VERSION, _open_deals_args, _open_deals_answer),
    AppRead(
        "hubspot.contact", "hubspot", "a contact, by name or email (HubSpot)",
        "HUBSPOT_SEARCH_CONTACTS_BY_CRITERIA", HUBSPOT_VERSION, _contact_args, _contact_answer,
        query_hint="a name, company or email"),
    AppRead(
        "outlook.mail", "outlook", "find an email (Outlook)",
        "OUTLOOK_SEARCH_MESSAGES", OUTLOOK_VERSION, _mail_args, _mail_answer,
        query_hint="a name, a subject or words from the email"),
    AppRead(
        "outlook.today", "outlook", "today's calendar (Outlook)",
        "OUTLOOK_GET_CALENDAR_VIEW", OUTLOOK_VERSION, _today_args, _today_answer),
    AppRead(
        "calendly.week", "calendly", "bookings in the next 7 days (Calendly)",
        "CALENDLY_LIST_SCHEDULED_EVENTS", CALENDLY_VERSION, _week_args, _week_answer),
    AppRead(
        "square.owed", "square", "who owes you on Square, and what's overdue (Square)",
        "SQUARE_LIST_INVOICES", SQUARE_VERSION, lambda q, today, tz: {"limit": 200},
        _square_owed_answer),
    AppRead(
        "square.sales", "square", "how much you took: completed payments (Square)",
        "SQUARE_LIST_PAYMENTS", SQUARE_VERSION, _square_sales_args, _square_sales_answer,
        query_hint="yesterday, today or this week"),
)}


# -- running a read -------------------------------------------------------------------------


def on(env: Mapping[str, str] | None = None) -> bool:
    return composio_apps.enabled(env)


def app_labels() -> dict[str, str]:
    """App key → the name the owner sees ("HubSpot")."""
    return {k: a.label for k, a in composio_apps.APPS.items()}


def connected_reads(root: Path | None, env: Mapping[str, str] | None = None) -> list[AppRead]:
    """The reads this business can use now: its connected apps only."""
    if root is None or not on(env):
        return []
    out = []
    for app in composio_apps.APPS.values():
        if composio_apps.connected_account(Path(root), app):
            out += [r for r in READS.values() if r.app == app.key]
    return out


def run(root: Path, read_id: str, query: str = "", *, today: date, tz: str = "UTC",
        quiet_after: int = QUIET_AFTER,
        env: Mapping[str, str] | None = None, http: Any = None) -> tuple[AppRead, str]:
    """(the read, its answer in plain lines). Raises ReadFailed."""
    env = os.environ if env is None else env
    read = READS.get(str(read_id or ""))
    if read is None:
        raise ReadFailed("not_listed")
    if not on(env):
        raise ReadFailed("off")
    if read.app == "square":
        # Every location, then each one's pages (Square reads one location at a time).
        data = _square_fetch(Path(root), read, query, today=today, tz=tz, env=env, http=http)
        return read, read.answer(data, query, today, quiet_after, tz)
    data = _execute(Path(root), read, query, env=env, http=http, today=today, tz=tz)
    if read.id == "hubspot.deals":
        # The owner's own stage names (WP79b-3), as a read-back would say them.
        return read, _open_deals_answer(data, query, today, quiet_after, tz,
                                        stages=stage_names(root, env, http))
    if read.id == "calendly.week":
        return read, _week_answer(data, query, today, quiet_after, tz,
                                  names=_name_lookup(root, env, http))
    return read, read.answer(data, query, today, quiet_after, tz)


def _execute(root: Path, read: AppRead, query: str, *, env: Mapping[str, str] | None,
             http: Any = None, today: date | None = None, tz: str = "UTC",
             arguments: Mapping[str, Any] | None = None) -> Any:
    """Run one listed read's tool for this business; its data. ``arguments``
    (built in code, never from the model) replaces the read's own."""
    if not on(env):
        raise ReadFailed("off")
    record = composio_apps.read_record(root, composio_apps.APPS[read.app])
    if record is None:
        raise ReadFailed("not_connected")
    arguments = dict(arguments) if arguments is not None else \
        read.arguments(query, today or date.today(), tz)
    try:
        client = ComposioClient.from_env(env, http=http)
        if arguments.get("user") == CALENDLY_USER:
            arguments = {**arguments, "user": _calendly_user(root, record, client)}
        return client.execute_tool(read.tool, str(record["connected_account_id"]),
                                   str(record.get("user_id") or ""), arguments, read.version)
    except ComposioError as exc:
        text = str(exc)
        kind = text.split(":", 1)[0] if ":" in text[:20] else "composio"
        raise ReadFailed(kind) from None


# -- the brief ------------------------------------------------------------------------------


@dataclass(frozen=True)
class Covered:
    """What QuickBooks answered for in the brief: the overdue invoices'
    numbers and customers, so the brief says each debt once; ``debts``
    (customer, amount, due day) lets Square's line skip the same debt."""
    numbers: frozenset
    customers: frozenset
    debts: frozenset = frozenset()


def brief_line(root: Path | None, *, today: date, env: Mapping[str, str] | None = None,
               http: Any = None, covered: list | None = None) -> tuple[str | None, str] | None:
    """(spoken line or None, app line) for QuickBooks' overdue money, or
    None when QuickBooks isn't connected. Built in code, no model. When
    QuickBooks answered, ``covered`` (if given) gets a ``Covered``."""
    reads = {r.id for r in connected_reads(root, env)}
    if "quickbooks.overdue" not in reads:
        return None
    cant = "I couldn't get a clear answer from QuickBooks today."
    read = READS["quickbooks.overdue"]
    try:
        data = _execute(Path(root), read, "", env=env, http=http)
        late = overdue(_invoices(data), today)
    except ReadFailed as exc:
        logger.warning("app brief: quickbooks.overdue failed (%s)", exc.kind)
        return None, cant
    if covered is not None:
        covered.append(Covered(frozenset(i.number.lower() for i in late if i.number),
                               frozenset(i.customer.lower() for i in late),
                               frozenset((i.customer.lower()[:NAME_CHARS].strip(), i.balance, i.due,
                           i.currency) for i in late)))
    if not late:
        return None, "From QuickBooks: nothing is overdue."

    def line(whole: bool) -> str:
        n = len(late)
        return (f"From QuickBooks: {n} overdue invoice{'s' if n != 1 else ''}, "
                f"{_totals(late, whole)} in all. The oldest is {_item(late[0], today, whole)}.")

    return line(True), line(False)


def hubspot_brief_line(root: Path | None, *, today: date, env: Mapping[str, str] | None = None,
                       http: Any = None, quiet_after: int = QUIET_AFTER,
                       covered: list | None = None) -> tuple[str | None, str] | None:
    """(spoken line or None, app line) for HubSpot deals gone quiet, or
    None when HubSpot isn't connected. Built in code, no model."""
    if "hubspot.deals" not in {r.id for r in connected_reads(root, env)}:
        return None
    try:
        data = _execute(Path(root), READS["hubspot.deals"], "", env=env, http=http, today=today)
        deals = _deals(data, today, stage_names(root, env, http))
    except ReadFailed as exc:
        logger.warning("app brief: hubspot.deals failed (%s)", exc.kind)
        return None, "I couldn't get a clear answer from HubSpot today."
    quiet = sorted((d for d in deals if _quiet(d, quiet_after)), key=lambda d: -d.quiet_days)
    if covered is not None:
        covered.append(frozenset(d.name.lower() for d in quiet))
    if not quiet:
        return None, "From HubSpot: no open deal has gone quiet."
    n = len(quiet)
    line = (f"From HubSpot: {n} open deal{'s have' if n != 1 else ' has'} gone quiet for "
            f"more than {span(quiet_after)}. The quietest is {_deal_item(quiet[0], quiet_after)}.")
    return line, line


def calendly_brief_line(root: Path | None, *, now: Any, tz: str,
                        env: Mapping[str, str] | None = None,
                        http: Any = None) -> tuple[str | None, str] | None:
    """(spoken line or None, app line) for Calendly: new bookings and
    cancellations since the last working day, for bookings in the next 30
    days; None when Calendly isn't connected. Built in code, no model.

    Bookings already in the calendar part of the brief are not listed
    again: a booking today is counted here but never named. "Nothing new"
    is shown in the app only."""
    from datetime import datetime as _dt, timedelta
    from zoneinfo import ZoneInfo

    if "calendly.week" not in {r.id for r in connected_reads(root, env)}:
        return None
    local = now.astimezone(ZoneInfo(tz))
    today = local.date()
    back = 3 if today.weekday() == 0 else 1          # Monday: since Friday
    since_day = today - timedelta(days=back)
    since = _dt(since_day.year, since_day.month, since_day.day, tzinfo=ZoneInfo(tz))
    label = "since yesterday" if back == 1 else "since Friday"
    try:
        data = _execute(Path(root), READS["calendly.week"], "", env=env, http=http,
                        today=today, tz=tz, arguments=_week_args("", today, tz, BRIEF_DAYS))
        events = calendly_events(data, tz)
    except ReadFailed as exc:
        logger.warning("app brief: calendly.week failed (%s)", exc.kind)
        return None, "I couldn't get a clear answer from Calendly today."
    new = [b for b in events if b.active and b.created is not None and b.created >= since]
    gone = [b for b in events if not b.active and b.cancelled_at is not None
            and b.cancelled_at >= since]
    if not new and not gone and _has_next(data):
        return None, "I couldn't read all your Calendly bookings today."
    if not new and not gone:
        return None, f"From Calendly: no new bookings or cancellations {label}."
    parts = []
    least = "at least " if _has_next(data) else ""   # a further page: never said as all
    if new:
        parts.append(f"{least}{len(new)} new booking{'s' if len(new) != 1 else ''}")
    if gone:
        parts.append(f"{least}{len(gone)} cancellation{'s' if len(gone) != 1 else ''}")
    line = f"From Calendly: {label}, {' and '.join(parts)}."
    names = _name_lookup(Path(root), env, http)
    later = [b for b in new if b.start.date() != today]
    if later:
        b = later[0]
        who = names(b.uuid) if b.guests <= 1 else ""
        day = say_day(b.start, today)
        on = day if day in ("today", "tomorrow") else f"for {day}"
        a = _article(b.kind)
        line += (f" {who} booked {a} {b.kind} {on} at {say_clock(b.start)}." if who else
                 f" {a.capitalize()} {b.kind} was booked {on} at {say_clock(b.start)}.")
    if gone:
        b = gone[0]
        who = names(b.uuid) if b.guests <= 1 else ""
        day = say_day(b.start, today)
        on = day if day in ("today", "tomorrow") else f"on {day}"
        line += (f" {who} cancelled the {b.kind} {on} at {say_clock(b.start)}." if who else
                 f" The {b.kind} {on} at {say_clock(b.start)} was cancelled.")
    return line, line


@dataclass(frozen=True)
class SquareBrief:
    """What Square answered for the brief; the line is made by ``render``
    once QuickBooks has answered, so a debt both apps hold is said once."""
    label: str                         # "yesterday", "Friday to Sunday"
    takings: Takings | None            # None: the payments read failed
    late: tuple                        # overdue SquareInvoices, oldest first
    late_more: bool
    invoices_failed: bool
    today: date

    def render(self, covered: Any = None) -> tuple[str | None, str]:
        """(spoken line or None, app line). ``covered`` is QuickBooks'
        ``Covered`` when its line answered."""
        if self.takings is None and self.invoices_failed:
            return None, "I couldn't get a clear answer from Square today."
        debts = getattr(covered, "debts", frozenset()) or frozenset()
        # The same customer, amount and due day (and currency, when
        # QuickBooks names one) is the same debt.
        late = [i for i in self.late
                if (i.customer.lower(), i.balance, i.due, i.currency) not in debts
                and (i.customer.lower(), i.balance, i.due, "") not in debts]
        oldest = "oldest I saw" if self.late_more else "oldest"
        also = bool(debts)

        def line(whole: bool, speak: bool) -> str | None:
            parts: list[str] = []
            t = self.takings
            if t is not None and t.count:
                parts.append(f"{self.label} you took {_took(t, whole)}.")
            elif t is not None and not speak:
                if t.more:
                    parts.append("I couldn't read all your Square payments today.")
                else:
                    parts.append(f"no payments {self.label}.")
            elif t is None and not speak:
                parts.append("I couldn't read your Square payments today.")
            if late:
                n = len(late)
                total = _square_totals(late, self.late_more, whole)
                least = "at least " if self.late_more else ""
                if also:
                    if n == 1 and not self.late_more:
                        i = late[0]
                        bit = (f"1 overdue invoice, {say_money(i.balance, i.currency, whole)}, "
                               f"from {i.customer}.")
                    else:
                        bit = (f"{least}{n} overdue invoices, {total} in all. The {oldest} is "
                               f"{_whose(late[0], self.today, whole)}.")
                    parts.append(("Also on Square: " if parts else "") + bit)
                else:
                    verb = "invoice is" if n == 1 and not self.late_more else "invoices are"
                    parts.append(f"{least}{n} {verb} overdue, {total} in all. "
                                 f"The {oldest} is {_whose(late[0], self.today, whole)}.")
            elif not speak:
                if self.invoices_failed:
                    parts.append("I couldn't read your Square invoices today.")
                elif self.late_more and not self.late:
                    parts.append("I couldn't read all your Square invoices today.")
                elif not self.late:
                    parts.append("Nothing is overdue.")
            if not parts:
                return None
            text = " ".join([parts[0]] + [p[:1].upper() + p[1:] for p in parts[1:]])
            if also and late and len(parts) == 1:
                return "Also on Square: " + text
            return "From Square: " + text

        spoken = line(True, True)
        shown = line(False, False) or "From Square: nothing new."
        return spoken, shown


def square_brief(root: Path | None, *, now: Any, tz: str, env: Mapping[str, str] | None = None,
                 http: Any = None) -> SquareBrief | None:
    """Square's part of the brief (takings since the last working day and
    overdue invoices), or None when Square isn't connected. Built in code."""
    from datetime import timedelta
    from zoneinfo import ZoneInfo

    if "square.sales" not in {r.id for r in connected_reads(root, env)}:
        return None
    today = now.astimezone(ZoneInfo(tz)).date()
    monday = today.weekday() == 0
    first = today - timedelta(days=3 if monday else 1)      # Monday: since Friday
    label = "from Friday to Sunday" if monday else "yesterday"
    try:
        places = _execute(Path(root), _SQUARE_LOCATIONS, "", env=env, http=http)
    except ReadFailed as exc:
        logger.warning("app brief: square locations failed (%s)", exc.kind)
        return SquareBrief(label, None, (), False, True, today)
    def sales() -> Takings | None:
        try:
            replies, more = _square_fetch(Path(root), READS["square.sales"], "", today=today,
                                          tz=tz, env=env, http=http, places=places,
                                          arguments=_payments_args(first, today, tz))
            return square_takings(replies, more)
        except ReadFailed as exc:
            logger.warning("app brief: square.sales failed (%s)", exc.kind)
            return None

    def owed() -> tuple[list, bool] | None:
        try:
            replies, more = _square_fetch(Path(root), READS["square.owed"], "", today=today,
                                          tz=tz, env=env, http=http, places=places)
            return overdue(square_invoices(replies), today), more
        except ReadFailed as exc:
            logger.warning("app brief: square.owed failed (%s)", exc.kind)
            return None

    # Side by side: the brief's budget covers every source at once.
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="square-brief") as pool:
        got_sales, got_owed = pool.submit(sales), pool.submit(owed)
        takings, debts = got_sales.result(), got_owed.result()
    late, late_more = debts if debts is not None else ([], False)
    return SquareBrief(label, takings, tuple(late), late_more, debts is None, today)


def square_brief_line(root: Path | None, *, now: Any, tz: str,
                      env: Mapping[str, str] | None = None, http: Any = None,
                      covered: Any = None) -> tuple[str | None, str] | None:
    """(spoken line or None, app line) for Square, or None when it isn't
    connected."""
    got = square_brief(root, now=now, tz=tz, env=env, http=http)
    return None if got is None else got.render(covered)


def quiet_after(config: Any) -> int:
    """The business's stale_threshold_days (the local pipeline's rule)."""
    raw = None
    if isinstance(config, Mapping):
        raw = config.get("stale_threshold_days")
        if raw is None and isinstance(config.get("pipeline"), Mapping):
            raw = config["pipeline"].get("stale_threshold_days")
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return QUIET_AFTER
    return value if value > 0 else QUIET_AFTER
