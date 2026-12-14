"""WP79e-1: routines. Scheduled drafts, the once-per-day key, the chase
guards, the batch yes, and the Everyday jobs card."""
from __future__ import annotations

import json
import re
import sys
import threading
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

ROOT = Path(__file__).resolve().parents[1]
for extra in (ROOT, ROOT / "voice", ROOT / "shared" / "scripts", Path(__file__).resolve().parent):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

from mwp_voice import routines as rt  # noqa: E402
from mwp_voice.workspace_api import WorkspaceApiService  # noqa: E402

NY = ZoneInfo("America/New_York")
UTC = timezone.utc
ON = {"MWP_ROUTINES": "1"}


def ny(y, mo, d, h, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=NY)


def weekly_monday(**extra):
    base = {"kind": "chase_invoices", "cadence": "weekly", "days": [0], "time": "09:00",
            "created_at": "2026-01-01T00:00:00+00:00"}
    base.update(extra)
    return base


# -- the schedule -----------------------------------------------------------------------


def test_times_snap_to_fifteen_minutes():
    assert rt.snap_time("9:07") == "09:00"
    assert rt.snap_time("9:08") == "09:15"
    assert rt.snap_time("23:59") == "23:45"
    for bad in ("25:00", "nine", "", None, "9"):
        with pytest.raises(rt.ScheduleError):
            rt.snap_time(bad)


def test_schedules_are_checked_in_plain_words():
    assert rt.clean_schedule({"cadence": "weekly", "days": [3, 0, 0], "time": "9:00"}) == {
        "cadence": "weekly", "time": "09:00", "days": [0, 3]}
    assert rt.clean_schedule({"cadence": "monthly", "day_of_month": 28, "time": "17:00"})[
        "day_of_month"] == 28
    for body, words in (
        ({"cadence": "hourly", "time": "9:00"}, "daily, weekdays"),
        ({"cadence": "weekly", "days": [], "time": "9:00"}, "at least one day"),
        ({"cadence": "weekly", "days": [7], "time": "9:00"}, "at least one day"),
        ({"cadence": "weekly", "days": [True], "time": "9:00"}, "at least one day"),
        ({"cadence": "monthly", "day_of_month": 31, "time": "9:00"}, "1 to 28"),
    ):
        with pytest.raises(rt.ScheduleError, match=words):
            rt.clean_schedule(body)


def test_due_only_on_the_day_after_the_slot_and_once():
    r = weekly_monday()
    monday = ny(2026, 12, 21, 8, 59)
    assert rt.due_period(r, monday, NY) is None                      # before 9
    assert rt.due_period(r, ny(2026, 12, 21, 9, 0), NY) == "2026-12-21"
    assert rt.due_period(r, ny(2026, 12, 21, 16, 0), NY) == "2026-12-21"   # missed slot, same day
    r["last_period"] = "2026-12-21"
    assert rt.due_period(r, ny(2026, 12, 21, 9, 5), NY) is None      # already ran today
    assert rt.due_period(r, ny(2026, 12, 22, 9, 5), NY) is None      # Tuesday: not a run day
    assert rt.due_period(r, ny(2026, 12, 28, 9, 0), NY) == "2026-12-28"
    assert rt.due_period(dict(r, paused=True), ny(2026, 12, 28, 9, 0), NY) is None


def test_weekdays_daily_and_monthly():
    wd = weekly_monday(cadence="weekdays", days=None)
    assert rt.due_period(wd, ny(2026, 12, 19, 10), NY) is None       # Saturday
    assert rt.due_period(wd, ny(2026, 12, 18, 10), NY) == "2026-12-18"
    daily = weekly_monday(cadence="daily", days=None)
    assert rt.due_period(daily, ny(2026, 12, 19, 10), NY) == "2026-12-19"
    monthly = weekly_monday(cadence="monthly", days=None, day_of_month=1)
    assert rt.due_period(monthly, ny(2027, 1, 1, 10), NY) == "2027-01-01"
    assert rt.due_period(monthly, ny(2027, 1, 2, 10), NY) is None


def test_a_routine_made_after_todays_slot_first_runs_next_time():
    now = ny(2026, 12, 14, 10, 30)                                   # a Monday, after 9
    r = weekly_monday(created_at=now.astimezone(UTC).isoformat())
    assert rt.due_period(r, now + timedelta(minutes=5), NY) is None
    assert rt.next_run(r, now, NY) == date(2026, 12, 21)
    assert rt.created_line(r, now, NY) == "Done. First run Monday the 21st."


def test_the_owners_midnight_not_utcs():
    # 23:45 in New York is 04:45 UTC the next day. The period is New York's date.
    r = weekly_monday(cadence="daily", days=None, time="23:45")
    now = datetime(2026, 12, 22, 4, 50, tzinfo=UTC)
    assert rt.due_period(r, now, NY) == "2026-12-21"
    r["last_period"] = "2026-12-21"
    assert rt.due_period(r, now + timedelta(minutes=10), NY) is None


def test_dst_spring_gap_runs_and_autumn_repeat_runs_once():
    spring = weekly_monday(cadence="daily", days=None, time="02:30")
    # 2027-03-14: New York jumps from 01:59 to 03:00. The 02:30 slot runs at 03:00.
    assert rt.due_period(spring, datetime(2027, 3, 14, 7, 0, tzinfo=UTC), NY) == "2027-03-14"
    autumn = weekly_monday(cadence="daily", days=None, time="01:30")
    first = datetime(2026, 11, 1, 5, 35, tzinfo=UTC)                 # 01:35 EDT
    second = datetime(2026, 11, 1, 6, 35, tzinfo=UTC)                # 01:35 EST, again
    assert rt.due_period(autumn, first, NY) == "2026-11-01"
    autumn["last_period"] = "2026-11-01"
    assert rt.due_period(autumn, second, NY) is None


# -- the store: cap, claim, restart, two ticks at once -----------------------------------


NOW = datetime(2026, 12, 21, 14, 5, tzinfo=UTC)                     # Monday 9:05 New York
MADE = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)


def make(root, **schedule):
    sched = {"cadence": "weekly", "days": [0], "time": "09:00"}
    sched.update(schedule)
    return rt.RoutinesStore(root).create("chase_invoices", sched, now=MADE)


def test_cap_of_ten_and_no_twins(tmp_path):
    store = rt.RoutinesStore(tmp_path)
    for h in range(10):
        make(tmp_path, time=f"{8 + h:02d}:00")
    with pytest.raises(rt.RoutineError) as exc:
        make(tmp_path, time="20:00")
    assert exc.value.code == "too_many" and "Remove one" in exc.value.message
    store.remove(store.all()[0]["id"])
    with pytest.raises(rt.RoutineError) as twin:
        make(tmp_path, time="09:00")
    assert twin.value.code == "same_schedule"
    with pytest.raises(rt.RoutineError):
        store.create("send_everything", {"cadence": "daily", "time": "09:00"}, now=MADE)


def test_claim_writes_the_key_before_work_and_a_restart_cannot_rerun(tmp_path):
    r = make(tmp_path)
    claimed = rt.RoutinesStore(tmp_path).claim(r["id"], NOW, NY)
    assert claimed is not None
    taken, period, run_id = claimed
    on_disk = json.loads((tmp_path / rt.FILENAME).read_text(encoding="utf-8"))["routines"][0]
    assert on_disk["last_period"] == "2026-12-21" and on_disk["last_run"]["status"] == "running"
    # A restart is a fresh store object reading the same file.
    assert rt.RoutinesStore(tmp_path).claim(r["id"], NOW + timedelta(minutes=1), NY) is None


def test_two_ticks_at_once_claim_exactly_one_run(tmp_path):
    r = make(tmp_path)
    wins, gate = [], threading.Barrier(8)

    def go():
        gate.wait()
        if rt.RoutinesStore(tmp_path).claim(r["id"], NOW, NY) is not None:
            wins.append(1)

    threads = [threading.Thread(target=go) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(wins) == 1


def test_a_cut_off_run_is_settled_interrupted_and_not_rerun(tmp_path):
    r = make(tmp_path)
    store = rt.RoutinesStore(tmp_path)
    store.claim(r["id"], NOW, NY)
    assert store.sweep_stale(NOW + timedelta(minutes=10)) == 0
    assert store.sweep_stale(NOW + timedelta(minutes=31)) == 1
    last = store.get(r["id"])["last_run"]
    assert last["status"] == "interrupted"
    assert store.claim(r["id"], NOW + timedelta(minutes=40), NY) is None


def test_only_the_claiming_run_settles(tmp_path):
    r = make(tmp_path)
    store = rt.RoutinesStore(tmp_path)
    _t, _p, run_id = store.claim(r["id"], NOW, NY)
    store.finish(r["id"], "run-someone-else", rt.RunResult("done", "x"), now=NOW)
    assert store.get(r["id"])["last_run"]["status"] == "running"
    store.finish(r["id"], run_id, rt.RunResult("nothing", "nothing overdue"), now=NOW)
    assert store.get(r["id"])["last_run"]["status"] == "nothing"


# -- the scheduler over every business ----------------------------------------------------


def test_tick_runs_each_business_from_its_own_root_only(tmp_path):
    a, b, c = tmp_path / "a", tmp_path / "b", tmp_path / "c"
    make(a)
    make(b, cadence="daily", days=None, time="12:00")               # not due at 9:05
    c.mkdir()                                                        # no routines file
    ran = []

    def run(business, routine, run_id, now):
        ran.append((business.business_id, str(business.root)))
        return rt.RunResult("nothing", "nothing overdue")

    businesses = [rt.Business("a", a), rt.Business("a-again", a), rt.Business("b", b),
                  rt.Business("c", c)]
    started = rt.tick(businesses, NOW, run=run, tz_for=lambda _b: NY)
    assert started == 1 and ran == [("a", str(a))]
    assert not (c / rt.FILENAME).exists()
    assert rt.RoutinesStore(b).all()[0]["last_run"] is None
    # The next tick, same day: nothing.
    assert rt.tick(businesses, NOW + timedelta(minutes=1), run=run, tz_for=lambda _b: NY) == 0


def test_a_failing_run_is_recorded_and_the_next_business_still_runs(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    make(a)
    make(b)
    notes = []

    def run(business, routine, run_id, now):
        if business.business_id == "a":
            raise RuntimeError("boom")
        return rt.RunResult("done", "One reminder drafted",
                            items=[{"id": "act-1", "who": "Acme", "amount": "$1,200"}])

    def notify(business, routine, result, now):
        notes.append((business.business_id, rt.notice_text(routine, result, now, NY, channel="slack")))

    rt.tick([rt.Business("a", a), rt.Business("b", b)], NOW, run=run,
            tz_for=lambda _b: NY, notify=notify)
    assert rt.RoutinesStore(a).all()[0]["last_run"]["status"] == "failed"
    assert rt.RoutinesStore(b).all()[0]["last_run"]["status"] == "done"
    assert notes[0] == ("a", "Your Monday chase didn't run because something went wrong on our "
                             "side. I'll try again next Monday.")
    assert notes[1][0] == "b" and notes[1][1].endswith(
        "Nothing goes out until you say yes, in the app or on your next call.")


def test_businesses_come_from_the_registry_else_the_workspace(tmp_path):
    reg = tmp_path / "registry.json"
    reg.write_text(json.dumps({"businesses": [
        {"business_id": "b1", "workspace_root": str(tmp_path / "w1"), "phone_number": "+15550000001",
         "business_name": "B1", "owner_phone": "+15551000001"},
        {"business_id": "b2", "workspace_root": str(tmp_path / "w2"), "phone_number": "+15550000002",
         "business_name": "B2", "owner_phone": "+15551000002"},
    ]}), encoding="utf-8")
    got = rt.businesses_from_env({"MWP_BUSINESS_REGISTRY": str(reg)})
    assert [b.business_id for b in got] == ["b1", "b2"]
    assert rt.businesses_from_env({"MWP_WORKSPACE_DIR": str(tmp_path / "w")}) == [
        rt.Business("", tmp_path / "w")]
    assert rt.start_routines_in_background({"MWP_WORKSPACE_DIR": str(tmp_path)}) is None  # flag off


# -- the chase and its guards ---------------------------------------------------------------


@dataclass
class FakeQueue:
    invoices: list
    email_map: dict
    waiting: set
    states: dict
    queued: list

    def overdue(self):
        if self.invoices is None:
            raise OSError("unreadable")
        return self.invoices

    def emails(self):
        return self.email_map

    def waiting_invoices(self):
        return self.waiting

    def state_of(self, action_id):
        return self.states.get(action_id)

    def history(self):
        return getattr(self, "hist", {})

    def queue(self, inv, email, run_id):
        self.queued.append((inv["id"], email, run_id))
        return f"act-{inv['id']}"


def inv(i, who, amount, direction="sent"):
    return {"id": i, "counterparty": who, "amount": amount, "currency": "USD",
            "direction": direction, "due_date": "2026-12-01", "days_overdue": 20}


def test_chase_drafts_one_per_invoice_and_skips_what_it_must():
    now = NOW
    q = FakeQueue(
        invoices=[inv("1001", "Acme", 1200), inv("1002", "Bloom", 450), inv("1003", "Cole", 300),
                  inv("1004", "Dee", 90), inv("1005", "Eve", 80), inv("1006", "Fay", 70),
                  inv("1007", "Bills Inc", 60, direction="received")],
        email_map={"1001": "a@x.test", "1002": "b@x.test", "1003": "c@x.test",
                   "1004": "d@x.test", "1005": "e@x.test"},
        waiting={"1004"},                       # a draft already waiting
        states={"old-1": "executed", "old-2": "executed", "old-3": "executed",
                "dec-1": "rejected"},
        queued=[],
    )
    reminders = {
        "1002": [{"id": "old-1", "at": (now - timedelta(days=30)).isoformat()},
                 {"id": "old-2", "at": (now - timedelta(days=20)).isoformat()},
                 {"id": "old-3", "at": (now - timedelta(days=10)).isoformat()}],   # 3 sent: stop
        "1005": [{"id": "dec-1", "at": (now - timedelta(days=3)).isoformat()}],    # turned down 3 days ago
    }
    result = rt.run_chase(q, reminders, "run-1", now)
    assert [x[0] for x in q.queued] == ["1001", "1003"]
    assert all(x[2] == "run-1" for x in q.queued)
    assert result.status == "done"
    assert [i["who"] for i in result.items] == ["Acme", "Cole"]
    assert result.items[0]["amount"] == "$1,200"
    assert result.stopped == ["Bloom"]
    assert result.summary == "Two reminders drafted; one with no email address on file"
    assert set(result.reminders) == {"1001", "1003"}


def test_a_one_off_chase_draft_counts_toward_the_week():
    q = FakeQueue([inv("1001", "Acme", 1200)], {"1001": "a@x.test"}, set(), {"one-off": "executed"}, [])
    q.hist = {"1001": [{"id": "one-off", "at": (NOW - timedelta(days=2)).isoformat()}]}
    assert rt.run_chase(q, {}, "run-3", NOW).items == []
    q.hist = {"1001": [{"id": f"o{i}", "at": (NOW - timedelta(days=10 * (i + 1))).isoformat()}
                       for i in range(3)]}
    q.states = {"o0": "executed", "o1": "executed", "o2": "executed"}
    res = rt.run_chase(q, {}, "run-4", NOW)
    assert res.items == [] and res.stopped == ["Acme"]


def test_the_lock_file_sits_beside_the_store(tmp_path):
    make(tmp_path)
    assert (tmp_path / (rt.FILENAME + ".lock")).exists()


def test_a_turned_down_draft_is_drafted_again_after_a_week():
    q = FakeQueue([inv("1005", "Eve", 80)], {"1005": "e@x.test"}, set(), {"dec-1": "rejected"}, [])
    old = {"1005": [{"id": "dec-1", "at": (NOW - timedelta(days=8)).isoformat()}]}
    assert [i["invoice"] for i in rt.run_chase(q, old, "run-2", NOW).items] == ["1005"]


def test_chase_says_nothing_and_fails_plainly():
    empty = FakeQueue([], {}, set(), {}, [])
    assert rt.run_chase(empty, {}, "r", NOW).status == "nothing"
    broken = FakeQueue(None, {}, set(), {}, [])
    res = rt.run_chase(broken, {}, "r", NOW)
    assert (res.status, res.summary) == ("failed", "I couldn't read your invoices")


# -- what the owner hears and reads --------------------------------------------------------


def test_the_read_backs_are_the_product_managers():
    r = weekly_monday()
    assert rt.readback(r) == ("Every Monday at 9 in the morning, I'll find unpaid invoices and "
                              "draft a reminder for each. Nothing goes out until you say yes. "
                              "Set that up?")
    assert rt.removed_line(r) == "Removed. I won't chase invoices on Mondays any more."
    assert rt.readback(weekly_monday(cadence="monthly", days=None, day_of_month=1, time="14:30")) \
        .startswith("On the 1st of each month at 2:30 in the afternoon,")


def test_the_notice_after_a_run():
    r = weekly_monday()
    items = [{"id": "1", "who": "Acme", "amount": "$1,200"}, {"id": "2", "who": "Bloom", "amount": "$450"},
             {"id": "3", "who": "Cole", "amount": "$300"}]
    res = rt.RunResult("done", "", items=items, stopped=["Dee"])
    app = rt.notice_text(r, res, NOW, NY, channel="app")
    assert app == ("Monday invoice chase: Three reminders ready. Acme $1,200, Bloom $450, Cole $300. "
                   "Send all three, or go one by one? "
                   "Dee has had three reminders. You may want to call them.")
    slack = rt.notice_text(r, res, NOW, NY, channel="slack")
    assert "Send all" not in slack and "in the app or on your next call." in slack
    assert rt.notice_text(r, rt.RunResult("nothing", "nothing overdue"), NOW, NY, channel="app") is None


def test_failed_line_says_when_it_tries_again():
    run_day = date(2026, 12, 21)                                     # a Monday
    now = ny(2026, 12, 21, 9, 5)
    daily = dict(weekly_monday(cadence="daily", days=None), last_period="2026-12-21")
    assert rt.failed_line(daily, run_day, "I couldn't read your invoices", now, NY) == (
        "Your Monday chase didn't run because I couldn't read your invoices. "
        "I'll try again tomorrow.")
    two = dict(weekly_monday(days=[0, 3]), last_period="2026-12-21")
    assert rt.failed_line(two, run_day, "x", now, NY).endswith("I'll try again on Thursday.")
    weekly = dict(weekly_monday(), last_period="2026-12-21")
    assert rt.failed_line(weekly, run_day, "x", now, NY).endswith("I'll try again next Monday.")
    monthly = dict(weekly_monday(cadence="monthly", days=None, day_of_month=21),
                   last_period="2026-12-21")
    assert rt.failed_line(monthly, run_day, "x", now, NY).endswith(
        "I'll try again on Thursday the 21st.")


def test_card_row_and_brief_line(tmp_path):
    r = make(tmp_path)
    store = rt.RoutinesStore(tmp_path)
    _t, _p, run_id = store.claim(r["id"], NOW, NY)
    store.finish(r["id"], run_id, rt.RunResult(
        "done", "", items=[{"id": "a1", "who": "Acme", "amount": "$1,200"},
                           {"id": "a2", "who": "Bloom", "amount": "$450"}]), now=NOW)
    row = rt.card_row(store.get(r["id"]), NOW, NY)
    assert row["name"] == "Chase unpaid invoices"
    assert row["when"] == "Mondays, 9:00 AM"
    assert row["next"] == "Mon Dec 28"
    assert row["last"] == "Last run Mon 9:05 AM: two reminders drafted."
    states = {"a1": "requested", "a2": "executed"}
    lines = rt.brief_sentences(tmp_path, None, NOW, NY, state_of=states.get)
    assert lines == ["Monday invoice chase: One reminder ready. Acme $1,200. "
                     "They're waiting for your yes."]


# -- the worker API -------------------------------------------------------------------------


class FakeGate:
    def __init__(self, good="2468"):
        self.good, self.begun, self.checked = good, [], []

    def account_locked(self):
        return False

    def is_locked(self, action_id):
        return False

    def record_hold(self, action_id):
        pass

    def begin(self, action_id):
        self.begun.append(action_id)

    def check_digits(self, action_id, digits):
        self.checked.append(action_id)
        from mwp_voice.pin_gate import PinCheck

        ok = digits == self.good
        return PinCheck(verified=ok, held=False, heard_digits=True, attempts_left=2)

    def check_batch(self, action_ids, digits, *, spoken=False, door="call"):
        self.checked.append((tuple(action_ids), door))
        from mwp_voice.pin_gate import PinCheck

        ok = digits == self.good
        return PinCheck(verified=ok, held=False, heard_digits=True, attempts_left=2)


@dataclass
class Outcome:
    ok: bool
    stage: str = "executed"
    message: str = ""
    message_id: str = ""
    support_told: bool = False


class FakeBridge:
    def __init__(self, root):
        self.root = Path(root)
        self.states, self.risk, self.confirmed, self.executed = {}, {}, [], []
        self.fail = set()
        self.gate = FakeGate()
        self.gateway = self

    def owner_timezone(self):
        return NY

    def action_state(self, action_id):
        return self.states.get(action_id)

    def action_problem(self, action_id):
        return None

    def email_readback(self, action_id):
        return {"to": f"{action_id}@client.test", "subject": f"Invoice {action_id} payment reminder"}

    def risk_level(self, action_id):
        return self.risk.get(action_id, "high")

    def make_pin_gate(self, stored_hash):
        return self.gate

    def confirm(self, action_id, kind, approver):
        self.confirmed.append(action_id)
        self.states[action_id] = "approved"

    def execute(self, action_id):
        self.executed.append(action_id)
        ok = action_id not in self.fail
        self.states[action_id] = "executed" if ok else "failed"
        return Outcome(ok, message="" if ok else "the mail server said no")


def service(tmp_path, env=ON, pin=True):
    bridge = FakeBridge(tmp_path)
    svc = WorkspaceApiService(bridge, pin_configured=pin, pin_hash="h" if pin else None, env=env)
    return svc, bridge


def ran_once(tmp_path, bridge, ids=("a1", "a2", "a3")):
    r = make(tmp_path)
    store = rt.RoutinesStore(tmp_path)
    _t, _p, run_id = store.claim(r["id"], NOW, NY)
    items = [{"id": i, "who": w, "amount": a} for i, w, a in
             zip(ids, ("Acme", "Bloom", "Cole"), ("$1,200", "$450", "$300"))]
    store.finish(r["id"], run_id, rt.RunResult("done", "", items=items), now=NOW)
    for i in ids:
        bridge.states[i] = "requested"
    return r, run_id


def test_api_is_off_without_the_flag(tmp_path):
    svc, _b = service(tmp_path, env={})
    assert svc.routines()[0] == 404
    assert svc.change_routines({"action": "preview"})[0] == 404
    assert svc.approve_run({"run_id": "x", "ids": []})[0] == 404


def test_api_preview_create_pause_resume_remove(tmp_path):
    svc, _b = service(tmp_path)
    sched = {"kind": "chase_invoices", "cadence": "weekly", "days": [0], "time": "9:00"}
    status, body = svc.change_routines({"action": "preview", **sched})
    assert status == 200 and body["readback"].startswith("Every Monday at 9 in the morning")
    status, body = svc.change_routines({"action": "create", **sched})
    assert (status, body["error"]) == (409, "readback_required")
    assert rt.RoutinesStore(tmp_path).all() == []
    status, body = svc.change_routines({"action": "create", "readback_confirmed": True, **sched})
    assert status == 200 and body["message"].startswith("Done. First run Monday the")
    rid = body["routine"]["id"]
    status, body = svc.change_routines({"action": "pause", "id": rid})
    assert body["message"] == "Paused. I won't chase invoices on Mondays until you resume it."
    assert svc.routines()[1]["routines"][0]["paused"] is True
    status, body = svc.change_routines({"action": "resume", "id": rid})
    assert body["message"].startswith("Resumed. Next run Monday the")
    status, body = svc.change_routines({"action": "remove", "id": rid})
    assert body["message"] == "Removed. I won't chase invoices on Mondays any more."
    assert svc.change_routines({"action": "remove", "id": rid})[0] == 404
    assert svc.change_routines({"action": "preview", "cadence": "weekly", "days": [], "time": "9:00"})[0] == 400
    assert svc.change_routines({"action": "explode"})[0] == 400


def test_api_card_lists_the_runs_waiting_drafts(tmp_path):
    svc, bridge = service(tmp_path)
    _r, run_id = ran_once(tmp_path, bridge)
    bridge.states["a2"] = "executed"
    row = svc.routines()[1]["routines"][0]
    assert row["run_id"] == run_id
    assert [w["who"] for w in row["waiting"]] == ["Acme", "Cole"]
    assert row["waiting"][0]["to"] == "a1@client.test"
    assert row["waiting"][0]["subject"] == "Invoice a1 payment reminder"
    assert row["notice"] == "Monday invoice chase: Two reminders ready. Acme $1,200, Cole $300."
    assert row["ask"] == "Send both, or go one by one?"


def test_batch_yes_needs_the_exact_list_and_the_read_back(tmp_path):
    svc, bridge = service(tmp_path)
    _r, run_id = ran_once(tmp_path, bridge)
    status, body = svc.approve_run({"run_id": run_id, "ids": ["a1", "a2"], "readback_confirmed": True})
    assert (status, body["error"]) == (409, "run_changed")
    assert [w["id"] for w in body["waiting"]] == ["a1", "a2", "a3"]
    status, body = svc.approve_run({"run_id": run_id, "ids": ["a1", "a2", "a3", "zzz"],
                                    "readback_confirmed": True})
    assert body["error"] == "run_changed"
    status, body = svc.approve_run({"run_id": run_id, "ids": ["a1", "a2", "a3"]})
    assert body["error"] == "readback_required"
    assert bridge.confirmed == []
    assert svc.approve_run({"run_id": "run-nope", "ids": ["a1"], "readback_confirmed": True})[0] == 404


def test_batch_yes_asks_the_pin_once_and_reports_what_was_sent(tmp_path):
    svc, bridge = service(tmp_path)
    _r, run_id = ran_once(tmp_path, bridge)
    ask = {"run_id": run_id, "ids": ["a3", "a1", "a2"], "readback_confirmed": True}
    status, body = svc.approve_run(ask)
    assert (status, body["error"]) == (409, "pin_required") and bridge.confirmed == []
    status, body = svc.approve_run({**ask, "pin": "0000"})
    assert body["error"] == "pin_incorrect" and bridge.confirmed == []
    bridge.fail = {"a2"}
    status, body = svc.approve_run({**ask, "pin": "2468"})
    assert status == 200
    # One PIN check per attempt, judged for every draft at once (WP79e-1b-2c).
    assert bridge.gate.checked == [(("a3", "a1", "a2"), "app")] * 2
    assert sorted(bridge.confirmed) == ["a1", "a2", "a3"]
    assert (body["sent"], body["total"]) == (2, 3)
    assert [r["id"] for r in body["results"] if not r["ok"]] == ["a2"]
    # Nothing is waiting now: a second yes is a changed list, not a resend.
    assert svc.approve_run({**ask, "pin": "2468"})[1]["error"] == "run_changed"


def test_one_yes_sends_at_most_ten(tmp_path):
    svc, bridge = service(tmp_path)
    ids = [f"b{i}" for i in range(11)]
    r = make(tmp_path)
    store = rt.RoutinesStore(tmp_path)
    _t, _p, run_id = store.claim(r["id"], NOW, NY)
    store.finish(r["id"], run_id, rt.RunResult(
        "done", "", items=[{"id": i, "who": "C", "amount": "$1"} for i in ids]), now=NOW)
    for i in ids:
        bridge.states[i] = "requested"
    row = svc.routines()[1]["routines"][0]
    assert row["batch_ok"] is False and "one by one" in row["ask"]
    status, body = svc.approve_run({"run_id": run_id, "ids": ids, "readback_confirmed": True,
                                    "pin": "2468"})
    assert (status, body["error"]) == (409, "too_many") and bridge.confirmed == []


def test_batch_yes_with_no_pin_set_is_refused(tmp_path):
    svc, bridge = service(tmp_path, pin=False)
    _r, run_id = ran_once(tmp_path, bridge)
    bridge.gate = type("G", (), {"record_unconfigured_app_refusal": lambda self, a: None})()
    status, body = svc.approve_run({"run_id": run_id, "ids": ["a1", "a2", "a3"],
                                    "readback_confirmed": True})
    assert (status, body["error"]) == (409, "pin_not_set") and bridge.confirmed == []


# -- the web tier ----------------------------------------------------------------------------


@pytest.fixture()
def web(tmp_path):
    import test_web_jobs_wp47 as wj

    class Worker(wj.WorkerFake):
        def __call__(self, method, url, token, body, timeout):
            self.calls.append((method, url, token, body))
            if url.endswith("/internal/routines") and method == "GET":
                return 200, {"enabled": True, "max": 10, "routines": []}
            if url.endswith("/internal/routines"):
                return 200, {"message": "ok"}
            if url.endswith("/internal/routines/approve-run"):
                return 200, {"sent": 1, "total": 1, "results": []}
            raise AssertionError(url)

    def start(**overrides):
        running = wj.RunningServer(tmp_path, **overrides)
        running.worker.__class__ = Worker      # same state, routines answers added
        return running

    servers = []

    def factory(**overrides):
        servers.append(start(**overrides))
        return servers[-1]

    yield factory
    for s in servers:
        s.stop()


def test_web_routes_are_off_without_the_flag(web):
    server = web()
    cookie = server.login("google")
    assert server.get_json("/api/routines", cookie)[0] == 404
    assert server.post_json("/api/routines", cookie, {"action": "preview"})[0] == 404
    assert server.post_json("/api/routines/approve-run", cookie, {"run_id": "r", "ids": []})[0] == 404
    assert server.worker.calls == []


def test_web_forwards_only_clean_fields(web):
    server = web(routines=True)
    cookie = server.login("google")
    assert server.get_json("/api/routines", None)[0] == 401
    assert server.get_json("/api/routines", cookie)[0] == 200
    assert server.post_json("/api/routines", cookie, {"action": "send_now"})[0] == 400
    assert server.post_json("/api/routines", cookie, {"action": "preview", "cadence": "weekly",
                                                      "time": "09:00", "days": ["mon"]})[0] == 400
    status, _ = server.post_json("/api/routines", cookie, {
        "action": "create", "cadence": "weekly", "time": "09:00", "days": [0],
        "readback_confirmed": True, "extra": "dropped"})
    assert status == 200
    body = server.worker.calls_to("/internal/routines")[-1][3]
    assert body == {"action": "create", "kind": "chase_invoices", "cadence": "weekly",
                    "time": "09:00", "days": [0], "readback_confirmed": True}
    status, _ = server.post_json("/api/routines/approve-run", cookie, {
        "run_id": "run-1", "ids": ["a1"], "readback_confirmed": True, "pin": "2468"})
    assert status == 200
    assert server.worker.calls_to("/internal/routines/approve-run")[-1][3] == {
        "run_id": "run-1", "ids": ["a1"], "readback_confirmed": True, "pin": "2468"}


# -- the page ------------------------------------------------------------------------------


PAGE = (ROOT / "ui" / "app" / "index.html").read_text(encoding="utf-8")


def _script():
    start = PAGE.index("// WP79e-1: routines. The owner's scheduled jobs")
    return PAGE[start:PAGE.index("</script>", start)]


def test_page_drops_the_sample_switch_and_ships_the_real_card_hidden():
    assert "Invoice chasing" not in PAGE and "invoice-chasing" not in PAGE
    assert re.search(r'<section class="sub-section rt"[^>]*id="routines-real" hidden>', PAGE)
    assert "Nothing goes out until you say yes." in PAGE
    assert 'id="job-routine-offer" hidden' in PAGE
    assert "Want me to do this every Monday at 9?" in PAGE


def test_page_only_creates_after_the_read_back_and_shows_worker_words():
    js = _script()
    assert js.count("readback_confirmed: true") == 2          # create, and the batch yes
    create_at = js.index("action: 'create', readback_confirmed: true")
    assert js.rindex("rbYes.addEventListener('click'", 0, create_at) > js.index("rbText.textContent = res.body.readback")
    assert "res.body.message" in js
    assert "The list changed while you were looking. Here it is now." in js
    assert "/api/routines/approve-run" in js


# -- real paths: the real queue, gateway, PIN gate and execute --------------------------


@pytest.fixture()
def real(tmp_path, monkeypatch):
    from mwp_voice.foundation_bridge import VoiceBridge

    monkeypatch.setenv("CHIEF_OF_STAFF_HERMES_HOME", str(tmp_path / "standin-home"))
    with VoiceBridge.sample(tmp_path / "ws") as bridge:
        yield bridge


def test_real_queue_drafts_with_the_run_id_and_reads_back(real):
    q = rt.StateDbChaseQueue(real.config, real.root, date(2026, 12, 21))
    action_id = q.queue(inv("9001", "Acme", 1200), "ap@acme.test", "run-real")
    assert action_id and q.state_of(action_id) == "requested"
    assert "9001" in q.waiting_invoices()
    assert [h["id"] for h in q.history()["9001"]] == [action_id]
    import state_db

    payload = state_db.get_pending_action(real.config, action_id)["payload"]
    assert payload["routine_run"] == "run-real" and payload["source"] == "invoice_chase"
    assert real.email_readback(action_id) == {"to": "ap@acme.test",
                                              "subject": "Invoice 9001 payment reminder"}


def test_real_batch_yes_through_the_gateway_and_pin(real, monkeypatch):
    from mwp_voice.pin_gate import PinGate, hash_pin

    monkeypatch.setattr(real, "make_pin_gate", lambda h: PinGate(h, audit=real.note_pin_audit))
    q = rt.StateDbChaseQueue(real.config, real.root, date(2026, 12, 21))
    ids = [q.queue(inv(n, w, a), f"ap@{w.lower()}.test", "run-x")
           for n, w, a in (("9101", "Acme", 1200), ("9102", "Bloom", 450))]
    store = rt.RoutinesStore(real.root)
    made = store.create("chase_invoices", {"cadence": "weekly", "days": [0], "time": "09:00"}, now=MADE)
    _t, _p, run_id = store.claim(made["id"], NOW, NY)
    store.finish(made["id"], run_id, rt.RunResult("done", "", items=[
        {"id": ids[0], "who": "Acme", "amount": "$1,200"},
        {"id": ids[1], "who": "Bloom", "amount": "$450"}]), now=NOW)
    svc = WorkspaceApiService(real, pin_hash=hash_pin("135790"), env=ON)
    row = svc.routines()[1]["routines"][0]
    assert [w["to"] for w in row["waiting"]] == ["ap@acme.test", "ap@bloom.test"]
    ask = {"run_id": run_id, "ids": ids, "readback_confirmed": True}
    assert svc.approve_run(ask)[1]["error"] == "pin_required"
    assert {real.action_state(i) for i in ids} == {"requested"}
    status, body = svc.approve_run({**ask, "pin": "135790"})
    assert status == 200 and body["total"] == 2
    assert {real.action_state(i) for i in ids} == {"executed"}
    assert body["sent"] == 2


def test_business_tz_prefers_the_business_over_the_worker(monkeypatch):
    monkeypatch.setenv("MWP_TIMEZONE", "America/New_York")
    assert str(rt.business_tz({"delivery": {"timezone": "America/Los_Angeles"}})) == "America/Los_Angeles"
    assert str(rt.business_tz({})) == "America/New_York"


def test_slack_notice_only_for_the_business_this_worker_serves(tmp_path, monkeypatch):
    monkeypatch.setenv("MWP_WORKSPACE_DIR", str(tmp_path / "pilot"))
    assert rt._served_here(rt.Business("p", tmp_path / "pilot")) is True
    assert rt._served_here(rt.Business("o", tmp_path / "other")) is False
    called = []
    monkeypatch.setattr(rt, "_config_for", lambda root: called.append(root) or {})
    rt.production_notify(rt.Business("o", tmp_path / "other"), {}, rt.RunResult("done", ""), NOW)
    assert called == []
