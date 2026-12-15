#!/usr/bin/env python3
"""The dial trigger: place one outbound call, on purpose, from the shell.

The scheduler (scheduler.py) decides place / hold / stop and never dials;
livekit_worker.place_outbound_call is the telephony half and, until now,
only the tests ever called it (build plan, section 2, cause 3). This is
the missing manual trigger: a person (or a cron driver acting on a
scheduler "place" decision) runs it, and one phone rings.

    PYTHONPATH=voice .venv/bin/python -m mwp_voice.dial +15550101010 \
        --reason "scheduled morning brief"

The number is the owner's number in E.164 form. ``--reason`` is the
scheduler's reason for the call; it travels in the dispatch metadata and
lands in the call log, and is never a decision made here.

With no outbound trunk configured (no MWP_OUTBOUND_TRUNK_ID and no
carrier SIP settings in the environment), the command stops with the
worker's precise "not provisioned" message and exit code 2, the same
refusal shape as the worker's own start-up checks — never a stack trace.
Nothing here provisions anything: trunk setup stays with the worker's
start path and the carrier account.
"""
from __future__ import annotations

import argparse
import sys

from .livekit_worker import place_outbound_call


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="mwp-dial",
        description="Place one My Work Pal outbound call to the owner's phone.",
    )
    parser.add_argument(
        "to",
        help="the number to ring, in E.164 form, e.g. +15550101010",
    )
    parser.add_argument(
        "--business-id",
        default=None,
        help="the business this call is for (needed when the owner's phone "
        "serves two or more businesses; the business's own id from the registry)",
    )
    parser.add_argument(
        "--reason",
        default="",
        help="why this call is being placed (recorded with the call; "
        "the decision to call is the scheduler's or yours, never made here)",
    )
    args = parser.parse_args(argv)
    try:
        business_id = (args.business_id or "").strip()
        extra = {"business_id": business_id} if business_id else {}
        result = place_outbound_call(args.to, reason=args.reason, **extra)
    except RuntimeError as exc:
        print(f"Outbound call not placed: {exc}", file=sys.stderr)
        return 2
    print(
        f"Call placed to {result['to']}: room {result['room']}, "
        f"participant {result['participant_id']}, "
        f"sip call {result['sip_call_id']}."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
