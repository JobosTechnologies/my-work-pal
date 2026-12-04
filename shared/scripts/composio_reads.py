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
    arguments: Callable[[str], dict[str, Any]]
    answer: Callable[[Any, str, date], str]
    takes_query: bool = False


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


def _owed_answer(data: Any, query: str, today: date) -> str:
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


def _overdue_answer(data: Any, query: str, today: date) -> str:
    late = overdue(_invoices(data), today)
    if not late:
        return "Nothing is overdue in QuickBooks."
    lines = [f"{len(late)} overdue invoice{'s' if len(late) != 1 else ''}, {_totals(late)} in all."]
    lines += ["- " + _item(i, today) for i in late[:MAX_SPOKEN_ITEMS]]
    if len(late) > MAX_SPOKEN_ITEMS:
        lines.append(f"(and {len(late) - MAX_SPOKEN_ITEMS} more)")
    return "\n".join(lines)


def _customer_args(query: str) -> dict[str, Any]:
    name = clean_name(query)
    if not name:
        raise ReadFailed("no_name")
    return {"query": f"SELECT * FROM Customer WHERE DisplayName LIKE '%{name}%' MAXRESULTS 10"}


def _customer_answer(data: Any, query: str, today: date) -> str:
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


READS: dict[str, AppRead] = {r.id: r for r in (
    AppRead(
        "quickbooks.owed", "quickbooks", "who owes you money (QuickBooks)",
        "QUICKBOOKS_QUERY_INVOICES", QUICKBOOKS_VERSION,
        lambda q: {"query": f"SELECT * FROM Invoice WHERE Balance > '0' MAXRESULTS {MAX_ROWS}"},
        _owed_answer),
    AppRead(
        "quickbooks.overdue", "quickbooks", "overdue invoices (QuickBooks)",
        "QUICKBOOKS_QUERY_INVOICES", QUICKBOOKS_VERSION,
        lambda q: {"status": "Overdue", "max_results": MAX_ROWS},
        _overdue_answer),
    AppRead(
        "quickbooks.customer", "quickbooks", "a customer, by name (QuickBooks)",
        "QUICKBOOKS_QUERY_CUSTOMERS", QUICKBOOKS_VERSION,
        _customer_args, _customer_answer, takes_query=True),
)}


# -- running a read -------------------------------------------------------------------------


def on(env: Mapping[str, str] | None = None) -> bool:
    return composio_apps.enabled(env)


def connected_reads(root: Path | None, env: Mapping[str, str] | None = None) -> list[AppRead]:
    """The reads this business can use now: its connected apps only."""
    if root is None or not on(env):
        return []
    out = []
    for app in composio_apps.APPS.values():
        if composio_apps.connected_account(Path(root), app):
            out += [r for r in READS.values() if r.app == app.key]
    return out


def run(root: Path, read_id: str, query: str = "", *, today: date,
        env: Mapping[str, str] | None = None, http: Any = None) -> tuple[AppRead, str]:
    """(the read, its answer in plain lines). Raises ReadFailed."""
    env = os.environ if env is None else env
    read = READS.get(str(read_id or ""))
    if read is None:
        raise ReadFailed("not_listed")
    if not on(env):
        raise ReadFailed("off")
    return read, read.answer(_execute(Path(root), read, query, env=env, http=http), query, today)


def _execute(root: Path, read: AppRead, query: str, *, env: Mapping[str, str],
             http: Any = None) -> Any:
    """Run one listed read's tool for this business; its data."""
    if not on(env):
        raise ReadFailed("off")
    record = composio_apps.read_record(root, composio_apps.APPS[read.app])
    if record is None:
        raise ReadFailed("not_connected")
    arguments = read.arguments(query)
    try:
        client = ComposioClient.from_env(env, http=http)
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
    numbers and customers, so the brief says each debt once."""
    numbers: frozenset
    customers: frozenset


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
                               frozenset(i.customer.lower() for i in late)))
    if not late:
        return None, "From QuickBooks: nothing is overdue."

    def line(whole: bool) -> str:
        n = len(late)
        return (f"From QuickBooks: {n} overdue invoice{'s' if n != 1 else ''}, "
                f"{_totals(late, whole)} in all. The oldest is {_item(late[0], today, whole)}.")

    return line(True), line(False)
