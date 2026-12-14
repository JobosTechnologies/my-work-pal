#!/usr/bin/env python3
"""Fail if the removed workspace provider is referenced anywhere in code.

WP1 removed the Composio provider (paid hosted connector — breaks the
open-source rule). This scan is the regression gate: it searches the whole
repository for the provider's name, package, or API host and fails when any
hit appears in executable code, configuration, skills, or tests.

WP78 (owner decision 2026-12-04, docs/PARITY-PLAN-2026-12.md): Composio
returns as a launch bridge for Google data only. The scan stays a
regression gate: Composio may be named only in the exact files listed in
``BRIDGE_FILES`` (the bridge, the readers of its record, and its test).
Any other file that names it still fails; a directory is never allowed.

Historical documents are reported separately and do not fail the scan:
``docs/``, ``CHANGELOG.md``, ``README.md``, ``BRIEF.md`` and ``.hermes/``
record what the upstream project was; they are not executable surface.

Usage:
    python shared/scripts/no_composio_scan.py [--root PATH]
Exit code 0 = clean, 1 = in-scope references found.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

_PATTERN = re.compile(r"composio", re.IGNORECASE)

_SKIP_DIRS = {".git", ".venv", "venv", "__pycache__", ".pytest_cache", "node_modules"}
# The scanner and its test necessarily name the thing they hunt.
_SKIP_FILES = {"no_composio_scan.py", "test_no_composio_scan.py"}
# WP78: the Composio bridge for Google data, by exact path only.
BRIDGE_FILES = frozenset({
    "shared/scripts/composio_bridge.py",
    "shared/scripts/connection_health.py",
    "shared/scripts/google_api.py",
    "shared/scripts/google_oauth.py",
    "voice/mwp_voice/voice_config.py",
    "voice/mwp_voice/workspace_api.py",
    "voice/mwp_voice/workspace_provision.py",
    "tests/test_composio_bridge_wp78.py",
    # WP78b: the web half (connect, callback, status, disconnect).
    "web_auth.py",
    "serve_web.py",
    "tests/test_composio_connect_wp78b.py",
    # WP79a: the owner connects their own apps (Composio long-term,
    # owner decision 2026-12-04): connections, the reviewed reads, the
    # call/Slack glue, and the switch the hub reads check.
    "shared/scripts/composio_apps.py",
    "shared/scripts/composio_reads.py",
    "voice/mwp_voice/app_reads.py",
    "voice/mwp_voice/hub_reads.py",
    "tests/test_composio_apps_wp79a.py",
    "tests/test_composio_apps_wp79a2.py",
    # WP79b: changes in connected apps, after the owner's yes.
    "shared/scripts/composio_writes.py",
    "shared/scripts/app_switches.py",   # WP79g: the owner's own on/off
    "voice/mwp_voice/app_writes.py",
    "tests/test_composio_writes_wp79b.py",
    "tests/test_composio_writes_wp79b2.py",
    "tests/test_composio_writes_wp79b3a.py",
    "tests/test_composio_writes_wp79b3b.py",
    "tests/test_composio_writes_wp79d1a.py",
    "tests/test_composio_writes_wp79d1b1.py",
    "tests/test_composio_writes_wp79d1b2.py",
    "tests/test_composio_writes_wp79d1c.py",
    "tests/test_composio_writes_wp79d1c2.py",
    "tests/test_composio_writes_wp79d1d1.py",
    "tests/test_app_switches_wp79g1.py",
    "tests/test_app_switches_wp79g2.py",
    "tests/test_app_switches_wp79g3a.py",
    "tests/test_composio_writes_wp79d1c3a.py",
    # WP79d-1c-3: the sandbox probe RoseDen runs once, and its test.
    "shared/scripts/probe_quickbooks_wp79d1c3.py",
    "tests/test_probe_quickbooks_wp79d1c3.py",
    # WP79d-2a: Calendly reads, the read-only probe RoseDen runs once,
    # and their tests.
    "shared/scripts/probe_calendly_wp79d2.py",
    "tests/test_calendly_reads_wp79d2a.py",
    # WP79d-2b-1: cancelling one Calendly booking after the yes and PIN.
    "tests/test_calendly_cancel_wp79d2b1.py",
    # WP79d-2b-2: a one-time booking link, emailed from the owner's Gmail.
    "tests/test_calendly_link_wp79d2b2.py",
    # WP79c: the owner's brief questions, tested on the real app reads.
    "tests/test_brief_questions_wp79c.py",
    "tests/test_brief_questions_voice_wp79c2.py",
    # WP80: the Connected apps dialog tests name the bridge whose
    # disclosures and disconnects the page wires up.
    "tests/test_connected_apps_dialog_wp80.py",
    # Call behaviour fixes (2026-12-12): the tests pin the prompt's
    # books-lookup instruction with the apps switch on.
    "tests/test_call_behaviour_fixes.py",
    # WP81: the Google reconnect tests name the bridge whose road
    # the reconnect actions are gated on.
    "tests/test_google_reconnect_wp81.py",
})
# WP78b: the web service names the bridge but must never hold its key
# or load an SDK. In these files only those references still fail.
WEB_BRIDGE_FILES = frozenset({"web_auth.py", "serve_web.py"})
_WEB_FORBIDDEN = re.compile(r"COMPOSIO_API_KEY|^\s*(?:import|from)\s+composio", re.IGNORECASE)
# Historical / documentation trees: reported, never failing.
_DOC_PREFIXES = ("docs/", ".hermes/")
_DOC_FILES = {"CHANGELOG.md", "README.md", "BRIEF.md"}
_TEXT_SUFFIXES = {".py", ".sh", ".yaml", ".yml", ".toml", ".md", ".json", ".txt", ".cfg", ".ini"}


def _iter_files(root: Path):
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root)
        if any(part in _SKIP_DIRS for part in rel.parts):
            continue
        if path.name in _SKIP_FILES or rel.as_posix() in BRIDGE_FILES:
            continue
        if path.suffix.lower() not in _TEXT_SUFFIXES and path.name not in {"plugin.yaml"}:
            continue
        yield rel, path


def scan(root: Path) -> tuple[list[str], list[str]]:
    """Return (blocking_hits, historical_hits) as 'path:line: text' strings."""
    blocking: list[str] = []
    historical: list[str] = []
    for rel, path in _iter_files(root):
        rel_posix = rel.as_posix()
        is_doc = rel_posix.startswith(_DOC_PREFIXES) or rel.name in _DOC_FILES
        try:
            lines = path.read_text(encoding="utf-8", errors="strict").splitlines()
        except (OSError, UnicodeDecodeError):
            continue
        for lineno, line in enumerate(lines, 1):
            if _PATTERN.search(line):
                entry = f"{rel_posix}:{lineno}: {line.strip()[:120]}"
                (historical if is_doc else blocking).append(entry)
    for name in sorted(WEB_BRIDGE_FILES):
        path = root / name
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            continue
        for lineno, line in enumerate(lines, 1):
            if _WEB_FORBIDDEN.search(line):
                blocking.append(f"{name}:{lineno}: {line.strip()[:120]}")
    return blocking, historical


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fail on any reference to the removed Composio provider in code")
    parser.add_argument("--root", default=str(Path(__file__).resolve().parents[2]),
                        help="Repository root to scan (default: this repo)")
    args = parser.parse_args(argv)
    blocking, historical = scan(Path(args.root))
    for hit in blocking:
        print(f"FAIL {hit}")
    for hit in historical:
        print(f"note (historical doc) {hit}")
    if blocking:
        print(f"\n{len(blocking)} blocking reference(s) found.")
        return 1
    print(f"OK: no references in code/config/skills/tests ({len(historical)} historical doc mention(s)).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
