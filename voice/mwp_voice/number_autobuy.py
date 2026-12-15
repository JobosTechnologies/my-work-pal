"""WP82c-4a: buy pool numbers automatically when businesses are waiting.

Off unless ``MWP_NUMBER_AUTOBUY=1`` and the pool and multi-business are on.
Every bought number is a monthly cost (LiveKit bills a released number for
the whole month), so this module is built to fail closed:

* It buys only when a business on a trial or paid plan is waiting (only
  those join the waiting list) and the pool has no free number for it.
* One number per tick (ticks are five minutes apart), under three caps:
  ``MWP_NUMBER_AUTOBUY_PER_DAY`` (UTC day), ``MWP_NUMBER_AUTOBUY_TOTAL``
  (numbers this module has ever bought; default 0, so nothing is bought
  until RoseDen sets it from the price and quota) and
  ``MWP_NUMBER_AUTOBUY_PROJECT_MAX`` (numbers the LiveKit project holds,
  counted at LiveKit, so a lost local file can't overspend past it). A bad
  or negative value is 0. The need is re-checked under the state lock just
  before the order is written, so a second process can't buy a second
  number for one waiting business; the five-minute fill runs in one
  worker process today.
* Its state (counters, the order in flight, pauses, alert days) lives in
  ``<pool>.autobuy`` with its own lock, never in the pool file, so a pool
  write can't drop it. A missing pool file means no buying at all.
* Search, then write the exact number to the order record, then buy. After
  a crash, only that exact number is adopted into the pool, and only if
  LiveKit lists it. An unknown project number (the pilot's line, a number
  bought by hand, another deployment's) is never adopted. If LiveKit can't
  be listed, nothing is adopted and nothing is bought.
* No lock is held during a LiveKit call. The order record serialises buyers
  across processes.
* Any LiveKit error pauses buying for an hour, with one support email a
  day. Never a retry inside the tick, so never a double buy.
* The signed token carries the SIP admin grant only and lives 60 seconds.
  Logs carry the last two digits of a number at most; never the token, a
  request body or an error body.
"""
from __future__ import annotations

import json
import logging
import os
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Callable, Mapping

from .business_registry import file_lock, numbers_match

logger = logging.getLogger("mwp_voice.number_autobuy")

ENV = "MWP_NUMBER_AUTOBUY"
PER_DAY_ENV = "MWP_NUMBER_AUTOBUY_PER_DAY"
TOTAL_ENV = "MWP_NUMBER_AUTOBUY_TOTAL"
PROJECT_MAX_ENV = "MWP_NUMBER_AUTOBUY_PROJECT_MAX"
DEFAULT_PER_DAY = 5
DEFAULT_TOTAL = 0
DEFAULT_PROJECT_MAX = 10
ORDER_GRACE_SECONDS = 600.0      # an order not listed after this never happened
PAUSE_SECONDS = 3600.0           # after any LiveKit error
REQUEST_TIMEOUT_SECONDS = 10.0
TOKEN_TTL_SECONDS = 60
WARN_AT = 0.8                    # warn support at 80% of the total cap


class LiveKitError(Exception):
    """A LiveKit phone-number call failed. Carries no body and no number."""

    def __init__(self, kind: str, status: int = 0) -> None:
        super().__init__(f"{kind} ({status})" if status else kind)
        self.kind = kind
        self.status = status


def _last_two(number: str | None) -> str:
    digits = "".join(ch for ch in str(number or "") if ch.isdigit())
    return ("…" + digits[-2:]) if digits else ""


def _cap(env: Mapping[str, str], name: str, default: int) -> int:
    raw = env.get(name)
    if raw is None or str(raw).strip() == "":
        return default
    try:
        value = int(str(raw).strip())
    except ValueError:
        return 0
    return value if value > 0 else 0


def enabled(env: Mapping[str, str] | None = None) -> bool:
    env = os.environ if env is None else env
    from .business_services import flag_on

    return (str(env.get(ENV, "")).strip() == "1"
            and bool(str(env.get("MWP_NUMBER_POOL", "") or "").strip())
            and flag_on(env))


# -- LiveKit's PhoneNumberService over Twirp ----------------------------------

class LiveKitNumbers:
    """Search, buy and list US numbers in the LiveKit project.

    The installed livekit-api has no phone-number client, so this calls the
    Twirp endpoints directly with a short-lived token signed by the existing
    LIVEKIT_API_KEY / LIVEKIT_API_SECRET.
    """

    def __init__(self, env: Mapping[str, str] | None = None, *,
                 opener: Callable[..., Any] | None = None) -> None:
        env = os.environ if env is None else env
        url = str(env.get("LIVEKIT_URL", "") or "").strip()
        if url.startswith("wss://"):
            url = "https://" + url[len("wss://"):]
        elif url.startswith("ws://"):
            url = "http://" + url[len("ws://"):]
        self._base = url.rstrip("/") + "/twirp/livekit.PhoneNumberService/"
        self._key = str(env.get("LIVEKIT_API_KEY", "") or "")
        self._secret = str(env.get("LIVEKIT_API_SECRET", "") or "")
        self._opener = opener or urllib.request.urlopen

    def _token(self) -> str:
        from datetime import timedelta

        from livekit import api

        return (api.AccessToken(self._key, self._secret)
                .with_sip_grants(api.SIPGrants(admin=True))
                .with_ttl(timedelta(seconds=TOKEN_TTL_SECONDS))
                .to_jwt())

    def _call(self, method: str, body: Mapping[str, Any]) -> dict:
        if not (self._base.startswith("http") and self._key and self._secret):
            raise LiveKitError("not_configured")
        request = urllib.request.Request(
            self._base + method, data=json.dumps(body).encode("utf-8"), method="POST",
            headers={"Authorization": f"Bearer {self._token()}",
                     "Content-Type": "application/json"})
        try:
            with self._opener(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            raise LiveKitError("http", int(exc.code)) from None
        except Exception as exc:  # noqa: BLE001 - type only, never the text
            raise LiveKitError(type(exc).__name__) from None
        try:
            data = json.loads(raw or b"{}")
        except ValueError:
            raise LiveKitError("bad_reply") from None
        return data if isinstance(data, dict) else {}

    @staticmethod
    def _e164(item: Mapping[str, Any]) -> str:
        for key in ("e164_format", "e164Format", "phone_number", "phoneNumber", "number"):
            value = item.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return ""

    def search(self, *, limit: int = 5) -> list[str]:
        data = self._call("SearchPhoneNumbers", {"country_code": "US", "limit": limit})
        return [n for n in (self._e164(i) for i in data.get("items") or []
                            if isinstance(i, dict)) if n]

    def purchase(self, number: str) -> str:
        data = self._call("PurchasePhoneNumber", {"phone_numbers": [number]})
        for item in data.get("phone_numbers") or data.get("phoneNumbers") or []:
            if isinstance(item, dict) and numbers_match(self._e164(item), number):
                return self._e164(item)
        raise LiveKitError("not_bought")

    def held(self) -> list[str]:
        """Every number the project holds that isn't released."""
        data = self._call("ListPhoneNumbers", {"limit": 1000})
        self.total_count = int(data.get("total_count") or data.get("totalCount") or 0)
        out = []
        for item in data.get("items") or []:
            if not isinstance(item, dict):
                continue
            status = str(item.get("status", "")).upper()
            if "RELEASED" in status:
                continue
            number = self._e164(item)
            if number:
                out.append(number)
        return out


# -- state, in its own file ----------------------------------------------------

class AutobuyState:
    def __init__(self, pool_path: str | Path, *, clock: Callable[[], float] = time.time) -> None:
        self.path = Path(str(pool_path) + ".autobuy")
        self._clock = clock

    def lock(self):
        return file_lock(self.path)

    def read(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            # Unreadable state: treat the caps as used up (fail closed).
            return {"unreadable": True}
        return data if isinstance(data, dict) else {"unreadable": True}

    def write(self, data: Mapping[str, Any]) -> None:
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps(dict(data), indent=2, sort_keys=True), encoding="utf-8")
        os.replace(tmp, self.path)

    def today(self) -> str:
        return time.strftime("%Y-%m-%d", time.gmtime(self._clock()))


# -- one tick -------------------------------------------------------------------

def need(pool: Any) -> tuple[int, int]:
    """(waiting without a number on the way, free numbers).

    A waiting business that already has a pool entry (a claim in flight or
    one that failed) is not counted: buying for it again would buy a number
    every pass while its claim keeps failing.
    """
    waiting = 0
    for business_id, _info in pool.waiting():
        if pool.entry_for(business_id) is None:
            waiting += 1
    return waiting, pool.free_count()


# Alert days when the state file can't be written to (per process).
_ALERTED_IN_MEMORY: dict[str, str] = {}

Alert = Callable[[str, Mapping[str, int]], Any]


def tick(pool: Any, env: Mapping[str, str] | None = None, *,
         numbers: LiveKitNumbers | None = None, alert: Alert | None = None,
         clock: Callable[[], float] = time.time, dry_run: bool = False) -> dict:
    """One pass: settle an order in flight, else buy at most one number.

    Returns what happened, for logs and tests (no numbers in it).
    ``dry_run`` reads local state only: it signs nothing and calls nothing.
    """
    env = os.environ if env is None else env
    if not enabled(env):
        return {"action": "off"}
    if not Path(pool.path).exists():
        return {"action": "no_pool_file"}
    state = AutobuyState(pool.path, clock=clock)
    now = clock()
    per_day = _cap(env, PER_DAY_ENV, DEFAULT_PER_DAY)
    total = _cap(env, TOTAL_ENV, DEFAULT_TOTAL)
    project_max = _cap(env, PROJECT_MAX_ENV, DEFAULT_PROJECT_MAX)

    with state.lock():
        data = state.read()
    if data.get("unreadable"):
        _once_a_day(state, alert, "state_unreadable", {})
        return {"action": "state_unreadable"}
    order = data.get("ordering")
    if dry_run:
        return _dry_run(pool, data, state, per_day, total, now)
    numbers = numbers or LiveKitNumbers(env)

    if isinstance(order, dict):
        return _settle(pool, state, numbers, order, alert, now)
    paused = float(data.get("paused_at") or 0)
    if paused and now - paused < PAUSE_SECONDS:
        return {"action": "paused"}

    try:
        waiting, free = need(pool)
    except Exception:  # noqa: BLE001 - an unreadable pool buys nothing
        return {"action": "pool_unreadable"}
    if waiting <= 0 or free >= waiting:
        return {"action": "none_needed", "waiting": waiting, "free": free}

    bought_total = int(data.get("bought_total") or 0)
    bought_today = int((data.get("days") or {}).get(state.today()) or 0)
    if bought_total >= total:
        _once_a_day(state, alert, "total_cap", {"bought": bought_total, "cap": total,
                                                "waiting": waiting})
        return {"action": "total_cap"}
    if bought_today >= per_day:
        return {"action": "day_cap"}

    try:
        held = numbers.held()
        # Released numbers aren't counted, though LiveKit bills their month.
        project_count = max(len(held), int(getattr(numbers, "total_count", 0) or 0))
        if project_count >= project_max:
            _once_a_day(state, alert, "project_cap", {"held": project_count, "cap": project_max,
                                                      "waiting": waiting})
            return {"action": "project_cap"}
        known = set(pool.entries())
        candidate = next((n for n in numbers.search()
                          if not any(numbers_match(n, k) for k in known)
                          and not any(numbers_match(n, h) for h in held)), "")
    except LiveKitError as exc:
        return _pause(state, alert, exc, now)
    if not candidate:
        return {"action": "nothing_found"}

    attempt = uuid.uuid4().hex[:12]
    with state.lock():
        data = state.read()
        if data.get("unreadable") or isinstance(data.get("ordering"), dict):
            return {"action": "another_order"}   # another process got there first
        if int(data.get("bought_total") or 0) >= total:
            return {"action": "total_cap"}
        days = {k: v for k, v in (data.get("days") or {}).items() if k == state.today()}
        if int(days.get(state.today()) or 0) >= per_day:
            return {"action": "day_cap"}
        # Re-check the need under the lock: another process may have bought
        # and handed over a number while this one was searching.
        try:
            waiting_now, free_now = need(pool)
        except Exception:  # noqa: BLE001
            return {"action": "pool_unreadable"}
        if waiting_now <= 0 or free_now >= waiting_now:
            return {"action": "none_needed", "waiting": waiting_now, "free": free_now}
        # Counted at intent: a buy that fails still uses its slot (fail closed).
        data["ordering"] = {"number": candidate, "attempt": attempt, "at": now}
        data["bought_total"] = int(data.get("bought_total") or 0) + 1
        days[state.today()] = int(days.get(state.today()) or 0) + 1
        data["days"] = days
        state.write(data)
    try:
        bought = numbers.purchase(candidate)
    except LiveKitError as exc:
        # The order stays: the next tick adopts it if LiveKit lists it,
        # or drops it once the grace period has passed.
        return _pause(state, alert, exc, now)
    return _adopt(pool, state, attempt, bought, alert, bought_total + 1, total)


def _settle(pool: Any, state: AutobuyState, numbers: LiveKitNumbers, order: Mapping[str, Any],
            alert: Alert | None, now: float) -> dict:
    number = str(order.get("number") or "")
    try:
        held = numbers.held()
    except LiveKitError as exc:
        return _pause(state, alert, exc, now)   # unsure: adopt nothing, buy nothing
    if number and any(numbers_match(number, h) for h in held):
        return _adopt(pool, state, str(order.get("attempt") or ""), number, alert, None, None)
    if now - float(order.get("at") or 0) < ORDER_GRACE_SECONDS:
        return {"action": "order_pending"}
    with state.lock():
        data = state.read()
        if (data.get("ordering") or {}).get("attempt") == order.get("attempt"):
            data.pop("ordering", None)
            state.write(data)
    logger.info("number autobuy: order for %s never landed; dropped", _last_two(number))
    # It may have been bought and listed late: support checks LiveKit for a
    # number held by nobody.
    _once_a_day(state, alert, "order_dropped", {})
    return {"action": "order_dropped"}


def _adopt(pool: Any, state: AutobuyState, attempt: str, number: str, alert: Alert | None,
           bought_total: int | None, total: int | None) -> dict:
    pool.add([number], source="autobuy")
    with state.lock():
        data = state.read()
        if (data.get("ordering") or {}).get("attempt") == attempt:
            data.pop("ordering", None)
            state.write(data)
    logger.info("number autobuy: bought %s and added it to the pool", _last_two(number))
    if bought_total is not None and total and bought_total >= WARN_AT * total:
        _once_a_day(state, alert, "near_total_cap", {"bought": bought_total, "cap": total})
    return {"action": "bought"}


def _pause(state: AutobuyState, alert: Alert | None, exc: LiveKitError, now: float) -> dict:
    with state.lock():
        data = state.read()
        if not data.get("unreadable"):
            data["paused_at"] = now
            state.write(data)
    logger.warning("number autobuy: LiveKit call failed (%s); paused for an hour", exc.kind)
    kind = "sign_in" if exc.status in (401, 403) else "livekit_error"
    _once_a_day(state, alert, kind, {"status": exc.status})
    return {"action": "paused", "error": exc.kind, "status": exc.status}


def _once_a_day(state: AutobuyState, alert: Alert | None, kind: str,
                counts: Mapping[str, int]) -> None:
    if alert is None:
        return
    with state.lock():
        data = state.read()
        if data.get("unreadable"):
            if _ALERTED_IN_MEMORY.get(kind) == state.today():
                return
            _ALERTED_IN_MEMORY[kind] = state.today()
        else:
            sent = dict(data.get("alerted") or {})
            if sent.get(kind) == state.today():
                return
            sent[kind] = state.today()
            data["alerted"] = sent
            state.write(data)
    try:
        alert(kind, dict(counts))
    except Exception:  # noqa: BLE001
        logger.warning("number autobuy: support alert failed")


def _dry_run(pool: Any, data: Mapping[str, Any], state: AutobuyState, per_day: int,
             total: int, now: float) -> dict:
    try:
        waiting, free = need(pool)
    except Exception:  # noqa: BLE001
        return {"action": "pool_unreadable", "dry_run": True}
    bought_total = int(data.get("bought_total") or 0)
    bought_today = int((data.get("days") or {}).get(state.today()) or 0)
    would = 0
    if not isinstance(data.get("ordering"), dict) and waiting > free:
        if bought_total < total and bought_today < per_day:
            would = 1
    return {"action": "dry_run", "dry_run": True, "waiting": waiting, "free": free,
            "bought_total": bought_total, "bought_today": bought_today,
            "total_cap": total, "day_cap": per_day, "would_buy": would,
            "order_in_flight": isinstance(data.get("ordering"), dict)}
