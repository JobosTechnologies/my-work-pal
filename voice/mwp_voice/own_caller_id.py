"""WP82c-8: the owner's own number as the number WorkPal calls them from.

An owner proves they control their business number with a code Telnyx
sends to it (a short call by default), types the code back in the app,
and only then does WorkPal call them from that number. The worker holds
the Telnyx key and alone records "verified", and only after its own
successful check of the code for the number this business started. It
never takes "Telnyx says verified" as proof: verified numbers belong to
the whole shared Telnyx account, so another owner's verification would
otherwise hand the number to anyone.

Off unless ``MWP_OWN_CALLER_ID=1`` and the business is on the operator's
allowlist (``MWP_OWN_CALLER_ID_BUSINESSES``: comma-separated ids, or
``*``), and ``TELNYX_API_KEY`` is set. The allowlist protects a trial
Telnyx account, which allows one verified number and 15 attempts in its
lifetime. Turning the flag off makes the worker ignore every verified
number at once (the calling line is used again).

Verifying a number for caller ID does not move it: customers who call it
still reach the owner's own phone.

Numbers are logged by their last two digits only; codes are never stored
or logged; Telnyx error bodies (which repeat the number) are never read
into logs.
"""

from __future__ import annotations

import json
import logging
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable, Mapping

logger = logging.getLogger(__name__)

FLAG_ENV = "MWP_OWN_CALLER_ID"
ALLOW_ENV = "MWP_OWN_CALLER_ID_BUSINESSES"
KEY_ENV = "TELNYX_API_KEY"
SMS_ENV = "MWP_OWN_CALLER_ID_SMS"
DAILY_MAX_ENV = "MWP_OWN_CALLER_ID_DAILY_MAX"
DEFAULT_DAILY_MAX = 20

FRESH_SECONDS = 36 * 3600      # a verified number unchecked this long is not used
RECHECK_SECONDS = 12 * 3600    # re-read at Telnyx twice a day
PENDING_SECONDS = 15 * 60      # a code is good for 15 minutes
YEAR_SECONDS = 365 * 86400     # WP82c-8b: confirm the number again once a year
HOUR, DAY = 3600, 86400
PER_BUSINESS_HOUR, PER_BUSINESS_DAY = 3, 10
PER_NUMBER_DAY = 5
PER_ACCOUNT_DAY = 15
WRONG_CODES = 5                # then a 1-hour hold, per business and per number
HOLD_SECONDS = HOUR

TELNYX_BASE = "https://api.telnyx.com/v2"

# Area codes inside +1 that are not the US mainland: Canada, the Caribbean
# (classic toll-fraud targets) and US territories. Codes go only to US
# mainland and Hawaii/Alaska numbers.
_NOT_US_MAINLAND = frozenset("""
204 226 236 249 250 257 263 273 289 306 343 354 365 367 368 382 387 403 416 418 428 431 437
438 450 460 468 474 506 514 519 548 579 581 584 587 600 604 613 622 639 647 672 683 705 709
742 753 778 780 782 807 819 825 867 873 879 902 905 942
242 246 264 268 284 340 345 441 473 649 658 664 670 671 684 721 758 767 784 787 809 829 849
868 869 876 939
""".split())
_TOLL_FREE = frozenset("800 833 844 855 866 877 888".split())


class TelnyxError(Exception):
    """A Telnyx call failed. Carries the HTTP status only, never the body."""

    def __init__(self, status: int):
        super().__init__(f"telnyx answered {status}")
        self.status = status


def last2(number: str) -> str:
    digits = "".join(c for c in str(number or "") if c.isdigit())
    return f"..{digits[-2:]}" if digits else ".."


def us_number(raw: Any) -> str:
    """``+1NXXNXXXXXX`` for a US mainland number, else ``""``. Refuses
    other countries, Canada and the Caribbean, US territories, toll-free,
    900, N11 codes and the 976 premium exchange."""
    if not isinstance(raw, str) or len(raw) > 40:
        return ""
    digits = "".join(c for c in raw if c.isdigit())
    if raw.strip().startswith("+") and not digits.startswith("1"):
        return ""
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    if len(digits) != 10:
        return ""
    area, exchange = digits[:3], digits[3:6]
    if area[0] in "01" or exchange[0] in "01":
        return ""
    if area[1:] == "11" or exchange[1:] == "11":
        return ""
    if area in _NOT_US_MAINLAND or area in _TOLL_FREE or area == "900":
        return ""
    if exchange == "976" or area[1] == "9":  # N9X codes are unassigned/reserved
        return ""
    return "+1" + digits


def _same(a: str, b: str) -> bool:
    da = "".join(c for c in str(a or "") if c.isdigit())[-10:]
    db = "".join(c for c in str(b or "") if c.isdigit())[-10:]
    return bool(da) and da == db


def enabled(env: Mapping[str, str] | None = None) -> bool:
    env = os.environ if env is None else env
    return str(env.get(FLAG_ENV, "") or "").strip().lower() in ("1", "true", "yes", "on")


def allowed(business_id: str, env: Mapping[str, str] | None = None) -> bool:
    """Flag on, key set, and the business on the operator's allowlist."""
    env = os.environ if env is None else env
    if not enabled(env) or not str(env.get(KEY_ENV, "") or "").strip():
        return False
    listed = {s.strip() for s in str(env.get(ALLOW_ENV, "") or "").split(",") if s.strip()}
    return "*" in listed or (bool(business_id) and business_id in listed)


def verified_own_number(record: Any, env: Mapping[str, str] | None = None,
                        now: float | None = None) -> str:
    """The number this business may call its owner from, or ``""``.

    Only a number this worker verified itself, checked at Telnyx within the
    last 36 hours (by the worker's clock), with the feature on and the
    business allowlisted, and never the owner's own phone."""
    env = os.environ if env is None else env
    own = getattr(record, "own_caller_id", None) or {}
    verified = own.get("verified") if isinstance(own, dict) else None
    if not isinstance(verified, dict):
        return ""
    number = str(verified.get("number") or "")
    if not number or not enabled(env):
        return ""
    listed = {s.strip() for s in str(env.get(ALLOW_ENV, "") or "").split(",") if s.strip()}
    if "*" not in listed and str(getattr(record, "business_id", "")) not in listed:
        return ""
    now = time.time() if now is None else now
    try:
        checked = float(verified.get("checked_at") or 0)
    except (TypeError, ValueError):
        return ""
    if not (0 < now - checked < FRESH_SECONDS):
        return ""
    if _same(number, getattr(record, "owner_phone", "")):
        return ""
    # WP82c-8b: a number verified while the owner had another phone, or more
    # than a year ago, is confirmed again before it's used.
    if needs_confirming(record, verified, now):
        return ""
    return number


def needs_confirming(record: Any, verified: Mapping[str, Any], now: float) -> str:
    """WP82c-8b: "phone" when the owner's phone changed since the number was
    verified, "year" when it was verified a year ago or more, else ""."""
    phone_then = str(verified.get("owner_phone") or "")
    if phone_then and not _same(phone_then, getattr(record, "owner_phone", "")):
        return "phone"
    try:
        if now - float(verified.get("verified_at") or 0) >= YEAR_SECONDS:
            return "year"
    except (TypeError, ValueError):
        return "year"
    return ""


class TelnyxVerifiedNumbers:
    """Telnyx's Verified Numbers API, over plain HTTPS."""

    def __init__(self, api_key: str, *, base: str = TELNYX_BASE,
                 opener: Callable[..., Any] | None = None, timeout: float = 15.0):
        self._key = api_key
        self._base = base.rstrip("/")
        self._open = opener or urllib.request.urlopen
        self._timeout = timeout

    def _call(self, method: str, path: str, body: dict | None = None) -> dict:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self._base + path, data=data, method=method, headers={
            "Authorization": f"Bearer {self._key}", "Content-Type": "application/json",
            "Accept": "application/json"})
        try:
            with self._open(req, timeout=self._timeout) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            raise TelnyxError(exc.code) from None
        except (urllib.error.URLError, OSError, TimeoutError):
            raise TelnyxError(0) from None
        try:
            return json.loads(raw or b"{}")
        except ValueError:
            return {}

    @staticmethod
    def _q(number: str) -> str:
        return urllib.parse.quote(number, safe="")

    def start(self, number: str, method: str) -> None:
        self._call("POST", "/verified_numbers",
                   {"phone_number": number, "verification_method": method})

    def verify(self, number: str, code: str) -> bool:
        """True only when Telnyx answers with the number's verified time."""
        data = self._call("POST", f"/verified_numbers/{self._q(number)}/actions/verify",
                          {"verification_code": code}).get("data") or {}
        return bool(data.get("verified_at"))

    def is_verified(self, number: str) -> bool:
        """True when Telnyx still lists it as verified; False when it's gone
        (404) or not verified. Raises TelnyxError when Telnyx can't say."""
        try:
            data = self._call("GET", f"/verified_numbers/{self._q(number)}").get("data") or {}
        except TelnyxError as exc:
            if exc.status == 404:
                return False
            raise
        return bool(data.get("verified_at"))

    def delete(self, number: str) -> None:
        try:
            self._call("DELETE", f"/verified_numbers/{self._q(number)}")
        except TelnyxError as exc:
            if exc.status != 404:
                raise

    def account_owns(self, number: str) -> bool:
        data = self._call("GET", "/phone_numbers?filter%5Bphone_number%5D="
                          + self._q(number)).get("data") or []
        return bool(data)


def telnyx_from_env(env: Mapping[str, str] | None = None) -> TelnyxVerifiedNumbers | None:
    env = os.environ if env is None else env
    key = str(env.get(KEY_ENV, "") or "").strip()
    return TelnyxVerifiedNumbers(key) if key else None


class _Limits:
    """Send and wrong-code counters in a small JSON file beside the
    registry, under its own lock (never the registry's), so a worker
    restart never resets them. A file that exists but can't be read
    counts as "at the limit": the counters fail closed."""

    def __init__(self, path: Path):
        self.path = path

    def lock(self):
        from .business_registry import file_lock

        return file_lock(self.path)

    def _load(self) -> dict | None:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}
        except OSError:
            return None
        try:
            data = json.loads(raw)
        except ValueError:
            return None
        return data if isinstance(data, dict) else None

    def _save(self, data: dict) -> None:
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        os.replace(tmp, self.path)

    @staticmethod
    def _recent(rows: list, now: float, window: float, **match: str) -> list:
        return [r for r in rows if isinstance(r, dict) and now - float(r.get("t", 0)) < window
                and all(r.get(k) == v for k, v in match.items())]

    def take_send(self, now: float, business: str, account: str, number: str,
                  daily_max: int) -> str:
        """Count one send attempt, or say why not: "held" (with the time
        in ``self.until``), "global", "limit", or "" when counted."""
        self.until = 0.0
        with self.lock():
            data = self._load()
            if data is None:
                return "limit"
            held = self._held(data, now, business, number)
            if held:
                self.until = held
                return "held"
            rows = self._recent(data.get("sends") or [], now, DAY)
            if len(rows) >= daily_max:
                return "global"
            if (len(self._recent(rows, now, HOUR, b=business)) >= PER_BUSINESS_HOUR
                    or len(self._recent(rows, now, DAY, b=business)) >= PER_BUSINESS_DAY
                    or len(self._recent(rows, now, DAY, n=number)) >= PER_NUMBER_DAY
                    or (account and len(self._recent(rows, now, DAY, a=account))
                        >= PER_ACCOUNT_DAY)):
                return "limit"
            rows.append({"t": now, "b": business, "a": account, "n": number})
            data["sends"] = rows
            self._save(data)
        return ""

    def _held(self, data: dict, now: float, business: str, number: str) -> float:
        rows = data.get("wrong") or []
        for match in ({"b": business}, {"n": number}):
            recent = self._recent(rows, now, HOLD_SECONDS, **match)
            if len(recent) >= WRONG_CODES:
                return max(float(r["t"]) for r in recent) + HOLD_SECONDS
        return 0.0

    def held_until(self, now: float, business: str, number: str) -> float:
        with self.lock():
            data = self._load()
        if data is None:
            return now + HOLD_SECONDS
        return self._held(data, now, business, number)

    def note_wrong(self, now: float, business: str, number: str) -> tuple[float, int]:
        """Count a wrong code; (held until, tries left)."""
        with self.lock():
            data = self._load()
            if data is None:
                return now + HOLD_SECONDS, 0
            rows = self._recent(data.get("wrong") or [], now, HOLD_SECONDS)
            rows.append({"t": now, "b": business, "n": number})
            data["wrong"] = rows
            self._save(data)
            used = max(len(self._recent(rows, now, HOLD_SECONDS, b=business)),
                       len(self._recent(rows, now, HOLD_SECONDS, n=number)))
            return self._held(data, now, business, number), max(WRONG_CODES - used, 0)

    def alerted_today(self, now: float) -> bool:
        with self.lock():
            data = self._load() or {}
        return data.get("alerted") == time.strftime("%Y-%m-%d", time.gmtime(now))

    def mark_alerted(self, now: float) -> None:
        with self.lock():
            data = self._load()
            if data is None:
                return
            data["alerted"] = time.strftime("%Y-%m-%d", time.gmtime(now))
            self._save(data)


class OwnCallerId:
    """The worker's half: start, verify, remove, status, and the recheck."""

    def __init__(self, registry: Any, *, env: Mapping[str, str] | None = None,
                 telnyx: Callable[[], Any] | None = None,
                 served_business_id: str = "",
                 alert: Callable[[str], None] | None = None,
                 notify: Callable[..., bool] | None = None,
                 clock: Callable[[], float] = time.time):
        self._registry = registry
        self._env = os.environ if env is None else env
        self._telnyx = telnyx or (lambda: telnyx_from_env(self._env))
        self._served = served_business_id
        self._alert = alert
        self._notify = notify
        self._clock = clock
        self._limits = _Limits(Path(str(registry.path) + ".own-number.json"))

    # -- helpers ---------------------------------------------------------------

    def _lock(self):
        from .business_registry import file_lock

        return file_lock(self._registry.path)

    def _record(self, body: Mapping[str, Any]):
        """(record, error): checks the business, its account and the switch."""
        business_id = str(body.get("business_id") or "").strip()
        if not business_id:
            return None, (400, {"error": "business_id_required"})
        if not allowed(business_id, self._env):
            return None, (404, {"error": "not_available"})
        record = self._registry.by_id(business_id)
        if record is None:
            return None, (404, {"error": "unknown_business"})
        account = body.get("account")
        account = account if isinstance(account, str) and account.isalnum() else ""
        if record.account and record.account != account:
            return None, (403, {"error": "account_mismatch"})
        from .scheduler_driver import is_served_business

        if (self._served and business_id == self._served) or is_served_business(record, self._env):
            # The pilot calls from the trunk's number; this never changes it.
            return None, (409, {"error": "served_business"})
        return record, None

    def _refresh_email(self, record: Any, body: Mapping[str, Any]) -> Any:
        """WP82c-8b: keep the lapse email's address current."""
        email = body.get("owner_email")
        email = email.strip()[:254] if isinstance(email, str) else ""
        verified = (record.own_caller_id or {}).get("verified")
        if not email or not isinstance(verified, dict) or verified.get("email") == email:
            return record
        with self._lock():
            fresh = self._registry.by_id(record.business_id)
            cur = (fresh.own_caller_id or {}).get("verified") if fresh else None
            if not isinstance(cur, dict):
                return fresh or record
            return self._save(fresh, {**fresh.own_caller_id, "verified": {**cur, "email": email}})

    def _calls_from(self, record: Any) -> str:
        """The number WorkPal calls this owner from today ("" for none)."""
        from .scheduler_driver import outbound_caller_id

        try:
            number, how = outbound_caller_id(record, self._env)
        except Exception:  # noqa: BLE001
            return ""
        return (number or "") if how in ("own", "calling_line", "verified_own") else ""

    def _workspace_email(self, record: Any) -> str:
        """WP82c-8c: the owner's address from the business's own workspace,
        for a number verified before WP82c-8b kept one."""
        try:
            import yaml  # noqa: PLC0415

            path = Path(str(getattr(record, "workspace_root", "") or "")) / "company.yaml"
            if not getattr(record, "workspace_root", "") or not path.is_file():
                return ""
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            email = ((data.get("user") or {}) if isinstance(data, dict) else {}).get("email")
            return email.strip()[:254] if isinstance(email, str) and "@" in email else ""
        except Exception:  # noqa: BLE001
            return ""

    def _save(self, record: Any, own: dict) -> Any:
        return self._registry.register(replace(record, own_caller_id=own))

    def _in_use_elsewhere(self, number: str, business_id: str) -> bool:
        for other in self._registry.all():
            if other.business_id == business_id:
                continue
            own = other.own_caller_id or {}
            for part in ("verified", "pending"):
                if isinstance(own.get(part), dict) and _same(own[part].get("number"), number):
                    return True
        return False

    def _cant_use(self, number: str, record: Any) -> bool:
        """Numbers that can never be an owner's own: the pilot's line, the
        calling line, any pool number, the owner's own phone (it would call
        itself), and any number another account has started or verified."""
        env = self._env
        if _same(number, env.get("MWP_CALLER_ID", "")):
            return True
        if _same(number, env.get("MWP_CALLING_LINE_NUMBER", "")):
            return True
        if _same(number, getattr(record, "owner_phone", "")):
            return True
        from .number_pool import pool_number_status

        if pool_number_status(number, env) != "not_pool":
            return True  # in the pool in any state, or the pool can't be read
        for other in self._registry.all():
            if other.business_id == record.business_id:
                continue
            if _same(other.number, number) or _same(other.caller_id, number):
                return True
            own = other.own_caller_id or {}
            for part in ("verified", "pending"):
                if isinstance(own.get(part), dict) and _same(own[part].get("number"), number):
                    if not (record.account and other.account == record.account):
                        return True
        return False

    def _forget_at_telnyx(self, number: str, business_id: str) -> None:
        if not number or self._in_use_elsewhere(number, business_id):
            return
        if _same(number, self._env.get("MWP_CALLER_ID", "")) or _same(
                number, self._env.get("MWP_CALLING_LINE_NUMBER", "")):
            return
        client = self._telnyx()
        if client is None:
            return
        try:
            client.delete(number)
        except TelnyxError as exc:
            logger.warning("own caller id: delete %s at Telnyx failed (%s)", last2(number), exc.status)

    # -- the routes ------------------------------------------------------------

    def status(self, body: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
        record, error = self._record(body)
        if error is not None:
            return error
        record = self._refresh_email(record, body)
        own = record.own_caller_id or {}
        verified = own.get("verified") if isinstance(own.get("verified"), dict) else None
        pending = own.get("pending") if isinstance(own.get("pending"), dict) else None
        now = self._clock()
        in_use = verified_own_number(record, self._env, now=now)
        out: dict[str, Any] = {
            "available": True,
            "calling_line": str(self._env.get("MWP_CALLING_LINE_NUMBER", "") or ""),
            "text_allowed": str(self._env.get(SMS_ENV, "")).strip() == "1",
            "verified_number": verified["number"] if verified else "",
            "in_use": bool(in_use),
            "pending_number": (pending["number"] if pending and now - float(
                pending.get("started_at", 0)) < PENDING_SECONDS else ""),
            "lapsed_at": float(own.get("lapsed_at") or 0),
            "lapsed_why": str(own.get("lapsed_why") or ""),
            # WP82c-8c: the app says which number and why, and the number
            # WorkPal really calls from now ("" when it won't call).
            "lapsed_number": str(own.get("lapsed_number") or ""),
            "calls_from": self._calls_from(record),
            "pending_method": (pending or {}).get("method", "call"),
            "held_until": self._limits.held_until(
                now, record.business_id, str((pending or verified or {}).get("number") or "")),
        }
        return 200, out

    def start(self, body: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
        # No lock is held across a network call, and the pool is never read
        # under the registry lock (the pool takes its own lock first).
        record, error = self._record(body)
        if error is not None:
            return error
        number = us_number(body.get("number"))
        if not number:
            return 200, {"status": "cant_use"}
        method = "sms" if (body.get("method") == "sms" and str(
            self._env.get(SMS_ENV, "")).strip() == "1") else "call"
        now = self._clock()
        try:
            daily_max = int(str(self._env.get(DAILY_MAX_ENV, "") or DEFAULT_DAILY_MAX))
        except ValueError:
            daily_max = 0
        # Every attempt counts, refusals included, so nobody can ask without
        # limit which numbers are taken.
        refusal = self._limits.take_send(now, record.business_id, record.account,
                                         number, max(daily_max, 0))
        if refusal == "held":
            return 200, {"status": "held", "until": self._limits.until}
        if refusal == "global":
            if self._alert is not None and not self._limits.alerted_today(now):
                try:
                    if self._alert("own_caller_id_daily_max") is not False:
                        self._limits.mark_alerted(now)
                except Exception:  # noqa: BLE001
                    pass
            return 200, {"status": "limit"}
        if refusal:
            return 200, {"status": "limit"}
        if self._cant_use(number, record):
            return 200, {"status": "cant_use"}
        client = self._telnyx()
        if client is None:
            return 404, {"error": "not_available"}
        try:
            if client.account_owns(number):
                return 200, {"status": "cant_use"}
        except TelnyxError as exc:
            logger.warning("own caller id: ownership check failed (%s)", exc.status)
            return 502, {"error": "carrier_unreachable"}
        try:
            client.start(number, method)
        except TelnyxError as exc:
            # Includes Telnyx refusing a number it already holds as verified:
            # the same answer as any failed send.
            logger.warning("own caller id: code to %s not sent (%s)", last2(number), exc.status)
            return 200, {"status": "send_failed"}
        with self._lock():
            fresh = self._registry.by_id(record.business_id)
            if fresh is None:
                return 404, {"error": "unknown_business"}
            own = dict(fresh.own_caller_id or {})
            own.pop("lapsed_at", None)
            own.pop("lapsed_number", None)
            own["pending"] = {"number": number, "started_at": now, "method": method}
            self._save(fresh, own)
        logger.info("own caller id: code sent to %s for %s", last2(number), record.business_id)
        return 200, {"status": "code_sent", "method": method, "number": number}

    def verify(self, body: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
        code = body.get("code")
        if not isinstance(code, str) or not code.isdigit() or not 4 <= len(code) <= 8:
            return 400, {"error": "code_required"}
        record, error = self._record(body)
        if error is not None:
            return error
        own = record.own_caller_id or {}
        pending = own.get("pending") if isinstance(own.get("pending"), dict) else None
        now = self._clock()
        if not pending or now - float(pending.get("started_at", 0)) >= PENDING_SECONDS:
            return 200, {"status": "expired"}
        # The number comes from this business's own pending record, never
        # from the request.
        number = str(pending.get("number") or "")
        held = self._limits.held_until(now, record.business_id, number)
        if held:
            return 200, {"status": "held", "until": held}
        client = self._telnyx()
        if client is None:
            return 404, {"error": "not_available"}
        try:
            confirmed = client.verify(number, code)
        except TelnyxError as exc:
            if exc.status in (400, 422):
                held, left = self._limits.note_wrong(now, record.business_id, number)
                if held:
                    return 200, {"status": "held", "until": held}
                return 200, {"status": "wrong_code", "tries_left": left}
            # Our key, Telnyx or the network: never the owner's wrong code.
            logger.warning("own caller id: code check failed (%s)", exc.status)
            return 502, {"error": "carrier_unreachable"}
        if not confirmed:
            logger.warning("own caller id: Telnyx answered without a verified time")
            return 502, {"error": "carrier_unreachable"}
        with self._lock():
            fresh = self._registry.by_id(record.business_id)
            cur = (fresh.own_caller_id or {}) if fresh is not None else {}
            still = cur.get("pending") if isinstance(cur.get("pending"), dict) else None
            if fresh is None or not still or not _same(still.get("number"), number):
                return 200, {"status": "expired"}  # removed or restarted meanwhile
            old = cur.get("verified") if isinstance(cur.get("verified"), dict) else None
            email = body.get("owner_email")
            email = email.strip()[:254] if isinstance(email, str) else ""
            self._save(fresh, {"verified": {
                "number": number, "verified_at": now, "checked_at": now,
                # WP82c-8b: what a later re-check compares against, and
                # where the one lapse email goes.
                "owner_phone": str(fresh.owner_phone or ""), "email": email}})
        if old and not _same(old.get("number"), number):
            self._forget_at_telnyx(str(old.get("number") or ""), record.business_id)
        logger.info("own caller id: %s verified for %s", last2(number), record.business_id)
        return 200, {"status": "verified", "number": number}


    def remove(self, body: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
        with self._lock():
            record, error = self._record(body)
            if error is not None:
                return error
            own = record.own_caller_id or {}
            numbers = [own[p].get("number") for p in ("verified", "pending")
                       if isinstance(own.get(p), dict)]
            self._save(record, {})
        for number in numbers:
            self._forget_at_telnyx(str(number or ""), record.business_id)
        return 200, {"status": "removed"}

    # -- the recheck -------------------------------------------------------------

    def recheck(self) -> dict[str, int]:
        """Twice a day: is every verified number still verified at Telnyx?
        Gone: dropped, the owner sees it in the app. Telnyx unreachable: left
        alone (after 36 hours unchecked it stops being used, no notice).
        A business whose calls are off loses its number."""
        counts = {"checked": 0, "lapsed": 0, "cleared": 0, "errors": 0}
        if not enabled(self._env):
            return counts
        client = self._telnyx()
        now = self._clock()
        for record in list(self._registry.all()):
            own = record.own_caller_id or {}
            verified = own.get("verified") if isinstance(own.get("verified"), dict) else None
            if not verified:
                continue
            number = str(verified.get("number") or "")
            if not record.calls_allowed:
                cleared = False
                with self._lock():
                    fresh = self._registry.by_id(record.business_id)
                    if fresh is not None and not fresh.calls_allowed:
                        self._save(fresh, {})
                        cleared = True
                if cleared:
                    self._forget_at_telnyx(number, record.business_id)
                    counts["cleared"] += 1
                continue
            why = needs_confirming(record, verified, now)
            if why:
                if self._lapse(record.business_id, number, now, why):
                    counts["lapsed"] += 1
                continue
            if client is None or now - float(verified.get("checked_at") or 0) < RECHECK_SECONDS:
                continue
            try:
                still = client.is_verified(number)
            except TelnyxError as exc:
                logger.warning("own caller id: recheck of %s failed (%s)", last2(number), exc.status)
                counts["errors"] += 1
                continue
            if not still:
                if self._lapse(record.business_id, number, now, "carrier"):
                    counts["lapsed"] += 1
                continue
            with self._lock():
                fresh = self._registry.by_id(record.business_id)
                cur = (fresh.own_caller_id or {}).get("verified") if fresh else None
                if not isinstance(cur, dict) or not _same(cur.get("number"), number):
                    continue  # changed meanwhile
                self._save(fresh, {**fresh.own_caller_id,
                                   "verified": {**cur, "checked_at": now}})
                counts["checked"] += 1
        return counts

    def _lapse(self, business_id: str, number: str, now: float, why: str) -> bool:
        """Drop the number (the owner sees it in the app) and email them
        once. Only for a real reason: Telnyx says it's no longer verified,
        a year has passed, or the owner's phone changed; never because
        Telnyx couldn't be reached."""
        with self._lock():
            fresh = self._registry.by_id(business_id)
            cur = (fresh.own_caller_id or {}).get("verified") if fresh else None
            if not isinstance(cur, dict) or not _same(cur.get("number"), number):
                return False  # changed meanwhile
            email = str(cur.get("email") or "") or self._workspace_email(fresh)
            after = self._save(fresh, {"lapsed_at": now, "lapsed_number": number,
                                       "lapsed_why": why})
        logger.info("own caller id: %s needs confirming for %s (%s)", last2(number),
                    business_id, why)
        if why != "carrier":  # Telnyx still holds it: forget it so it can be verified again
            self._forget_at_telnyx(number, business_id)
        # The number WorkPal really calls from now, named in the email ("" when
        # there is none, and the email says so).
        from .scheduler_driver import outbound_caller_id

        try:
            fallback, how = outbound_caller_id(after, self._env)
        except Exception:  # noqa: BLE001
            fallback, how = None, "skip"
        fallback = (fallback or "") if how in ("own", "calling_line") else ""
        if email and self._notify is not None:
            kind = {"year": "own_lapsed_year", "phone": "own_lapsed_phone"}.get(why, "own_lapsed")
            try:
                self._notify(kind=kind, to=email, number=number, calling_line=fallback)
            except Exception:  # noqa: BLE001 - the app still shows it
                logger.warning("own caller id: lapse email not sent", exc_info=False)
        return True
