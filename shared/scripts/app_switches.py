"""WP79g-1: the owner's own on/off for each kind of change in a connected app.

Two layers decide whether WorkPal may offer a kind of change:

* WorkPal's ceiling, ``MWP_COMPOSIO_WRITES`` (an operator variable): the
  kinds that are built and checked here. It is also the emergency stop.
* The owner's choice, per business, stored here. It only ever means "may
  be proposed": every change still waits for the owner's yes (and their
  PIN for the high-risk ones). Nothing in this module approves or runs
  anything.

A kind is offered only when both say yes. The owner layer is off unless
``MWP_COMPOSIO_OWNER_SWITCHES=1``; unset, the ceiling alone decides,
exactly as before this package.

The file is ``connected-apps/switches.json`` under the business's own
workspace root, written atomically (0600). A kind with no stored choice is
on (the product call: each change still needs a yes). A file that is there
but cannot be read counts as everything off, so a damaged file never turns
on something the owner turned off. Every change of a choice is one line in
``.audit/app-switches.log`` under the same root: who (the owner's id, never
an email), which kind, on or off, and when.

Every read-change-write holds a thread lock and a lock file next to the
switches file (``switches.json.lock``), so processes that share this volume
(the worker and the one-off migration in its shell; the voice process only
if it mounts the same volume, which RoseDen confirms) never lose each other's
writes (WP79g-2).
"""
from __future__ import annotations

import calendar
import contextlib
import errno
import json
import os
import re
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Iterable, Mapping

FLAG = "MWP_COMPOSIO_OWNER_SWITCHES"
VOICE_FLAG = "MWP_SWITCH_BY_VOICE"     # WP79g-3a: switching on a call or in Slack
# One question waiting for a yes per channel: a question asked in Slack never
# replaces one asked on a call.
HOLD_VIAS = ("call", "slack")
HOLD_SECONDS = 600
FILE = Path("connected-apps") / "switches.json"
# WP79g-3b: a kind WorkPal newly offers shows "New" on the card for a week,
# or until the owner touches its switch.
NEW_SECONDS = 7 * 24 * 3600
AUDIT = Path(".audit") / "app-switches.log"
VERSION = 1

# Every kind the owner can switch, by app, in the order the app shows them.
# The names are the ceiling's own names, so one word means one kind in both
# layers. The owner's switches are independent of each other: turning the
# invoice email off never turns new invoices off.
KINDS: dict[str, str] = {
    "quickbooks": "quickbooks",            # email invoices to customers
    "quickbooks_records": "quickbooks",    # new invoices and payments
    "quickbooks_messages": "quickbooks",   # the owner's message on an invoice
    "quickbooks_customers": "quickbooks",  # customer email addresses
    "hubspot": "hubspot",                  # deal changes
    "hubspot_records": "hubspot",          # new notes, tasks, contacts, deals
    "outlook": "outlook",                  # email drafts
}

# What the owner hears and reads for each kind (the product manager's labels,
# the same as the Settings card), and each app's name.
LABELS: dict[str, str] = {
    "quickbooks": "Email invoices to customers",
    "quickbooks_records": "New invoices and payments",
    "quickbooks_messages": "Your message on an invoice",
    "quickbooks_customers": "Customer email addresses",
    "hubspot": "Deal changes",
    "hubspot_records": "New notes, tasks, contacts and deals",
    "outlook": "Email drafts",
}
APP_NAMES: dict[str, str] = {"quickbooks": "QuickBooks", "hubspot": "HubSpot",
                             "outlook": "Outlook"}
# What WorkPal says on a call or in Slack: works mid-sentence and names the app.
SPOKEN: dict[str, str] = {
    "quickbooks": "QuickBooks invoice emails",
    "quickbooks_records": "new QuickBooks invoices and payments",
    "quickbooks_messages": "your note on QuickBooks invoices",
    "quickbooks_customers": "QuickBooks customer email updates",
    "hubspot": "HubSpot deal changes",
    "hubspot_records": "new HubSpot notes, tasks, contacts and deals",
    "outlook": "Outlook email drafts",
}

# Kinds not built or not yet checked: the week they are due, so the app
# never guesses a date. A kind the ceiling stops that is not listed here is
# "paused by WorkPal" (the emergency stop), and the owner's choice is kept.
NOT_READY_UNTIL: dict[str, str] = {
    "quickbooks_messages": "2027-01-04",   # WP79d-1c-3a proof
    "quickbooks_customers": "2027-01-04",  # WP79d-1d-2
}

_OWNER = re.compile(r"^[A-Za-z0-9._:|-]{1,128}$")   # an id, never an email
_LOCK = threading.Lock()


@contextlib.contextmanager
def _locked(root: Path):
    """This process's thread lock and a lock file other processes honour."""
    target = path(root)
    target.parent.mkdir(parents=True, exist_ok=True)
    with _LOCK, open(str(target) + ".lock", "a+b") as fh:
        if os.name == "nt":
            import msvcrt

            fh.seek(0)
            while True:
                try:
                    msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)
                    break
                except OSError as exc:   # LK_LOCK gives up after ~10s; wait on
                    if exc.errno not in (errno.EDEADLK, errno.EACCES):
                        raise
            try:
                yield
            finally:
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


class SwitchRefused(ValueError):
    """The choice was not saved; the message is safe to show the owner."""


def enabled(env: Mapping[str, str] | None = None) -> bool:
    return str((os.environ if env is None else env).get(FLAG, "")).strip() == "1"


def path(root: Path) -> Path:
    return Path(root) / FILE


def _read_all(root: Path) -> tuple[dict[str, dict[str, Any]], dict[str, float] | None] | None:
    """(the stored choices by kind, when each kind was first offered or None
    if that was never recorded), or None when the file is unreadable."""
    try:
        raw = path(root).read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}, None
    except OSError:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    if (not isinstance(data, Mapping) or data.get("version") != VERSION
            or not isinstance(data.get("kinds"), Mapping)):
        return None
    out: dict[str, dict[str, Any]] = {}
    for kind, entry in data["kinds"].items():
        if kind not in KINDS:
            continue
        if not isinstance(entry, Mapping) or not isinstance(entry.get("on"), bool):
            return None   # one bad entry: the whole file counts as off
        out[kind] = dict(entry)
    offered: dict[str, float] | None = None
    raw_offered = data.get("offered")
    if isinstance(raw_offered, Mapping):
        offered = {}
        for kind, at in raw_offered.items():
            if kind in KINDS and isinstance(at, (int, float)) and not isinstance(at, bool):
                offered[kind] = float(at)
    return out, offered


def read(root: Path) -> dict[str, dict[str, Any]] | None:
    """The stored choices by kind; {} when there are none yet, and None when
    the file is there but unreadable (callers then treat every kind as off)."""
    found = _read_all(root)
    return None if found is None else found[0]


def owner_on(root: Path | None, kind: str, env: Mapping[str, str] | None = None) -> bool:
    """Does the owner allow this kind? Always True while the layer is off."""
    if not enabled(env):
        return True
    if root is None or kind not in KINDS:
        return False
    try:
        stored = read(Path(root))
    except TypeError:
        return False
    if stored is None:
        return False
    entry = stored.get(kind)
    return True if entry is None else bool(entry["on"])


def choices(root: Path) -> dict[str, bool]:
    """Every kind with the owner's choice (stored, else the default: on).
    Unreadable file: every kind off."""
    stored = read(root)
    if stored is None:
        return {k: False for k in KINDS}
    return {k: bool(stored[k]["on"]) if k in stored else True for k in KINDS}


def _write(root: Path, kinds: Mapping[str, Mapping[str, Any]],
           offered: Mapping[str, float] | None = None) -> None:
    """Every write keeps when each kind was first offered (WP79g-3b)."""
    target = path(root)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=target.name + ".", suffix=".tmp", dir=str(target.parent))
    try:
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            data: dict[str, Any] = {"version": VERSION,
                                    "kinds": {k: dict(v) for k, v in kinds.items()}}
            if offered is not None:
                data["offered"] = {k: float(v) for k, v in offered.items()}
            json.dump(data, fh, indent=2, sort_keys=True)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    try:
        os.chmod(target, 0o600)
    except OSError:
        pass


def _audit(root: Path, entry: Mapping[str, Any]) -> None:
    log = Path(root) / AUDIT
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(dict(entry), sort_keys=True) + "\n")
        fh.flush()
        os.fsync(fh.fileno())


def _stamp(clock: float | None) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() if clock is None else clock))


def set_choice(root: Path, kind: str, on: bool, owner_id: str, *,
               clock: float | None = None, via: str = "app") -> dict[str, Any]:
    """Save the owner's choice for one kind, and audit it. Whether the
    ceiling allows the kind is the caller's check (turning on something
    WorkPal hasn't checked is refused there)."""
    if kind not in KINDS:
        raise SwitchRefused("That isn't a kind of change WorkPal knows.")
    if not isinstance(on, bool):
        raise SwitchRefused("Say on or off.")
    owner = str(owner_id or "").strip()
    if not _OWNER.match(owner):
        raise SwitchRefused("I couldn't tell who is signed in.")
    at = _stamp(clock)
    with _locked(root):
        found = _read_all(root)
        stored, offered = found if found is not None else (None, None)
        if stored is None:
            # A damaged file counts as every kind off; start again from
            # that, so saving one choice never turns the others back on.
            stored = {k: {"on": False, "by": "recovered", "at": at} for k in KINDS}
        before = stored.get(kind, {}).get("on")
        stored[kind] = {"on": on, "by": owner, "at": at}
        _write(root, stored, offered)
        entry = {"timestamp": at, "kind": kind, "on": on, "before": before,
                 "actor": owner, "action": "switch"}
        if via != "app":
            entry["via"] = via   # WP79g-3a: "call" or "slack"; never a number or user id
        _audit(root, entry)
    return {"kind": kind, "on": on}


def migrate(root: Path, allowed: Iterable[str], *, dry_run: bool = False,
            clock: float | None = None) -> list[str]:
    """The one-off step before the layer is switched on: record "on" for
    each kind the ceiling allows here today, marked as migrated, so turning
    the layer on changes nothing the business has now. Choices already
    stored are left alone. Returns the kinds it wrote (or would write)."""
    allowed = [k for k in allowed if k in KINDS]
    with _locked(root):
        found = _read_all(root)
        if found is None:
            return []   # unreadable: left for a person to look at, never overwritten
        stored, offered = found
        todo = [k for k in allowed if k not in stored]
        if dry_run or not todo:
            return todo
        at = _stamp(clock)
        for k in todo:
            stored[k] = {"on": True, "by": "migrated", "at": at, "migrated": True}
        _write(root, stored, offered)
        for k in todo:
            _audit(root, {"timestamp": at, "kind": k, "on": True, "before": None,
                          "actor": "migrated", "action": "migrate"})
    return todo


# -- WP79g-3b: the "New" tag ---------------------------------------------------------------
# Recorded lazily, per kind: the first status read with no record writes every
# kind allowed now as the quiet baseline (0), so no business sees a burst of
# tags. After that, a kind the ceiling newly allows gets the time it was first
# seen. A kind that leaves the ceiling and comes back keeps its first time.


def _epoch(at: Any) -> float | None:
    try:
        return float(calendar.timegm(time.strptime(str(at), "%Y-%m-%dT%H:%M:%SZ")))
    except (ValueError, OverflowError):
        return None


def note_offered(root: Path, allowed: Iterable[str], now: float,
                 built: Iterable[str] = ()) -> dict[str, float] | None:
    """When each kind was first offered here, recording any kind allowed now
    that has no time yet. The quiet baseline covers every kind allowed or
    built (paused ones too), so a ceiling that is empty or partial on the
    first read never causes a burst of tags later. None when it can't be
    read or saved (no tags)."""
    allowed = [k for k in allowed if k in KINDS]
    with _locked(root):
        found = _read_all(root)
        if found is None:
            return None
        stored, offered = found
        if offered is None:                                 # the quiet baseline
            offered = {k: 0.0 for k in KINDS if k in set(allowed) | set(built)}
        elif all(k in offered for k in allowed):
            return offered
        else:
            offered = {**offered, **{k: float(now) for k in allowed if k not in offered}}
        _write(root, stored, offered)
        return offered


def new_kinds(root: Path, allowed: Iterable[str], now: float,
              built: Iterable[str] = ()) -> set[str]:
    """The kinds to tag "New": allowed now, first offered less than a week
    ago (never the baseline), and not touched by the owner since."""
    allowed = [k for k in allowed if k in KINDS]
    offered = note_offered(root, allowed, now, built)
    stored = read(root)
    if not offered or stored is None:
        return set()
    out = set()
    for kind in allowed:
        first = offered.get(kind, 0.0)
        if first <= 0 or not 0 <= now - first < NEW_SECONDS:
            continue
        entry = stored.get(kind)
        if entry and entry.get("by") not in ("migrated", "recovered"):
            touched = _epoch(entry.get("at"))
            if touched is None or touched >= int(first):
                continue   # the owner switched it since it was offered
        out.add(kind)
    return out


# -- WP79g-3a: a turn-off asked about on a call or in Slack ---------------------------------
# Slack builds fresh state for every message, so the question waiting for the
# owner's yes is kept on disk, one per channel, like a brief question.


def voice_enabled(env: Mapping[str, str] | None = None) -> bool:
    env = os.environ if env is None else env
    return enabled(env) and str(env.get(VOICE_FLAG, "")).strip() == "1"


def hold_path(root: Path, via: str) -> Path:
    if via not in HOLD_VIAS:
        raise SwitchRefused("Switching by voice works only on a call or in Slack.")
    return Path(root) / "connected-apps" / f"switch-hold.{via}.json"


def _write_hold(target: Path, data: dict[str, Any]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=target.name + ".", suffix=".tmp", dir=str(target.parent))
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh)
    os.replace(tmp, target)


def hold(root: Path, kind: str, via: str, now: float, heard: bool = True) -> None:
    """Keep the question "turn this off?" for this channel. On a call it
    counts as heard only once it has finished playing (mark_heard)."""
    if kind not in KINDS:
        raise SwitchRefused("That isn't a kind of change WorkPal knows.")
    _write_hold(hold_path(root, via), {"kind": kind, "via": via, "at": now, "heard": heard})


def _valid(data: Any, via: str, now: float) -> tuple[str, float, bool] | None:
    try:
        kind, at, heard = str(data["kind"]), float(data["at"]), data.get("heard") is True
    except (ValueError, TypeError, KeyError, AttributeError):
        return None
    if data.get("via") != via or kind not in KINDS or not 0 <= now - at <= HOLD_SECONDS:
        return None
    return kind, at, heard


def held(root: Path, via: str, now: float) -> tuple[str, float, bool] | None:
    """The kind waiting for a yes on this channel, held in the last ten
    minutes, when it was asked (or finished playing), and whether the
    owner has heard it."""
    try:
        data = json.loads(hold_path(root, via).read_text(encoding="utf-8"))
    except (OSError, ValueError, SwitchRefused):
        return None
    return _valid(data, via, now)


def mark_heard(root: Path, via: str, now: float) -> bool:
    """The question finished playing on the call: a yes from now on counts."""
    found = held(root, via, now)
    if found is None or found[2]:
        return False
    if held(root, via, now) != found:    # replaced since the read: leave it unheard
        return False
    hold(root, found[0], via, now, heard=True)
    return True


def take_hold(root: Path, via: str, now: float, at: float) -> str | None:
    """Claim the held question once, in any process: rename first, then act
    only if the claimed file is the very question the yes was checked
    against (asked at ``at``, heard). Returns its kind."""
    try:
        path = hold_path(root, via)
    except SwitchRefused:
        return None
    claimed = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.claimed")
    try:
        os.replace(path, claimed)
    except OSError:
        return None
    try:
        data = json.loads(claimed.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    finally:
        claimed.unlink(missing_ok=True)
    found = _valid(data, via, now)
    if found is None or not found[2] or found[1] != at:
        return None
    return found[0]


def drop_hold(root: Path, via: str) -> None:
    try:
        hold_path(root, via).unlink(missing_ok=True)
    except (OSError, SwitchRefused):
        pass


# -- the one-off step before the layer is switched on ---------------------------------------


def _registry_roots(registry: Path) -> list[tuple[str, Path]]:
    data = json.loads(Path(registry).read_text(encoding="utf-8"))
    rows = data.get("businesses") if isinstance(data, Mapping) else None
    if not isinstance(rows, list):
        raise ValueError("the business registry has no 'businesses' list")
    out = []
    for row in rows:
        if isinstance(row, Mapping) and row.get("workspace_root"):
            out.append((str(row.get("business_id") or ""), Path(str(row["workspace_root"]))))
    return out


def run_migration(roots: Iterable[tuple[str, Path]], env: Mapping[str, str] | None = None, *,
                  dry_run: bool = False) -> list[dict[str, Any]]:
    """For each business with a connected app, record "on" for each kind
    WorkPal's ceiling allows today. Returns one row per business (ids and
    kind names only)."""
    import composio_apps
    import composio_writes

    allowed = composio_writes.allowed_kinds(env)
    rows, seen = [], set()
    for business_id, root in roots:
        try:
            key = Path(root).resolve()
        except OSError:
            key = Path(root)
        if key in seen:
            continue
        seen.add(key)
        connected = [a.key for a in composio_apps.APPS.values()
                     if composio_apps.read_record(Path(root), a) is not None]
        if not connected:
            rows.append({"business_id": business_id, "skipped": "no connected app"})
            continue
        kinds = [k for k in allowed if KINDS[k] in connected]
        if read(Path(root)) is None:
            rows.append({"business_id": business_id, "skipped": "switches file unreadable"})
            continue
        wrote = migrate(Path(root), kinds, dry_run=dry_run)
        rows.append({"business_id": business_id, "kinds": wrote, "dry_run": dry_run})
    return rows


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(
        description="WP79g: record the kinds of change on today before the owner layer is on.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("migrate")
    m.add_argument("--registry", help="the business registry JSON (MWP_BUSINESS_REGISTRY)")
    m.add_argument("--root", action="append", default=[],
                   help="a workspace root (MWP_WORKSPACE_DIR); repeatable")
    m.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    roots: list[tuple[str, Path]] = [("default", Path(r)) for r in args.root]
    if args.registry:
        roots += _registry_roots(Path(args.registry))
    if not roots:
        parser.error("give --registry and/or --root")
    print(json.dumps({"migrated": run_migration(roots, dry_run=args.dry_run)}, indent=2))
    return 0


if __name__ == "__main__":
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    raise SystemExit(main())
