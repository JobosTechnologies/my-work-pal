#!/usr/bin/env python3
"""Gated Slack write (WP35) — prepare only.

The one WP35 write is a QUEUED action, never a direct call:

    slack_actions.py prepare-post --channel C0123ABCD \
        --text "Approved message..." [--thread-ts 1700000000.000100]

prepare creates a pending action (``slack.post``, HIGH risk — see
action_risk.py) in 'requested' state. From there the standard queue
flow applies: preview and approve with review_queue.py, execute with
review_queue.py execute (which routes through webhook_events.py and
the approval gateway in action_execution.py). Nothing in this module
posts to Slack; the capability check only confirms the provider
surface exists — the token is needed at execution time, not here.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

PLUGIN_ROOT = Path(__file__).resolve().parents[2]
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
    from providers.slack_workspace import get_slack_client
    return get_slack_client(config)


def cmd_prepare_post(args: argparse.Namespace) -> int:
    """Queue a slack.post: one message to a channel or DM."""
    cfg = load_config(args.config)
    if cfg is None:
        print("Could not load config", file=sys.stderr)
        return 1
    client = get_client(cfg)

    from workspace_capabilities import require_capability
    unsupported = require_capability(client, "slack.post", target=args.channel)
    if unsupported:
        print_result(unsupported, args.summary, "slack.post prepare")
        return 1

    payload: dict[str, Any] = {"channel": args.channel, "text": args.text}
    if args.thread_ts:
        payload["thread_ts"] = args.thread_ts
    summary = f"Post a Slack message to {args.channel} ({len(args.text)} characters)"

    from state_db import create_pending_action
    action = create_pending_action(
        config=cfg,
        action_type="slack.post",
        provider=client.provider_name,
        target=args.channel,
        payload=payload,
        summary=summary,
    )
    print_result(action, args.summary, "slack.post prepared")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Gated Slack write (WP35) — prepare queued actions")
    parser.add_argument("--config", help="Path to company.yaml")
    parser.add_argument("--summary", action="store_true", help="Print human-readable summary")
    sub = parser.add_subparsers(dest="command", required=True)

    post = sub.add_parser("prepare-post", help="Queue a slack.post message")
    post.add_argument("--channel", required=True,
                      help="Channel id (C…) or DM channel id (D…)")
    post.add_argument("--text", required=True, help="The approved message text")
    post.add_argument("--thread-ts", help="Reply inside this thread (message ts)")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "prepare-post":
        return cmd_prepare_post(args)
    parser.error("unknown command")
    return 2


if __name__ == "__main__":
    sys.exit(main())
