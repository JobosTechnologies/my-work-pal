#!/usr/bin/env python3
"""The business registry: which business a phone number belongs to (WP23).

Until WP23 the worker knew exactly one business: one workspace
(``MWP_WORKSPACE_DIR``), one owner phone (``MWP_OWNER_PHONE``), one
caller ID. The product was never designed that way — every business
gets its OWN number, bought inside the system at signup, and a call is
routed by the number that was dialled. This module is the map that
makes that possible:

    phone number  ->  BusinessRecord(workspace root, business name,
                      owner phone, assistant name, outbound caller ID)

The worker asks the registry two questions: "whose number was dialled?"
(inbound routing, :meth:`BusinessRegistry.by_number`) and "whose agent
is this?" for an outbound job it placed itself
(:meth:`by_id` / :meth:`by_owner_phone`). Everything else — opening the
workspace, checking the caller, dialling — stays where WP21/WP22 put
it; the registry only names the business.

The registry sits behind a small interface on purpose. The owner's
architecture decision (2026-11-26) puts central hosting data — owner
accounts and phone routing — in Supabase, while each business's own
data stays in its isolated workspace. This file ships the file-backed
implementation (one JSON document under a central root, in the same
spirit as the foundation's file stores); a Supabase-backed
implementation can replace it behind this same interface without the
worker, the driver, or provisioning changing at all. That swap is a
deploy step, recorded in voice/README.md.

Number matching follows the worker's caller-check tolerance
(livekit_worker.phone_numbers_match): exact digit equality, or the
last ten digits when both sides carry at least ten, so a dialed number
presented without its country code still finds its business. Anything
shorter or emptier never matches — routing fails closed, like the
caller check does.
"""
from __future__ import annotations

import contextlib
import errno
import threading

import json
import os
import tempfile
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol


class OutboundRefused(RuntimeError):
    """An outbound call refused before dialling (WP82b-2a). Here, not in the
    worker, so the scheduler can tell a refusal from a failed dial without
    importing LiveKit (WP82b-3)."""


def _digits(number: str | None) -> str:
    return "".join(ch for ch in (number or "") if ch.isdigit())


def numbers_match(a: str | None, b: str | None) -> bool:
    """Same phone number, tolerating a country-code prefix difference."""
    da, db = _digits(a), _digits(b)
    if not da or not db:
        return False
    if da == db:
        return True
    return len(da) >= 10 and len(db) >= 10 and da[-10:] == db[-10:]


@dataclass
class BusinessRecord:
    """One business in the registry: its number, its workspace, its owner.

    ``number`` is the business's own phone number — the one clients and
    the owner dial to reach this business's assistant, and the number
    the routing keys on. ``caller_id`` is what outbound calls from this
    business present as their from-number; it defaults to the
    business's own number (see :attr:`effective_caller_id`), because a
    business's calls should come from the number its owner saved as a
    contact.
    """

    business_id: str
    business_name: str
    workspace_root: str
    owner_phone: str
    assistant_name: str = "Pal"
    owner_name: str = "the owner"
    number: str = ""
    caller_id: str = ""
    timezone: str = "America/New_York"
    # WP27: this business's call rules, in company.yaml call_rules
    # shape ("" / None = unset, the pilot defaults apply). The record
    # only carries the raw values; validation and fallback live where
    # the rules are consumed (voice_config.resolve_call_rules), so a
    # bad value in the registry degrades to the defaults with a
    # warning instead of breaking routing or the driver.
    morning_time: str = ""
    quiet_start: str = ""
    quiet_end: str = ""
    urgent_limit: int | None = None
    followup_gap_hours: float | None = None
    followup_cap: int | None = None
    # WP29: the plan the owner chose in the setup wizard ("free",
    # "workpal", "team"). The web service's account store has carried
    # plan since WP28; the record reads it natively now. Records
    # written before WP29 have no plan key and load as "free".
    plan: str = "free"
    # WP82b-2b: an opaque tag for the web account that holds this business
    # (never the account id or email). Calling-in on a shared phone groups
    # only businesses on the same account: a phone typed into someone
    # else's account never joins, pauses or resets this one. Records
    # written before WP82b-2b have none and stand alone.
    account: str = ""
    # WP82c-4c: when the web last said this business's plan went live
    # (calls on) and when it last said the plan ended (calls off). The
    # newer stamp wins, so a late plan-end never undoes a re-subscribe.
    # Records written before WP82c-4c have neither and are allowed until
    # the web's first sync. The worker's own business ignores both.
    calls_on_at: float = 0.0
    calls_off_at: float = 0.0
    # WP82c-8: the owner's own number as the number WorkPal calls them from.
    # Written only by the worker (own_caller_id.py), after its own check of
    # the code Telnyx sent: {"verified": {number, verified_at, checked_at},
    # "pending": {number, started_at, method}} or {"lapsed_at": ...}.
    # Never read as ``caller_id``: only the "verified_own" branch uses it.
    own_caller_id: dict = field(default_factory=dict)

    @property
    def calls_allowed(self) -> bool:
        return float(self.calls_off_at or 0) <= float(self.calls_on_at or 0)

    @property
    def effective_caller_id(self) -> str:
        """The from-number for this business's outbound calls."""
        return self.caller_id or self.number

    def call_rules_section(self) -> dict[str, Any]:
        """The set call-rule fields, as a ``call_rules`` config section.

        Only fields the record actually carries are included, so an
        all-default record yields an empty section and
        resolve_call_rules returns the pure defaults.
        """
        section: dict[str, Any] = {}
        for key in (
            "morning_time",
            "quiet_start",
            "quiet_end",
            "urgent_limit",
            "followup_gap_hours",
            "followup_cap",
        ):
            value = getattr(self, key)
            if value is not None and value != "":
                section[key] = value
        return section

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "BusinessRecord":
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in data.items() if k in known})


class BusinessRegistry(Protocol):
    """The routing map, as an interface.

    Implementations: :class:`FileBusinessRegistry` here; a
    Supabase-backed one later, behind these same methods.
    """

    def by_number(self, number: str | None) -> BusinessRecord | None:
        """The business whose own number was dialled, or None."""
        ...

    def by_id(self, business_id: str | None) -> BusinessRecord | None:
        """The business with this id, or None."""
        ...

    def by_owner_phone(self, phone: str | None) -> BusinessRecord | None:
        """The business whose owner carries this phone, or None."""
        ...

    def all(self) -> list[BusinessRecord]:
        """Every registered business, in registration order."""
        ...

    def register(self, record: BusinessRecord) -> BusinessRecord:
        """Add a business, or replace the record with the same id."""
        ...

    def remove(self, business_id: str) -> bool:
        """Drop a business by id. True when one was removed."""
        ...


_LOCKS: dict[str, threading.RLock] = {}
_LOCKS_GUARD = threading.Lock()
_HELD = threading.local()


@contextlib.contextmanager
def file_lock(target: Path | str):
    """One writer at a time across threads and processes (WP82c-2).

    Locks ``<target>.lock``. Re-entrant within a thread, so a holder can
    call another writer of the same file without deadlocking itself.
    """
    lock_path = str(target) + ".lock"
    with _LOCKS_GUARD:
        rlock = _LOCKS.setdefault(lock_path, threading.RLock())
    with rlock:
        held = getattr(_HELD, "paths", None)
        if held is None:
            held = _HELD.paths = {}
        if held.get(lock_path):
            held[lock_path] += 1
            try:
                yield
            finally:
                held[lock_path] -= 1
            return
        Path(lock_path).parent.mkdir(parents=True, exist_ok=True)
        with open(lock_path, "a+b") as fh:
            if os.name == "nt":
                import msvcrt

                fh.seek(0)
                while True:
                    try:
                        msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)
                        break
                    except OSError as exc:
                        if exc.errno != errno.EDEADLK:
                            raise
            else:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            held[lock_path] = 1
            try:
                yield
            finally:
                held[lock_path] = 0
                if os.name == "nt":
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


class FileBusinessRegistry:
    """The registry as one JSON document under a central root.

    The file holds ``{"businesses": [record, ...]}`` and is rewritten
    whole on each change — the registry is small (one row per customer)
    and read far more often than written. Writes go to a temp file in
    the same directory and are renamed over the original, so a crash
    mid-write leaves the last good registry, never a torn one. A
    missing file is an empty registry; a malformed one raises, because
    routing on a half-read map would send calls to the wrong business.
    """

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)

    # -- storage ---------------------------------------------------------

    def _load(self) -> list[BusinessRecord]:
        if not self.path.exists():
            return []
        data = json.loads(self.path.read_text(encoding="utf-8"))
        rows = data.get("businesses") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            raise ValueError(
                f"business registry at {self.path} is malformed: "
                "expected a JSON object with a 'businesses' list"
            )
        return [BusinessRecord.from_dict(row) for row in rows]

    def _save(self, records: list[BusinessRecord]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"businesses": [r.to_dict() for r in records]}
        fd, tmp = tempfile.mkstemp(
            dir=str(self.path.parent), prefix=self.path.name + ".", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, indent=2)
                fh.write("\n")
            os.replace(tmp, self.path)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    # -- the interface -----------------------------------------------------

    def by_number(self, number: str | None) -> BusinessRecord | None:
        """The one business with this number; None when none or several
        (WP82c-carrier: a duplicated number is never guessed between)."""
        found = self.all_by_number(number)
        return found[0] if len(found) == 1 else None

    def all_by_number(self, number: str | None) -> list[BusinessRecord]:
        if not number:
            return []
        return [r for r in self._load() if r.number and numbers_match(number, r.number)]

    def by_id(self, business_id: str | None) -> BusinessRecord | None:
        if not business_id:
            return None
        for record in self._load():
            if record.business_id == business_id:
                return record
        return None

    def by_owner_phone(self, phone: str | None) -> BusinessRecord | None:
        if not phone:
            return None
        for record in self._load():
            if numbers_match(phone, record.owner_phone):
                return record
        return None

    def owners_sharing(self, phone: str | None) -> list[BusinessRecord]:
        """Every business whose owner carries this phone (WP82b).

        One owner with several businesses on one account registers the
        same mobile for each, so a phone alone can't say which business
        is meant. This is the one definition of "shared".
        """
        if not phone:
            return []
        return [r for r in self._load() if numbers_match(phone, r.owner_phone)]

    def only_owner_of(self, phone: str | None) -> BusinessRecord | None:
        """The business for this owner phone only when exactly one carries
        it; never a guess between several (WP82b)."""
        found = self.owners_sharing(phone)
        return found[0] if len(found) == 1 else None

    def all(self) -> list[BusinessRecord]:
        return self._load()

    def register(self, record: BusinessRecord) -> BusinessRecord:
        with file_lock(self.path):
            records = self._load()
            for i, existing in enumerate(records):
                if existing.business_id == record.business_id:
                    records[i] = record
                    break
            else:
                records.append(record)
            self._save(records)
        return record

    def remove(self, business_id: str) -> bool:
        with file_lock(self.path):
            records = self._load()
            kept = [r for r in records if r.business_id != business_id]
            if len(kept) == len(records):
                return False
            self._save(kept)
        return True


class RoutingLog:
    """The central append-only log of routing decisions (WP23).

    One JSONL file beside the registry. Its first job is the record of
    calls that reached NO business — a stranger dialling a number that
    is not in service, or a call whose dialed number could not be read
    — because those attempts touch no workspace and would otherwise
    leave no trace anywhere. Entries carry the dialed number and the
    caller's number as presented; they never carry business data.
    """

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)

    def append(
        self,
        kind: str,
        action: str,
        detail: str = "",
        *,
        at: datetime | None = None,
        **extra: Any,
    ) -> dict[str, Any]:
        entry = {
            "ts": (at or datetime.now(timezone.utc)).isoformat(),
            "kind": kind,
            "action": action,
            "detail": detail,
            **extra,
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")
        return entry

    def entries(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        return [
            json.loads(line)
            for line in self.path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]


def routing_log_for(registry_path: Path | str) -> RoutingLog:
    """The central routing log that sits beside a registry file."""
    return RoutingLog(Path(registry_path).parent / "routing-log.jsonl")
