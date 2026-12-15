#!/usr/bin/env python3
"""The call PIN gate: one more proof for critical approvals (WP19).

The product's hard rule is unchanged: nothing leaves the business without
the owner's yes, and only the ApprovalGateway can sign that yes. This
module sits *inside* that rule, never instead of it. For a **critical**
approval — one whose execution sends something outside the business or
changes external state through the bridge — a clear yes alone is not
enough: the owner must also type their PIN on the phone keypad, and
the decision is handed to the gateway only after the PIN verifies.

Critical means the foundation's own risk level ``high``
(:mod:`action_risk`): sends, deletes, cancels, payments marked paid, the
spend envelope. Medium and low items keep the plain clear-yes path.

The PIN itself is never stored, logged, or printed anywhere:

* Configuration holds only a salted hash (PBKDF2-HMAC-SHA256), resolved
  from ``MWP_OWNER_PIN_HASH`` by :func:`voice_config.resolve_owner_pin_hash`.
  ``python -m mwp_voice.pin_gate`` sets one: it prompts without echo and
  prints only the hash line for the worker's environment.
* Verification recomputes the hash of what was heard and compares in
  constant time. Attempt records carry counts only — a guessed PIN is
  still a PIN and is never written down.

Behaviour, deliberately explicit:

* PIN configured + critical item: after the clear yes, the owner is
  asked to type the PIN on the phone keypad. Three failed attempts
  (a wrong PIN, or words with no PIN digits in them) hold the
  approval: nothing is signed, the item stays in ``requested``, and
  the hold is audit-logged.
* No PIN configured: the gate can verify nothing, so a call cannot
  approve a critical item at all (WP40): the call paths refuse and
  point the owner at the app, where they are signed in, and the
  refusal is audit-logged (``pin_not_configured_refused``). The app
  path itself proceeds after its read-back attestation and records
  ``pin_not_configured`` through :meth:`PinGate.record_unconfigured_critical`,
  so the gap is on the record rather than silent.
* Attempt counts are per action, and a decline or a hold does not reset
  them: cycling yes/no cannot buy fresh guesses.

WP22 hardening:

* Attempt counts persist across calls when the gate is given a store
  (the worker's real-workspace gate stores them in a counts-only JSON
  file in the workspace, via the bridge). An item whose attempts were
  already exhausted when a call *starts* is locked for that call: the
  PIN step does not open for it until the owner clears the hold by
  handling the action in the queue (any state other than ``requested``
  clears it — see :meth:`PinGate.is_locked` and :meth:`PinGate.clear`).
  A hold reached during the call itself keeps WP19's behaviour: the
  owner may still complete with the correct PIN on that same call
  after a fresh read-back, because the counter was not reset, only
  continued.
* A PIN is at least 6 digits when set (the CLI enforces it).
* The PIN can be entered on the phone keypad: the LiveKit stack in
  this repo receives SIP DTMF (the room's ``sip_dtmf_received``
  event), so the worker feeds keypad digits to
  :class:`DtmfPinBuffer` and judges them with
  :meth:`PinGate.check_digits` — the digits never become speech, never
  enter a transcript, and are never logged.

WP40 leftovers (the last of the audit's PIN findings):

* Keypad only. A spoken PIN never verifies: speech passes through
  the model and lands in the transcript, so digits said aloud would
  leak even as they were checked. :meth:`PinGate.check` — the spoken
  judge — therefore never returns verified; it counts the utterance
  as a failed attempt (spoken guessing still burns the counters) and
  flags it ``spoken_refused``, identically whether the digits were
  right or wrong, so the refusal can never become an oracle for the
  PIN. Only :meth:`PinGate.check_digits` can verify. A call with no
  keypad (an in-app call) has no channel that may carry a PIN, so
  its critical approvals are refused and pointed at the app too.
* An account-wide failure limit sits beside the per-action one:
  ``account_limit`` failed attempts (spoken or keypad, any action)
  inside a rolling ``account_window`` lock ALL call PIN approvals
  for ``account_cooldown``. Tripping the limit records
  ``pin_account_locked`` once per lock episode — the owner alert:
  it rides the same audit road as every other PIN event, and the
  morning brief's health section surfaces a live lock from the
  account state file. A verified PIN clears the failure history.
* The account state lives with the attempt counts: a timestamps-
  only JSON file (``pin_account.json``, via
  :class:`JsonFilePinAccountStore`) when a store is supplied, in
  memory otherwise. Failure timestamps are kept only inside the
  rolling window; no digits, ever.

Audit records go through an injected callable (the worker wires it to
``VoiceBridge.note_pin_audit``); with no callable they are skipped, so
the gate is usable and testable without the foundation present.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import re
import threading
import time
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any, Callable, Protocol, Sequence

# The foundation risk level that makes an approval critical. Kept as a
# named constant so the mapping is one obvious line: action_risk rates
# sends, deletes, cancels and paid-state changes "high" precisely
# because they reach outside the business.
CRITICAL_RISK_LEVEL = "high"

MAX_PIN_ATTEMPTS = 3

# WP51: one lock for every gate's read-judge-save in this process. The
# phone gate (built once per call) and the app door (a fresh gate per
# request) live in the same worker process and share the same store
# files; without this, one gate's save of its stale in-memory copy
# could wipe failures the other just recorded.
_STORE_LOCK = threading.RLock()

# WP79e-1b-2b: the PIN attempt record fails closed. A store file that
# exists but can't be read, or holds anything but the exact shape, is
# unreadable; so is a missing file once the record has been sealed.
# While unreadable, nothing is judged and nothing is written, until the
# owner resets their PIN after signing in again.
SEAL_NAME = "pin_store.json"
ATTEMPTS_NAME = "pin_attempts.json"
ACCOUNT_NAME = "pin_account.json"

# What the owner hears and sees (product manager, WP79e-1b-2b). Never the
# account-lock words: this pause doesn't clear on its own.
STORE_PAUSED_CALL = ("PIN approvals are paused to keep your account safe. It's not something "
                     "you did. This one stays in your queue, unsent. To turn approvals back "
                     "on, open Settings in the app and tap Forgot your PIN.")
STORE_PAUSED_BATCH = ("PIN approvals are paused to keep your account safe. It's not something "
                      "you did. Nothing has gone out. To turn them back on, open Settings in "
                      "the app and tap Forgot your PIN.")
STORE_PAUSED_TOOL = ("Action {id} cannot be approved right now: call PIN approvals are paused "
                     "for safety until the owner resets their PIN in the app. It is still "
                     "waiting, unsent.")
STORE_PAUSED_BRIEF = ("System health: needs attention (call PIN approvals are paused for "
                      "safety until you reset your PIN in the app).")
STORE_PAUSED_PANEL = ("Call PIN approvals are paused for safety. Open Settings and tap Forgot "
                      "your PIN to turn them back on.")
STORE_PAUSED_SPOKEN = ("Call PIN approvals are paused for safety. To turn them back on, open "
                       "Settings in the app and tap Forgot your PIN.")


class PinStoreUnreadable(RuntimeError):
    """The PIN attempt record can't be trusted: judge nothing, write nothing."""


_MISSING = object()


def _no_constant(_name: str) -> Any:
    raise ValueError("NaN and Infinity are not valid here")


def _read_json(path: Path) -> Any:
    """The parsed file, or ``_MISSING`` when there is no file at all."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return _MISSING
    except OSError as exc:
        raise PinStoreUnreadable(f"{path.name} unreadable ({type(exc).__name__})") from None
    try:
        return json.loads(text, parse_constant=_no_constant)
    except ValueError:
        raise PinStoreUnreadable(f"{path.name} is not valid JSON") from None


def _finite(value: Any) -> bool:
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(float(value)))


def store_sealed(directory: Path | str) -> bool:
    """Whether this workspace's PIN record has been written since WP79e-1b-2b.

    Once sealed, a missing store file is unreadable, not clean. A seal
    that exists but isn't a valid seal is itself unreadable."""
    data = _read_json(Path(directory) / SEAL_NAME)
    if data is _MISSING:
        return False
    if not isinstance(data, dict) or type(data.get("v")) is not int or data.get("v") != 1:
        raise PinStoreUnreadable(f"{SEAL_NAME} is not a valid seal")
    return True


def _write_atomic(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)

# WP51: the audit subject of a PIN change. A change is not a queued
# action, so its records carry this fixed subject instead of an ID.
PIN_CHANGE_SUBJECT = "owner-pin-change"

# WP40: the account-wide failure limit. Five failed PIN attempts
# (any action, spoken or keypad) inside one rolling hour lock call
# PIN approvals for thirty minutes. The workspace's call_rules can
# set all three (``pin_failure_limit``, ``pin_failure_window_minutes``
# and ``pin_lockout_minutes``, resolved by
# voice_config.resolve_call_rules and handed in by the bridge);
# these are the defaults when it does not.
DEFAULT_PIN_FAILURE_LIMIT = 5
DEFAULT_PIN_FAILURE_WINDOW = timedelta(hours=1)
DEFAULT_PIN_LOCKOUT_COOLDOWN = timedelta(minutes=30)

# A PIN is at least this many digits when set (enforced by the CLI
# below). Four digits was the WP19 floor; six is the WP22 floor.
MIN_PIN_LENGTH = 6

_HASH_SCHEME = "pbkdf2_sha256"
_HASH_ITERATIONS = 200_000
_SALT_BYTES = 16

# Spoken digits: STT returns words as often as figures ("four eight one
# five"), and zero is as often "oh" as "zero" on a phone call.
_NUMBER_WORDS = {
    "zero": "0",
    "oh": "0",
    "one": "1",
    "two": "2",
    "three": "3",
    "four": "4",
    "five": "5",
    "six": "6",
    "seven": "7",
    "eight": "8",
    "nine": "9",
}

AuditFn = Callable[[str, str, str], None]  # (action_id, status, detail)


def is_critical_risk(risk_level: str | None) -> bool:
    """True when a foundation risk level makes an approval critical."""
    return risk_level == CRITICAL_RISK_LEVEL


def hash_pin(pin: str, *, salt: bytes | None = None) -> str:
    """The stored form of a PIN: scheme, iterations, salt, digest.

    The plaintext PIN goes in; only this string is ever kept. A fresh
    random salt per PIN means two owners with the same PIN store
    different strings, and the string alone cannot be reversed.
    """
    salt = os.urandom(_SALT_BYTES) if salt is None else salt
    digest = hashlib.pbkdf2_hmac(
        "sha256", pin.encode("utf-8"), salt, _HASH_ITERATIONS
    )
    return f"{_HASH_SCHEME}${_HASH_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_pin_hash(stored: str | None, pin: str) -> bool:
    """Constant-time check of a candidate PIN against the stored hash.

    A malformed stored value is simply False: a broken configuration
    must fail closed on a live call, never raise and never pass.
    """
    if not stored or not pin:
        return False
    try:
        scheme, iterations, salt_hex, digest_hex = stored.split("$")
        if scheme != _HASH_SCHEME:
            return False
        candidate = hashlib.pbkdf2_hmac(
            "sha256",
            pin.encode("utf-8"),
            bytes.fromhex(salt_hex),
            int(iterations),
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(candidate.hex(), digest_hex)


def normalise_spoken_pin(text: str) -> str | None:
    """The digit string in a spoken PIN utterance, or None if there is none.

    Accepts digit characters ("4815", "4 8 1 5", "4, 8, 1, 5") and number
    words ("four eight one five", mixed with digits). Every token must be
    a digit run or a number word; one stray word ("my pin is ...") makes
    the whole utterance not-a-PIN, which the gate counts as a failed
    attempt rather than guessing at which words were the PIN.
    """
    cleaned = re.sub(r"[.,!?;:'\"-]+", " ", text.strip().lower())
    digits: list[str] = []
    for token in cleaned.split():
        if token.isdigit():
            digits.append(token)
        elif token in _NUMBER_WORDS:
            digits.append(_NUMBER_WORDS[token])
        else:
            return None
    joined = "".join(digits)
    return joined or None


class PinAttemptStore(Protocol):
    """Where attempt counts live between calls: counts only, never digits."""

    def load(self) -> dict[str, int]: ...

    def save(self, counts: dict[str, int]) -> None: ...


class JsonFilePinAttemptStore:
    """Attempt counts in a JSON file in the workspace (WP22).

    The file maps action id to failed-attempt count — nothing else.
    It fails closed (WP79e-1b-2b): a file that can't be read, isn't a
    JSON object, or holds anything but whole counts of 0 or more raises
    :class:`PinStoreUnreadable`, and so does a missing file once the
    record is sealed. Only a missing file in an unsealed workspace (new,
    or not yet written since this change) reads as no attempts. Writes
    are atomic (tmp + replace) so a crashed call cannot leave a torn file.
    """

    def __init__(self, path: Path | str) -> None:
        self._path = Path(path)

    @property
    def path(self) -> Path:
        return self._path

    def load(self) -> dict[str, int]:
        sealed = store_sealed(self._path.parent)       # a bad seal is unreadable too
        data = _read_json(self._path)
        if data is _MISSING:
            if sealed:
                raise PinStoreUnreadable(f"{self._path.name} is missing")
            return {}
        if not isinstance(data, dict):
            raise PinStoreUnreadable(f"{self._path.name} is not an object")
        counts: dict[str, int] = {}
        for key, value in data.items():
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise PinStoreUnreadable(f"{self._path.name} holds a bad count")
            counts[str(key)] = value
        return counts

    def save(self, counts: dict[str, int]) -> None:
        _write_atomic(self._path, counts)


class PinAccountStore(Protocol):
    """Where the account-wide PIN failure state lives: timestamps only."""

    def load(self) -> dict[str, Any]: ...

    def save(self, state: dict[str, Any]) -> None: ...


def _empty_account_state() -> dict[str, Any]:
    """A clean account state: no failures, no lock, no alert sent."""
    return {"failures": [], "locked_until": None, "alert_recorded": False}


class JsonFilePinAccountStore:
    """The account-wide PIN failure state in a JSON file (WP40).

    The file holds failed-attempt timestamps (epoch seconds; the
    gate prunes them to the rolling window), the current lock's end
    when locked, and whether this lock episode's alert was already
    recorded — never digits, never PIN candidates. It fails closed
    exactly like the attempt-counts file beside it (WP79e-1b-2b):
    ``failures`` must be a list of finite numbers and ``locked_until``
    None or a finite number. Writes are atomic (tmp + replace).
    """

    def __init__(self, path: Path | str) -> None:
        self._path = Path(path)

    @property
    def path(self) -> Path:
        return self._path

    def load(self) -> dict[str, Any]:
        sealed = store_sealed(self._path.parent)       # a bad seal is unreadable too
        data = _read_json(self._path)
        if data is _MISSING:
            if sealed:
                raise PinStoreUnreadable(f"{self._path.name} is missing")
            return _empty_account_state()
        if not isinstance(data, dict):
            raise PinStoreUnreadable(f"{self._path.name} is not an object")
        raw_failures = data.get("failures")
        if not isinstance(raw_failures, list) or not all(_finite(v) for v in raw_failures):
            raise PinStoreUnreadable(f"{self._path.name} has bad failure times")
        failures = [float(v) for v in raw_failures]
        locked_until = data.get("locked_until")
        if locked_until is not None:
            if not _finite(locked_until):
                raise PinStoreUnreadable(f"{self._path.name} has a bad lock time")
            locked_until = float(locked_until)
        return {
            "failures": failures,
            "locked_until": locked_until,
            "alert_recorded": bool(data.get("alert_recorded")),
        }

    def save(self, state: dict[str, Any]) -> None:
        _write_atomic(self._path, state)


def pin_store_state(path: Path | str, *, now: float | None = None) -> str:
    """"ok", "locked" (a live account lock) or "unreadable" (WP79e-1b-2b).

    ``path`` is the account state file; its sibling attempt file and seal
    are checked too. Any error reading them is "unreadable": the morning
    brief must never call a record it can't read healthy."""
    path = Path(path)
    try:
        account = JsonFilePinAccountStore(path).load()
        JsonFilePinAttemptStore(path.parent / ATTEMPTS_NAME).load()
    except Exception:  # noqa: BLE001 - fails closed
        return "unreadable"
    locked_until = account.get("locked_until")
    if isinstance(locked_until, (int, float)) and float(locked_until) > (
            time.time() if now is None else now):
        return "locked"
    return "ok"


def account_lock_active(path: Path | str, *, now: float | None = None) -> bool:
    """Whether call PIN approvals are paused: a live account lock, or a
    PIN record that can't be read (WP79e-1b-2b fails closed).

    The morning brief's health section reads the gate's state file
    through here, so the file's shape stays owned by this module.
    """
    return pin_store_state(path, now=now) != "ok"


class DtmfPinBuffer:
    """Keypad digits for one PIN entry (WP22).

    The worker feeds each ``sip_dtmf_received`` digit here while a PIN
    step is pending. ``#`` submits the buffered digits (returned from
    :meth:`feed`); ``*`` clears them; anything that is not a digit,
    ``#`` or ``*`` is ignored. The buffer is the only place keypad
    digits exist, and it is never logged or transcribed.
    """

    MAX_DIGITS = 12

    def __init__(self) -> None:
        self._digits: list[str] = []

    def feed(self, digit: str) -> str | None:
        """One keypad press; the submitted PIN on ``#``, else None."""
        if digit == "#":
            submitted = "".join(self._digits)
            self._digits = []
            return submitted or None
        if digit == "*":
            self._digits = []
            return None
        if digit.isdigit() and len(digit) == 1:
            if len(self._digits) < self.MAX_DIGITS:
                self._digits.append(digit)
        return None

    def reset(self) -> None:
        self._digits = []

    @property
    def pending(self) -> str:
        """The digits buffered so far (test/inspection only)."""
        return "".join(self._digits)


@dataclass(frozen=True)
class PinCheck:
    """The outcome of one PIN utterance against one action."""

    verified: bool
    held: bool  # attempts exhausted: the approval is held, not signed
    heard_digits: bool  # the utterance carried PIN digits at all
    attempts_left: int
    # WP40: the attempt was spoken, so it was refused without ever
    # being judged against the hash (keypad entry only verifies).
    spoken_refused: bool = False
    # WP40: the hold comes from the account-wide failure lock, not
    # from this action's own attempts.
    account_locked: bool = False
    # WP79e-1b-2b: the PIN record couldn't be read, so nothing was judged.
    # Always comes with held and account_locked; doors pick their words
    # from this first (the account-lock words would be untrue).
    store_unreadable: bool = False


class PinGate:
    """PIN state for critical approvals: configuration, attempts, audit.

    Constructed by the call's owner channel (the worker; the mock driver
    in tests) with the stored hash — or None, the not-configured pilot
    path. The conversation layers ask; this gate answers and remembers.

    Attempts live in memory for the call and, when a ``store`` is
    supplied (the real workspace's counts file, WP22), across calls.
    The gate also remembers, per action, whether the attempts were
    already exhausted when this call first touched the action — the
    arrival snapshot behind :meth:`is_locked`.
    """

    def __init__(
        self,
        stored_hash: str | None,
        *,
        audit: AuditFn | None = None,
        max_attempts: int = MAX_PIN_ATTEMPTS,
        store: PinAttemptStore | None = None,
        account_store: PinAccountStore | None = None,
        account_limit: int = DEFAULT_PIN_FAILURE_LIMIT,
        account_window: timedelta = DEFAULT_PIN_FAILURE_WINDOW,
        account_cooldown: timedelta = DEFAULT_PIN_LOCKOUT_COOLDOWN,
        now_fn: Callable[[], float] | None = None,
    ) -> None:
        self._stored_hash = stored_hash or None
        self._audit = audit
        self._max_attempts = max_attempts
        self._store = store
        self._store_bad = False
        self._bad_recorded = False
        self._attempts: dict[str, int] = {}
        self._held_on_arrival: dict[str, bool] = {}
        # The account-wide failure limit (WP40): state beside the
        # per-action counts, persisted when a store is supplied.
        self._account_store = account_store
        self._account_limit = max(int(account_limit), 1)
        self._account_window_seconds = max(account_window.total_seconds(), 0.0)
        self._account_cooldown_seconds = max(account_cooldown.total_seconds(), 0.0)
        self._now_fn = now_fn or time.time
        self._account: dict[str, Any] = _empty_account_state()
        # Never crashes call setup or an app request: an unreadable
        # record is a paused gate, not an error (WP79e-1b-2b).
        with _STORE_LOCK:
            self._refresh()

    @property
    def store_unreadable(self) -> bool:
        """True while the PIN record can't be read: nothing is judged."""
        return self._store_bad

    def _unreadable_check(self, digits: str | None = None, spoken: bool = False) -> PinCheck:
        return PinCheck(verified=False, held=True, heard_digits=digits is not None,
                        attempts_left=0, spoken_refused=spoken, account_locked=True,
                        store_unreadable=True)

    def matches_for_call_unlock(self, digits: str) -> bool:
        """Whether keypad digits match this PIN, recording nothing (WP82b-2b).

        Only the shared-line unlock uses this: its wrong tries are counted
        by its own record (call_unlock), keyed on the shared phone, so a
        stranger faking the owner's number can never pause app approvals,
        and a correct unlock never clears an approval's held attempts.
        """
        if self._store_bad or self._stored_hash is None:
            return False
        if not (isinstance(digits, str) and digits.isascii() and digits.isdigit()):
            return False
        return verify_pin_hash(self._stored_hash, digits)

    @property
    def configured(self) -> bool:
        """True when the owner has set a PIN (a stored hash exists)."""
        return self._stored_hash is not None

    def begin(self, action_id: str) -> None:
        """Record that a critical approval is now waiting on its PIN.

        Attempts are deliberately NOT reset here: a fresh clear yes for
        the same action later in the call does not buy fresh guesses.
        """
        self._snapshot(action_id)
        self._record(action_id, "pin_requested", "critical approval: PIN asked")

    def check(self, action_id: str, spoken_text: str) -> PinCheck:
        """Judge one spoken PIN utterance for one action (WP40).

        A spoken PIN never verifies: speech passes through the model
        and the transcript, so the digits would leak even as they
        were checked. The utterance is counted as a failed attempt —
        spoken guessing still burns the per-action and account-wide
        counters — and flagged ``spoken_refused``, identically
        whether the digits were right or wrong, so the refusal can
        never become an oracle for the PIN. Only keypad entry
        (:meth:`check_digits`) can verify.
        """
        return self._judge(
            action_id, normalise_spoken_pin(spoken_text), spoken=True
        )

    def check_digits(self, action_id: str, digits: str) -> PinCheck:
        """Judge an exact digit string (keypad entry, WP22).

        Keypad digits never pass through speech normalisation — there
        are no words to mis-hear — and they are never written anywhere:
        the judge records counts only, exactly as for spoken attempts.
        This is the only judge that can verify (WP40).
        """
        return self._judge(
            action_id, digits if digits and digits.isdigit() else None, spoken=False
        )

    def account_locked(self) -> bool:
        """True while the account-wide failure lock (WP40) is running.

        An expired lock clears itself here: the failure history and
        the alert flag reset with it, so the next episode starts
        clean and alerts again.
        """
        if self._store_bad:
            return True
        locked_until = self._account.get("locked_until")
        if locked_until is None:
            return False
        if self._now_fn() < float(locked_until):
            return True
        # Expired: cleared from the files' current state, never from this
        # gate's memory (WP79e-1b-2b), so a stale gate can't heal a bad one.
        with _STORE_LOCK:
            if not self._refresh():
                return True
            locked_until = self._account.get("locked_until")
            if locked_until is not None and self._now_fn() < float(locked_until):
                return True
            self._account = _empty_account_state()
            self._persist_account()
        return False

    def _persist_account(self) -> None:
        self._save()

    def _save(self, *, force: bool = False) -> None:
        """Write both files, then the seal last (WP79e-1b-2b).

        Never while the record is unreadable (only the owner's reset
        forces it): a save would write a clean file over the bad one.
        Both files are always written together, so a sealed record
        always has both; the seal goes last, so a crash between writes
        never leaves a seal beside a missing file."""
        if self._store_bad and not force:
            return
        if self._store is not None:
            self._store.save(dict(self._attempts))
        if self._account_store is not None:
            self._account_store.save(
                {
                    "failures": list(self._account.get("failures") or []),
                    "locked_until": self._account.get("locked_until"),
                    "alert_recorded": bool(self._account.get("alert_recorded")),
                }
            )
        paths = [getattr(s, "path", None) for s in (self._store, self._account_store)]
        if all(isinstance(p, Path) for p in paths) and paths[0].parent == paths[1].parent:
            seal = paths[0].parent / SEAL_NAME
            if not seal.exists():
                _write_atomic(seal, {"v": 1, "since": int(self._now_fn())})

    def _register_account_failure(self, action_id: str) -> None:
        """Count one failed attempt against the account-wide limit (WP40).

        Failures older than the rolling window stop counting. The
        failure that reaches the limit starts the lock and records
        the owner alert — once per episode, through the same audit
        callable as every other PIN record.
        """
        now = self._now_fn()
        horizon = now - self._account_window_seconds
        failures = [
            float(t) for t in (self._account.get("failures") or []) if float(t) > horizon
        ]
        failures.append(now)
        self._account["failures"] = failures
        if (
            len(failures) >= self._account_limit
            and self._account.get("locked_until") is None
        ):
            self._account["locked_until"] = now + self._account_cooldown_seconds
            if not self._account.get("alert_recorded"):
                self._account["alert_recorded"] = True
                self._record(
                    action_id,
                    "pin_account_locked",
                    f"{len(failures)} failed PIN attempts inside the "
                    "window; call PIN approvals are locked for the "
                    "cooldown, and the lock is on the record",
                )
        self._persist_account()

    def _clear_account_failures(self) -> None:
        """A verified PIN clears the account failure history (WP40)."""
        if self._account.get("failures") or self._account.get("alert_recorded"):
            self._account["failures"] = []
            self._account["alert_recorded"] = False
            self._persist_account()

    def attempts_for(self, action_id: str) -> int:
        """Failed attempts recorded against this action, across calls."""
        return self._attempts.get(action_id, 0)

    def is_locked(self, action_id: str) -> bool:
        """True when this action arrived at the call already held (WP22).

        Locked means: the stored attempts were already exhausted when
        this call first touched the action, and they have not been
        cleared since. A locked action's PIN step must not open on this
        call — the owner clears the hold by handling the action in the
        queue, which the conversation layer observes and reports
        through :meth:`clear`. A hold reached *during* this call is
        not a lock: WP19's same-call completion still applies.
        """
        self._snapshot(action_id)
        return bool(
            self._held_on_arrival.get(action_id)
            and self._attempts.get(action_id, 0) >= self._max_attempts
        )

    def record_hold(self, action_id: str) -> None:
        """Put a locked action's continued hold on the audit record."""
        self._record(
            action_id,
            "pin_hold",
            "approval held: PIN attempts were exhausted on an earlier "
            "call; the hold clears when the action is handled in the queue",
        )

    def clear(self, action_id: str) -> None:
        """Clear an action's attempts and lock (it was handled in the queue).

        From the files' current state, under the lock: never a save of this
        gate's start-of-call memory over failures recorded since, and never
        a write while the record is unreadable (WP79e-1b-2b)."""
        with _STORE_LOCK:
            if not self._refresh():
                return
            if action_id in self._attempts:
                self._attempts.pop(action_id, None)
                self._persist()
        self._held_on_arrival[action_id] = False
        self._record(
            action_id,
            "pin_hold_cleared",
            "PIN hold cleared: the action was handled in the queue",
        )

    def _snapshot(self, action_id: str) -> None:
        if action_id not in self._held_on_arrival:
            self._held_on_arrival[action_id] = (
                self._attempts.get(action_id, 0) >= self._max_attempts
            )

    def _persist(self) -> None:
        self._save()

    # -- one PIN for one routine run's drafts (WP79e-1b-2) -----------------

    def batch_held(self, action_ids: Sequence[str]) -> str | None:
        """The first draft whose own attempts are spent, or None.

        A batch is held when any of its drafts is: "held" means the same
        on a call and in the app, item by item.
        """
        with _STORE_LOCK:
            if not self._refresh():
                ids = [str(i) for i in action_ids if i]
                return ids[0] if ids else ""        # held: the record can't be read
            for action_id in action_ids:
                if self._attempts.get(action_id, 0) >= self._max_attempts:
                    return action_id
        return None

    def check_batch(self, action_ids: Sequence[str], digits: str | None, *,
                    spoken: bool = False, door: str = "call") -> PinCheck:
        """Judge one PIN entry for every draft of a batch at once.

        Keypad digits only can verify; a spoken attempt is refused unjudged,
        as for one item. A failure is charged to EACH draft's own counter
        (and once to the account), so a batch never buys extra guesses: it
        holds when any draft reaches the limit. A match clears each draft's
        counter and is recorded on each draft. ``door`` ("call" or "app",
        WP79e-1b-2c) only words the audit; the judging is the same.
        """
        where = "in the app" if door == "app" else "on the call"
        ids = [str(i) for i in action_ids if i]
        with _STORE_LOCK:
            if not self._refresh():
                return self._unreadable_check(digits, spoken)
            if not ids or any(self._attempts.get(i, 0) >= self._max_attempts for i in ids):
                return PinCheck(verified=False, held=True, heard_digits=digits is not None,
                                attempts_left=0, spoken_refused=spoken)
            if self.account_locked():
                return PinCheck(verified=False, held=True, heard_digits=digits is not None,
                                attempts_left=0, spoken_refused=spoken, account_locked=True)
            if (not spoken and digits is not None and digits.isdigit()
                    and verify_pin_hash(self._stored_hash, digits)):
                for action_id in ids:
                    self._attempts.pop(action_id, None)
                # Saved before the audit says verified (as one item does).
                self._persist()
                for action_id in ids:
                    self._record(action_id, "pin_verified",
                                 f"PIN matched {where}, for a batch of {len(ids)}")
                self._clear_account_failures()
                return PinCheck(verified=True, held=False, heard_digits=True,
                                attempts_left=self._max_attempts)
            used = 0
            for action_id in ids:
                n = self._attempts.get(action_id, 0) + 1
                self._attempts[action_id] = n
                used = max(used, n)
                self._record(action_id, "pin_failed",
                             f"batch attempt {where}: {n} of {self._max_attempts} did not match")
            self._persist()
            self._register_account_failure(ids[0])
            locked_now = self.account_locked()
            if used >= self._max_attempts:
                for action_id in ids:
                    self._record(action_id, "pin_hold",
                                 "batch held after failed PIN attempts; item left waiting")
                return PinCheck(verified=False, held=True, heard_digits=digits is not None,
                                attempts_left=0, spoken_refused=spoken, account_locked=locked_now, store_unreadable=self._store_bad)
            return PinCheck(verified=False, held=locked_now, heard_digits=digits is not None,
                            attempts_left=max(self._max_attempts - used, 0),
                            spoken_refused=spoken, account_locked=locked_now, store_unreadable=self._store_bad)

    def _refresh(self) -> bool:
        """Re-read the persisted counts before changing them (WP51).

        Another gate in this process (the app door, or another call)
        may have recorded failures since this gate loaded; judging
        from the files' current state means a save here never undoes
        them. Gates without stores keep their in-memory state.
        """
        try:
            attempts = self._store.load() if self._store is not None else self._attempts
            account = (self._account_store.load() if self._account_store is not None
                       else self._account)
        except PinStoreUnreadable as exc:
            # WP79e-1b-2b: judge nothing, write nothing, say so once.
            self._store_bad = True
            if not self._bad_recorded:
                self._bad_recorded = True
                self._record(PIN_CHANGE_SUBJECT, "pin_store_unreadable",
                             "PIN approvals paused: the PIN attempt record couldn't be "
                             f"read ({exc}); nothing is judged until the owner resets the PIN")
            return False
        except Exception as exc:  # noqa: BLE001 - any other failure fails closed too
            self._store_bad = True
            if not self._bad_recorded:
                self._bad_recorded = True
                self._record(PIN_CHANGE_SUBJECT, "pin_store_unreadable",
                             "PIN approvals paused: the PIN attempt record couldn't be "
                             f"read ({type(exc).__name__}); nothing is judged until the "
                             "owner resets the PIN")
            return False
        self._attempts = attempts
        self._account = account
        self._store_bad = False
        self._bad_recorded = False          # a later breakage goes on the record again
        return True

    def _judge(
        self, action_id: str, digits: str | None, *, spoken: bool = False
    ) -> PinCheck:
        """Judge one PIN candidate (keypad-exact, or spoken-refused)."""
        with _STORE_LOCK:
            if not self._refresh():
                return self._unreadable_check(digits, spoken)
            return self._judge_locked(action_id, digits, spoken=spoken)

    def _judge_locked(
        self, action_id: str, digits: str | None, *, spoken: bool = False
    ) -> PinCheck:
        self._snapshot(action_id)
        if self.is_locked(action_id):
            # Held since an earlier call: the PIN is not judged at all
            # until the owner clears the hold in the queue (WP22).
            return PinCheck(
                verified=False, held=True, heard_digits=digits is not None,
                attempts_left=0, spoken_refused=spoken,
            )
        if self.account_locked():
            # The account-wide lock (WP40): nothing is judged while
            # it runs, and attempts made under it do not extend it.
            return PinCheck(
                verified=False, held=True, heard_digits=digits is not None,
                attempts_left=0, spoken_refused=spoken, account_locked=True, store_unreadable=self._store_bad,
            )
        if not spoken and digits is not None and verify_pin_hash(self._stored_hash, digits):
            self._attempts.pop(action_id, None)
            self._persist()
            self._clear_account_failures()
            self._record(action_id, "pin_verified", "PIN matched on the call")
            return PinCheck(
                verified=True,
                held=False,
                heard_digits=True,
                attempts_left=self._max_attempts,
            )
        used = self._attempts.get(action_id, 0) + 1
        self._attempts[action_id] = used
        self._persist()
        left = max(self._max_attempts - used, 0)
        # Counts only: the digits heard are never written anywhere.
        self._record(
            action_id,
            "pin_failed",
            f"attempt {used} of {self._max_attempts} did not match",
        )
        self._register_account_failure(action_id)
        locked_now = self.account_locked()
        if used >= self._max_attempts:
            self._record(
                action_id,
                "pin_hold",
                "approval held after failed PIN attempts; item left waiting",
            )
            return PinCheck(
                verified=False, held=True, heard_digits=digits is not None,
                attempts_left=0, spoken_refused=spoken, account_locked=locked_now, store_unreadable=self._store_bad,
            )
        if locked_now:
            return PinCheck(
                verified=False, held=True, heard_digits=digits is not None,
                attempts_left=left, spoken_refused=spoken, account_locked=True, store_unreadable=self._store_bad,
            )
        return PinCheck(
            verified=False, held=False, heard_digits=digits is not None,
            attempts_left=left, spoken_refused=spoken,
        )

    def record_unconfigured_critical(self, action_id: str) -> None:
        """Put the no-PIN path on the record for one critical approval.

        Called by the app path (the workspace API) when a critical
        item is approved there on the read-back attestation alone
        because the owner has not set a PIN: allowed in the app,
        where the owner is signed in, but never silent. A call
        refuses the same item instead — see
        :meth:`record_unconfigured_refusal`.
        """
        self._record(
            action_id,
            "pin_not_configured",
            "critical approval proceeded on a clear yes; no PIN is set",
        )

    def check_for_change(self, digits: str | None) -> PinCheck:
        """Judge the current PIN offered to change it (WP51).

        Changing a set PIN needs the current one, so this check is a
        PIN oracle unless it is rate-limited like every other door:
        failures count against the same account-wide limit (any
        action, any door), and while the account lock runs nothing
        is judged. There is no per-action counter here — the change
        is not a queued action, so a hold would have nothing to clear
        it. A match clears the account failure history, exactly as a
        verified approval does. Counts only: digits are never written.
        """
        with _STORE_LOCK:
            if not self._refresh():
                return self._unreadable_check(digits)
            return self._check_for_change_locked(digits)

    def check_for_copy(self, digits: str | None) -> PinCheck:
        """Judge this account's PIN for use by another business (WP82a-3b).

        The owner set up a second business with "use the same PIN". The
        PIN is judged exactly as a PIN change is (same account-wide
        failure count and lock; a match clears the history), but nothing
        is written and the audit says what it was for.
        """
        with _STORE_LOCK:
            if not self._refresh():
                return self._unreadable_check(digits)
            return self._check_for_change_locked(
                digits, ok=("pin_copy_verified", "PIN matched; used for another business"),
                bad=("pin_copy_failed", "PIN did not match; not used for another business"))

    def _check_for_change_locked(self, digits: str | None, *,
                                 ok: tuple[str, str] = ("pin_change_verified",
                                                        "current PIN matched; PIN change allowed"),
                                 bad: tuple[str, str] = ("pin_change_failed",
                                                         "current PIN did not match; PIN not changed"),
                                 ) -> PinCheck:
        if self.account_locked():
            return PinCheck(
                verified=False, held=True, heard_digits=digits is not None,
                attempts_left=0, account_locked=True, store_unreadable=self._store_bad,
            )
        if digits and digits.isdigit() and verify_pin_hash(self._stored_hash, digits):
            self._clear_account_failures()
            self._record(PIN_CHANGE_SUBJECT, ok[0], ok[1])
            return PinCheck(
                verified=True, held=False, heard_digits=True,
                attempts_left=self._max_attempts,
            )
        self._record(PIN_CHANGE_SUBJECT, bad[0], bad[1])
        self._register_account_failure(PIN_CHANGE_SUBJECT)
        locked = self.account_locked()
        return PinCheck(
            verified=False, held=locked, heard_digits=digits is not None,
            attempts_left=0, account_locked=locked, store_unreadable=self._store_bad,
        )

    def reset_after_reauth(self) -> bool:
        """Clear the account-wide lock after a re-sign-in reset (WP56).

        The owner signed in again with their own account and set a new
        PIN, so the account lock — the pause on every PIN approval —
        is lifted. Per-item holds stay: an item held because someone
        guessed at it is still suspect, and the owner clears it the
        way the app says (reject it, ask again). Under the same lock
        as every judge, and on the record.
        """
        with _STORE_LOCK:
            was_bad = not self._refresh()
            try:
                if was_bad:
                    # Decided fresh, file by file (WP79e-1b-2b). A bad seal
                    # goes first, so it can't make a readable attempts file
                    # look unreadable: that file keeps its per-item holds;
                    # only an unreadable one is replaced.
                    seal = None
                    for s in (self._store, self._account_store):
                        p = getattr(s, "path", None)
                        if isinstance(p, Path):
                            seal = p.parent / SEAL_NAME
                    if seal is not None:
                        try:
                            store_sealed(seal.parent)
                        except PinStoreUnreadable:
                            seal.unlink(missing_ok=True)
                    try:
                        self._attempts = self._store.load() if self._store is not None else {}
                    except Exception:  # noqa: BLE001
                        self._attempts = {}
                self._account = _empty_account_state()
                self._save(force=True)
            except Exception as exc:  # noqa: BLE001 - never a crash after the PIN is written
                self._store_bad = True
                self._record(PIN_CHANGE_SUBJECT, "pin_store_reset_failed",
                             "PIN reset could not rewrite the PIN record "
                             f"({type(exc).__name__}); PIN approvals stay paused")
                return False
            self._store_bad = False
            self._bad_recorded = False
        if was_bad:
            self._record(PIN_CHANGE_SUBJECT, "pin_store_reset",
                         "PIN reset after the owner signed in again; the unreadable PIN "
                         "record was replaced and approvals are back on (held items stay "
                         "held unless their own record was unreadable)")
        self._record(
            PIN_CHANGE_SUBJECT,
            "pin_reset",
            "PIN reset after the owner signed in again; account lock cleared",
        )
        return True

    def record_unconfigured_app_refusal(self, action_id: str) -> None:
        """Record the app refusing a critical approval: no PIN set (WP51).

        Since WP51 the app no longer approves a critical item on the
        read-back attestation alone — a signed-in session is one
        factor, and a send that leaves the business needs the second.
        The item stays queued until the owner sets a PIN.
        """
        self._record(
            action_id,
            "pin_not_configured_refused",
            "critical approval refused in the app: no PIN is set, "
            "so the item waits until the owner sets one in Settings",
        )

    def record_unconfigured_refusal(self, action_id: str) -> None:
        """Record a call refusing a critical approval: no PIN set (WP40).

        With no PIN configured, a call cannot approve a critical
        item at all; the item stays in the queue for the app, where
        the owner is signed in.
        """
        self._record(
            action_id,
            "pin_not_configured_refused",
            "critical approval refused on the call: no PIN is set, "
            "so the item waits for approval in the app",
        )

    def record_no_keypad_critical(self, action_id: str) -> None:
        """Record a call refusing a critical approval: no keypad (WP40).

        The PIN is configured, but this channel (an in-app call) has
        no keypad, and a spoken PIN never counts — so the item waits
        for approval in the app.
        """
        self._record(
            action_id,
            "pin_no_keypad",
            "critical approval refused on the call: this channel has "
            "no keypad for the PIN, so the item waits for approval "
            "in the app",
        )

    def record_store_hold(self, action_id: str) -> None:
        """Record an approval held because the PIN record is unreadable."""
        self._record(
            action_id,
            "pin_store_hold",
            "approval held: PIN approvals are paused because the PIN "
            "record couldn't be read; they come back when the owner "
            "resets the PIN",
        )

    def record_account_hold(self, action_id: str) -> None:
        """Record a critical approval held by the account lock (WP40)."""
        self._record(
            action_id,
            "pin_account_hold",
            "approval held: call PIN approvals are locked after "
            "repeated failed PIN attempts; the lock clears on its "
            "own when the cooldown ends",
        )

    def _record(self, action_id: str, status: str, detail: str) -> None:
        if self._audit is not None:
            self._audit(action_id, status, detail)


def _main() -> int:
    """Set a PIN: prompt without echo, print only the hash line.

    The printed line goes in the worker's environment (the same place
    the other MWP_* settings live). The PIN itself is never printed,
    stored, or logged — it exists only in the owner's memory and in
    what they say on a call.
    """
    import getpass

    pin = getpass.getpass(f"New call PIN (digits only, at least {MIN_PIN_LENGTH}): ")
    if not pin.isdigit() or len(pin) < MIN_PIN_LENGTH:
        print(
            f"PIN must be at least {MIN_PIN_LENGTH} digits, digits only. "
            "Nothing was set."
        )
        return 2
    if getpass.getpass("Again, to confirm: ") != pin:
        print("The two entries did not match. Nothing was set.")
        return 2
    print("Put this line in the worker's environment:")
    print(f"MWP_OWNER_PIN_HASH={hash_pin(pin)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
