#!/usr/bin/env python3
"""WP79d-3 probe: what Composio's Square tools really take and return.

For RoseDen to run once on the worker, against a TEST Square seller
account connected through Composio. Read only: it never charges, refunds
or changes anything. It prints only shapes (field names, types, lengths),
counts, yes/no answers and the names of the permissions Square granted.
It never prints an amount, a name, an email, a token or the API key.
Paste the whole output back.

What it does, in order:
1. Lists the Square toolkit's tool slugs (the version WorkPal pins, and
   the newest), says whether a refunds-list tool is published, and reads
   the published schemas of the tools WP79d-3 uses. Read only.
2. Lists the locations with ``SQUARE_LIST_LOCATIONS`` and says whether
   WorkPal's parser finds active ones (yes/no, how many).
3. For the first location: yesterday's payments with ``SQUARE_LIST_PAYMENTS``
   and the invoices with ``SQUARE_LIST_INVOICES``, saying whether WorkPal's
   parser reads them (yes/no, how many), whether a further page exists, and
   whether any payment carries Square's ``refunded_money`` field.
4. If the toolkit has a token-status tool, the permissions (scopes) Square
   granted, so RoseDen can check they are read-only.

Usage (on the worker, from the repo root, with COMPOSIO_API_KEY set):

    python shared/scripts/probe_square_wp79d3.py --root <project root of the test business>

or ``--account <connected account id> --user <its user id>`` instead of
``--root`` when the test account was connected straight in Composio.

Exit code 0 = every step ran (a tool's own failure is reported, not
raised); 2 = it could not start (no key, no connection, bad arguments).
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Mapping

sys.path.insert(0, str(Path(__file__).resolve().parent))

import time  # noqa: E402

from probe_calendly_wp79d2 import _run as _run_once, _schema  # noqa: E402  (read-only helpers)


def _run(client: Any, slug: str, account: str, user: str, args: Mapping[str, Any],
         version: str) -> tuple[dict[str, Any], Any]:
    """One read, with how long it took (the brief has 8 seconds for all)."""
    began = time.monotonic()
    step, data = _run_once(client, slug, account, user, args, version)
    step["seconds"] = round(time.monotonic() - began, 2)
    return step, data


_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_SCOPE = re.compile(r"^[A-Z][A-Z_]{2,60}$")
SCHEMAS = ("SQUARE_LIST_LOCATIONS", "SQUARE_LIST_PAYMENTS", "SQUARE_LIST_INVOICES",
           "SQUARE_GET_INVOICE", "SQUARE_GET_REFUND")


def _tools(client: Any, version: str) -> dict[str, Any]:
    status, payload = client._call(
        "GET", f"/tools?toolkit_slug=square&limit=500&toolkit_versions={version}")
    items = payload.get("items") if isinstance(payload, Mapping) else None
    if status != 200 or not isinstance(items, list):
        return {"status": status, "error": "tool list not served"}
    slugs = sorted(str(i.get("slug")) for i in items if isinstance(i, Mapping))
    return {"count": len(slugs), "slugs": slugs,
            "refunds_list_tool": [s for s in slugs if "REFUND" in s and "LIST" in s],
            "token_status_tool": [s for s in slugs if "TOKEN_STATUS" in s],
            "invoice_search_tool": [s for s in slugs if "SEARCH_INVOICES" in s]}


def _scopes(data: Any, depth: int = 0) -> list[str] | None:
    """Scope names only (they are Square's permission names, not secrets)."""
    if depth > 4:
        return None
    if isinstance(data, Mapping):
        value = data.get("scopes")
        if isinstance(value, list):
            return sorted(str(s) for s in value if _SCOPE.match(str(s)))
        for v in data.values():
            found = _scopes(v, depth + 1)
            if found is not None:
                return found
    return None


def main(argv: list[str] | None = None) -> int:
    import composio_apps
    import composio_reads as cr
    from composio_bridge import ComposioClient, ComposioError

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root")
    parser.add_argument("--account")
    parser.add_argument("--user", default="")
    args = parser.parse_args(argv)
    if args.root:
        record = composio_apps.read_record(Path(args.root), composio_apps.APPS["square"])
        if record is None:
            print("No Square connection under that root.", file=sys.stderr)
            return 2
        account, user = str(record["connected_account_id"]), str(record.get("user_id") or "")
    elif args.account and _ID.match(args.account) and args.user and _ID.match(args.user):
        account, user = args.account, args.user
    else:
        print("Give --root, or --account and --user (the user id it was connected under).", file=sys.stderr)
        return 2
    try:
        client = ComposioClient.from_env()
    except ComposioError:
        print("COMPOSIO_API_KEY is not set.", file=sys.stderr)
        return 2
    version = cr.SQUARE_VERSION
    pinned = _tools(client, version)
    report: dict[str, Any] = {"pinned_version": version,
                              "tools": {"pinned": pinned, "latest": _tools(client, "latest")},
                              "schemas": {s: _schema(client, s, version) for s in SCHEMAS}}
    step, data = _run(client, cr.SQUARE_LOCATIONS_TOOL, account, user, {}, version)
    locations: list[str] = []
    if data is not None:
        try:
            locations, more = cr.square_locations(data)
            step["workpal_reads_locations"] = True
            step["active_locations_read"] = len(locations)
            step["more_than_workpal_reads"] = more
        except cr.ReadFailed as exc:
            step["workpal_reads_locations"] = False
            step["why"] = exc.kind
    report["list_locations"] = step
    if locations:
        today = date.today()
        pay_args = {**cr._payments_args(today - timedelta(days=1), today, "UTC"),
                    "location_id": locations[0]}
        step, data = _run(client, cr.READS["square.sales"].tool, account, user, pay_args, version)
        if data is not None:
            try:
                t = cr.square_takings([data], False)
                step["workpal_reads_payments"] = True
                step["completed_payments_read"] = t.count
                rows = cr._find_rows(data, ("id", "status", "amount_money")) or []
                step["refunded_money_field_seen"] = any("refunded_money" in r for r in rows)
                step["further_page"] = bool(cr._square_cursor(data))
            except cr.ReadFailed as exc:
                step["workpal_reads_payments"] = False
                step["why"] = exc.kind
        report["list_payments"] = step
        step, data = _run(client, cr.READS["square.owed"].tool, account, user,
                          {"limit": 200, "location_id": locations[0]}, version)
        if data is not None:
            try:
                owed = cr.square_invoices([data])
                step["workpal_reads_invoices"] = True
                step["unpaid_invoices_read"] = len(owed)
                step["overdue_read"] = len(cr.overdue(owed, today))
                step["further_page"] = bool(cr._square_cursor(data))
            except cr.ReadFailed as exc:
                step["workpal_reads_invoices"] = False
                step["why"] = exc.kind
        report["list_invoices"] = step
    status_tools = pinned.get("token_status_tool") if isinstance(pinned, Mapping) else None
    if status_tools:
        step, data = _run(client, status_tools[0], account, user, {}, version)
        step.pop("data_shape", None)
        step["scopes"] = _scopes(data) if data is not None else None
        report["token_status"] = step
    else:
        report["token_status"] = {"ok": False, "error": "no token-status tool published; "
                                  "check the auth config's scopes in Composio instead"}
    print(json.dumps(report, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
