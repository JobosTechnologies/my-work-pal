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
    A missing or corrupt file reads as no attempts: the gate fails
    open on *history* (the PIN itself still has to match), and the
    next save rewrites the file cleanly. Writes are atomic
    (tmp + replace) so a crashed call cannot leave a torn file.
    """

    def __init__(self, path: Path | str) -> None:
        self._path = Path(path)

    def load(self) -> dict[str, int]:
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except Exception:
            return {}
        if not isinstance(data, dict):
            return {}
        counts: dict[str, int] = {}
        for key, value in data.items():
            try:
                counts[str(key)] = int(value)
            except (TypeError, ValueError):
                continue
        return counts

    def save(self, counts: dict[str, int]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(self._path.suffix + ".tmp")
        tmp.write_text(json.dumps(counts, sort_keys=True), encoding="utf-8")
        os.replace(tmp, self._path)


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
    recorded — never digits, never PIN candidates. A missing or
    corrupt file reads as a clean state, and writes are atomic
    (tmp + replace), exactly like the attempt-counts file beside it.
    """

    def __init__(self, path: Path | str) -> None:
        self._path = Path(path)

    def load(self) -> dict[str, Any]:
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except Exception:
            return _empty_account_state()
        if not isinstance(data, dict):
            return _empty_account_state()
        failures: list[float] = []
        raw_failures = data.get("failures")
        if isinstance(raw_failures, list):
            for value in raw_failures:
                try:
                    failures.append(float(value))
                except (TypeError, ValueError):
                    continue
        locked_until = data.get("locked_until")
        if locked_until is not None:
            try:
                locked_until = float(locked_until)
            except (TypeError, ValueError):
                locked_until = None
        return {
            "failures": failures,
            "locked_until": locked_until,
            "alert_recorded": bool(data.get("alert_recorded")),
        }

    def save(self, state: dict[str, Any]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(self._path.suffix + ".tmp")
        tmp.write_text(json.dumps(state, sort_keys=True), encoding="utf-8")
        os.replace(tmp, self._path)


def account_lock_active(path: Path | str, *, now: float | None = None) -> bool:
    """Whether the account state file at ``path`` holds a live lock.

    The morning brief's health section reads the gate's state file
    through here, so the file's shape stays owned by this module.
    No file (or no lock, or an expired one) is simply False.
    """
    locked_until = JsonFilePinAccountStore(path).load().get("locked_until")
    if not isinstance(locked_until, (int, float)):
        return False
    return float(locked_until) > (time.time() if now is None else now)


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
        self._attempts: dict[str, int] = store.load() if store is not None else {}
        self._held_on_arrival: dict[str, bool] = {}
        # The account-wide failure limit (WP40): state beside the
        # per-action counts, persisted when a store is supplied.
        self._account_store = account_store
        self._account_limit = max(int(account_limit), 1)
        self._account_window_seconds = max(account_window.total_seconds(), 0.0)
        self._account_cooldown_seconds = max(account_cooldown.total_seconds(), 0.0)
        self._now_fn = now_fn or time.time
        self._account: dict[str, Any] = (
            account_store.load() if account_store is not None else _empty_account_state()
        )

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
        locked_until = self._account.get("locked_until")
        if locked_until is None:
            return False
        if self._now_fn() < float(locked_until):
            return True
        self._account = _empty_account_state()
        self._persist_account()
        return False

    def _persist_account(self) -> None:
        if self._account_store is not None:
            self._account_store.save(
                {
                    "failures": list(self._account.get("failures") or []),
                    "locked_until": self._account.get("locked_until"),
                    "alert_recorded": bool(self._account.get("alert_recorded")),
                }
            )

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
        """Clear an action's attempts and lock (it was handled in the queue)."""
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
        if self._store is not None:
            self._store.save(dict(self._attempts))

    # -- one PIN for one routine run's drafts (WP79e-1b-2) -----------------

    def batch_held(self, action_ids: Sequence[str]) -> str | None:
        """The first draft whose own attempts are spent, or None.

        A batch is held when any of its drafts is: "held" means the same
        on a call and in the app, item by item.
        """
        with _STORE_LOCK:
            self._refresh()
            for action_id in action_ids:
                if self._attempts.get(action_id, 0) >= self._max_attempts:
                    return action_id
        return None

    def check_batch(self, action_ids: Sequence[str], digits: str | None, *,
                    spoken: bool = False) -> PinCheck:
        """Judge one PIN entry for every draft of a batch at once.

        Keypad digits only can verify; a spoken attempt is refused unjudged,
        as for one item. A failure is charged to EACH draft's own counter
        (and once to the account), so a batch never buys extra guesses: it
        holds when any draft reaches the limit. A match clears each draft's
        counter and is recorded on each draft.
        """
        ids = [str(i) for i in action_ids if i]
        with _STORE_LOCK:
            self._refresh()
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
                    self._record(action_id, "pin_verified",
                                 f"PIN matched on the call, for a batch of {len(ids)}")
                self._persist()
                self._clear_account_failures()
                return PinCheck(verified=True, held=False, heard_digits=True,
                                attempts_left=self._max_attempts)
            used = 0
            for action_id in ids:
                n = self._attempts.get(action_id, 0) + 1
                self._attempts[action_id] = n
                used = max(used, n)
                self._record(action_id, "pin_failed",
                             f"batch attempt: {n} of {self._max_attempts} did not match")
            self._persist()
            self._register_account_failure(ids[0])
            locked_now = self.account_locked()
            if used >= self._max_attempts:
                for action_id in ids:
                    self._record(action_id, "pin_hold",
                                 "batch held after failed PIN attempts; item left waiting")
                return PinCheck(verified=False, held=True, heard_digits=digits is not None,
                                attempts_left=0, spoken_refused=spoken, account_locked=locked_now)
            return PinCheck(verified=False, held=locked_now, heard_digits=digits is not None,
                            attempts_left=max(self._max_attempts - used, 0),
                            spoken_refused=spoken, account_locked=locked_now)

    def _refresh(self) -> None:
        """Re-read the persisted counts before changing them (WP51).

        Another gate in this process (the app door, or another call)
        may have recorded failures since this gate loaded; judging
        from the files' current state means a save here never undoes
        them. Gates without stores keep their in-memory state.
        """
        if self._store is not None:
            self._attempts = self._store.load()
        if self._account_store is not None:
            self._account = self._account_store.load()

    def _judge(
        self, action_id: str, digits: str | None, *, spoken: bool = False
    ) -> PinCheck:
        """Judge one PIN candidate (keypad-exact, or spoken-refused)."""
        with _STORE_LOCK:
            self._refresh()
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
                attempts_left=0, spoken_refused=spoken, account_locked=True,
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
                attempts_left=0, spoken_refused=spoken, account_locked=locked_now,
            )
        if locked_now:
            return PinCheck(
                verified=False, held=True, heard_digits=digits is not None,
                attempts_left=left, spoken_refused=spoken, account_locked=True,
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
            self._refresh()
            return self._check_for_change_locked(digits)

    def _check_for_change_locked(self, digits: str | None) -> PinCheck:
        if self.account_locked():
            return PinCheck(
                verified=False, held=True, heard_digits=digits is not None,
                attempts_left=0, account_locked=True,
            )
        if digits and digits.isdigit() and verify_pin_hash(self._stored_hash, digits):
            self._clear_account_failures()
            self._record(PIN_CHANGE_SUBJECT, "pin_change_verified",
                         "current PIN matched; PIN change allowed")
            return PinCheck(
                verified=True, held=False, heard_digits=True,
                attempts_left=self._max_attempts,
            )
        self._record(PIN_CHANGE_SUBJECT, "pin_change_failed",
                     "current PIN did not match; PIN not changed")
        self._register_account_failure(PIN_CHANGE_SUBJECT)
        locked = self.account_locked()
        return PinCheck(
            verified=False, held=locked, heard_digits=digits is not None,
            attempts_left=0, account_locked=locked,
        )

    def reset_after_reauth(self) -> None:
        """Clear the account-wide lock after a re-sign-in reset (WP56).

        The owner signed in again with their own account and set a new
        PIN, so the account lock — the pause on every PIN approval —
        is lifted. Per-item holds stay: an item held because someone
        guessed at it is still suspect, and the owner clears it the
        way the app says (reject it, ask again). Under the same lock
        as every judge, and on the record.
        """
        with _STORE_LOCK:
            self._refresh()
            self._account = _empty_account_state()
            self._persist_account()
        self._record(
            PIN_CHANGE_SUBJECT,
            "pin_reset",
            "PIN reset after the owner signed in again; account lock cleared",
        )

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
