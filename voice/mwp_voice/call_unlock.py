"""Calling in on a shared line: the keypad unlock's own record (WP82b-2b).

One owner with several businesses registers the same mobile for each, so
that phone's caller ID can't say which business, or even who, is calling.
With ``MWP_SHARED_LINE_PIN`` on, an inbound phone call on such a line opens
locked: nothing private until the owner types the business's call PIN on
the keypad.

This module keeps the wrong tries for that unlock. They are:

- keyed on the shared owner PHONE (a hash of its last ten digits, never the
  number), not on the business: businesses that share a phone often share a
  PIN (WP82a-3b "same PIN"), so a per-business count would multiply the
  guesses by the number of businesses;
- stored beside the business registry (one file for every business and
  every call, across processes, under a file lock), so hanging up and
  calling again never resets them;
- bounded: 5 wrong in 30 minutes pauses calling in for 30 minutes, and the
  third pause inside 24 hours holds it until the owner resets their PIN in
  the app (``reset_for_phone``);
- fail closed: a record that can't be read refuses every unlock.

A missing file is a clean record (this file is new and lives beside the
registry, never in a sealed workspace). A correct unlock clears only the
recent wrong tries here; it never touches the approval PIN's records.

Only the worker's keypad path calls :meth:`CallUnlockRecord.judge`. Speech,
a transcript, or a model tool can never unlock a call.
"""
from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import logging
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable

FLAG = "MWP_SHARED_LINE_PIN"
FILE_NAME = "call-unlock.json"
ALERT_FILE = "call_unlock_alert.json"

FAILURE_LIMIT = 5
WINDOW_SECONDS = 30 * 60
LOCK_SECONDS = 30 * 60
CEILING_PAUSES = 3
CEILING_WINDOW_SECONDS = 24 * 3600
CALL_TRY_LIMIT = 5

# The owner's open question (2026-12-14): does talking during the unlock step
# count as a wrong try? Built as "no" (speech can't unlock, and counting it
# would let anyone leaving a message pause calling in). One setting; the
# switch stays off until the owner answers.
UNLOCK_TALK_COUNTS = False

# The owner's open question: keypad PIN for every account ("all"), or only
# lines that two or more businesses share ("shared")? One setting.
SHARED_LINE_SCOPE = "shared"

_LOCK = threading.Lock()
logger = logging.getLogger(__name__)


def flag_on(env: Any = None) -> bool:
    env = os.environ if env is None else env
    return str(env.get(FLAG, "")).strip() == "1"


def phone_key(phone: str | None) -> str | None:
    digits = "".join(ch for ch in str(phone or "") if ch.isascii() and ch.isdigit())
    if len(digits) < 7:
        return None
    return hashlib.sha256(digits[-10:].encode("ascii")).hexdigest()[:24]


def talk_counts(final: bool, pending: bool, rule: bool | None = None) -> bool:
    """Whether one owner utterance during the unlock step is a wrong try."""
    rule = UNLOCK_TALK_COUNTS if rule is None else rule
    return bool(rule and final and pending)


def unlock_required(*, shared: bool, inbound_phone: bool, scope: str | None = None) -> bool:
    """Whether this call opens locked (the caller check's own rule)."""
    scope = SHARED_LINE_SCOPE if scope is None else scope
    if not inbound_phone:
        return False  # we rang the owner, or they are signed in to the app
    return scope == "all" or shared


@contextlib.contextmanager
def _locked(target: Path):
    target.parent.mkdir(parents=True, exist_ok=True)
    with _LOCK, open(str(target) + ".lock", "a+b") as fh:
        if os.name == "nt":
            import msvcrt

            fh.seek(0)
            while True:
                try:
                    msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)
                    break
                except OSError as exc:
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


class _Unreadable(Exception):
    pass


def _read(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise _Unreadable() from exc
    if not isinstance(data, dict):
        raise _Unreadable()
    return data


def _write(path: Path, data: dict) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


class CallUnlockRecord:
    """The wrong-try record for one shared owner phone."""

    def __init__(self, registry_path: str | Path, phone: str | None, *,
                 scope: str = "", clock: Callable[[], float] = time.time) -> None:
        self._path = Path(registry_path).parent / FILE_NAME
        key = phone_key(phone)
        # One record per phone AND account (security review): a phone typed
        # into another account is another record.
        self._key = f"{key}|{scope}" if key and scope else key
        self._clock = clock
        # After a wrong try: how many more the record allows before a pause.
        self.left = FAILURE_LIMIT

    def _entry(self, data: dict, now: float) -> dict:
        raw = data.get(self._key) if self._key else None
        entry = dict(raw) if isinstance(raw, dict) else {}
        entry["failures"] = [float(t) for t in entry.get("failures") or []
                             if isinstance(t, (int, float)) and float(t) > now - WINDOW_SECONDS]
        entry["pauses"] = [float(t) for t in entry.get("pauses") or []
                           if isinstance(t, (int, float))
                           and float(t) > now - CEILING_WINDOW_SECONDS]
        return entry

    @staticmethod
    def _state_of(entry: dict, now: float) -> str:
        if entry.get("held"):
            return "held"
        until = entry.get("locked_until")
        if isinstance(until, (int, float)) and now < float(until):
            return "locked"
        return "open"

    def state(self) -> str:
        """``open``, ``locked`` (30 minutes), ``held`` (until the app) or
        ``unreadable`` (refuse)."""
        if self._key is None:
            return "unreadable"
        now = self._clock()
        try:
            with _locked(self._path):
                return self._state_of(self._entry(_read(self._path), now), now)
        except (_Unreadable, OSError):
            return "unreadable"

    def judge(self, digits: str | None, verify: Callable[[str], bool]) -> str:
        """Judge one keypad entry: ``ok``, ``wrong``, ``locked``, ``held``,
        ``unreadable``. ``verify`` checks the digits against the business's
        own PIN; it is called only while the record is open."""
        if self._key is None:
            return "unreadable"
        now = self._clock()
        try:
            with _locked(self._path):
                data = _read(self._path)
                entry = self._entry(data, now)
                state = self._state_of(entry, now)
                if state != "open":
                    return state
                ok = (isinstance(digits, str) and digits.isascii() and digits.isdigit()
                      and 6 <= len(digits) <= 12 and bool(verify(digits)))
                if ok:
                    entry["failures"] = []
                    entry.pop("locked_until", None)
                    data[self._key] = entry
                    _write(self._path, data)
                    return "ok"
                entry["failures"].append(now)
                self.left = max(FAILURE_LIMIT - len(entry["failures"]), 0)
                result = "wrong"
                if len(entry["failures"]) >= FAILURE_LIMIT:
                    entry["failures"] = []
                    entry["pauses"].append(now)
                    entry["locked_until"] = now + LOCK_SECONDS
                    result = "locked"
                    if len(entry["pauses"]) >= CEILING_PAUSES:
                        entry["held"] = True
                        result = "held"
                data[self._key] = entry
                _write(self._path, data)
                return result
        except (_Unreadable, OSError):
            return "unreadable"

    def count_talk(self) -> str:
        """One utterance counted as a wrong try (only if the owner rules so)."""
        return self.judge("", lambda _d: False)

    def reset(self) -> None:
        """The owner signed in again and reset their PIN: start clean. A
        record that can't be read is replaced, since the reset is the proof."""
        if self._key is None:
            return
        with _locked(self._path):
            try:
                data = _read(self._path)
            except _Unreadable:
                data = {}
            data.pop(self._key, None)
            _write(self._path, data)


def write_alert(workspace_root: str | Path, state: str, business_name: str,
                now: float | None = None) -> None:
    """Tell the owner in their brief: calling in is paused (no number)."""
    now = time.time() if now is None else now
    target = Path(workspace_root) / ALERT_FILE
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        _write(target, {"state": state, "business_name": business_name, "at": now})
    except OSError:
        pass


def read_alert(workspace_root: str | Path) -> dict | None:
    try:
        data = _read(Path(workspace_root) / ALERT_FILE)
    except _Unreadable:
        return None
    if not data:
        return None
    if data.get("state") == "locked" and float(data.get("at") or 0) + LOCK_SECONDS < time.time():
        return None
    return data


def clear_alert(workspace_root: str | Path) -> None:
    with contextlib.suppress(OSError):
        (Path(workspace_root) / ALERT_FILE).unlink()


def alert_line(alert: dict | None) -> str | None:
    if not alert:
        return None
    if alert.get("state") == "held":
        return ("Calling in is off after repeated wrong call PINs. Reset your PIN in "
                "the app to turn it back on")
    return ("Calling in is paused for 30 minutes after 5 wrong call PINs. If that "
            "wasn't you, reset your PIN in the app")


def scope_of(business: Any) -> str:
    """The record scope: the business's account, or the business alone."""
    account = str(getattr(business, "account", "") or "")
    return account or f"biz-{getattr(business, 'business_id', '')}"


def group_for(registry: Any, business: Any) -> list:
    """The businesses that share this phone ON THE SAME ACCOUNT (this one
    included). A business with no account tag stands alone."""
    account = str(getattr(business, "account", "") or "")
    if not account or registry is None:
        return [business]
    try:
        found = [r for r in registry.owners_sharing(business.owner_phone)
                 if str(getattr(r, "account", "") or "") == account]
    except Exception:  # noqa: BLE001 - a registry that can't be read: alone
        return [business]
    if not any(getattr(r, "business_id", None) == business.business_id for r in found):
        found.insert(0, business)
    return found


def reset_for_workspace(registry_path: str | Path | None, workspace_root: str | Path) -> bool:
    """The app's PIN reset for this workspace's business also clears calling
    in, for this account's group only. False when it couldn't (logged)."""
    clear_alert(workspace_root)
    if not registry_path:
        return True
    try:
        from .business_registry import FileBusinessRegistry

        registry = FileBusinessRegistry(registry_path)
        own = None
        for record in registry.all():
            if _same(record.workspace_root, workspace_root):
                own = record
                break
        if own is None:
            return True
        CallUnlockRecord(registry_path, own.owner_phone, scope=scope_of(own)).reset()
        for other in group_for(registry, own):
            clear_alert(other.workspace_root)
        return True
    except Exception:  # noqa: BLE001 - never fails the PIN reset; logged
        logger.warning("calling-in reset failed for a workspace")
        return False


_DIGIT_RUN = re.compile(r"\d(?:[\s.\-]*\d){5,}")


def scrub_digits(text: str) -> str:
    """A message left on a locked call never keeps a run of 6+ digits: it may
    be a PIN said aloud (security review)."""
    return _DIGIT_RUN.sub("[number removed]", str(text or ""))


# -- one locked call --------------------------------------------------------

REMINDER_SECONDS = 10.0
REMINDER_LINE = "Type your call PIN, then press pound. Or tell me your message."
WRONG_LINE = "That PIN didn't match. Try again."
LAST_TRY_LINE = "That PIN didn't match. One more try."
UNREADABLE_LINE = ("I can't check call PINs right now, so I can't share business "
                   "details on this call. I can take a message instead.")
CALL_CAP_LINE = "That's too many tries for this call. I can take a message instead."
# The unlock's step id: never an action id, so a keypad entry for the unlock
# can never complete an approval, and an approval's digits can never unlock.
UNLOCK_STEP = "call-unlock:"


def opening_line(assistant_name: str, business_name: str) -> str:
    """The locked call's first words: who is answering, nothing private."""
    return (f"Hello, this is {assistant_name} from {business_name}. If you're the "
            "owner, type your call PIN, then press pound. Otherwise, I can take a "
            "message.")


def paused_line(business_name: str, held: bool = False) -> str:
    if held:
        return (f"Calling in is paused for {business_name} after too many tries. "
                "Reset your PIN in the app to turn it back on. I can take a message "
                "instead.")
    return (f"Calling in is paused for {business_name} after too many tries. "
            "Try again later, or reset your PIN in the app. I can take a message "
            "instead.")


def unlocked_line(owner_name: str, business_name: str) -> str:
    return f"Thanks, {owner_name}. This is your {business_name} brief."


class CallUnlockSession:
    """The keypad unlock for one locked call (worker code only).

    ``verify`` checks keypad digits against this business's own PIN and
    records nothing; ``gate_refuses`` is True while the approval PIN's own
    record is unreadable or its account lock is running, and then nothing
    unlocks. Each keypad entry is judged by the shared-phone record, so
    tries persist across calls; one call also stops after
    ``CALL_TRY_LIMIT`` tries.
    """

    def __init__(self, record: CallUnlockRecord, verify: Callable[[str], bool], *,
                 owner_name: str, business_name: str,
                 workspace_root: str | Path | None = None,
                 gate_refuses: Callable[[], bool] = lambda: False,
                 alert_roots: list | None = None) -> None:
        self._record = record
        self._verify = verify
        self._gate_refuses = gate_refuses
        self.owner_name = owner_name
        self.business_name = business_name
        self._root = workspace_root
        # Every business on the shared phone is paused together, so each
        # one's brief says so (not only the business that took the call).
        roots = list(alert_roots or [])
        if workspace_root is not None and not any(_same(workspace_root, r) for r in roots):
            roots.insert(0, workspace_root)
        self._alert_roots = roots
        self.pending = True
        self.tries = 0
        self.paused = False

    def opening_state(self) -> str | None:
        """The paused line when calling in is already paused, else None."""
        state = self._record.state()
        if state in ("locked", "held"):
            self.paused = True
            return paused_line(self.business_name, held=state == "held")
        if state == "unreadable":
            self.paused = True
            return UNREADABLE_LINE
        return None

    def enter(self, digits: str | None) -> tuple[str, str | None]:
        """Judge one keypad entry. Returns (outcome, line to say)."""
        if not self.pending:
            return "done", None
        if self.tries >= CALL_TRY_LIMIT:
            return "paused", CALL_CAP_LINE
        if self.paused:
            state = self._record.state()
            if state == "unreadable":
                return "unreadable", UNREADABLE_LINE
            return "paused", paused_line(self.business_name, held=state == "held")
        if self._gate_refuses():
            self.paused = True
            return "unreadable", UNREADABLE_LINE
        result = self._record.judge(digits, self._verify)
        if result == "ok":
            self.pending = False
            return "ok", unlocked_line(self.owner_name, self.business_name)
        if result == "wrong":
            self.tries += 1
            call_left = CALL_TRY_LIMIT - self.tries
            if call_left <= 0:
                return "paused", CALL_CAP_LINE
            left = min(call_left, getattr(self._record, "left", call_left))
            return "wrong", LAST_TRY_LINE if left == 1 else WRONG_LINE
        self.paused = True
        if result in ("locked", "held"):
            self._alert(result)
            return result, paused_line(self.business_name, held=result == "held")
        return "unreadable", UNREADABLE_LINE

    def heard_talk(self, final: bool) -> None:
        """One utterance during the unlock step (a try only if the owner rules so)."""
        if talk_counts(final, self.pending) and not self.paused:
            result = self._record.count_talk()
            if result in ("locked", "held"):
                self.paused = True
                self._alert(result)

    def _alert(self, state: str) -> None:
        for root in self._alert_roots:
            write_alert(root, state, self.business_name)


def active(env: Any = None, *, multi_business: bool, registry_mode: bool) -> bool:
    """The switch takes effect only with multi-business on, in registry mode."""
    return flag_on(env) and multi_business and registry_mode


def startup_warning(env: Any = None, *, multi_business: bool,
                    registry_mode: bool) -> str | None:
    """One line at worker start when the switch is set but can't apply."""
    if not flag_on(env):
        return None
    if not multi_business:
        return (f"{FLAG}=1 is ignored: it needs MWP_MULTI_BUSINESS=1. Calls open "
                "as they do today.")
    if not registry_mode:
        return (f"{FLAG}=1 is ignored: it needs MWP_BUSINESS_REGISTRY. Calls open "
                "as they do today.")
    return None


def build_session(*, registry_path: str | Path | None, registry: Any, business: Any,
                  pin_gate: Any, owner_name: str, business_name: str, keypad: bool,
                  scope: str | None = None) -> tuple[bool, "CallUnlockSession | None"]:
    """For an inbound phone call already routed to one business.

    Returns (locked, session). ``locked`` False: the call opens as today.
    ``locked`` True with no session: the call opens in plain limited mode
    (no call PIN set, or no keypad), today's words. Otherwise the session
    runs the keypad unlock.
    """
    group = group_for(registry, business)
    if not unlock_required(shared=len(group) >= 2, inbound_phone=True, scope=scope):
        return False, None
    configured = bool(getattr(pin_gate, "configured", False))
    if not (registry_path and keypad and configured):
        return True, None
    record = CallUnlockRecord(registry_path, business.owner_phone, scope=scope_of(business))

    def _refuses() -> bool:
        if getattr(pin_gate, "store_unreadable", False):
            return True
        locked = getattr(pin_gate, "account_locked", None)
        return bool(locked()) if callable(locked) else False

    return True, CallUnlockSession(record, pin_gate.matches_for_call_unlock,
                                   owner_name=owner_name, business_name=business_name,
                                   workspace_root=business.workspace_root,
                                   gate_refuses=_refuses,
                                   alert_roots=[r.workspace_root for r in group])


def for_call(*, in_app: bool, is_outbound: bool, business: Any, registry: Any,
             registry_path: Any, multi_business: bool, pin_gate: Any, owner_name: str,
             business_name: str, keypad: bool, caller_verified: bool,
             env: Any = None) -> tuple[bool, "CallUnlockSession | None", str | None]:
    """The worker's one decision for a call: (caller_verified, session, the
    paused line to say first). A locked call is never verified by caller ID."""
    if (in_app or is_outbound or business is None or registry is None
            or not active(env, multi_business=multi_business, registry_mode=True)):
        return caller_verified, None, None
    locked, session = build_session(
        registry_path=registry_path, registry=registry, business=business,
        pin_gate=pin_gate, owner_name=owner_name, business_name=business_name,
        keypad=keypad)
    if not locked:
        return caller_verified, None, None
    paused = session.opening_state() if session is not None else None
    return False, session, paused


def keypad_route(session: "CallUnlockSession | None", step: Any) -> str | None:
    """While the call is locked, every keypad press belongs to the unlock
    (its own step id), never to an approval; None once it is open."""
    if session is not None and session.pending:
        return UNLOCK_STEP
    return None


def _same(a: Any, b: Any) -> bool:
    try:
        return Path(a).resolve() == Path(b).resolve()
    except (OSError, TypeError, ValueError):
        return False
