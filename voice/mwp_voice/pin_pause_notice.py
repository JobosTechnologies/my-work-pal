"""WP79e-1b-2c: one heads-up when PIN approvals pause.

WP79e-1b-2b made an unreadable PIN attempt record pause PIN approvals.
The owner then learned of it only at their next PIN step or in the next
morning brief, and support learned nothing. The daily-loop driver now
asks this watcher on every tick (default every 5 minutes, due day or
not) and, once per pause:

* the owner gets one Slack DM, held until 7 AM in the business's own zone
  when it is quiet hours (9 PM to 7 AM);
* support gets one email through the WP58 Resend sender.

Rules the reviews set:

* Read-only on the PIN files: state comes from ``pin_store_state`` under
  the gate's own store lock, never from a ``PinGate`` (which can write).
* Two unreadable reads in a row before anyone is told, so a read that
  lands mid-save can never page anyone.
* No owner DM when no PIN is configured (there is nothing to reset), or
  when the deployment's ``MWP_OWNER_PIN_HASH`` is set (the in-app reset
  is refused there); support is told operator recovery is needed.
* The owner: one DM per stretch, at most 3 tries; quiet hours never use
  a try. Support: one email each time the pause starts or comes back, at
  most 3 emails per stretch. A stretch lasts until the record has read
  cleanly for 24 hours, so a flickering volume is not re-announced to
  the owner, while support learns that it keeps coming back.
* Memory is the truth once the record is read: a volume that cannot
  write (or remove) the record can never cause a DM every 5 minutes. A
  worker restart reads the record again.
* Never raises; never logs the PIN, its hash, counts or error text.

The record (``pin_pause_notice.json``) holds timestamps and try counts
only, and is separate from the PIN files.
"""
from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Mapping

logger = logging.getLogger(__name__)

RECORD_NAME = "pin_pause_notice.json"
OWNER_LINE = (
    "Heads up: PIN approvals are paused to keep your account safe. It's not "
    "something you did, and nothing went out that needs your PIN. To turn them "
    "back on, open Settings in the app and tap Forgot your PIN."
)
MAX_TRIES = 3
RETELL_AFTER = timedelta(hours=24)
QUIET_START_HOUR = 21
QUIET_END_HOUR = 7
STREAK_TO_TELL = 2

StateFn = Callable[[Path, datetime], str]
OwnerSend = Callable[[Path], str]          # "sent" | "not_connected" | "failed"
SupportSend = Callable[..., bool]


def _production_state(root: Path, now: datetime) -> str:
    from . import pin_gate as pg

    try:
        with pg._STORE_LOCK:
            return pg.pin_store_state(root / pg.ACCOUNT_NAME, now=now.timestamp())
    except Exception:  # noqa: BLE001 - fails closed, as everywhere else
        return "unreadable"


def _production_owner_send(root: Path) -> str:
    from .routines import _config_for

    try:
        from providers.slack_workspace import get_slack_client, slack_config
    except Exception:  # noqa: BLE001 - no Slack support in this build
        return "not_connected"
    try:
        config = _config_for(root)
        if not slack_config(config):
            return "not_connected"
        get_slack_client(config).reply_to_owner(OWNER_LINE)
        return "sent"
    except Exception as exc:  # noqa: BLE001 - counted as one failed try
        logger.warning("pin pause notice: Slack send failed (%s)", type(exc).__name__)
        return "failed"


def _production_support_send(**kwargs: Any) -> bool:
    from .support_alert import send_pin_paused_alert

    return send_pin_paused_alert(**kwargs)


def _production_config(root: Path) -> Any:
    from .routines import _config_for

    return _config_for(root)


def _parse(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        out = datetime.fromisoformat(value)
    except ValueError:
        return None
    return out if out.tzinfo is not None else None


def _count(value: Any) -> int:
    return value if type(value) is int and 0 <= value <= 1000 else 0


class PauseWatcher:
    """Watches one workspace. One per driver.

    Memory is the truth for this process: the record on disk is read once,
    on the first look, and from then on only written. So a record that
    cannot be written, or a stale one that cannot be removed, can never
    reopen a told pause or hand back spent tries (WP79e-1b-2c review). A
    restart reads the disk again.
    """

    def __init__(
        self,
        root: str | Path,
        *,
        env: Mapping[str, str] | None = None,
        state_fn: StateFn | None = None,
        owner_send: OwnerSend | None = None,
        support_send: SupportSend | None = None,
        config_fn: Callable[[Path], Any] | None = None,
    ) -> None:
        self.root = Path(root)
        self._env = env
        self._state = state_fn or _production_state
        self._owner_send = owner_send or _production_owner_send
        self._support_send = support_send or _production_support_send
        self._config = config_fn or _production_config
        self._streak = 0
        self._first_unreadable: datetime | None = None
        self._rec: dict[str, Any] | None = None     # None until read once

    # -- the record ------------------------------------------------------------

    @property
    def record_path(self) -> Path:
        return self.root / RECORD_NAME

    @staticmethod
    def _blank() -> dict[str, Any]:
        return {"paused_seen_at": None, "cleared_at": None, "owner_told_at": None,
                "owner_tries": 0, "support_told_at": None, "support_sends": 0}

    def _record(self) -> dict[str, Any]:
        if self._rec is None:
            rec = self._blank()
            try:
                raw = json.loads(self.record_path.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001 - missing or bad reads as none
                raw = {}
            if isinstance(raw, dict):
                for key in ("paused_seen_at", "cleared_at", "owner_told_at", "support_told_at"):
                    rec[key] = _parse(raw.get(key))
                for key in ("owner_tries", "support_sends"):
                    rec[key] = min(_count(raw.get(key)), MAX_TRIES)
            self._rec = rec
        return self._rec

    def _save(self, record: Mapping[str, Any]) -> None:
        try:
            flat = {k: (v.isoformat() if isinstance(v, datetime) else v)
                    for k, v in record.items()}
            tmp = self.record_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(flat, sort_keys=True), encoding="utf-8")
            os.replace(tmp, self.record_path)
        except Exception as exc:  # noqa: BLE001 - memory keeps the guard
            logger.warning("pin pause notice: record not saved (%s)", type(exc).__name__)

    def _forget(self) -> None:
        self._rec = self._blank()
        try:
            self.record_path.unlink()
        except FileNotFoundError:
            pass
        except Exception as exc:  # noqa: BLE001 - memory already forgot
            logger.warning("pin pause notice: record not removed (%s)", type(exc).__name__)

    # -- the rules -------------------------------------------------------------

    def _quiet(self, now: datetime, config: Any) -> bool:
        try:
            from .routines import business_tz

            hour = now.astimezone(business_tz(config)).hour
        except Exception:  # noqa: BLE001 - a bad zone falls back to UTC hours
            hour = now.hour
        return hour >= QUIET_START_HOUR or hour < QUIET_END_HOUR

    def watch(self, now: datetime) -> dict[str, Any]:
        """One look. Returns what happened (for logs and tests). Never raises."""
        try:
            return self._watch(now)
        except Exception as exc:  # noqa: BLE001 - never reaches the tick
            logger.warning("pin pause notice: watch failed (%s)", type(exc).__name__)
            return {"state": "error"}

    def _watch(self, now: datetime) -> dict[str, Any]:
        state = self._state(self.root, now)
        if state != "unreadable":
            self._streak = 0
            self._first_unreadable = None
            if state == "ok":
                self._settle(now)
            return {"state": state}
        self._streak += 1
        if self._first_unreadable is None:
            self._first_unreadable = now
        if self._streak < STREAK_TO_TELL:
            return {"state": state, "waiting": True}

        rec = self._record()
        cleared = rec["cleared_at"]
        if cleared is not None:
            if now - cleared > RETELL_AFTER:
                # Cleared over a day ago (a stale record): a new pause.
                rec.update(self._blank())
            else:
                # Back within a day: the owner is not told again and keeps
                # the same 3 tries; support hears that it came back, within
                # its own cap of 3 emails for the whole stretch.
                rec["support_told_at"] = None
                rec["cleared_at"] = None
        if rec["paused_seen_at"] is None:
            rec["paused_seen_at"] = self._first_unreadable or now

        config = self._safe_config()
        owner = self._tell_owner(rec, now, config)
        support = self._tell_support(rec, now, config, owner)
        self._save(rec)
        return {"state": state, "owner": owner, "support": support}

    def _settle(self, now: datetime) -> None:
        """The record reads again. Keep it for 24 hours, then forget."""
        rec = self._record()
        if rec == self._blank():
            return
        if rec["cleared_at"] is None:
            rec["cleared_at"] = now
            self._save(rec)
            return
        if now - rec["cleared_at"] > RETELL_AFTER:
            self._forget()

    def _safe_config(self) -> Any:
        try:
            return self._config(self.root)
        except Exception:  # noqa: BLE001
            return {}

    def _owner_skip(self, config: Any) -> str | None:
        from .voice_config import resolve_effective_pin_hash, resolve_owner_pin_hash

        env = os.environ if self._env is None else self._env
        try:
            if resolve_owner_pin_hash(env):
                return "no (operator recovery needed)"
            if not resolve_effective_pin_hash(env, config):
                return "no (no PIN set)"
        except Exception:  # noqa: BLE001 - unsure means do not tell the owner
            return "no (no PIN set)"
        return None

    def _tell_owner(self, rec: dict[str, Any], now: datetime, config: Any) -> str:
        if rec["owner_told_at"] is not None:
            return "yes"
        skip = self._owner_skip(config)
        if skip:
            return skip
        if rec["owner_tries"] >= MAX_TRIES:
            return "no (Slack failed)"
        if self._quiet(now, config):
            return "deferred (quiet hours)"
        # Counted before the send: a send that raises after Slack posted
        # still used its try.
        rec["owner_tries"] += 1
        result = self._owner_send(self.root)
        if result == "sent":
            rec["owner_told_at"] = now
            return "yes"
        if result == "not_connected":
            rec["owner_tries"] -= 1                 # nothing was tried
            return "no (Slack not connected)"
        return "no (Slack failed)"

    def _tell_support(self, rec: dict[str, Any], now: datetime, config: Any,
                      owner: str) -> str:
        if rec["support_told_at"] is not None:
            return "yes"
        if rec["support_sends"] >= MAX_TRIES:
            return "no (email cap reached)"
        env = os.environ if self._env is None else self._env
        if not (env.get("RESEND_API_KEY") or "").strip():
            return "no (email not configured)"
        from .daily_loop import _business_name
        from .voice_config import resolve_owner_pin_hash

        rec["support_sends"] += 1                   # every attempt counts
        ok = self._support_send(
            business=_business_name(config),
            workspace=self.root.name,
            found_at=(rec["paused_seen_at"] or now).isoformat(),
            owner_told=owner,
            operator_override=bool(resolve_owner_pin_hash(env)),
            env=env,
        )
        if ok:
            rec["support_told_at"] = now
            return "yes"
        return "no (email failed)"
