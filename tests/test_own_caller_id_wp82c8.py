"""WP82c-8: the owner's own number as the number WorkPal calls from.

- The worker alone records "verified", only after its own check of the code
  for the number this business started; never from the request, never from
  "Telnyx says verified".
- A verified number is used only while fresh (checked within 36 hours), with
  the switch on and the business allowlisted; never for the pilot.
- Numbers that can never be an owner's own are refused before any send:
  outside the US mainland, toll-free/premium, the pilot's line, the calling
  line, pool numbers, the owner's own phone, numbers Telnyx already owns,
  and another account's number (one generic answer).
- Sends and wrong codes are capped per business, per number, per account
  and per day; the counters survive a restart.
- The twice-daily recheck keeps, drops or leaves a number alone.
- The web relays only for trial and paid plans, bound to its business.
Fictional 555-01xx numbers only. The Telnyx client is a fake throughout.
"""
from __future__ import annotations

import dataclasses
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "shared" / "scripts", ROOT / "voice", ROOT / "tests"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from mwp_voice import own_caller_id as oc  # noqa: E402
from mwp_voice.business_registry import BusinessRecord, FileBusinessRegistry  # noqa: E402
from mwp_voice.own_caller_id import OwnCallerId, TelnyxError, us_number  # noqa: E402
from mwp_voice.scheduler_driver import driver_fingerprint, outbound_caller_id  # noqa: E402

ACCOUNT, OTHER = "acct0001", "acct0002"
OWN = "+16095550131"
CODE = "123456"


class FakeTelnyx:
    def __init__(self):
        self.calls = []
        self.owned = set()
        self.verified = set()
        self.fail_start = 0
        self.check_error = 0
        self.verify_error = 0
        self.no_verified_at = False
        self.on_start = None

    def account_owns(self, number):
        self.calls.append(("owns", number))
        return number in self.owned

    def start(self, number, method):
        self.calls.append(("start", number, method))
        if self.on_start:
            self.on_start()
        if self.fail_start:
            raise TelnyxError(self.fail_start)

    def verify(self, number, code):
        self.calls.append(("verify", number))
        if self.verify_error:
            raise TelnyxError(self.verify_error)
        if code != CODE:
            raise TelnyxError(400)
        self.verified.add(number)
        return not self.no_verified_at

    def is_verified(self, number):
        if self.check_error:
            raise TelnyxError(self.check_error)
        return number in self.verified

    def delete(self, number):
        self.calls.append(("delete", number))
        self.verified.discard(number)


class Clock:
    def __init__(self):
        import time

        self.t = time.time()  # outbound_caller_id reads the real clock

    def __call__(self):
        return self.t


def _rec(tmp_path, bid, account=ACCOUNT, **kw):
    values = dict(business_id=bid, business_name=bid.title(), number="",
                  workspace_root=str(tmp_path / bid), owner_phone="+16095550142",
                  account=account)
    values.update(kw)
    return BusinessRecord(**values)


@pytest.fixture()
def world(tmp_path, monkeypatch):
    env = {"MWP_OWN_CALLER_ID": "1", "MWP_OWN_CALLER_ID_BUSINESSES": "*",
           "TELNYX_API_KEY": "test-key", "MWP_PILOT_BUSINESS_ID": "pilot",
           "MWP_CALLER_ID": "+16095550100", "MWP_CALLING_LINE_NUMBER": "+16095550148"}
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("MWP_WORKSPACE_DIR", raising=False)
    monkeypatch.delenv("MWP_NUMBER_POOL", raising=False)
    reg = FileBusinessRegistry(tmp_path / "registry.json")
    reg.register(_rec(tmp_path, "tony"))
    reg.register(_rec(tmp_path, "bella"))  # same account as tony
    reg.register(_rec(tmp_path, "stranger", account=OTHER, owner_phone="+16095550143"))
    reg.register(_rec(tmp_path, "pilot"))
    telnyx, clock, alerts = FakeTelnyx(), Clock(), []
    own = OwnCallerId(reg, env=env, telnyx=lambda: telnyx, served_business_id="pilot",
                      alert=alerts.append, clock=clock)

    class W:
        pass

    w = W()
    w.env, w.reg, w.telnyx, w.clock, w.own, w.alerts = env, reg, telnyx, clock, own, alerts
    return w


def _start(w, bid="tony", number=OWN, account=ACCOUNT, **kw):
    return w.own.start({"business_id": bid, "account": account, "number": number, **kw})[1]


def _verify(w, bid="tony", code=CODE, account=ACCOUNT, **kw):
    return w.own.verify({"business_id": bid, "account": account, "code": code, **kw})[1]


def _verified(w, bid="tony"):
    assert _start(w, bid)["status"] == "code_sent"
    assert _verify(w, bid)["status"] == "verified"


# -- numbers ---------------------------------------------------------------------

@pytest.mark.parametrize("raw", ["+44 20 7946 0958", "+1 876 555 0131", "+1 809 555 0131",
                                 "+1 416 555 0131", "+1 787 555 0131", "800 555 0131",
                                 "+1 900 555 0131", "411 555 0131", "555 976 0131",
                                 "555 411 0131", "123", "", None])
def test_only_us_mainland_numbers_are_accepted(raw):
    assert us_number(raw) == ""


def test_a_us_number_is_normalised():
    assert us_number("(609) 555-0131") == OWN
    assert us_number("+1 609 555 0131") == OWN


# -- start and verify ------------------------------------------------------------

def test_a_verified_number_becomes_the_caller_id(world):
    assert _start(world)["status"] == "code_sent"
    assert ("start", OWN, "call") in world.telnyx.calls
    assert outbound_caller_id(world.reg.by_id("tony"), world.env)[1] != "verified_own"
    assert _verify(world)["status"] == "verified"
    assert outbound_caller_id(world.reg.by_id("tony"), world.env) == (OWN, "verified_own")
    stored = json.dumps(world.reg.by_id("tony").to_dict())
    assert CODE not in stored  # the code is never stored


def test_verify_checks_the_number_this_business_started_never_the_request_s(world):
    _start(world)
    _verify(world, number="+16095550199")
    assert ("verify", OWN) in world.telnyx.calls
    assert ("verify", "+16095550199") not in world.telnyx.calls


def test_telnyx_saying_verified_is_never_proof(world):
    world.telnyx.verified.add(OWN)  # verified at Telnyx by someone else
    assert _verify(world)["status"] == "expired"  # nothing started: nothing to verify
    assert outbound_caller_id(world.reg.by_id("tony"), world.env)[1] != "verified_own"


def test_an_older_caller_id_on_record_never_passes_as_verified(world):
    rec = world.reg.by_id("tony")
    world.reg.register(dataclasses.replace(rec, caller_id="+16095550177"))
    assert outbound_caller_id(world.reg.by_id("tony"), world.env)[1] == "own"
    _start(world)  # pending only
    assert outbound_caller_id(world.reg.by_id("tony"), world.env)[1] != "verified_own"


def test_a_stale_check_or_the_switch_off_falls_back(world):
    _verified(world)
    rec = world.reg.by_id("tony")
    assert oc.verified_own_number(rec, world.env, now=world.clock() + 35 * 3600) == OWN
    assert oc.verified_own_number(rec, world.env, now=world.clock() + 37 * 3600) == ""
    assert oc.verified_own_number(rec, {**world.env, "MWP_OWN_CALLER_ID": ""}) == ""
    assert oc.verified_own_number(rec, {**world.env, "MWP_OWN_CALLER_ID_BUSINESSES": "bella"}) == ""


def test_a_lapse_changes_the_fingerprint(world):
    _verified(world)
    rec = world.reg.by_id("tony")
    fresh = driver_fingerprint(rec, world.env)
    off = driver_fingerprint(rec, {**world.env, "MWP_OWN_CALLER_ID": ""})
    assert fresh != off and json.loads(off)["caller_id"] == "+16095550148"


def test_the_pilot_is_never_touched(world):
    assert world.own.start({"business_id": "pilot", "account": ACCOUNT, "number": OWN})[0] == 409
    rec = dataclasses.replace(world.reg.by_id("pilot"), own_caller_id={
        "verified": {"number": OWN, "verified_at": world.clock(), "checked_at": world.clock()}})
    assert outbound_caller_id(rec, world.env) == (None, "trunk")


def test_wrong_codes_count_down_then_hold(world):
    _start(world)
    for left in (4, 3, 2, 1):
        assert _verify(world, code="000000") == {"status": "wrong_code", "tries_left": left}
    held = _verify(world, code="000000")
    assert held["status"] == "held" and held["until"] > world.clock()
    assert _verify(world)["status"] == "held"  # even the right code waits


def test_a_hold_is_per_number_across_businesses(world):
    _start(world)
    for _ in range(5):
        _verify(world, code="000000")
    assert _start(world, "bella")["status"] == "held"


def test_a_code_expires(world):
    _start(world)
    world.clock.t += 16 * 60
    assert _verify(world)["status"] == "expired"


# -- numbers that can't be an owner's own ---------------------------------------

@pytest.mark.parametrize("number", ["+16095550100", "+16095550148", "+16095550142"])
def test_the_pilot_s_line_the_calling_line_and_the_owner_s_phone_are_refused(world, number):
    assert _start(world, number=number)["status"] == "cant_use"
    assert not [c for c in world.telnyx.calls if c[0] == "start"]


def test_a_number_telnyx_already_owns_is_refused(world):
    world.telnyx.owned.add(OWN)
    assert _start(world)["status"] == "cant_use"
    assert not [c for c in world.telnyx.calls if c[0] == "start"]


def test_a_pool_number_is_refused(world, tmp_path, monkeypatch):
    from mwp_voice import number_pool

    monkeypatch.setattr(number_pool, "pool_number_status",
                        lambda n, env=None: "pool" if n == OWN else "not_pool")
    assert _start(world)["status"] == "cant_use"


def test_another_account_gets_the_same_answer_and_no_send(world):
    _verified(world)
    sent = len([c for c in world.telnyx.calls if c[0] == "start"])
    answer = _start(world, "stranger", account=OTHER)
    assert answer == {"status": "cant_use"}
    assert len([c for c in world.telnyx.calls if c[0] == "start"]) == sent
    assert not world.reg.by_id("stranger").own_caller_id


def test_the_same_account_may_use_it_for_another_business(world):
    _verified(world)
    assert _start(world, "bella")["status"] == "code_sent"


def test_another_account_s_business_is_refused_outright(world):
    status, _ = world.own.start({"business_id": "tony", "account": OTHER, "number": OWN})
    assert status == 403


def test_not_on_the_allowlist_is_not_available(world):
    world.own._env = {**world.env, "MWP_OWN_CALLER_ID_BUSINESSES": "bella"}
    assert world.own.start({"business_id": "tony", "account": ACCOUNT, "number": OWN})[0] == 404


# -- limits ------------------------------------------------------------------------

def test_three_sends_an_hour_per_business(world):
    for _ in range(3):
        assert _start(world)["status"] == "code_sent"
    assert _start(world)["status"] == "limit"
    world.clock.t += 3601
    assert _start(world)["status"] == "code_sent"


def test_five_sends_a_day_per_number_across_businesses(world):
    for bid in ("tony", "tony", "tony", "bella", "bella"):
        assert _start(world, bid)["status"] == "code_sent"
    assert _start(world, "bella")["status"] == "limit"


def test_the_global_cap_stops_sends_and_alerts_once(world):
    world.own._env = {**world.env, oc.DAILY_MAX_ENV: "2"}
    assert _start(world)["status"] == "code_sent"
    assert _start(world, "bella", number="+16095550132")["status"] == "code_sent"
    assert _start(world, "bella", number="+16095550133")["status"] == "limit"
    assert _start(world, "tony", number="+16095550134")["status"] == "limit"
    assert world.alerts == ["own_caller_id_daily_max"]


def test_counters_survive_a_restart(world):
    for _ in range(3):
        _start(world)
    again = OwnCallerId(world.reg, env=world.env, telnyx=lambda: world.telnyx,
                        served_business_id="pilot", clock=world.clock)
    assert again.start({"business_id": "tony", "account": ACCOUNT, "number": OWN})[1][
        "status"] == "limit"


def test_a_failed_send_still_counts_and_says_nothing_more(world):
    world.telnyx.fail_start = 422  # e.g. Telnyx already holds it as verified
    for _ in range(3):
        assert _start(world) == {"status": "send_failed"}
    assert _start(world)["status"] == "limit"


# -- remove and recheck ---------------------------------------------------------

def test_remove_forgets_at_telnyx_unless_another_business_uses_it(world):
    _verified(world)
    _start(world, "bella")
    _verify(world, "bella")
    world.own.remove({"business_id": "tony", "account": ACCOUNT})
    assert ("delete", OWN) not in world.telnyx.calls  # bella still uses it
    world.own.remove({"business_id": "bella", "account": ACCOUNT})
    assert ("delete", OWN) in world.telnyx.calls
    assert outbound_caller_id(world.reg.by_id("tony"), world.env)[1] != "verified_own"


def test_the_recheck_keeps_drops_or_leaves_alone(world):
    _verified(world)
    world.clock.t += 13 * 3600
    assert world.own.recheck()["checked"] == 1
    assert world.reg.by_id("tony").own_caller_id["verified"]["checked_at"] == world.clock()
    world.clock.t += 13 * 3600
    world.telnyx.check_error = 503
    assert world.own.recheck()["errors"] == 1  # Telnyx unreachable: no lapse
    assert "verified" in world.reg.by_id("tony").own_caller_id
    world.telnyx.check_error = 0
    world.telnyx.verified.discard(OWN)
    assert world.own.recheck()["lapsed"] == 1
    own = world.reg.by_id("tony").own_caller_id
    assert "verified" not in own and own["lapsed_at"] == world.clock()
    assert world.own.status({"business_id": "tony", "account": ACCOUNT})[1]["lapsed_at"]


def test_calls_off_clears_the_number(world):
    _verified(world)
    rec = world.reg.by_id("tony")
    world.reg.register(dataclasses.replace(rec, calls_off_at=5.0))
    assert world.own.recheck()["cleared"] == 1
    assert world.reg.by_id("tony").own_caller_id == {}
    assert ("delete", OWN) in world.telnyx.calls


def test_logs_never_carry_the_whole_number(world, caplog):
    caplog.set_level("INFO")
    _verified(world)
    world.telnyx.fail_start = 500
    _start(world, "bella", number="+16095550132")
    assert "5550131" not in caplog.text and "5550132" not in caplog.text


# -- built-review fixes -----------------------------------------------------------

def test_no_registry_lock_is_held_while_telnyx_is_called(world, tmp_path):
    import threading

    done = []

    def other_writer():
        rec = world.reg.by_id("bella")
        world.reg.register(dataclasses.replace(rec, business_name="Bella 2"))
        done.append(True)

    def during_start():
        t = threading.Thread(target=other_writer)
        t.start()
        t.join(timeout=3)

    world.telnyx.on_start = during_start
    assert _start(world)["status"] == "code_sent"
    assert done == [True]  # another writer got through while the code was sent


def test_refusals_count_toward_the_caps(world):
    for _ in range(3):
        assert _start(world, number="+16095550148")["status"] == "cant_use"
    assert _start(world)["status"] == "limit"


def test_a_bad_key_is_never_the_owner_s_wrong_code(world):
    _start(world)
    world.telnyx.verify_error = 401
    for _ in range(6):
        assert world.own.verify({"business_id": "tony", "account": ACCOUNT, "code": "000000"})[0] == 502
    world.telnyx.verify_error = 0
    assert _verify(world)["status"] == "verified"


def test_a_verify_without_a_verified_time_fails_closed(world):
    _start(world)
    world.telnyx.no_verified_at = True
    assert world.own.verify({"business_id": "tony", "account": ACCOUNT, "code": CODE})[0] == 502
    assert outbound_caller_id(world.reg.by_id("tony"), world.env)[1] != "verified_own"


def test_an_unreadable_limits_file_fails_closed(world):
    Path(str(world.reg.path) + ".own-number.json").write_text("{not json", encoding="utf-8")
    assert _start(world)["status"] == "limit"
    assert not [c for c in world.telnyx.calls if c[0] == "start"]


def test_the_recheck_keeps_a_number_whose_calls_came_back(world, monkeypatch):
    _verified(world)
    rec = world.reg.by_id("tony")
    world.reg.register(dataclasses.replace(rec, calls_off_at=5.0))
    real = world.reg.by_id
    flips = {"n": 0}

    def by_id(bid):
        got = real(bid)
        flips["n"] += 1
        if bid == "tony" and flips["n"] > 0 and got is not None and not got.calls_allowed:
            world.reg.register(dataclasses.replace(got, calls_on_at=9.0))
            return real(bid)
        return got

    monkeypatch.setattr(world.reg, "by_id", by_id)
    assert world.own.recheck()["cleared"] == 0
    assert ("delete", OWN) not in world.telnyx.calls
    assert "verified" in real("tony").own_caller_id


def test_the_routes_need_the_worker_token(tmp_path):
    import threading
    import urllib.error
    import urllib.request
    from http.server import ThreadingHTTPServer

    from mwp_voice.workspace_api import make_handler

    class Stub:
        def __init__(self):
            self.seen = []

        def own_number(self, action, body):
            self.seen.append((action, dict(body)))
            return 200, {"status": "ok"}

    stub = Stub()
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(stub, "tok-123"))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/internal/own-number/start"
    body = json.dumps({"business_id": "tony", "number": OWN}).encode()
    try:
        req = urllib.request.Request(url, data=body, method="POST",
                                     headers={"Content-Type": "application/json"})
        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(req, timeout=5)
        assert err.value.code == 401 and stub.seen == []
        req = urllib.request.Request(url, data=body, method="POST", headers={
            "Content-Type": "application/json", "Authorization": "Bearer tok-123"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            assert resp.status == 200
        assert stub.seen == [("start", {"business_id": "tony", "number": OWN})]
    finally:
        server.shutdown()
        server.server_close()


def test_the_shared_trunk_is_built_with_the_deployment_s_number(world, monkeypatch):
    import asyncio

    from mwp_voice import livekit_worker as lw
    from mwp_voice.voice_config import OutboundConfig

    _verified(world)
    monkeypatch.setattr(lw, "_business_registry", lambda: world.reg)
    seen = []

    async def fake_trunk(lk, config):
        seen.append(config.caller_id)
        raise RuntimeError("stop here")

    monkeypatch.setattr(lw, "ensure_outbound_trunk", fake_trunk)
    base = OutboundConfig(trunk_id="ST_test", caller_id="+16095550100")
    with pytest.raises(RuntimeError):
        asyncio.run(lw.place_outbound_call_async("+16095550142", config=base,
                                                 business_id="tony", lk=object()))
    assert seen == ["+16095550100"]
