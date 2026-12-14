"""WP79e-1b-3b: stop drafting after two turn-downs; retry a failed Slack notice.

The turn-down rule runs against a fake queue and against the real approval
queue (state.db) with the app's real reject; the retry runs through the
real scheduler tick and the real RoutinesStore.
"""
from __future__ import annotations

import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT / "voice", ROOT / "shared" / "scripts", ROOT / "tests"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from test_routines_wp79e1 import (  # noqa: E402,F401
    MADE, NOW, NY, ON, FakeQueue, inv, make, ny, real,
)

from mwp_voice import routines as rt  # noqa: E402
from mwp_voice.workspace_api import WorkspaceApiService  # noqa: E402

APP_NO = "rejected by owner in the app"
CALL_STOP = "cancelled by owner on voice call"


class ReasonQueue(FakeQueue):
    reasons: dict = {}

    def reason_of(self, action_id):
        return self.reasons.get(action_id, "")


def _q(states, reasons, hist):
    q = ReasonQueue([inv("7001", "Bloom", 450), inv("7002", "Acme", 1200)],
                    {"7001": "ap@bloom.test", "7002": "ap@acme.test"}, set(), states, [])
    q.reasons = reasons
    q.hist = hist
    return q


def _ago(days):
    return rt._iso(NOW - timedelta(days=days))


def test_two_owner_nos_in_a_row_stop_drafting_and_say_so_once():
    hist = {"7001": [{"id": "a", "at": _ago(15)}, {"id": "b", "at": _ago(8)}]}
    q = _q({"a": "cancelled", "b": "cancelled"}, {"a": APP_NO, "b": CALL_STOP}, hist)
    res = rt.run_chase(q, {}, "run-1", NOW)
    assert [i for i, _e, _r in q.queued] == ["7002"]              # Acme still drafted
    assert res.skipped == ["Bloom"] and res.skipping[0]["newest"] == "b"
    text = rt.notice_text({}, res, NOW, NY, channel="slack")
    assert "You said no to Bloom's reminder twice, so I'll stop drafting it." in text
    # Told: the next run skips quietly.
    again = rt.run_chase(_q({"a": "cancelled", "b": "cancelled"}, {"a": APP_NO, "b": CALL_STOP}, hist),
                         {}, "run-2", NOW, told={"7001": "b"})
    assert again.skipped == [] and [s["who"] for s in again.skipping] == ["Bloom"]


def test_told_on_time_even_inside_the_seven_day_gap():
    hist = {"7001": [{"id": "a", "at": _ago(3)}, {"id": "b", "at": _ago(1)}]}
    res = rt.run_chase(_q({"a": "cancelled", "b": "cancelled"}, {"a": APP_NO, "b": APP_NO}, hist),
                       {}, "run-1", NOW)
    assert res.skipped == ["Bloom"]
    assert res.status == "done"


def test_only_the_owners_own_cancel_counts():
    for state, reason in (("cancelled", "switched off in the app"),
                          ("cancelled", "changed in the app; replaced by a new item"),
                          ("cancelled", ""),                 # e.g. stopped after a yes
                          ("dismissed", ""),                 # operator / Hermes
                          ("expired", ""),                   # a spoken no left it waiting
                          ("failed", "")):
        hist = {"7001": [{"id": "a", "at": _ago(15)}, {"id": "b", "at": _ago(8)}]}
        q = _q({"a": "cancelled", "b": state}, {"a": APP_NO, "b": reason}, hist)
        res = rt.run_chase(q, {}, "run-1", NOW)
        assert res.skipped == [] and not res.skipping, (state, reason)
        assert "7001" in [i for i, _e, _r in q.queued] or state == "failed", (state, reason)


def test_a_sent_reminder_resets_the_streak():
    hist = {"7001": [{"id": "a", "at": _ago(22)}, {"id": "s", "at": _ago(15)},
                     {"id": "b", "at": _ago(8)}]}
    q = _q({"a": "cancelled", "s": "executed", "b": "cancelled"}, {"a": APP_NO, "b": APP_NO}, hist)
    res = rt.run_chase(q, {}, "run-1", NOW)
    assert not res.skipping and "7001" in [i for i, _e, _r in q.queued]


def test_a_new_streak_is_told_again():
    hist = {"7001": [{"id": "c", "at": _ago(15)}, {"id": "d", "at": _ago(8)}]}
    q = _q({"c": "cancelled", "d": "cancelled"}, {"c": APP_NO, "d": APP_NO}, hist)
    res = rt.run_chase(q, {}, "run-1", NOW, told={"7001": "b"})    # told about an older streak
    assert res.skipped == ["Bloom"]


def test_the_store_keeps_who_was_told_and_the_card_keeps_the_line(tmp_path):
    made = make(tmp_path)
    store = rt.RoutinesStore(tmp_path)
    _t, _p, run_id = store.claim(made["id"], NOW, NY)
    res = rt.RunResult("done", "", skipping=[{"invoice": "7001", "who": "Bloom", "newest": "b"}],
                       skipped=["Bloom"])
    store.finish(made["id"], run_id, res, now=NOW)
    store.set_paused(made["id"], True)                 # any later save keeps it
    store.set_paused(made["id"], False)
    assert store.told() == {"7001": "b"}
    row = rt.card_row(store.get(made["id"]), NOW, NY)
    assert "Skipping Bloom: you said no to the last two reminders." in row["stopped"]
    # A later run that still skips (quietly) keeps the card line.
    _t, _p, run2 = store.claim(made["id"], NOW + timedelta(days=7), NY)
    store.finish(made["id"], run2, rt.RunResult(
        "nothing", "", skipping=[{"invoice": "7001", "who": "Bloom", "newest": "b"}]),
        now=NOW + timedelta(days=7))
    row = rt.card_row(store.get(made["id"]), NOW + timedelta(days=7), NY)
    assert "Skipping Bloom: you said no to the last two reminders." in row["stopped"]


def test_real_queue_counts_the_apps_reject_but_not_a_cancel_after_yes(real, monkeypatch):
    import state_db

    q = rt.StateDbChaseQueue(real.config, real.root, date(2026, 12, 21))
    svc = WorkspaceApiService(real, env=ON)
    first = q.queue(inv("9301", "Bloom", 450), "ap@bloom.test", "run-a")
    assert svc.reject(first)[0] == 200
    second = q.queue(inv("9301", "Bloom", 450), "ap@bloom.test", "run-b")
    assert svc.reject(second)[0] == 200
    assert q.state_of(second) == "cancelled" and q.reason_of(second) == APP_NO
    hist = q.history()["9301"]
    outcome = lambda i: (q.state_of(i), q.reason_of(i))  # noqa: E731
    assert rt.turned_down_streak(hist, outcome) == second
    # Stopped on a call while still waiting: the owner's own cancel counts.
    third = q.queue(inv("9302", "Cole", 300), "ap@cole.test", "run-c")
    assert real.cancel(third)
    assert q.reason_of(third) == CALL_STOP
    # Said yes, then stopped: hesitation, not a no (the row carries approved_at).
    row = dict(state_db.get_pending_action(real.config, third), approved_at="2026-12-21T14:00:00+00:00")
    monkeypatch.setattr(state_db, "get_pending_action", lambda _c, _i: row)
    assert q.reason_of(third) == ""


# -- the notice retry -------------------------------------------------------------------


def _ran(tmp_path, items):
    made = make(tmp_path)
    return made, (lambda b, r, run_id, now: rt.RunResult("done", "drafted", items=items))


def _boom(*_a):
    raise OSError("slack down")


def test_a_failed_notice_is_retried_rebuilt_and_counted_before_sending(tmp_path):
    made, run = _ran(tmp_path, [{"id": "x1", "who": "Acme", "amount": "$1,200"},
                                {"id": "x2", "who": "Bloom", "amount": "$450"}])
    biz = [rt.Business("b", tmp_path)]
    sent = []

    def resend(business, routine, now):
        # Rebuilt from what still waits: x1 was handled meanwhile.
        text = rt.retry_text(tmp_path, {}, routine, now, NY,
                             state_of=lambda i: "requested" if i == "x2" else "executed")
        sent.append(text)
        return {"ts": "1"}

    rt.tick(biz, NOW, run=run, tz_for=lambda _b: NY, notify=_boom, resend=resend)
    note = rt.RoutinesStore(tmp_path).get(made["id"])["last_run"]["notice"]
    assert note["tries"] == 1
    rt.tick(biz, NOW + timedelta(minutes=10), run=run, tz_for=lambda _b: NY, resend=resend)
    assert sent == []                                   # not due yet
    rt.tick(biz, NOW + timedelta(minutes=31), run=run, tz_for=lambda _b: NY, resend=resend)
    assert sent == ["Monday invoice chase: One reminder is still waiting. Bloom $450. "
                    "Nothing goes out until you say yes, in the app or on your next call."]
    assert "notice" not in rt.RoutinesStore(tmp_path).get(made["id"])["last_run"]


def test_at_most_three_tries_within_six_hours_and_never_at_night(tmp_path):
    made, run = _ran(tmp_path, [{"id": "x1", "who": "Acme", "amount": "$1,200"}])
    biz = [rt.Business("b", tmp_path)]
    tries = []

    def resend(business, routine, now):
        tries.append(now)
        raise OSError("still down")

    rt.tick(biz, NOW, run=run, tz_for=lambda _b: NY, notify=_boom, resend=resend)
    for minutes in range(5, 6 * 60 + 60, 5):
        rt.tick(biz, NOW + timedelta(minutes=minutes), run=run, tz_for=lambda _b: NY, resend=resend)
    assert len(tries) == 2                              # 1 first try + 2 retries = 3
    assert "notice" not in rt.RoutinesStore(tmp_path).get(made["id"])["last_run"]
    night = ny(2026, 12, 21, 22, 0)
    assert rt.notice_due({"last_run": {"notice": {"tries": 1, "first_at": rt._iso(night)}}},
                         night, NY) == "wait"


def test_dropped_when_paused_or_a_new_run_or_nothing_left(tmp_path):
    made, run = _ran(tmp_path, [{"id": "x1", "who": "Acme", "amount": "$1,200"}])
    biz = [rt.Business("b", tmp_path)]
    store = rt.RoutinesStore(tmp_path)
    rt.tick(biz, NOW, run=run, tz_for=lambda _b: NY, notify=_boom, resend=lambda *a: None)
    store.set_paused(made["id"], True)
    calls = []
    rt.tick(biz, NOW + timedelta(minutes=31), run=run, tz_for=lambda _b: NY,
            resend=lambda *a: calls.append(a))
    assert calls == [] and "notice" not in store.get(made["id"])["last_run"]
    # Nothing left to say: dropped, not retried.
    assert rt.retry_text(tmp_path, {}, store.get(made["id"]), NOW, NY,
                         state_of=lambda i: "executed") is None


def test_a_notice_that_went_through_is_never_retried(tmp_path):
    made, run = _ran(tmp_path, [{"id": "x1", "who": "Acme", "amount": "$1,200"}])
    calls = []
    rt.tick([rt.Business("b", tmp_path)], NOW, run=run, tz_for=lambda _b: NY,
            notify=lambda *a: None, resend=lambda *a: calls.append(a))
    assert "notice" not in rt.RoutinesStore(tmp_path).get(made["id"])["last_run"]
    assert calls == []


def test_two_workers_never_both_take_the_same_retry(tmp_path):
    made, run = _ran(tmp_path, [{"id": "x1", "who": "Acme", "amount": "$1,200"}])
    rt.tick([rt.Business("b", tmp_path)], NOW, run=run, tz_for=lambda _b: NY, notify=_boom,
            resend=lambda *a: None)
    store = rt.RoutinesStore(tmp_path)
    run_id = store.get(made["id"])["last_run"]["run_id"]
    later = NOW + timedelta(minutes=31)
    assert store.take_notice(made["id"], run_id, later) is True
    assert store.take_notice(made["id"], run_id, later) is False


def test_skip_only_notice_names_the_run_and_card_says_nothing_new(tmp_path):
    res = rt.RunResult("done", "", skipped=["Bloom"],
                       skipping=[{"invoice": "7001", "who": "Bloom", "newest": "b"}])
    assert rt.notice_text({}, res, NOW, NY, channel="slack") == (
        "Monday invoice chase: You said no to Bloom's reminder twice, so I'll stop drafting it.")
    made = make(tmp_path)
    store = rt.RoutinesStore(tmp_path)
    _t, _p, run_id = store.claim(made["id"], NOW, NY)
    store.finish(made["id"], run_id, rt.RunResult(
        "nothing", "", skipping=[{"invoice": "7001", "who": "Bloom", "newest": "b"}]), now=NOW)
    row = rt.card_row(store.get(made["id"]), NOW, NY)
    assert row["last"].endswith("nothing new to draft.")


def test_told_is_pruned_when_the_skip_ends(tmp_path):
    made = make(tmp_path)
    store = rt.RoutinesStore(tmp_path)
    _t, _p, run_id = store.claim(made["id"], NOW, NY)
    store.finish(made["id"], run_id, rt.RunResult(
        "done", "", skipping=[{"invoice": "7001", "who": "Bloom", "newest": "b"}]), now=NOW)
    assert store.told() == {"7001": "b"}
    # A failed run never forgets who was told.
    later = NOW + timedelta(days=7)
    _t, _p, run2 = store.claim(made["id"], later, NY)
    store.finish(made["id"], run2, rt.RunResult("failed", "I couldn't read your invoices"), now=later)
    assert store.told() == {"7001": "b"}
    # Nothing overdue any more: forgotten.
    latest = NOW + timedelta(days=14)
    _t, _p, run3 = store.claim(made["id"], latest, NY)
    store.finish(made["id"], run3, rt.RunResult("nothing", "nothing overdue"), now=latest)
    assert store.told() == {}


def test_a_newer_run_drops_the_old_notice(tmp_path):
    made, run = _ran(tmp_path, [{"id": "x1", "who": "Acme", "amount": "$1,200"}])
    biz = [rt.Business("b", tmp_path)]
    rt.tick(biz, NOW, run=run, tz_for=lambda _b: NY, notify=_boom, resend=lambda *a: None)
    nxt = NOW + timedelta(days=7)
    calls = []
    rt.tick(biz, nxt, run=run, tz_for=lambda _b: NY, notify=lambda *a: None,
            resend=lambda *a: calls.append(a))
    last = rt.RoutinesStore(tmp_path).get(made["id"])["last_run"]
    assert "notice" not in last and calls == []


def test_another_workers_business_is_never_claimed_or_dropped(tmp_path):
    made, run = _ran(tmp_path, [{"id": "x1", "who": "Acme", "amount": "$1,200"}])
    biz = [rt.Business("b", tmp_path)]
    rt.tick(biz, NOW, run=run, tz_for=lambda _b: NY, notify=_boom, resend=lambda *a: None)

    def not_mine(*_a):
        raise AssertionError("never sent from here")

    not_mine.mine = lambda _b: False
    rt.tick(biz, NOW + timedelta(minutes=31), run=run, tz_for=lambda _b: NY, resend=not_mine)
    note = rt.RoutinesStore(tmp_path).get(made["id"])["last_run"]["notice"]
    assert note["tries"] == 1                         # untouched for its own worker
    assert rt.production_resend.mine(rt.Business("o", tmp_path / "elsewhere")) is False


def test_the_calls_cancel_tool_only_cancels_on_a_clear_cancel_or_stop():
    src = (ROOT / "voice" / "mwp_voice" / "livekit_worker.py").read_text(encoding="utf-8")
    at = src.index("async def cancel_action(")
    doc = src[at:src.index('"""', src.index('"""', at) + 3)]
    assert "clearly says to cancel or stop it" in doc
    assert "'skip'" in doc and "leave it waiting" in doc
