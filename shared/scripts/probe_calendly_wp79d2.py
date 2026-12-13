#!/usr/bin/env python3
"""WP79d-2a probe: what Composio's Calendly tools really take and return.

For RoseDen to run once on the worker, against a TEST Calendly account
connected through Composio. Read only unless asked: it cancels one test
booking only with both ``--cancel-test-booking <uuid>`` and
``--this-is-a-test-account`` (WP79d-2b-1), and makes one test booking link
only with both ``--create-test-link <event type uuid>`` and that flag
(WP79d-2b-2). It never sends an email. It prints only shapes (field names, types, lengths,
and whether a string is a link and to which host). It never prints a
value, a token, the API key, a name, an email or a booking's details.
Paste the whole output back.

What it does, in order:
1. Lists the Calendly toolkit's tool slugs (the version WorkPal pins, and
   the newest), and reads the published schemas of the tools WP79d-2
   uses or will use. Read only.
2. Reads the connected user with ``CALENDLY_GET_USER`` and says whether
   WorkPal's own parser finds the user's URI in the reply (yes/no).
3. Lists the next 7 days of bookings with ``CALENDLY_LIST_SCHEDULED_EVENTS``
   and says whether WorkPal's parser reads them (yes/no, and how many).
4. Lists the invitees of the first booking with
   ``CALENDLY_LIST_EVENT_INVITEES`` and says whether a name was found.
5. (WP79d-2b-1) Reads that booking again with ``CALENDLY_GET_EVENT``, the
   check made before a cancel, and says whether WorkPal's parser reads it.
6. (WP79d-2b-1, only with both flags) Cancels the one named TEST booking
   with ``CALENDLY_CANCEL_SCHEDULED_EVENT`` and prints the reply's shape,
   then reads it again and says whether it now shows as cancelled.
   Calendly emails that booking's guest: use a guest address you control.
7. (WP79d-2b-2) Lists the user's event types with
   ``CALENDLY_LIST_EVENT_TYPES`` and says whether WorkPal's parser reads
   them (how many, how many on). Read only.
8. (WP79d-2b-2, only with both flags) Makes one single-use link for the
   named TEST event type with ``CALENDLY_CREATE_SINGLE_USE_SCHEDULING_LINK``
   and prints the reply's shape and whether WorkPal finds a calendly.com
   ``booking_url`` in it. The link itself is never printed, and nothing is
   emailed; an unused link expires on its own.

Usage (on the worker, from the repo root, with COMPOSIO_API_KEY set):

    python shared/scripts/probe_calendly_wp79d2.py --root <project root of the test business>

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
from datetime import date
from pathlib import Path
from typing import Any, Mapping

sys.path.insert(0, str(Path(__file__).resolve().parent))

from probe_quickbooks_wp79d1c3 import shape  # noqa: E402  (names and types only)

_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
SCHEMAS = ("CALENDLY_GET_USER", "CALENDLY_WHO_AM_I", "CALENDLY_LIST_SCHEDULED_EVENTS",
           "CALENDLY_LIST_EVENT_INVITEES", "CALENDLY_LIST_EVENT_TYPES",
           "CALENDLY_CANCEL_SCHEDULED_EVENT", "CALENDLY_CREATE_SINGLE_USE_SCHEDULING_LINK")


def _schema(client: Any, slug: str, version: str) -> dict[str, Any]:
    status, payload = client._call("GET", f"/tools/{slug}?version={version}")
    if status != 200 or not isinstance(payload, Mapping):
        return {"status": status, "error": "schema not served"}
    return {k: payload[k] for k in ("slug", "version", "available_versions", "input_parameters",
                                    "output_parameters", "is_deprecated") if k in payload}


def _tools(client: Any, version: str) -> dict[str, Any]:
    status, payload = client._call(
        "GET", f"/tools?toolkit_slug=calendly&limit=500&toolkit_versions={version}")
    items = payload.get("items") if isinstance(payload, Mapping) else None
    if status != 200 or not isinstance(items, list):
        return {"status": status, "error": "tool list not served"}
    return {"count": len(items),
            "slugs": sorted(str(i.get("slug")) for i in items if isinstance(i, Mapping))}


def _run(client: Any, slug: str, account: str, user: str, args: Mapping[str, Any],
         version: str) -> tuple[dict[str, Any], Any]:
    from composio_bridge import ComposioError

    try:
        data = client.execute_tool(slug, account, user, args, version, timeout=60)
    except ComposioError as exc:
        return {"ok": False, "error": str(exc).split(":", 1)[0][:40]}, None
    return {"ok": True, "data_shape": shape(data)}, data


def _get_event(client: Any, account: str, user: str, uuid: str, version: str) -> dict[str, Any]:
    """One booking read again, as the check before a cancel reads it."""
    import composio_reads as cr

    step, data = _run(client, "CALENDLY_GET_EVENT", account, user, {"uuid": uuid}, version)
    if data is None:
        return step
    try:
        found = [b for b in cr.calendly_events(data, "UTC") if b.uuid == uuid]
        step["workpal_reads_event"] = len(found) == 1
        step["active"] = found[0].active if found else None
    except cr.ReadFailed as exc:
        step["workpal_reads_event"] = False
        step["why"] = exc.kind
    return step


def _event_types(client: Any, account: str, user: str, user_uri: str,
                 version: str) -> dict[str, Any]:
    """The event types, read as a booking link reads them (counts only)."""
    import composio_writes as cw

    step, data = _run(client, cw.CALENDLY_TYPES_TOOL, account, user,
                      {"user": user_uri, "count": cw.MAX_TYPES}, version)
    if data is None:
        return step
    try:
        types = cw.calendly_event_types(data)
        step["workpal_reads_event_types"] = True
        step["event_types_read"] = len(types)
        step["turned_on"] = sum(1 for t in types if t.active)
        step["one_to_one"] = sum(1 for t in types if t.solo)
    except cw.WriteRefused:
        step["workpal_reads_event_types"] = False
    return step


def main(argv: list[str] | None = None) -> int:
    import composio_apps
    import composio_reads as cr
    from composio_bridge import ComposioClient, ComposioError

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root")
    parser.add_argument("--account")
    parser.add_argument("--user", default="")
    parser.add_argument("--cancel-test-booking", default="")
    parser.add_argument("--create-test-link", default="")
    parser.add_argument("--this-is-a-test-account", action="store_true")
    args = parser.parse_args(argv)
    if args.root:
        record = composio_apps.read_record(Path(args.root), composio_apps.APPS["calendly"])
        if record is None:
            print("No Calendly connection under that root.", file=sys.stderr)
            return 2
        account, user = str(record["connected_account_id"]), str(record.get("user_id") or "")
    elif args.account and _ID.match(args.account) and args.user and _ID.match(args.user):
        account, user = args.account, args.user
    else:
        print("Give --root, or --account and --user (the user id it was connected under).", file=sys.stderr)
        return 2
    cancel = str(args.cancel_test_booking or "")
    if cancel and (not args.this_is_a_test_account or not re.match(r"^[A-Za-z0-9-]{6,64}$", cancel)):
        print("A cancel needs a booking uuid and --this-is-a-test-account. Nothing was run.")
        return 2
    link = str(args.create_test_link or "")
    if link and (not args.this_is_a_test_account or not re.match(r"^[A-Za-z0-9-]{6,64}$", link)):
        print("A test link needs an event type uuid and --this-is-a-test-account. Nothing was run.")
        return 2
    try:
        client = ComposioClient.from_env()
    except ComposioError:
        print("COMPOSIO_API_KEY is not set.", file=sys.stderr)
        return 2
    version = cr.CALENDLY_VERSION
    report: dict[str, Any] = {"pinned_version": version,
                              "tools": {"pinned": _tools(client, version),
                                        "latest": _tools(client, "latest")},
                              "schemas": {s: _schema(client, s, version) for s in SCHEMAS}}
    step, data = _run(client, cr.CALENDLY_USER_TOOL, account, user, {}, version)
    found = cr.calendly_user_uri(data) if data is not None else None
    step["workpal_found_user_uri"] = bool(found)
    report["get_user"] = step
    if found:
        events_args = cr._week_args("", date.today(), "UTC")
        events_args["user"] = found
        events_args["count"] = 5
        step, data = _run(client, cr.READS["calendly.week"].tool, account, user, events_args,
                          version)
        try:
            events = cr.calendly_events(data, "UTC") if data is not None else []
            step["workpal_reads_events"] = True
            step["events_read"] = len(events)
        except cr.ReadFailed as exc:
            step["workpal_reads_events"] = False
            step["why"] = exc.kind
            events = []
        report["list_events"] = step
        if events:
            step, data = _run(client, cr.CALENDLY_INVITEES_TOOL, account, user,
                              {"uuid": events[0].uuid, "count": 5}, version)
            step["workpal_found_a_name"] = bool(cr.calendly_invitee_name(data)) if data else False
            report["list_invitees"] = step
            report["get_event"] = _get_event(client, account, user, events[0].uuid, version)
        report["list_event_types"] = _event_types(client, account, user, found, version)
    if cancel:
        step, data = _run(client, "CALENDLY_CANCEL_SCHEDULED_EVENT", account, user,
                          {"event_uuid": cancel, "reason": "WorkPal probe test"}, version)
        report["cancel_test_booking"] = step
        report["after_cancel"] = _get_event(client, account, user, cancel, version)
    if link:
        import composio_writes as cw

        step, data = _run(client, cw.TOOLS[cw.LINK_EMAIL][0], account, user,
                          {"owner": f"https://api.calendly.com/event_types/{link}",
                           "owner_type": "EventType", "max_event_count": 1}, version)
        if data is not None:
            step["workpal_found_booking_url"] = bool(cw.booking_url(data))
        report["create_test_link"] = step
    print(json.dumps(report, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
