"""WP79e-1b-2c (2 of 2): one heads-up when PIN approvals pause."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "voice", ROOT / "shared" / "scripts", Path(__file__).resolve().parent):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from mwp_voice import pin_gate as pg  # noqa: E402
from mwp_voice.pin_gate import (  # noqa: E402
    JsonFilePinAccountStore,
    JsonFilePinAttemptStore,
    PinGate,
    hash_pin,
)

PIN = "135790"
PIN_HASH = hash_pin(PIN)
WRONG = "000000"


# -- Part A: the heads-up -----------------------------------------------------------------

from datetime import datetime, timedelta, timezone  # noqa: E402

from mwp_voice import daily_loop  # noqa: E402
from mwp_voice import pin_pause_notice as ppn  # noqa: E402
from mwp_voice import support_alert  # noqa: E402

UTC = timezone.utc
NOON = datetime(2026, 12, 14, 17, 0, tzinfo=UTC)        # noon in New York
NIGHT = datetime(2026, 12, 15, 4, 0, tzinfo=UTC)        # 11 PM in New York
CONFIG = {"delivery": {"timezone": "America/New_York"}, "company": {"name": "Demo Plumbing"},
          "owner": {"pin_hash": PIN_HASH}}
KEY = {"RESEND_API_KEY": "test-key"}


class World:
    """A watcher with every outside door faked."""

    def __init__(self, root, *, state="unreadable", env=KEY, config=CONFIG, slack="sent",
                 email=True):
        self.state, self.slack, self.email = state, slack, email
        self.dms, self.emails = [], []
        self.watcher = ppn.PauseWatcher(
            root, env=env,
            state_fn=lambda r, n: self.state,
            owner_send=self._dm,
            support_send=self._mail,
            config_fn=lambda r: config,
        )

    def _dm(self, root):
        self.dms.append(root)
        return self.slack

    def _mail(self, **kw):
        self.emails.append(kw)
        return self.email

    def ticks(self, start, n, step=timedelta(minutes=5)):
        out = []
        for i in range(n):
            out.append(self.watcher.watch(start + i * step))
        return out


def test_one_dm_and_one_email_per_pause_after_two_unreadable_reads(tmp_path):
    w = World(tmp_path)
    first = w.watcher.watch(NOON)
    assert first == {"state": "unreadable", "waiting": True} and not w.dms and not w.emails
    w.ticks(NOON + timedelta(minutes=5), 6)
    assert len(w.dms) == 1 and len(w.emails) == 1
    assert w.emails[0]["owner_told"] == "yes" and w.emails[0]["operator_override"] is False
    assert w.emails[0]["business"] == "Demo Plumbing"


def test_a_single_unreadable_read_between_good_ones_tells_no_one(tmp_path):
    w = World(tmp_path)
    for i, state in enumerate(["unreadable", "ok", "unreadable", "ok"]):
        w.state = state
        w.watcher.watch(NOON + timedelta(minutes=5 * i))
    assert not w.dms and not w.emails


def test_flicker_within_a_day_tells_the_owner_once_and_support_up_to_three(tmp_path):
    w = World(tmp_path)
    w.ticks(NOON, 2)
    for i in range(10):
        w.state = "ok" if i % 2 == 0 else "unreadable"
        w.ticks(NOON + timedelta(hours=1 + i), 2)
    assert len(w.dms) == 1 and len(w.emails) == 3


def test_flicker_with_failing_slack_never_gets_fresh_tries(tmp_path):
    w = World(tmp_path, slack="failed")
    for i in range(12):
        w.state = "ok" if i % 2 else "unreadable"
        w.ticks(NOON + timedelta(minutes=30 * i), 2)
    assert len(w.dms) == 3


def test_a_stale_cleared_record_with_an_unwritable_volume_tells_once(tmp_path, monkeypatch):
    import json as _json

    old = (NOON - timedelta(days=3)).isoformat()
    (tmp_path / ppn.RECORD_NAME).write_text(_json.dumps({
        "paused_seen_at": old, "cleared_at": old, "owner_told_at": old,
        "support_told_at": old, "owner_tries": 0, "support_sends": 1}), encoding="utf-8")
    monkeypatch.setattr(ppn.PauseWatcher, "_save", lambda self, rec: None)
    monkeypatch.setattr(ppn.PauseWatcher, "_forget", lambda self: None)
    w = World(tmp_path)
    w.ticks(NOON, 20)
    assert len(w.dms) == 1 and len(w.emails) == 1


def test_a_recently_cleared_record_on_disk_keeps_its_spent_tries(tmp_path, monkeypatch):
    import json as _json

    recent = (NOON - timedelta(hours=2)).isoformat()
    (tmp_path / ppn.RECORD_NAME).write_text(_json.dumps({
        "paused_seen_at": recent, "cleared_at": recent, "owner_told_at": None,
        "support_told_at": recent, "owner_tries": 3, "support_sends": 3}), encoding="utf-8")
    monkeypatch.setattr(ppn.PauseWatcher, "_save", lambda self, rec: None)
    w = World(tmp_path)
    w.ticks(NOON, 20)
    assert not w.dms and not w.emails


def test_a_slack_send_that_raises_after_posting_still_used_its_try(tmp_path):
    w = World(tmp_path, slack="failed")
    w.ticks(NOON, 3)
    rec = w.watcher._record()
    assert rec["owner_tries"] == 2


def test_found_at_is_the_first_unreadable_read(tmp_path):
    w = World(tmp_path)
    w.ticks(NOON, 2)
    assert w.emails[0]["found_at"] == NOON.isoformat()


def test_a_pause_a_day_after_it_cleared_is_told_again(tmp_path):
    w = World(tmp_path)
    w.ticks(NOON, 2)
    w.state = "ok"
    w.ticks(NOON + timedelta(hours=1), 1)
    w.ticks(NOON + timedelta(hours=26), 1)              # forgotten after 24h clear
    assert not (tmp_path / ppn.RECORD_NAME).exists()
    w.state = "unreadable"
    w.ticks(NOON + timedelta(days=2), 2)
    assert len(w.dms) == 2 and len(w.emails) == 2


def test_quiet_hours_hold_the_dm_without_using_a_try_but_email_goes(tmp_path):
    w = World(tmp_path)
    out = w.ticks(NIGHT, 2)[-1]
    assert out["owner"] == "deferred (quiet hours)" and not w.dms
    assert len(w.emails) == 1 and w.emails[0]["owner_told"] == "deferred (quiet hours)"
    w.ticks(NIGHT + timedelta(minutes=5), 120)           # 11 PM to 9 AM local
    assert len(w.dms) == 1 and len(w.emails) == 1


def test_three_failed_slack_tries_then_stop(tmp_path):
    w = World(tmp_path, slack="failed")
    w.ticks(NOON, 20)
    assert len(w.dms) == 3


def test_slack_failing_with_an_unwritable_record_still_stops_at_three(tmp_path, monkeypatch):
    w = World(tmp_path, slack="failed", email=False)
    monkeypatch.setattr(ppn.PauseWatcher, "_save", lambda self, rec: None)
    w.ticks(NOON, 20)
    assert len(w.dms) == 3 and len(w.emails) == 3


def test_a_sent_dm_is_not_repeated_when_the_record_cannot_be_written(tmp_path, monkeypatch):
    w = World(tmp_path)
    monkeypatch.setattr(ppn.PauseWatcher, "_save", lambda self, rec: None)
    w.ticks(NOON, 20)
    assert len(w.dms) == 1 and len(w.emails) == 1


def test_a_bad_record_file_does_not_cause_repeats(tmp_path):
    w = World(tmp_path)
    w.ticks(NOON, 2)
    (tmp_path / ppn.RECORD_NAME).write_text("{oops", encoding="utf-8")
    w.ticks(NOON + timedelta(minutes=10), 10)
    assert len(w.dms) == 1 and len(w.emails) == 1


def test_slack_not_connected_skips_the_owner_and_still_emails(tmp_path):
    w = World(tmp_path, slack="not_connected")
    out = w.ticks(NOON, 2)[-1]
    assert out["owner"] == "no (Slack not connected)"
    assert w.emails[0]["owner_told"] == "no (Slack not connected)"


def test_no_pin_set_means_no_owner_dm(tmp_path):
    w = World(tmp_path, config={"delivery": {"timezone": "America/New_York"}})
    out = w.ticks(NOON, 2)[-1]
    assert out["owner"] == "no (no PIN set)" and not w.dms and len(w.emails) == 1


def test_operator_pin_override_means_no_owner_dm_and_recovery_email(tmp_path):
    w = World(tmp_path, env={**KEY, "MWP_OWNER_PIN_HASH": PIN_HASH})
    out = w.ticks(NOON, 2)[-1]
    assert out["owner"] == "no (operator recovery needed)" and not w.dms
    assert w.emails[0]["operator_override"] is True


def test_no_resend_key_sends_no_email_and_does_not_break(tmp_path):
    w = World(tmp_path, env={})
    out = w.ticks(NOON, 2)[-1]
    assert out["support"] == "no (email not configured)" and not w.emails
    assert len(w.dms) == 1


@pytest.mark.parametrize("state", ["ok", "locked"])
def test_ok_and_too_many_tries_lock_send_nothing(tmp_path, state):
    w = World(tmp_path, state=state)
    w.ticks(NOON, 5)
    assert not w.dms and not w.emails


def test_the_watch_never_raises(tmp_path):
    def boom(root, now):
        raise RuntimeError("disk")

    watcher = ppn.PauseWatcher(tmp_path, env={}, state_fn=boom)
    assert watcher.watch(NOON) == {"state": "error"}


def test_the_owner_line_is_the_product_managers():
    assert ppn.OWNER_LINE == (
        "Heads up: PIN approvals are paused to keep your account safe. It's not "
        "something you did, and nothing went out that needs your PIN. To turn them "
        "back on, open Settings in the app and tap Forgot your PIN.")
    assert "http" not in ppn.OWNER_LINE                # no link to tap


def test_the_production_watcher_never_touches_the_pin_files(tmp_path, monkeypatch):
    gate = PinGate(PIN_HASH, store=JsonFilePinAttemptStore(tmp_path / pg.ATTEMPTS_NAME),
                   account_store=JsonFilePinAccountStore(tmp_path / pg.ACCOUNT_NAME),
                   now_fn=lambda: 1_700_000_000.0)
    gate.check_digits("a1", WRONG)                       # writes both files and the seal
    names = (pg.ATTEMPTS_NAME, pg.ACCOUNT_NAME, pg.SEAL_NAME)

    def snap():
        return {n: ((tmp_path / n).read_bytes(), (tmp_path / n).stat().st_mtime_ns)
                for n in names}

    watcher = ppn.PauseWatcher(tmp_path, env={}, owner_send=lambda r: "not_connected",
                               config_fn=lambda r: CONFIG)
    before = snap()
    watcher.watch(NOON)                                  # ok
    assert snap() == before
    (tmp_path / pg.ATTEMPTS_NAME).write_text("{not json", encoding="utf-8")
    before = snap()
    out = [watcher.watch(NOON + timedelta(minutes=m)) for m in (5, 10)][-1]
    assert out["state"] == "unreadable"
    assert snap() == before


def test_the_support_email_carries_no_pin_data_or_error_text():
    msg = support_alert.build_pin_paused_message(
        business="Demo Plumbing", workspace="ws-demo", found_at=NOON.isoformat(),
        owner_told="yes", operator_override=False, sender="a@test", support="s@test")
    text = msg["text"] + msg["subject"]
    assert msg["subject"] == "PIN approvals paused: Demo Plumbing"
    for banned in (PIN, PIN_HASH, "pin_attempts", "pin_account", "Expecting", "attempts:"):
        assert banned not in text
    assert "Forgot your PIN" in text and "MWP_OWNER_PIN_HASH" not in text
    override = support_alert.build_pin_paused_message(
        business="Demo Plumbing", workspace="ws-demo", found_at=NOON.isoformat(),
        owner_told="no (operator recovery needed)", operator_override=True,
        sender="a@test", support="s@test")
    assert "Operator recovery needed" in override["text"]


def test_send_pin_paused_alert_posts_once_and_never_raises():
    sent = []

    class Resp:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def opener(request, timeout):
        sent.append(request)
        return Resp()

    kw = dict(business="B", workspace="w", found_at="t", owner_told="yes",
              operator_override=False)
    assert support_alert.send_pin_paused_alert(**kw, env=KEY, opener=opener) is True
    assert len(sent) == 1
    assert support_alert.send_pin_paused_alert(**kw, env={}, opener=opener) is False

    def broken(request, timeout):
        raise OSError("down")

    assert support_alert.send_pin_paused_alert(**kw, env=KEY, opener=broken) is False


class _Watch:
    def __init__(self):
        self.calls = 0

    def watch(self, now):
        self.calls += 1


def _driver(tmp_path, watch, *, daily_run=True, due=True):
    from mwp_voice.daily_loop import DailyJobs

    d = daily_loop.DailyLoopDriver(
        tmp_path, runner=lambda root, now: (_ for _ in ()).throw(RuntimeError("no run")),
        job_step=lambda root, now: 0,
        jobs_resolver=lambda root: DailyJobs(daily_run=daily_run),
        now_fn=lambda: NOON, pin_watch=watch)
    return d


def test_the_tick_watches_even_when_the_daily_run_is_off(tmp_path):
    watch = _Watch()
    _driver(tmp_path, watch, daily_run=False).tick()
    assert watch.calls == 1


def test_a_failing_watch_never_stops_the_tick(tmp_path):
    class Boom:
        def watch(self, now):
            raise RuntimeError("x")

    status = _driver(tmp_path, Boom(), daily_run=False).tick()
    assert status == daily_loop.STATUS_DISABLED
