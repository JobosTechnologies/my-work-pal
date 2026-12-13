#!/usr/bin/env python3
"""WP79d-1c-3 probe: what two QuickBooks tools really take and return.

For RoseDen to run once, against the QuickBooks **sandbox** company
connected through Composio. It prints only shapes: field names, types,
lengths, and what a string looks like (a PDF, base64 of a PDF, a link
and its host, or plain text). It never prints a value, a token, the API
key, an invoice's contents or a customer's details. Paste the whole
output back.

What it does, in order:
1. Reads each tool's published schema (inputs and outputs). Read only.
2. Reads the given invoice with ``QUICKBOOKS_READ_INVOICE``. Read only.
3. Calls ``QUICKBOOKS_GET_INVOICE_PDF`` on it. Read only.
3b. WP79d-1d, read only: lists the QuickBooks tools that name a customer
   (in the pinned toolkit and the newest), and with ``--customer-id``
   reads one sandbox customer and says which email fields it has, and
   tries two read-only GETs of it through Composio's proxy.
4. Only with ``--write-note`` and ``--sandbox-confirmed``: sets a short
   test note ("WorkPal probe <time>") on that one sandbox invoice with
   ``QUICKBOOKS_UPDATE_SPARSE_INVOICE``, reads the invoice back, and says
   which note fields changed (yes/no). Nothing is emailed.

Usage (on the worker, from the repo root, with COMPOSIO_API_KEY set):

    python shared/scripts/probe_quickbooks_wp79d1c3.py \\
        --root <project root whose QuickBooks connection is the sandbox> \\
        --invoice-id <a sandbox invoice id>

or, if the sandbox was connected straight in Composio rather than through
the app, ``--account <connected account id> --user <its user id>`` instead
of ``--root``. Add ``--write-note --sandbox-confirmed`` for step 4.

Exit code 0 = every step ran (a tool's own failure is reported, not
raised); 2 = it could not start (no key, no connection, bad arguments).
"""
from __future__ import annotations

import argparse
import base64
import binascii
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))

VERSION = "20261207_00"          # the QuickBooks toolkit version WP79d pins
READ = "QUICKBOOKS_READ_INVOICE"
PDF = "QUICKBOOKS_GET_INVOICE_PDF"
SPARSE = "QUICKBOOKS_UPDATE_SPARSE_INVOICE"
# WP79d-1d: saving a billing email needs a customer update. The pinned
# toolkit documents none; these read-only checks say what exists.
READ_CUSTOMER = "QUICKBOOKS_READ_CUSTOMER"
BATCH = "QUICKBOOKS_EXECUTE_BATCH_OPERATION"
NOTE_FIELDS = ("CustomerMemo", "PrivateNote")
_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
MAX_DEPTH = 6


def _looks(text: str) -> dict[str, Any]:
    """What a string is, never what it says."""
    out: dict[str, Any] = {"type": "str", "len": len(text)}
    head = text[:16]
    if head.startswith("%PDF"):
        out["looks"] = "pdf (raw text)"
    elif head.startswith("JVBERi0"):
        out["looks"] = "base64 of a pdf"
        try:
            raw = base64.b64decode(text, validate=True)
            out["decoded_bytes"] = len(raw)
            out["decoded_starts_pdf"] = raw[:4] == b"%PDF"
        except (binascii.Error, ValueError):
            out["decoded"] = "not clean base64"
    elif head.startswith(("http://", "https://")):
        parts = urlsplit(text)
        out["looks"] = "link"
        out["scheme"] = parts.scheme
        out["host"] = parts.hostname or ""
        out["has_query"] = bool(parts.query)
    elif head.startswith(("data:application/pdf", "data:")):
        out["looks"] = "data url (" + text[5:text.find(";")][:40] + ")"
    elif re.fullmatch(r"[A-Za-z0-9+/=\s]{40,}", text[:400] or "-"):
        out["looks"] = "base64 of something else"
    else:
        out["looks"] = "text"
    return out


def shape(value: Any, depth: int = 0) -> Any:
    """The shape of a response: names and types, never values."""
    if depth > MAX_DEPTH:
        return "…"
    if isinstance(value, Mapping):
        return {str(k): shape(v, depth + 1) for k, v in list(value.items())[:60]}
    if isinstance(value, list):
        return {"type": "list", "len": len(value),
                "first": shape(value[0], depth + 1) if value else None}
    if isinstance(value, str):
        return _looks(value)
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, (int, float)):
        return type(value).__name__
    if value is None:
        return "null"
    return type(value).__name__


def _schema(client: Any, slug: str) -> dict[str, Any]:
    status, payload = client._call("GET", f"/tools/{slug}?version={VERSION}")
    if status != 200 or not isinstance(payload, Mapping):
        return {"status": status, "error": "schema not served"}
    keep = {}
    for key in ("slug", "version", "available_versions", "input_parameters",
                "output_parameters", "is_deprecated", "no_auth"):
        if key in payload:
            keep[key] = payload[key]
    return keep


def _customer_tools(client: Any) -> dict[str, Any]:
    """QuickBooks tool slugs that name a customer, pinned and newest (names only)."""
    out: dict[str, Any] = {}
    for label, version in (("pinned", VERSION), ("latest", "latest")):
        status, payload = client._call(
            "GET", f"/tools?toolkit_slug=quickbooks&limit=500&toolkit_versions={version}")
        items = payload.get("items") if isinstance(payload, Mapping) else None
        if status != 200 or not isinstance(items, list):
            out[label] = {"status": status, "error": "tool list not served"}
            continue
        slugs = sorted(str(i.get("slug")) for i in items if isinstance(i, Mapping))
        out[label] = {"count": len(slugs),
                      "customer": [s for s in slugs if "CUSTOMER" in s],
                      "update": [s for s in slugs if "UPDATE" in s]}
    return out


def _proxy_reads(client: Any, account: str, customer_id: str) -> list[dict[str, Any]]:
    """WP79d-1d, read only: can Composio's proxy reach QuickBooks' own API?

    Two GETs of the customer, with the endpoint relative to the toolkit's
    base. Only statuses and shapes are kept; a write is never tried."""
    out = []
    for endpoint in (f"customer/{customer_id}", f"/customer/{customer_id}"):
        status, payload = client._call("POST", "/tools/execute/proxy", json_body={
            "endpoint": endpoint, "method": "GET", "connected_account_id": account})
        row: dict[str, Any] = {"endpoint_form": endpoint.replace(customer_id, "<id>"),
                               "composio_status": status}
        if isinstance(payload, Mapping):
            row["upstream_status"] = payload.get("status")
            row["data_shape"] = shape(payload.get("data"))
        out.append(row)
    return out


def _run(client: Any, slug: str, account: str, user: str,
         args: Mapping[str, Any]) -> tuple[dict[str, Any], Any]:
    """One call: its report (shape only) and the data, or None on failure."""
    from composio_bridge import ComposioError

    try:
        data = client.execute_tool(slug, account, user, args, VERSION, timeout=60)
    except ComposioError as exc:
        # The client scrubs the key; keep only the kind and a short reason.
        return {"ok": False, "error": str(exc).split(":", 1)[0][:40]}, None
    return {"ok": True, "data_shape": shape(data)}, data


def _sandbox_invoice(row: Mapping[str, Any]) -> bool:
    """A sandbox company's invoice links to developer.intuit.com (probe run,
    2026-12-12); a live company's does not."""
    from urllib.parse import urlsplit

    host = (urlsplit(str(row.get("InvoiceLink") or "")).hostname or "").lower()
    return host == "developer.intuit.com" or host.endswith(".developer.intuit.com")


def _status(value: Any) -> str:
    """QuickBooks' own email status words are safe to show; nothing else."""
    text = str(value or "")
    return text if text in ("NotSet", "NeedToSend", "EmailSent") else shape(value)


def _invoice_row(data: Any) -> Mapping[str, Any] | None:
    stack = [data]
    while stack:
        node = stack.pop()
        if isinstance(node, Mapping):
            if "SyncToken" in node and "Id" in node:
                return node
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return None


def _note_args(schema: Mapping[str, Any], row: Mapping[str, Any], note: str) -> dict | None:
    """The sparse update's arguments, only in a shape its schema names."""
    props = ((schema.get("input_parameters") or {}).get("properties") or {})
    invoice = {"Id": str(row["Id"]), "SyncToken": str(row["SyncToken"]), "sparse": True,
               "CustomerMemo": {"value": note}}
    if "invoice" in props:
        return {"invoice": invoice}
    if {"Id", "SyncToken"} <= set(props) or {"id", "sync_token"} <= set(props):
        return None   # a flat shape: report it, never guess the field names
    return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--root", help="project root whose QuickBooks connection is the sandbox")
    ap.add_argument("--account", help="connected account id (instead of --root)")
    ap.add_argument("--user", default="", help="its Composio user id (with --account)")
    ap.add_argument("--invoice-id", required=True, help="one sandbox invoice id")
    ap.add_argument("--customer-id", default="",
                    help="WP79d-1d: one sandbox customer id (read only)")
    ap.add_argument("--write-note", action="store_true",
                    help="step 4: set a test note on that sandbox invoice")
    ap.add_argument("--sandbox-confirmed", action="store_true",
                    help="required with --write-note: this connection is the sandbox")
    a = ap.parse_args(argv)

    def stop(why: str) -> int:
        print(json.dumps({"started": False, "why": why}, indent=2))
        return 2

    if not _ID.match(a.invoice_id):
        return stop("--invoice-id is not an id")
    if a.customer_id and not _ID.match(a.customer_id):
        return stop("--customer-id is not an id")
    if a.write_note and not a.sandbox_confirmed:
        return stop("--write-note needs --sandbox-confirmed (sandbox only, never the pilot)")
    if not os.environ.get("COMPOSIO_API_KEY", "").strip():
        return stop("COMPOSIO_API_KEY is not set in this shell")

    from composio_bridge import ComposioClient

    if a.account:
        account, user = a.account, a.user
    elif a.root:
        import composio_apps

        record = composio_apps.read_record(Path(a.root), composio_apps.APPS["quickbooks"])
        if not record:
            return stop("no QuickBooks connection saved under --root")
        account, user = str(record["connected_account_id"]), str(record.get("user_id") or "")
    else:
        return stop("give --root or --account")

    client = ComposioClient.from_env()
    report: dict[str, Any] = {"started": True, "version": VERSION,
                              "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    schemas = {slug: _schema(client, slug) for slug in (READ, PDF, SPARSE, READ_CUSTOMER,
                                                          BATCH)}
    report["schemas"] = schemas
    report["customer_tools"] = _customer_tools(client)
    if a.customer_id:
        report["read_customer"], cdata = _run(client, READ_CUSTOMER, account, user,
                                              {"customer_id": a.customer_id})
        crow = _invoice_row(cdata) if cdata is not None else None
        if report["read_customer"]["ok"]:
            report["read_customer"]["email_fields_present"] = (
                {f: f in crow for f in ("PrimaryEmailAddr", "SyncToken", "sparse")}
                if crow else "no customer row found")
        report["proxy_read_customer"] = _proxy_reads(client, account, a.customer_id)
    else:
        report["read_customer"] = {"skipped": "no --customer-id"}

    report["read_invoice"], data = _run(client, READ, account, user,
                                        {"invoice_id": a.invoice_id})
    row = _invoice_row(data) if data is not None else None
    if report["read_invoice"]["ok"]:
        report["read_invoice"]["note_fields_present"] = (
            {f: f in row for f in NOTE_FIELDS} if row else "no invoice row found")

    pdf_props = ((schemas[PDF].get("input_parameters") or {}).get("properties") or {})
    pdf_key = "invoice_id" if "invoice_id" in pdf_props or not pdf_props else None
    if pdf_key is None:
        report["get_invoice_pdf"] = {"skipped": "its schema names no invoice_id; inputs: "
                                                + ", ".join(sorted(pdf_props))}
    else:
        report["get_invoice_pdf"] = _run(client, PDF, account, user,
                                         {pdf_key: a.invoice_id})[0]

    if not a.write_note:
        report["update_sparse_invoice"] = {"skipped": "no --write-note (read-only run)"}
    elif row is None:
        report["update_sparse_invoice"] = {"skipped": "the invoice wasn't read"}
    elif not _sandbox_invoice(row):
        # Code review: the flag is only typed. A sandbox company's invoice
        # links to developer.intuit.com; anything else is never written.
        report["update_sparse_invoice"] = {"skipped": "this invoice isn't in a QuickBooks "
                                                      "sandbox company; nothing was written"}
    else:
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
        args = _note_args(schemas[SPARSE], row, f"WorkPal probe {stamp}")
        if args is None:
            report["update_sparse_invoice"] = {"skipped": "its schema isn't the documented "
                                                          "invoice object; see schemas"}
        else:
            report["update_sparse_invoice"] = _run(client, SPARSE, account, user, args)[0]
            _, again = _run(client, READ, account, user, {"invoice_id": a.invoice_id})
            if again is not None:
                after = _invoice_row(again) or {}
                report["update_sparse_invoice"]["after"] = {
                    "CustomerMemo_set": str((after.get("CustomerMemo") or {}).get("value", ""))
                    .startswith("WorkPal probe"),
                    "PrivateNote_changed": after.get("PrivateNote") != row.get("PrivateNote"),
                    "SyncToken_moved": str(after.get("SyncToken")) != str(row["SyncToken"]),
                    "EmailStatus": _status(after.get("EmailStatus")),
                }

    print(json.dumps(report, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
