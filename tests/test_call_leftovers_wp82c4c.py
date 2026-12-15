"""WP82c-4c: calls follow each business's plan, and drivers follow the registry.

- A stopped driver never dials again, not even later in the same tick.
- The supervisor stops a driver whose business was removed, whose calls are
  off or whose settings changed, and starts the replacement only after the
  old driver has finished.
- Calls on/off are stamped; the newer stamp wins, never across accounts and
  never for the worker's own business.
- The web tells the worker on every plan start and end, and the sweep
  brings every business in line.
Fictional 555-01xx numbers only.
"""
from __future__ import annotations

import asyncio
import dataclasses
import json
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "shared" / "scripts", ROOT / "voice", ROOT / "tests"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from mwp_voice.business_registry import BusinessRecord, FileBusinessRegistry  # noqa: E402
from mwp_voice.scheduler import CallLog, OutboundPlanner  # noqa: E402
from mwp_voice.scheduler_driver import (  # noqa: E402
    DriverStopped,
    DriverSupervisor,
    SchedulerDriver,
    build_drivers_from_registry,
)
from mwp_voice.voice_config import OutboundConfig  # noqa: E402
from mwp_voice.workspace_provision import WorkspaceProvisioner  # noqa: E402
from test_voice_driver import PHONE, FakeDial, _at, _settings  # noqa: E402

PROVISIONED = OutboundConfig(trunk_id="ST_test")
HAND = "+16095550122"
ACCOUNT = "acct0001"


def _env(tmp_path, **extra):
    env = {"MWP_SCHEDULER_DRIVER": "on", "MWP_CALLER_ID": "+16095550100",
           "MWP_OUTBOUND_TRUNK_ID": "ST_test", "MWP_PILOT_BUSINESS_ID": "pilot"}
    env.update(extra)
    return env


def _rec(tmp_path, bid, **kw):
    values = dict(business_id=bid, business_name=bid.title(), number=HAND,
                  workspace_root=str(tmp_path / bid), owner_phone="+16095550142",
                  account=ACCOUNT)
    values.update(kw)
    return BusinessRecord(**values)


# -- the stop ------------------------------------------------------------------

def _driver(tmp_path, dial):
    planner = OutboundPlanner(_settings(), CallLog(tmp_path / "calls.jsonl"))
    return SchedulerDriver(planner, owner_phone=PHONE, dial=dial,
                           outbound_config=PROVISIONED), planner


def test_a_stopped_driver_never_dials(tmp_path):
    dial = FakeDial()
    driver, _ = _driver(tmp_path, dial)
    driver.stopped.set()
    summary = asyncio.run(driver.tick(_at(8, 0)))
    assert dial.calls == [] and summary["status"] == "stopped"
    with pytest.raises(DriverStopped):
        asyncio.run(driver._place(_at(8, 0), kind="morning", reason="morning"))


def test_a_stop_during_a_call_lets_it_finish_and_nothing_more_rings(tmp_path):
    """Security blocker 1: the owner changes phones mid-call; the old driver
    never goes on to a follow-up or attention call in the same tick."""
    driver, planner = _driver(tmp_path, None)
    calls = []

    async def dial(to, *, reason=""):
        calls.append(to)
        driver.stopped.set()  # the rescan stops it while the call is up
        return {"room": "r1", "to": to, "participant_id": "p1", "sip_call_id": "s1"}

    driver._dial = dial
    seen = []
    real_followups = driver._tick_followups

    async def followups(now, summary):
        seen.append("followups")
        await real_followups(now, summary)

    driver._tick_followups = followups
    summary = asyncio.run(driver.tick(_at(8, 0)))
    assert calls == [PHONE] and summary["status"] == "stopped"
    assert seen == []  # the next step never ran
    # The answered morning call is in the log, so a replacement driver over
    # the same log never rings a second morning call that day.
    dial2 = FakeDial()
    replacement = SchedulerDriver(planner, owner_phone=PHONE, dial=dial2,
                                  outbound_config=PROVISIONED)
    asyncio.run(replacement.tick(_at(8, 5)))
    assert dial2.calls == []


def test_the_real_run_loop_ends_within_a_second_of_a_stop(tmp_path):
    dial = FakeDial()
    driver, _ = _driver(tmp_path, dial)
    driver.tick_seconds = 30
    thread = threading.Thread(target=lambda: asyncio.run(driver.run()), daemon=True)
    thread.start()
    threading.Event().wait(0.2)
    driver.stopped.set()
    thread.join(timeout=3)
    assert not thread.is_alive()


# -- the supervisor ----------------------------------------------------------------

class FakeThread:
    def __init__(self, driver):
        self.driver = driver
        self.alive = True

    def is_alive(self):
        return self.alive


def _supervisor(tmp_path, reg, env, forgot=None):
    threads = []

    def start(driver):
        t = FakeThread(driver)
        threads.append(t)
        return t

    sup = DriverSupervisor(reg, env=env, start=start,
                           forget_bridge=(forgot.append if forgot is not None else None))
    return sup, threads


def test_an_unchanged_registry_changes_nothing(tmp_path):
    reg = FileBusinessRegistry(tmp_path / "registry.json")
    reg.register(_rec(tmp_path, "tony"))
    sup, threads = _supervisor(tmp_path, reg, _env(tmp_path))
    assert len(sup.rescan()) == 1
    assert sup.rescan() == [] and sup.rescan() == []
    assert len(threads) == 1 and not threads[0].driver.stopped.is_set()


def test_a_new_owner_phone_stops_the_old_driver_then_starts_one_after_it_ends(tmp_path):
    reg = FileBusinessRegistry(tmp_path / "registry.json")
    reg.register(_rec(tmp_path, "tony"))
    sup, threads = _supervisor(tmp_path, reg, _env(tmp_path))
    sup.rescan()
    reg.register(_rec(tmp_path, "tony", owner_phone="+16095550143"))
    assert sup.rescan() == []  # stopped, but its thread hasn't finished
    assert threads[0].driver.stopped.is_set()
    assert sup.rescan() == []  # still finishing: never two at once
    threads[0].alive = False
    started = sup.rescan()
    assert len(started) == 1 and started[0].driver.owner_phone == "+16095550143"


def test_a_removed_business_is_stopped_and_its_bridge_dropped(tmp_path):
    reg = FileBusinessRegistry(tmp_path / "registry.json")
    reg.register(_rec(tmp_path, "tony"))
    forgot = []
    sup, threads = _supervisor(tmp_path, reg, _env(tmp_path), forgot)
    sup.rescan()
    reg.remove("tony")
    sup.rescan()
    assert threads[0].driver.stopped.is_set() and forgot == ["tony"]


def test_calls_off_stops_the_driver_and_calls_on_brings_it_back(tmp_path):
    reg = FileBusinessRegistry(tmp_path / "registry.json")
    reg.register(_rec(tmp_path, "tony", calls_on_at=100.0))
    sup, threads = _supervisor(tmp_path, reg, _env(tmp_path))
    sup.rescan()
    reg.register(dataclasses.replace(reg.by_id("tony"), calls_off_at=200.0))
    sup.rescan()
    assert threads[0].driver.stopped.is_set()
    threads[0].alive = False
    assert sup.rescan() == []  # calls off: nothing starts
    reg.register(dataclasses.replace(reg.by_id("tony"), calls_on_at=300.0))
    assert len(sup.rescan()) == 1


def test_a_pool_blip_restarts_nothing(tmp_path):
    from mwp_voice.number_pool import NumberPool

    pool = NumberPool(tmp_path / "pool.json")
    pool.add(["+16095550111"])
    env = _env(tmp_path, MWP_NUMBER_POOL=str(tmp_path / "pool.json"),
               MWP_CALLING_LINE_NUMBER="+16095550190")
    reg = FileBusinessRegistry(tmp_path / "registry.json")
    reg.register(_rec(tmp_path, "tony", number="+16095550111", caller_id="+16095550111"))
    sup, threads = _supervisor(tmp_path, reg, env)
    sup.rescan()
    (tmp_path / "pool.json").write_text("{broken", encoding="utf-8")
    assert sup.rescan() == []
    assert not threads[0].driver.stopped.is_set()


def test_a_driver_whose_thread_died_is_started_again(tmp_path):
    reg = FileBusinessRegistry(tmp_path / "registry.json")
    reg.register(_rec(tmp_path, "tony"))
    sup, threads = _supervisor(tmp_path, reg, _env(tmp_path))
    sup.rescan()
    threads[0].alive = False
    assert len(sup.rescan()) == 1


def test_a_fingerprint_is_stable(tmp_path):
    from mwp_voice.scheduler_driver import driver_fingerprint

    env = _env(tmp_path)
    a = driver_fingerprint(_rec(tmp_path, "tony"), env)
    b = driver_fingerprint(BusinessRecord.from_dict(
        dict(reversed(list(_rec(tmp_path, "tony").to_dict().items())))), env)
    assert a == b and a is not None and "0142" in a  # a fingerprint, never logged


# -- the gate on the worker ----------------------------------------------------------

def test_legacy_records_are_allowed_and_the_newer_stamp_wins():
    rec = BusinessRecord(business_id="t", business_name="T", workspace_root="/x",
                         owner_phone="+16095550142")
    assert rec.calls_allowed
    assert not dataclasses.replace(rec, calls_off_at=5.0).calls_allowed
    assert dataclasses.replace(rec, calls_off_at=5.0, calls_on_at=6.0).calls_allowed


def _prov(tmp_path, monkeypatch, served="pilot"):
    # A multi-business worker that knows its own business.
    monkeypatch.setenv("MWP_PILOT_BUSINESS_ID", "pilot")
    monkeypatch.delenv("MWP_WORKSPACE_DIR", raising=False)
    reg = FileBusinessRegistry(tmp_path / "registry.json")
    reg.register(_rec(tmp_path, "tony"))
    reg.register(_rec(tmp_path, "pilot", number=""))
    prov = WorkspaceProvisioner(registry_path=tmp_path / "registry.json",
                                workspaces_root=tmp_path / "ws",
                                default_root=tmp_path / "pilot",
                                served_business_id=served)
    return prov, reg


def test_a_late_plan_end_never_undoes_a_resubscribe(tmp_path, monkeypatch):
    prov, reg = _prov(tmp_path, monkeypatch)
    gate = lambda on, at: prov.set_calls_gate(  # noqa: E731
        {"business_id": "tony", "account": ACCOUNT, "on": on, "at": at})
    assert gate(True, 300.0)[1]["allowed"] is True
    status, payload = gate(False, 200.0)  # the plan end that was in flight
    assert status == 200 and payload["allowed"] is True  # the newer "on" wins
    assert reg.by_id("tony").calls_allowed
    assert gate(False, 400.0)[1]["allowed"] is False


def test_the_gate_refuses_another_account_and_ignores_the_worker_s_own(tmp_path, monkeypatch):
    prov, reg = _prov(tmp_path, monkeypatch)
    status, payload = prov.set_calls_gate(
        {"business_id": "tony", "account": "other999", "on": False, "at": 9.0})
    assert status == 403 and reg.by_id("tony").calls_allowed
    status, payload = prov.set_calls_gate(
        {"business_id": "pilot", "account": ACCOUNT, "on": False, "at": 9.0})
    assert payload["reason"] == "served_business"
    assert reg.by_id("pilot").calls_off_at == 0.0
    for bad in ({"business_id": "tony", "at": 9.0},
                {"business_id": "tony", "on": "no", "at": 9.0},
                {"business_id": "tony", "on": True, "at": -1},
                {"on": True, "at": 9.0}):
        assert prov.set_calls_gate(bad)[0] == 400
    assert prov.set_calls_gate({"business_id": "nope", "on": True, "at": 9.0})[1][
        "reason"] == "unknown_business"


def test_the_pilot_is_never_gated_even_when_the_pool_is_off(tmp_path, monkeypatch):
    # The provisioner only learns served_business_id with the pool on; the
    # pilot is still recognised by MWP_PILOT_BUSINESS_ID, so the web's
    # "calls off" for a comped pilot never lands.
    prov, reg = _prov(tmp_path, monkeypatch, served="")
    status, payload = prov.set_calls_gate(
        {"business_id": "pilot", "account": ACCOUNT, "on": False, "at": 9.0})
    assert status == 200 and payload["reason"] == "served_business"
    assert reg.by_id("pilot").calls_allowed


def test_one_pool_read_decides_the_fingerprint(tmp_path, monkeypatch):
    from mwp_voice import number_pool
    from mwp_voice.scheduler_driver import driver_fingerprint

    reads = iter(["not_pool", "unknown"])
    monkeypatch.setattr(number_pool, "pool_number_status", lambda n, env=None: next(reads))
    env = {"MWP_CALLING_LINE_NUMBER": "+16095550148"}
    fp = driver_fingerprint(_rec(tmp_path, "tony"), env)
    assert fp is not None and json.loads(fp)["caller_id"] == HAND


def test_a_business_with_calls_off_gets_no_driver_and_no_call(tmp_path, monkeypatch):
    from mwp_voice import livekit_worker as lw

    reg = FileBusinessRegistry(tmp_path / "registry.json")
    reg.register(_rec(tmp_path, "tony", calls_off_at=10.0))
    reg.register(_rec(tmp_path, "pilot", number="", owner_phone="+16095550143",
                      calls_off_at=10.0))  # the pilot ignores the gate
    env = _env(tmp_path)
    ids = {d.business_id for d in build_drivers_from_registry(
        reg, env=env, outbound_config=PROVISIONED)}
    assert ids == {"pilot"}
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(lw, "_business_registry", lambda: reg)
    with pytest.raises(lw.OutboundRefused):
        asyncio.run(lw.place_outbound_call_async(
            "+16095550142", config=PROVISIONED, business_id="tony"))


# -- the web side ------------------------------------------------------------------

import web_auth  # noqa: E402
from test_web_bridge_wp44 import RunningServer, WorkerFake, complete_wizard  # noqa: E402


class GateWorker(WorkerFake):
    def __init__(self):
        super().__init__()
        self.gates = []
        self.gate_answer = (200, {"changed": True})

    def __call__(self, method, url, token, body, timeout):
        if url.endswith("/internal/calls-gate"):
            self.gates.append(dict(body))
            return self.gate_answer
        if url.endswith("/internal/phone-line/release"):
            return (200, {"released": False, "reason": "unknown_business"})
        return super().__call__(method, url, token, body, timeout)


@pytest.fixture()
def web(tmp_path):
    running = RunningServer(tmp_path)
    running.worker = GateWorker()
    running.service._worker_http = running.worker
    yield running
    running.stop()


def _business(web, status):
    cookie = web.login()
    complete_wizard(web, cookie)
    owner = web.service.store.get_owner("google", "google-sub-1")
    business = web.service.store.get_business(owner["id"])
    business["billing"] = {"billing_status": status}
    web.service.store.save_business(owner["id"], business)
    web.worker.gates.clear()  # the word sent at provisioning (tested below)
    return owner["id"], business["business_id"]


def _wait(check):
    for _ in range(250):
        if check():
            return True
        threading.Event().wait(0.02)
    return check()


def test_a_plan_end_turns_calls_off_whatever_the_line(web):
    owner_id, bid = _business(web, "canceled")
    web.service.plan_ended(owner_id, bid, ended_at=1234.0)
    assert _wait(lambda: web.worker.gates)
    gate = web.worker.gates[0]
    assert gate["business_id"] == bid and gate["on"] is False and gate["at"] == 1234.0
    assert gate["account"] and "@" not in json.dumps(gate)


def test_a_plan_going_live_turns_calls_on(web, monkeypatch):
    owner_id, bid = _business(web, "trialing")
    monkeypatch.setattr(web.service, "retry_phone_line", lambda o, b: None)
    web.service.plan_live(owner_id, bid)
    assert _wait(lambda: web.worker.gates)
    assert web.worker.gates[0]["on"] is True


def test_the_sweep_sends_each_business_s_word_once(web):
    owner_id, bid = _business(web, "active")
    web.service.sync_calls_gates(owner_id)
    web.service.sync_calls_gates(owner_id)
    assert [g["on"] for g in web.worker.gates] == [True]
    business = web.service.store.business_by_id(owner_id, bid)
    business["billing"] = {"billing_status": "canceled"}
    web.service.store.save_business(owner_id, business)
    web.service.sync_calls_gates(owner_id)
    assert [g["on"] for g in web.worker.gates] == [True, False]


def test_an_older_worker_is_asked_again_and_a_refusal_is_final(web):
    owner_id, _bid = _business(web, "active")
    web.worker.gate_answer = (404, {"error": "not_found"})
    web.service.sync_calls_gates(owner_id)
    web.service.sync_calls_gates(owner_id)
    assert len(web.worker.gates) == 2  # resent until the worker knows the route
    web.worker.gate_answer = (403, {"error": "account_mismatch"})
    web.service.sync_calls_gates(owner_id)
    web.service.sync_calls_gates(owner_id)
    assert len(web.worker.gates) == 3  # final: never resent


def test_provisioning_says_the_plan_s_word_at_once(web):
    cookie = web.login()
    complete_wizard(web, cookie)  # no plan yet: Free
    assert _wait(lambda: web.worker.gates)
    assert web.worker.gates[-1]["on"] is False


def test_an_unknown_business_is_asked_again(web):
    owner_id, bid = _business(web, "active")
    web.worker.gate_answer = (200, {"changed": False, "reason": "unknown_business"})
    web.service.sync_calls_gates(owner_id)
    web.service.sync_calls_gates(owner_id)
    assert len(web.worker.gates) == 2
    assert web.service.store.business_by_id(owner_id, bid)["calls_gate"]["sent"] is False


def test_the_word_is_resent_once_a_day(web):
    owner_id, bid = _business(web, "active")
    web.service.sync_calls_gates(owner_id)
    web.service.sync_calls_gates(owner_id)
    assert len(web.worker.gates) == 1
    business = web.service.store.business_by_id(owner_id, bid)
    business["calls_gate"]["sent_at"] -= web_auth.CALLS_GATE_RESEND_SECONDS + 1
    web.service.store.save_business(owner_id, business)
    web.service.sync_calls_gates(owner_id)  # heals a worker rolled back and redeployed
    assert len(web.worker.gates) == 2
