#!/usr/bin/env python3
"""Gated Sheets/Docs writes (WP33) — prepare only.

The two WP33 writes are QUEUED actions, never direct calls:

    sheets_docs_actions.py prepare-append --spreadsheet-id ID \
        --values '["2026-12-01", "Invoice 12", "450.00"]' [--range A1]
    sheets_docs_actions.py prepare-doc --title "Call notes" \
        --body "Approved text..." [--parent FOLDER_ID]

prepare creates a pending action (``sheets.append`` / ``docs.create``,
both medium risk — see action_risk.py) in 'requested' state. From there
the standard queue flow applies: preview and approve with
review_queue.py, execute with review_queue.py execute (which routes
through webhook_events.py and the approval gateway in
action_execution.py). Nothing in this module touches Google directly.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

PLUGIN_ROOT = Path(__file__).resolve().parents[3]
SHARED_SCRIPTS = PLUGIN_ROOT / "shared" / "scripts"
if str(SHARED_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SHARED_SCRIPTS))

from action_result_cli import print_result

try:
    from config_loader import load_config  # type: ignore
except Exception as exc:  # pragma: no cover
    print(f"Chief-of-Staff bootstrap incomplete: {exc}", file=sys.stderr)
    raise SystemExit(2)


def get_client(config: Any):
    from workspace_client import get_workspace_client
    return get_workspace_client(config)


def _prepare(args: argparse.Namespace, action_type: str, target: str,
             payload: dict[str, Any], summary: str) -> int:
    cfg = load_config(args.config)
    if cfg is None:
        print("Could not load config", file=sys.stderr)
        return 1
    client = get_client(cfg)

    from workspace_capabilities import require_capability
    unsupported = require_capability(client, action_type, target=target)
    if unsupported:
        print_result(unsupported, args.summary, f"{action_type} prepare")
        return 1

    from state_db import create_pending_action
    action = create_pending_action(
        config=cfg,
        action_type=action_type,
        provider=client.provider_name,
        target=target,
        payload=payload,
        summary=summary,
    )
    print_result(action, args.summary, f"{action_type} prepared")
    return 0


def cmd_prepare_append(args: argparse.Namespace) -> int:
    """Queue a sheets.append: one row onto a spreadsheet."""
    try:
        values = json.loads(args.values)
    except (TypeError, ValueError) as exc:
        print(f"--values must be a JSON array of cell values: {exc}", file=sys.stderr)
        return 1
    if not isinstance(values, list) or not values:
        print("--values must be a non-empty JSON array of cell values", file=sys.stderr)
        return 1
    payload: dict[str, Any] = {"spreadsheet_id": args.spreadsheet_id, "values": values}
    if args.range:
        payload["range"] = args.range
    return _prepare(
        args, "sheets.append", args.spreadsheet_id, payload,
        summary=f"Append a row ({len(values)} cells) to spreadsheet {args.spreadsheet_id}",
    )


def cmd_prepare_doc(args: argparse.Namespace) -> int:
    """Queue a docs.create: a new Google Doc with approved content."""
    payload: dict[str, Any] = {"title": args.title, "body": args.body}
    if args.parent:
        payload["parent_id"] = args.parent
    return _prepare(
        args, "docs.create", args.title, payload,
        summary=f"Create Google Doc {args.title!r} ({len(args.body)} characters)",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Gated Sheets/Docs writes (WP33) — prepare queued actions")
    parser.add_argument("--config", help="Path to company.yaml")
    parser.add_argument("--summary", action="store_true", help="Print human-readable summary")
    sub = parser.add_subparsers(dest="command", required=True)

    append = sub.add_parser("prepare-append", help="Queue a sheets.append row")
    append.add_argument("--spreadsheet-id", required=True)
    append.add_argument("--values", required=True,
                        help="JSON array of cell values for the one row")
    append.add_argument("--range", help="Sheet/range to append to (default: first sheet)")

    doc = sub.add_parser("prepare-doc", help="Queue a docs.create")
    doc.add_argument("--title", required=True)
    doc.add_argument("--body", required=True, help="The approved document text")
    doc.add_argument("--parent", help="Drive folder id to create the doc in")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "prepare-append":
        return cmd_prepare_append(args)
    if args.command == "prepare-doc":
        return cmd_prepare_doc(args)
    parser.error("unknown command")
    return 2


if __name__ == "__main__":
    sys.exit(main())
