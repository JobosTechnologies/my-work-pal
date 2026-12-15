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
import contextlib
import dataclasses
import errno
import json
import logging
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

from .business_registry import BusinessRecord, FileBusinessRegistry, numbers_match

logger = logging.getLogger(__name__)

ENV = "MWP_NUMBER_POOL"
COOLING_SECONDS = 90 * 24 * 3600
CLAIM_TIMEOUT_SECONDS = 20.0  # under the web's 30-second provisioning wait
LOW_POOL = 3
MAX_NUMBERS_PER_ACCOUNT = 5
_THREAD_LOCK = threading.Lock()


class PoolUnreadable(Exception):
    """The pool file exists but can't be read: refuse claims, never 'empty'."""


def last_two(number: str | None) -> str:
    digits = "".join(ch for ch in str(number or "") if ch.isdigit())
    return f"…{digits[-2:]}" if digits else "…"


@contextlib.contextmanager
def _locked(target: Path):
    target.parent.mkdir(parents=True, exist_ok=True)
    with _THREAD_LOCK, open(str(target) + ".lock", "a+b") as fh:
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

    def _write(self, numbers: dict[str, dict]) -> None:
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps({"numbers": numbers}, indent=2, sort_keys=True),
                       encoding="utf-8")
        os.replace(tmp, self.path)

    # -- operator ------------------------------------------------------------

    def entries(self) -> dict[str, dict]:
        with _locked(self.path):
            return self._read()

    def add(self, numbers: list[str]) -> int:
        """Add bought numbers as free. A number already listed is left alone."""
        added = 0
        with _locked(self.path):
            data = self._read()
            for raw in numbers:
                number = str(raw).strip()
                if not number or any(numbers_match(number, n) for n in data):
                    continue
                data[number] = {"state": "free"}
                added += 1
            self._write(data)
        return added

    def entry_for(self, business_id: str) -> tuple[str, dict] | None:
        for number, entry in self.entries().items():
            if (entry.get("business_id") == business_id
                    and entry.get("state") in ("claiming", "held")):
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
    def _is_free(entry: dict, now: float, account: str | None) -> bool:
        state = entry.get("state")
        if state == "free":
            return True
        if state == "cooling":
            if account and entry.get("account") == account:
                return True  # the same account gets its old number back
            return float(entry.get("cooling_until") or 0) <= now
        return False

    # -- claiming --------------------------------------------------------------

    def reserve(self, record: BusinessRecord, registry: Any) -> tuple[str, str | None]:
        """Step 1, under the lock: ``(held|claiming, number)``, ``(pending,
        None)`` when nothing is free, or ``(refused, reason)``."""
        now = self._clock()
        with _locked(self.path):
            data = self._read()
            for number, entry in data.items():
                if (entry.get("business_id") == record.business_id
                        and entry.get("state") in ("claiming", "held")):
                    return entry["state"], number
            account = str(getattr(record, "account", "") or "")
            if account:
                holding = sum(1 for e in data.values()
                              if e.get("account") == account
                              and e.get("state") in ("claiming", "held"))
                if holding >= MAX_NUMBERS_PER_ACCOUNT:
                    return "refused", "account_cap"
            others = [r for r in registry.all() if r.business_id != record.business_id]
            # The same account's own cooling number first, then the rest.
            order = sorted(data.items(), key=lambda kv: (
                not (account and kv[1].get("state") == "cooling"
                     and kv[1].get("account") == account), kv[0]))
            for number, entry in order:
                if not self._is_free(entry, now, account or None):
                    continue
                if any(r.number and numbers_match(number, r.number) for r in others):
                    continue  # one number, one business: never hand out a used one
                data[number] = {"state": "claiming", "business_id": record.business_id,
                                "account": account, "since": now}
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

    def release(self, business_id: str, registry: Any, unwire: Callable[[str], None]) -> str | None:
        """Operator release (rollback): unwire first (rule, then trunk), then
        clear the registry's number and caller ID, then cool for 90 days. If
        unwiring fails the number stays held, never reissued."""
        with _locked(self.path):
            data = self._read()
            found = [(n, e) for n, e in data.items()
                     if e.get("business_id") == business_id
                     and e.get("state") in ("claiming", "held")]
        if not found:
            return None
        number, _entry = found[0]
        unwire(number)  # raises on failure: nothing below runs
        with _locked(self.path):
            data = self._read()
            record = registry.by_id(business_id)
            if record is not None and record.number and numbers_match(record.number, number):
                registry.register(dataclasses.replace(record, number="", caller_id=""))
            entry = data.get(number) or {}
            entry.update(state="cooling", cooling_until=self._clock() + COOLING_SECONDS)
            data[number] = entry
            self._write(data)
        return number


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


def pool_from_env(env: Any = None) -> NumberPool | None:
    env = os.environ if env is None else env
    path = str(env.get(ENV, "") or "").strip()
    return NumberPool(path) if path else None


def assign(pool: NumberPool, registry: FileBusinessRegistry,
           carrier_factory: Callable[[], Any], record: BusinessRecord, *,
           low_pool_alert: Callable[[int], None] | None = None) -> dict[str, Any]:
    """Give one business its number. Never raises; the result says where it
    stands: ``held`` (with the number), ``pending`` (none free yet, or a claim
    to retry) or ``refused`` (with a reason). Signup goes on either way."""
    try:
        own = pool.entry_for(record.business_id)
        current = registry.by_id(record.business_id) or record
        if current.number and (own is None or not numbers_match(current.number, own[0])):
            # A line set up by hand (the pilot's, or one an operator put on
            # the record): never replace it.
            return {"status": "held", "number": current.number}
        state, value = pool.reserve(record, registry)
    except PoolUnreadable:
        logger.warning("number pool: unreadable; no claim for %s", record.business_id)
        return {"status": "refused", "reason": "pool_unreadable"}
    except Exception:  # noqa: BLE001
        logger.exception("number pool: reserve failed for %s", record.business_id)
        return {"status": "pending"}
    if state == "refused":
        logger.warning("number pool: %s refused (%s)", record.business_id, value)
        return {"status": "refused", "reason": value}
    if state == "pending":
        logger.warning("number pool: empty; %s waits for a number", record.business_id)
        if low_pool_alert is not None:
            _alert(pool, low_pool_alert, 0)
        return {"status": "pending"}
    number = str(value)
    if state == "held":
        current = registry.by_id(record.business_id)
        if current is not None and current.number and numbers_match(current.number, number):
            return {"status": "held", "number": number}
    try:
        _run(_claim(carrier_factory, record.business_id, number))
        pool.confirm(record, number, registry)
    except Exception as exc:  # noqa: BLE001 - the entry stays claiming: a retry uses it
        # The error's type only: its text could carry the full number.
        logger.warning("number pool: claim for %s (%s) failed (%s); will retry",
                       record.business_id, last_two(number), type(exc).__name__)
        return {"status": "pending"}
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
    args = parser.parse_args(argv)
    pool = pool_from_env()
    if pool is None:
        print(f"{ENV} is not set.", file=sys.stderr)
        return 2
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

        released = pool.release(args.business_id, FileBusinessRegistry(registry_path), unwire)
        print("Nothing held for that business." if released is None
              else f"Released {released}; it cools for 90 days.")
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
