#!/usr/bin/env python3
"""The call PIN gate: one more proof for critical approvals (WP19).

The product's hard rule is unchanged: nothing leaves the business without
the owner's yes, and only the ApprovalGateway can sign that yes. This
module sits *inside* that rule, never instead of it. For a **critical**
approval — one whose execution sends something outside the business or
changes external state through the bridge — a clear yes alone is not
enough: the owner must also say their PIN on the call, and the decision
is handed to the gateway only after the PIN verifies.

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
  asked for the PIN. Three failed attempts (a wrong PIN, or words with
  no PIN digits in them) hold the approval: nothing is signed, the item
  stays in ``requested``, and the hold is audit-logged.
* No PIN configured: the pilot is not blocked. The approval proceeds on
  the normal clear-yes path, and the audit log records
  ``pin_not_configured`` for the critical item, so the gap is on the
  record rather than silent.
* Attempt counts are per call and per action, and a decline or a hold
  does not reset them: cycling yes/no cannot buy fresh guesses.

Audit records go through an injected callable (the worker wires it to
``VoiceBridge.note_pin_audit``); with no callable they are skipped, so
the gate is usable and testable without the foundation present.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
from dataclasses import dataclass
from typing import Callable

# The foundation risk level that makes an approval critical. Kept as a
# named constant so the mapping is one obvious line: action_risk rates
# sends, deletes, cancels and paid-state changes "high" precisely
# because they reach outside the business.
CRITICAL_RISK_LEVEL = "high"

MAX_PIN_ATTEMPTS = 3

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


@dataclass(frozen=True)
class PinCheck:
    """The outcome of one PIN utterance against one action."""

    verified: bool
    held: bool  # attempts exhausted: the approval is held, not signed
    heard_digits: bool  # the utterance carried PIN digits at all
    attempts_left: int


class PinGate:
    """Per-call PIN state: configuration, attempts, and the audit trail.

    Constructed by the call's owner channel (the worker; the mock driver
    in tests) with the stored hash — or None, the not-configured pilot
    path. The conversation layers ask; this gate answers and remembers.
    """

    def __init__(
        self,
        stored_hash: str | None,
        *,
        audit: AuditFn | None = None,
        max_attempts: int = MAX_PIN_ATTEMPTS,
    ) -> None:
        self._stored_hash = stored_hash or None
        self._audit = audit
        self._max_attempts = max_attempts
        self._attempts: dict[str, int] = {}

    @property
    def configured(self) -> bool:
        """True when the owner has set a PIN (a stored hash exists)."""
        return self._stored_hash is not None

    def begin(self, action_id: str) -> None:
        """Record that a critical approval is now waiting on its PIN.

        Attempts are deliberately NOT reset here: a fresh clear yes for
        the same action later in the call does not buy fresh guesses.
        """
        self._record(action_id, "pin_requested", "critical approval: PIN asked")

    def check(self, action_id: str, spoken_text: str) -> PinCheck:
        """Judge one spoken PIN utterance for one action."""
        digits = normalise_spoken_pin(spoken_text)
        if digits is not None and verify_pin_hash(self._stored_hash, digits):
            self._attempts.pop(action_id, None)
            self._record(action_id, "pin_verified", "PIN matched on the call")
            return PinCheck(
                verified=True,
                held=False,
                heard_digits=True,
                attempts_left=self._max_attempts,
            )
        used = self._attempts.get(action_id, 0) + 1
        self._attempts[action_id] = used
        left = max(self._max_attempts - used, 0)
        # Counts only: the digits heard are never written anywhere.
        self._record(
            action_id,
            "pin_failed",
            f"attempt {used} of {self._max_attempts} did not match",
        )
        if used >= self._max_attempts:
            self._record(
                action_id,
                "pin_hold",
                "approval held after failed PIN attempts; item left waiting",
            )
            return PinCheck(
                verified=False, held=True, heard_digits=digits is not None,
                attempts_left=0,
            )
        return PinCheck(
            verified=False, held=False, heard_digits=digits is not None,
            attempts_left=left,
        )

    def record_unconfigured_critical(self, action_id: str) -> None:
        """Put the no-PIN path on the record for one critical approval.

        Called when a critical item proceeds on a clear yes alone
        because the owner has not set a PIN: allowed (the pilot is not
        blocked), but never silent.
        """
        self._record(
            action_id,
            "pin_not_configured",
            "critical approval proceeded on a clear yes; no PIN is set",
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

    pin = getpass.getpass("New call PIN (digits only, at least 4): ")
    if not pin.isdigit() or len(pin) < 4:
        print("PIN must be at least 4 digits, digits only. Nothing was set.")
        return 2
    if getpass.getpass("Again, to confirm: ") != pin:
        print("The two entries did not match. Nothing was set.")
        return 2
    print("Put this line in the worker's environment:")
    print(f"MWP_OWNER_PIN_HASH={hash_pin(pin)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
