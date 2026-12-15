"""Each business gets its own number at signup, from a pool (WP82c-carrier).

Owner decisions, 2026-12-14: every business has its own phone number (the
business is known from the number called); signup must make a business
voice-ready by itself; numbers go only to businesses on a trial or a paid
plan. The LiveKit SDK this repo uses can't search or buy numbers, so the
operator buys numbers into the LiveKit project ahead of time and lists them
in a pool file (``MWP_NUMBER_POOL``). At provisioning the worker reserves
the next free one, wires it through the carrier (provisioning.py), and
writes it to the business's registry record.

The pool file holds numbers and who holds them; never a secret. Every change
happens under one cross-process file lock, in a crash-safe order:

    free -> claiming:<business> -> (carrier claim) -> registry write -> held

A retry finds the business's own ``claiming`` entry first, so a crash after
the claim never hands the business a second number. A ``claiming`` entry is
never handed to anyone else. Released numbers cool for 90 days before anyone
else gets them; the same account coming back inside that window gets its old
number back.

Logs carry the business id and the last two digits only.
"""
from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

from .business_registry import BusinessRecord, FileBusinessRegistry, file_lock, numbers_match

logger = logging.getLogger(__name__)

ENV = "MWP_NUMBER_POOL"
COOLING_SECONDS = 90 * 24 * 3600
CLAIM_TIMEOUT_SECONDS = 20.0  # under the web's 30-second provisioning wait
LOW_POOL = 3
MAX_NUMBERS_PER_ACCOUNT = 5


class PoolUnreadable(Exception):
    """The pool file exists but can't be read: refuse claims, never 'empty'."""


def last_two(number: str | None) -> str:
    digits = "".join(ch for ch in str(number or "") if ch.isdigit())
    return f"…{digits[-2:]}" if digits else "…"


def _locked(target: Path):
    return file_lock(target)


class NumberPool:
    def __init__(self, path: str | Path, *, clock: Callable[[], float] = time.time) -> None:
        self.path = Path(path)
        self._clock = clock

    # -- storage -------------------------------------------------------------

    def _read(self) -> dict[str, dict]:
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}
        except OSError as exc:
            raise PoolUnreadable(str(exc)) from exc
        try:
            data = json.loads(text)
            numbers = data["numbers"]
            if not isinstance(numbers, dict) or not all(
                    isinstance(v, dict) for v in numbers.values()):
                raise ValueError("bad shape")
            return {str(k): dict(v) for k, v in numbers.items()}
        except (ValueError, KeyError, TypeError) as exc:
            raise PoolUnreadable("malformed pool file") from exc

    def _read_waiting(self) -> dict[str, dict]:
        """WP82c-2: businesses on a live plan waiting for a number."""
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        waiting = data.get("waiting") if isinstance(data, dict) else None
        if not isinstance(waiting, dict):
            return {}
        return {str(k): dict(v) for k, v in waiting.items() if isinstance(v, dict)}

    def _write(self, numbers: dict[str, dict], waiting: dict[str, dict] | None = None) -> None:
        if waiting is None:
            waiting = self._read_waiting()
        body: dict[str, Any] = {"numbers": numbers}
        if waiting:
            body["waiting"] = waiting
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps(body, indent=2, sort_keys=True), encoding="utf-8")
        os.replace(tmp, self.path)

    def add_waiting(self, business_id: str, account: str, owner_email: str) -> None:
        with _locked(self.path):
            numbers = self._read()
            waiting = self._read_waiting()
            entry = waiting.get(business_id) or {"since": self._clock()}
            entry["account"] = account
            if owner_email:
                entry["owner_email"] = owner_email[:254]
            waiting[business_id] = entry
            self._write(numbers, waiting)

    def waiting(self) -> list[tuple[str, dict]]:
        """Oldest first."""
        with _locked(self.path):
            self._read()  # refuse an unreadable file
            return sorted(self._read_waiting().items(), key=lambda kv: kv[1].get("since", 0))

    def drop_waiting(self, business_id: str) -> None:
        with _locked(self.path):
            numbers = self._read()
            waiting = self._read_waiting()
            if waiting.pop(business_id, None) is not None:
                self._write(numbers, waiting)

    def mark_long_wait(self, business_id: str) -> bool:
        """True the first time only: support hears once per waiting business."""
        with _locked(self.path):
            numbers = self._read()
            waiting = self._read_waiting()
            entry = waiting.get(business_id)
            if entry is None or entry.get("long_wait_alerted"):
                return False
            entry["long_wait_alerted"] = True
            waiting[business_id] = entry
            self._write(numbers, waiting)
            return True

    def mark_ready_emailed(self, number: str) -> bool:
        """True the first time only: one "number ready" email per claim."""
        with _locked(self.path):
            numbers = self._read()
            entry = numbers.get(number)
            if not entry or entry.get("ready_emailed_since") == entry.get("since"):
                return False
            entry["ready_emailed_since"] = entry.get("since")
            numbers[number] = entry
            self._write(numbers)
            return True

    # -- operator ------------------------------------------------------------

    def entries(self) -> dict[str, dict]:
        with _locked(self.path):
            return self._read()

    def add(self, numbers: list[str], *, source: str = "") -> int:
        """Add bought numbers as free. A number already listed is left alone.
        ``source`` ("autobuy", WP82c-4a) records who bought it."""
        added = 0
        with _locked(self.path):
            data = self._read()
            for raw in numbers:
                number = str(raw).strip()
                if not number or any(numbers_match(number, n) for n in data):
                    continue
                data[number] = {"state": "free", **({"source": source} if source else {})}
                added += 1
            self._write(data)
        return added

    def entry_for(self, business_id: str) -> tuple[str, dict] | None:
        for number, entry in self.entries().items():
            if (entry.get("business_id") == business_id
                    and entry.get("state") in ("claiming", "held", "releasing")):
                return number, entry
        return None

    def take_alert_slot(self) -> bool:
        """At most one low-pool email a day, however many signups wait."""
        today = time.strftime("%Y-%m-%d", time.gmtime(self._clock()))
        marker = Path(str(self.path) + ".alerted")
        with _locked(self.path):
            try:
                if marker.read_text(encoding="utf-8").strip() == today:
                    return False
            except OSError:
                pass
            marker.write_text(today, encoding="utf-8")
            return True

    def free_count(self) -> int:
        now = self._clock()
        return sum(1 for e in self.entries().values() if self._is_free(e, now, None))

    @staticmethod
    def _own_cooling(entry: dict, account: str | None, business_id: str | None) -> bool:
        """WP82c-3: a cooling number waits for the business that held it
        (and its account), never a sister business."""
        return (entry.get("state") == "cooling" and bool(business_id)
                and entry.get("business_id") == business_id
                and (not entry.get("account") or entry.get("account") == account))

    @classmethod
    def _is_free(cls, entry: dict, now: float, account: str | None,
                 business_id: str | None = None) -> bool:
        state = entry.get("state")
        if state == "free":
            return True
        if state == "cooling":
            if cls._own_cooling(entry, account, business_id):
                return True  # the same business gets its old number back
            return float(entry.get("cooling_until") or 0) <= now
        return False

    # -- claiming --------------------------------------------------------------

    def reserve(self, record: BusinessRecord, registry: Any, *,
                reclaim_releasing: bool = False,
                wanted_at: float | None = None) -> tuple[str, str | None]:
        """Step 1, under the lock: ``(held|claiming, number)``, ``(pending,
        None)`` when nothing is free, or ``(refused, reason)``.

        Only ``assign`` calls this, inside the business lock. With
        ``reclaim_releasing`` (a live plan asked, WP82c-3) a release left
        half-done is taken back: the claim re-wires the same number.
        ``wanted_at`` is when a live plan last asked (the release fence);
        it defaults to now."""
        now = self._clock()
        asked = now if wanted_at is None else float(wanted_at)
        with _locked(self.path):
            data = self._read()
            for number, entry in data.items():
                if entry.get("business_id") == record.business_id:
                    if entry.get("state") in ("claiming", "held"):
                        return entry["state"], number
                    if entry.get("state") == "releasing":
                        if not reclaim_releasing:
                            return "busy", number
                        entry.update(state="claiming", wanted_at=asked)
                        data[number] = entry
                        self._write(data)
                        logger.warning("number pool: %s takes back a half-released %s",
                                       record.business_id, last_two(number))
                        return "claiming", number
            account = str(getattr(record, "account", "") or "")
            if account:
                holding = sum(
                    1 for e in data.values()
                    if e.get("account") == account and (
                        e.get("state") in ("claiming", "held")
                        # WP82c-3: numbers cooling for the account's other
                        # businesses count too, so cycling businesses can't
                        # drain the pool.
                        or (e.get("state") == "cooling"
                            and e.get("business_id") != record.business_id
                            and float(e.get("cooling_until") or 0) > now)))
                if holding >= MAX_NUMBERS_PER_ACCOUNT:
                    return "refused", "account_cap"
            others = [r for r in registry.all() if r.business_id != record.business_id]
            # This business's own cooling number first, then the rest.
            order = sorted(data.items(), key=lambda kv: (
                not self._own_cooling(kv[1], account or None, record.business_id), kv[0]))
            for number, entry in order:
                if not self._is_free(entry, now, account or None, record.business_id):
                    continue
                if any(r.number and numbers_match(number, r.number) for r in others):
                    continue  # one number, one business: never hand out a used one
                data[number] = {"state": "claiming", "business_id": record.business_id,
                                "account": account, "since": now, "wanted_at": asked}
                self._write(data)
                return "claiming", number
            return "pending", None

    def confirm(self, record: BusinessRecord, number: str, registry: Any) -> BusinessRecord:
        """Step 3, under the lock: write the registry, then mark it held."""
        with _locked(self.path):
            data = self._read()
            entry = data.get(number) or {}
            if entry.get("business_id") != record.business_id or entry.get("state") not in (
                    "claiming", "held"):
                raise RuntimeError("pool entry is no longer this business's")
            with file_lock(registry.path):  # pool lock first, then registry
                current = registry.by_id(record.business_id) or record
                if any(r.business_id != record.business_id and r.number
                       and numbers_match(number, r.number) for r in registry.all()):
                    raise RuntimeError("number already held by another business")
                saved = registry.register(dataclasses.replace(current, number=number,
                                                              caller_id=number))
            entry["state"] = "held"
            data[number] = entry
            self._write(data)
            return saved

    def business_lock(self, business_id: str):
        """One claim or release per business at a time, across processes
        (WP82c-2), held through the LiveKit calls. Order: business, pool,
        registry."""
        return _locked(Path(f"{self.path}.{business_id}"))

    def stamp_wanted(self, business_id: str) -> None:
        """Mark that a live plan asked for this business's number now: a
        release decided before this moment is stale and refused."""
        with _locked(self.path):
            data = self._read()
            for number, entry in data.items():
                if (entry.get("business_id") == business_id
                        and entry.get("state") in ("claiming", "held")):
                    entry["wanted_at"] = self._clock()
                    data[number] = entry
                    self._write(data)
                    return

    def release(self, business_id: str, registry: Any, unwire: Callable[[str], None], *,
                account: str | None = None, ended_at: float | None = None) -> dict[str, Any]:
        """Give a business's number back (plan ended, or the operator).

        Unwire first (rule, then trunk); then clear the record's number and
        caller ID; then cool for 90 days. A refusal is final (``released``
        False with a reason); an unwire failure raises and the number stays
        held, never reissued. Never touches a line set up by hand.
        """
        with self.business_lock(business_id):
            with _locked(self.path):
                data = self._read()
                found = [(n, e) for n, e in data.items()
                         if e.get("business_id") == business_id
                         and e.get("state") in ("claiming", "held", "releasing")]
                if not found:
                    self._drop_waiting(data, business_id)
                    return {"released": False, "reason": "nothing_held"}
                number, entry = found[0]
                if account and entry.get("account") and entry["account"] != account:
                    return {"released": False, "reason": "account_mismatch"}
                if ended_at is not None and float(entry.get("wanted_at") or 0) > float(ended_at):
                    return {"released": False, "reason": "stale"}
                record = registry.by_id(business_id)
                if record is not None and record.number and not numbers_match(record.number, number):
                    return {"released": False, "reason": "hand_made"}
                previous = entry.get("state")
                entry["state"] = "releasing"
                data[number] = entry
                self._write(data)
            try:
                unwire(number)
            except Exception:
                try:
                    with _locked(self.path):
                        data = self._read()
                        entry = data.get(number) or {}
                        entry["state"] = "held" if previous == "releasing" else previous
                        data[number] = entry
                        self._write(data)
                except Exception:  # noqa: BLE001
                    logger.warning("number pool: %s left releasing (%s); a retry finishes it",
                                   business_id, last_two(number))
                raise
            with _locked(self.path):
                data = self._read()
                with file_lock(registry.path):
                    record = registry.by_id(business_id)
                    if record is not None and record.number and numbers_match(record.number, number):
                        registry.register(dataclasses.replace(record, number="", caller_id=""))
                hold_until = self._clock() + COOLING_SECONDS
                entry = data.get(number) or {}
                entry.update(state="cooling", cooling_until=hold_until)
                data[number] = entry
                self._drop_waiting(data, business_id)
                self._write(data)
        return {"released": True, "number": number, "hold_until": hold_until}

    def _drop_waiting(self, data: dict, business_id: str) -> None:
        """Called under the pool lock: a released business stops waiting."""
        waiting = self._read_waiting()
        if waiting.pop(business_id, None) is not None:
            self._write(data, waiting)


WAITING_DAYS = 30


def fill_waiting(pool: NumberPool, registry: Any, carrier_factory: Callable[[], Any], *,
                 env: Any = None, opener: Any = None,
                 low_pool_alert: Callable[[int], None] | None = None) -> int:
    """WP82c-2: numbers arrived; give them to waiting businesses, oldest
    first, and email each owner once that their number is ready. Runs in the
    worker only (one process wires LiveKit). Returns how many were filled."""
    from .support_alert import send_long_wait_alert, send_owner_number_email

    filled = 0
    long_waits = 0
    result_pending_seen = False
    try:
        queue = pool.waiting()
    except PoolUnreadable:
        return 0
    now = pool._clock()
    for business_id, entry in queue:
        if now - float(entry.get("since") or now) > WAITING_DAYS * 86400:
            # Product decision: a business on a plan keeps waiting until we
            # supply a number; support hears once. (A plan that ends leaves
            # the list through the release.)
            if pool.mark_long_wait(business_id):
                long_waits += 1
        record = registry.by_id(business_id)
        if record is None:
            pool.drop_waiting(business_id)
            continue
        if result_pending_seen:
            continue
        result = assign(pool, registry, carrier_factory, record,
                        low_pool_alert=low_pool_alert,
                        owner_email=str(entry.get("owner_email") or ""),
                        wanted_at=float(entry.get("since") or now))
        if result.get("status") != "held":
            if result.get("status") == "pending" and not result.get("retry"):
                result_pending_seen = True  # the pool is empty again
            continue
        filled += 1
        to = str(entry.get("owner_email") or "")
        try:
            if to and pool.mark_ready_emailed(result["number"]):
                send_owner_number_email(kind="ready", to=to, number=result["number"],
                                        env=env, opener=opener)
        except Exception:  # noqa: BLE001 - a failed email never undoes the fill
            logger.warning("number pool: ready email for %s failed", business_id)
    if long_waits:
        try:
            send_long_wait_alert(waiting=long_waits, env=env, opener=opener)
        except Exception:  # noqa: BLE001
            logger.warning("number pool: long-wait alert failed")
    return filled


def release_with_carrier(pool: NumberPool, registry: Any, carrier_factory: Callable[[], Any],
                         business_id: str, **kwargs: Any) -> dict[str, Any]:
    """Release through the carrier: rule first, then trunk; bounded wait."""
    def unwire(number: str) -> None:
        async def _go() -> None:
            carrier = carrier_factory()
            try:
                await asyncio.wait_for(
                    carrier.release_number(business_id=business_id, number=number),
                    CLAIM_TIMEOUT_SECONDS)
            finally:
                closer = getattr(carrier, "aclose", None)
                if closer is not None:
                    try:
                        await closer()
                    except Exception:  # noqa: BLE001
                        pass

        _run(_go())

    return pool.release(business_id, registry, unwire, **kwargs)


def pool_number_not_held_by(number: str, business_id: str, env: Any = None) -> bool:
    """True when ``number`` is a pool number this business doesn't hold
    (free, cooling, or another business's). Unsure (unreadable) is True."""
    pool = pool_from_env(env)
    if pool is None or not number:
        return False
    try:
        entries = pool.entries()
    except PoolUnreadable:
        return True
    for pooled, entry in entries.items():
        if numbers_match(pooled, number):
            return not (entry.get("business_id") == business_id
                        and entry.get("state") in ("claiming", "held"))
    return False


def pool_number_status(number: str, env: Any = None) -> str:
    """WP82c-4b: "pool" when ``number`` is in the pool (any state),
    "not_pool" when it isn't or no pool is configured, "unknown" when
    the pool can't be read. Pool numbers are LiveKit numbers, which
    take calls in but can't dial out."""
    pool = pool_from_env(env)
    if pool is None or not number:
        return "not_pool"
    try:
        entries = pool.entries()
    except PoolUnreadable:
        return "unknown"
    return "pool" if any(numbers_match(p, number) for p in entries) else "not_pool"


def pool_from_env(env: Any = None) -> NumberPool | None:
    env = os.environ if env is None else env
    path = str(env.get(ENV, "") or "").strip()
    return NumberPool(path) if path else None


def assign(pool: NumberPool, registry: FileBusinessRegistry,
           carrier_factory: Callable[[], Any], record: BusinessRecord, *,
           low_pool_alert: Callable[[int], None] | None = None,
           owner_email: str = "", plan_live: bool = False,
           wanted_at: float | None = None) -> dict[str, Any]:
    """Give one business its number. Never raises; the result says where it
    stands: ``held`` (with the number), ``pending`` (none free yet, or a claim
    to retry) or ``refused`` (with a reason). Signup goes on either way.

    ``plan_live`` (WP82c-3): only the web's provision for a plan it sees as
    live sets it. It may take back a half-released number and it stamps the
    release fence. The waiting-list fill passes ``wanted_at`` instead."""
    try:
        lock = pool.business_lock(record.business_id)
        lock.__enter__()
    except Exception:  # noqa: BLE001
        return {"status": "pending"}
    try:
        result = _assign_locked(pool, registry, carrier_factory, record,
                                low_pool_alert=low_pool_alert,
                                reclaim_releasing=plan_live, wanted_at=wanted_at)
        try:
            if result.get("status") == "held":
                if plan_live:
                    pool.stamp_wanted(record.business_id)
                pool.drop_waiting(record.business_id)
            elif result.get("status") == "pending" or result.get("reason") == "pool_unreadable":
                # WP82c-2: the worker fills this business as soon as numbers
                # arrive, without waiting for the owner to sign in.
                pool.add_waiting(record.business_id,
                                 str(getattr(record, "account", "") or ""), owner_email)
        except Exception:  # noqa: BLE001
            pass
        return result
    finally:
        lock.__exit__(None, None, None)


def _assign_locked(pool: NumberPool, registry: FileBusinessRegistry,
                   carrier_factory: Callable[[], Any], record: BusinessRecord, *,
                   low_pool_alert: Callable[[int], None] | None = None,
                   reclaim_releasing: bool = False,
                   wanted_at: float | None = None) -> dict[str, Any]:
    try:
        own = pool.entry_for(record.business_id)
        current = registry.by_id(record.business_id) or record
        if current.number and (own is None or not numbers_match(current.number, own[0])):
            # A line set up by hand (the pilot's, or one an operator put on
            # the record): never replace it.
            return {"status": "held", "number": current.number}
        state, value = pool.reserve(record, registry, reclaim_releasing=reclaim_releasing,
                                    wanted_at=wanted_at)
    except PoolUnreadable:
        logger.warning("number pool: unreadable; no claim for %s", record.business_id)
        return {"status": "refused", "reason": "pool_unreadable"}
    except Exception:  # noqa: BLE001
        logger.exception("number pool: reserve failed for %s", record.business_id)
        return {"status": "pending"}
    if state == "busy":
        return {"status": "pending", "retry": True}  # being released right now
    if state == "refused":
        logger.warning("number pool: %s refused (%s)", record.business_id, value)
        return {"status": "refused", "reason": value}
    if state == "pending":
        logger.warning("number pool: empty; %s waits for a number", record.business_id)
        if low_pool_alert is not None:
            _alert(pool, low_pool_alert, 0)
        return {"status": "pending"}
    number = str(value)
    # A held number is claimed again too: the claim replaces, never adds, so
    # it re-wires a line a half-done release left broken.
    try:
        _run(_claim(carrier_factory, record.business_id, number))
        pool.confirm(record, number, registry)
    except Exception as exc:  # noqa: BLE001 - the entry stays claiming: a retry uses it
        # The error's type only: its text could carry the full number.
        logger.warning("number pool: claim for %s (%s) failed (%s); will retry",
                       record.business_id, last_two(number), type(exc).__name__)
        return {"status": "pending", "retry": True}
    logger.info("number pool: %s holds %s", record.business_id, last_two(number))
    if low_pool_alert is not None:
        try:
            left = pool.free_count()
        except Exception:  # noqa: BLE001
            left = None
        if left is not None and left < LOW_POOL:
            _alert(pool, low_pool_alert, left)
    return {"status": "held", "number": number}


async def _claim(carrier_factory: Callable[[], Any], business_id: str, number: str) -> Any:
    carrier = carrier_factory()
    try:
        return await asyncio.wait_for(
            carrier.claim_number(business_id=business_id, number=number),
            CLAIM_TIMEOUT_SECONDS)
    finally:
        closer = getattr(carrier, "aclose", None)
        if closer is not None:
            try:
                await closer()
            except Exception:  # noqa: BLE001
                pass


def _alert(pool: NumberPool, fn: Callable[[int], None], left: int) -> None:
    try:
        if pool.take_alert_slot():
            fn(left)
    except Exception:  # noqa: BLE001
        logger.warning("number pool: low-pool alert failed")


def _run(coro: Any) -> Any:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    # Called from inside a loop (not the worker API's threads): run it apart.
    out: dict[str, Any] = {}

    def _go() -> None:
        try:
            out["value"] = asyncio.run(coro)
        except BaseException as exc:  # noqa: BLE001
            out["error"] = exc

    t = threading.Thread(target=_go)
    t.start()
    t.join()
    if "error" in out:
        raise out["error"]
    return out.get("value")


# -- operator command -----------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    """``python -m mwp_voice.number_pool list | add <number>... | release <business_id>``"""
    import argparse

    from .voice_config import resolve_business_registry

    parser = argparse.ArgumentParser(prog="mwp-number-pool")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    add = sub.add_parser("add")
    add.add_argument("numbers", nargs="+")
    rel = sub.add_parser("release")
    rel.add_argument("business_id")
    auto = sub.add_parser("autobuy", help="WP82c-4a: what one auto-buy pass would do")
    auto.add_argument("--dry-run", action="store_true", required=True,
                      help="read local state only: signs nothing, calls nothing")
    args = parser.parse_args(argv)
    pool = pool_from_env()
    if pool is None:
        print(f"{ENV} is not set.", file=sys.stderr)
        return 2
    if args.cmd == "autobuy":
        from . import number_autobuy

        result = number_autobuy.tick(pool, dry_run=True)
        print(json.dumps(result, sort_keys=True))
        return 0
    try:
        if args.cmd == "list":
            for number, entry in sorted(pool.entries().items()):
                print(number, entry.get("state"), entry.get("business_id", ""))
            return 0
        if args.cmd == "add":
            print(f"Added {pool.add(args.numbers)} number(s).")
            return 0
        registry_path = resolve_business_registry()
        if not registry_path:
            print("MWP_BUSINESS_REGISTRY is not set.", file=sys.stderr)
            return 2
        from .provisioning import LiveKitNumberCarrier

        def unwire(number: str) -> None:
            async def _go() -> None:
                carrier = LiveKitNumberCarrier()
                try:
                    await carrier.release_number(business_id=args.business_id,
                                                 number=number)
                finally:
                    await carrier.aclose()

            _run(_go())

        result = pool.release(args.business_id, FileBusinessRegistry(registry_path), unwire)
        print(f"Released {last_two(result['number'])}; it cools for 90 days."
              if result.get("released") else f"Not released: {result.get('reason')}.")
        return 0
    except PoolUnreadable:
        print("The pool file can't be read; fix it before changing anything.",
              file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001
        print(f"Not done: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
