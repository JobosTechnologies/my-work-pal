"""WP82c-carrier: every business gets its own phone number, from a pool.

Owner decisions, 2026-12-14: the business is known from the number called;
signup must make a business voice-ready by itself; a number only for a
business on a trial or a paid plan; calls stay natural (no keypad PIN).

Proven here, on the real pool file, the real registry, the real
provisioner and the real web service (the worker and LiveKit faked at
their seams):

* a trial or paid business gets one number, written to the registry as
  its number and caller ID; a Free business gets none;
* one number never reaches two businesses, a crash mid-claim retries the
  same number, and a line set up by hand is never replaced;
* an empty or unreadable pool never fails signup; support hears about a
  low pool at most once a day; logs never carry a full number;
* a released number stops reaching its old business at once and cools
  for 90 days (its own account can have it back);
* the carrier replaces a trunk's numbers instead of adding one, never
  takes a number another line carries, and rebuilds a stale rule;
* the web asks for a number only on a trial or paid plan, keeps what the
  worker answers, and tries again at sign-in and when a plan goes live;
* the app and the wizard stop showing the sample number and stop
  promising that WorkPal calls the owner.
"""
from __future__ import annotations

import asyncio
import json
import logging
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "voice", ROOT / "tests"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from mwp_voice import livekit_worker as lw  # noqa: E402
from mwp_voice import number_pool as np_mod  # noqa: E402
from mwp_voice.business_registry import BusinessRecord, FileBusinessRegistry  # noqa: E402
from mwp_voice.number_pool import NumberPool, PoolUnreadable, assign  # noqa: E402
from mwp_voice.workspace_provision import WorkspaceProvisioner  # noqa: E402

try:  # the carrier's request types
    from livekit import api as _lk_api  # noqa: F401
    HAS_LIVEKIT = True
except Exception:  # noqa: BLE001
    HAS_LIVEKIT = False

N1 = "+15550100101"
N2 = "+15550100102"
N3 = "+15550100103"
OWNER = "+15550100190"
ACCOUNT = "a" * 24
OTHER_ACCOUNT = "b" * 24


class FakeCarrier:
    """The carrier seam: records claims, can be told to fail."""

    claims: list = []
    fail = False

    def __init__(self):
        self.closed = False

    async def claim_number(self, *, business_id, number=None, area_code=None):
        if FakeCarrier.fail:
            raise RuntimeError("carrier down")
        FakeCarrier.claims.append((business_id, number))
        return SimpleNamespace(number=number)

    async def aclose(self):
        self.closed = True


@pytest.fixture(autouse=True)
def _reset_carrier():
    FakeCarrier.claims = []
    FakeCarrier.fail = False
    yield


class Clock:
    def __init__(self, now=1_800_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


def _setup(tmp_path, numbers=(N1, N2, N3), clock=None):
    pool = NumberPool(tmp_path / "pool.json", clock=clock or Clock())
    if numbers:
        pool.add(list(numbers))
    registry = FileBusinessRegistry(tmp_path / "registry.json")
    return pool, registry


def _record(registry, business_id, account=ACCOUNT, number=""):
    return registry.register(BusinessRecord(
        business_id=business_id, business_name=business_id.title(),
        workspace_root=f"/ws/{business_id}", owner_phone=OWNER,
        number=number, caller_id=number, account=account))


def _provisioner(tmp_path, pool, alerts=None):
    return WorkspaceProvisioner(
        registry_path=tmp_path / "registry.json",
        workspaces_root=tmp_path / "workspaces",
        default_root=tmp_path / "pilot",
        number_pool=pool,
        carrier_factory=FakeCarrier,
        low_pool_alert=(alerts.append if alerts is not None else None),
    )


def _body(business_id="biz-a", wanted=True, account=ACCOUNT):
    return {"business_id": business_id, "business_name": "Ada's Bakery",
            "owner_mobile": OWNER, "account": account, "number_wanted": wanted}


# ---------------------------------------------------------------------------
# Claiming a number


def test_a_trial_or_paid_business_gets_its_own_number(tmp_path):
    pool, registry = _setup(tmp_path)
    status, payload = _provisioner(tmp_path, pool).provision(_body())
    assert status == 200
    assert payload["phone_line"] == {"status": "held", "number": N1}
    record = registry.by_id("biz-a")
    assert record.number == N1 and record.caller_id == N1
    assert pool.entries()[N1]["state"] == "held"
    assert FakeCarrier.claims == [("biz-a", N1)]
    # The business is now found from the number called.
    assert registry.by_number(N1).business_id == "biz-a"


def test_a_free_business_gets_no_number(tmp_path):
    pool, registry = _setup(tmp_path)
    status, payload = _provisioner(tmp_path, pool).provision(_body(wanted=False))
    assert status == 200
    assert payload["phone_line"] == {"status": "not_eligible"}
    assert registry.by_id("biz-a").number == ""
    assert FakeCarrier.claims == []
    assert all(e["state"] == "free" for e in pool.entries().values())


def test_re_provisioning_keeps_the_same_number(tmp_path):
    pool, _registry = _setup(tmp_path)
    prov = _provisioner(tmp_path, pool)
    prov.provision(_body())
    _status, payload = prov.provision(_body())
    assert payload["phone_line"] == {"status": "held", "number": N1}
    assert [e for e in pool.entries().values() if e["state"] == "held"] == [
        pool.entries()[N1]]


def test_two_businesses_never_share_a_number(tmp_path):
    pool, registry = _setup(tmp_path)
    prov = _provisioner(tmp_path, pool)
    prov.provision(_body("biz-a"))
    prov.provision(_body("biz-b", account=OTHER_ACCOUNT))
    assert registry.by_id("biz-a").number == N1
    assert registry.by_id("biz-b").number == N2


def test_a_number_already_on_a_business_is_never_handed_out(tmp_path):
    pool, registry = _setup(tmp_path)
    # Written as another business's number in a different form.
    _record(registry, "biz-pilot", account="", number="+1 (555) 010-0101")
    _status, payload = _provisioner(tmp_path, pool).provision(_body())
    assert payload["phone_line"]["number"] == N2


def test_a_line_set_up_by_hand_is_never_replaced(tmp_path):
    pool, registry = _setup(tmp_path)
    _record(registry, "biz-a", number=N3)
    _status, payload = _provisioner(tmp_path, pool).provision(_body())
    assert payload["phone_line"] == {"status": "held", "number": N3}
    assert FakeCarrier.claims == []
    assert pool.entries()[N1]["state"] == "free"


def test_a_failed_claim_retries_the_same_number_and_never_gives_it_away(tmp_path):
    pool, registry = _setup(tmp_path)
    prov = _provisioner(tmp_path, pool)
    FakeCarrier.fail = True
    _status, payload = prov.provision(_body())
    assert payload["phone_line"] == {"status": "pending"}
    assert pool.entries()[N1]["state"] == "claiming"
    assert registry.by_id("biz-a").number == ""
    # Meanwhile another business never gets the half-claimed number.
    FakeCarrier.fail = False
    prov.provision(_body("biz-b", account=OTHER_ACCOUNT))
    assert registry.by_id("biz-b").number == N2
    # The retry finishes the same number: never a second one.
    _status, payload = prov.provision(_body())
    assert payload["phone_line"] == {"status": "held", "number": N1}


def test_a_crash_after_the_registry_write_finishes_on_retry(tmp_path):
    pool, registry = _setup(tmp_path)
    record = _record(registry, "biz-a")
    state, number = pool.reserve(record, registry)
    assert (state, number) == ("claiming", N1)
    # The registry was written but the pool was never marked held.
    import dataclasses
    registry.register(dataclasses.replace(record, number=N1, caller_id=N1))
    result = assign(pool, registry, FakeCarrier, record)
    assert result == {"status": "held", "number": N1}
    assert pool.entries()[N1]["state"] == "held"


def test_an_account_holds_at_most_five_numbers(tmp_path):
    numbers = [f"+155501001{i:02d}" for i in range(10, 17)]
    pool, registry = _setup(tmp_path, numbers=numbers)
    prov = _provisioner(tmp_path, pool)
    for i in range(5):
        _s, payload = prov.provision(_body(f"biz-{i}"))
        assert payload["phone_line"]["status"] == "held"
    _s, payload = prov.provision(_body("biz-6"))
    assert payload["phone_line"] == {"status": "refused", "reason": "account_cap"}
    assert registry.by_id("biz-6").number == ""


# ---------------------------------------------------------------------------
# An empty or broken pool never fails signup


def test_an_empty_pool_leaves_the_number_on_its_way(tmp_path):
    pool, registry = _setup(tmp_path, numbers=())
    alerts: list = []
    status, payload = _provisioner(tmp_path, pool, alerts).provision(_body())
    assert status == 200 and payload["ok"] is True
    assert payload["phone_line"] == {"status": "pending"}
    assert registry.by_id("biz-a") is not None  # the business is still set up
    assert alerts == [0]


def test_support_hears_about_a_low_pool_at_most_once_a_day(tmp_path):
    clock = Clock()
    pool, _registry = _setup(tmp_path, numbers=(N1, N2), clock=clock)
    alerts: list = []
    prov = _provisioner(tmp_path, pool, alerts)
    prov.provision(_body("biz-a"))                          # 1 left: alert
    prov.provision(_body("biz-b", account=OTHER_ACCOUNT))   # 0 left: same day
    prov.provision(_body("biz-c", account="c" * 24))        # empty: same day
    assert alerts == [1]
    clock.now += 24 * 3600
    prov.provision(_body("biz-d", account="d" * 24))
    assert alerts == [1, 0]


def test_an_unreadable_pool_refuses_claims_but_not_signup(tmp_path):
    (tmp_path / "pool.json").write_text("{not json", encoding="utf-8")
    pool = NumberPool(tmp_path / "pool.json")
    status, payload = _provisioner(tmp_path, pool).provision(_body())
    assert status == 200
    assert payload["phone_line"] == {"status": "refused", "reason": "pool_unreadable"}
    with pytest.raises(PoolUnreadable):
        pool.add([N1])  # nothing is written over a broken file


def test_logs_never_carry_a_full_number(tmp_path, caplog):
    pool, _registry = _setup(tmp_path)
    caplog.set_level(logging.DEBUG)
    prov = _provisioner(tmp_path, pool)
    FakeCarrier.fail = True
    prov.provision(_body())
    FakeCarrier.fail = False
    prov.provision(_body())
    text = caplog.text
    assert "biz-a" in text
    for number in (N1, N2, N3):
        assert number not in text and number[1:] not in text


# ---------------------------------------------------------------------------
# Release (operator rollback) and cooling


def test_the_pilot_keeps_its_hand_made_line_and_is_never_given_a_pool_number(tmp_path):
    pool, registry = _setup(tmp_path)
    _record(registry, "biz-pilot", number="")  # its trunk was made by hand
    prov = WorkspaceProvisioner(
        registry_path=tmp_path / "registry.json", workspaces_root=tmp_path / "ws",
        default_root=tmp_path / "pilot", number_pool=pool, carrier_factory=FakeCarrier,
        served_business_id="biz-pilot")
    _s, payload = prov.provision(_body("biz-pilot"))
    assert payload["phone_line"] == {"status": "off"}
    assert FakeCarrier.claims == [] and registry.by_id("biz-pilot").number == ""


def test_strict_routing_still_opens_a_pilot_with_no_number_on_record(tmp_path, monkeypatch):
    pool, registry = _setup(tmp_path)
    monkeypatch.setenv(np_mod.ENV, str(tmp_path / "pool.json"))
    _record(registry, "biz-pilot", number="")
    meta = json.dumps({"business_id": "biz-pilot"})
    hand_made = [SimpleNamespace(attributes={"sip.trunkPhoneNumber": "+15550100177"})]
    routed = lw._route_inbound(registry, participants=hand_made, metadata=meta,
                               caller_number=OWNER, strict=True)
    assert routed is not None and routed.business_id == "biz-pilot"
    # But a pool number it doesn't hold never opens it.
    pooled = [SimpleNamespace(attributes={"sip.trunkPhoneNumber": N1})]
    assert lw._route_inbound(registry, participants=pooled, metadata=meta,
                             caller_number=OWNER, strict=True) is None


def test_an_operators_hand_set_number_wins_over_the_pool(tmp_path):
    import dataclasses
    pool, registry = _setup(tmp_path)
    prov = _provisioner(tmp_path, pool)
    prov.provision(_body())
    record = registry.by_id("biz-a")
    registry.register(dataclasses.replace(record, number=N3, caller_id=N3))
    _s, payload = prov.provision(_body())
    assert payload["phone_line"] == {"status": "held", "number": N3}
    assert registry.by_id("biz-a").number == N3


def test_a_hung_carrier_claim_gives_up_and_waits(tmp_path, monkeypatch):
    monkeypatch.setattr(np_mod, "CLAIM_TIMEOUT_SECONDS", 0.05)

    class Slow(FakeCarrier):
        async def claim_number(self, **_kw):
            await asyncio.sleep(5)

    pool, registry = _setup(tmp_path)
    prov = WorkspaceProvisioner(
        registry_path=tmp_path / "registry.json", workspaces_root=tmp_path / "ws",
        default_root=tmp_path / "pilot", number_pool=pool, carrier_factory=Slow)
    _s, payload = prov.provision(_body())
    assert payload["phone_line"] == {"status": "pending"}
    assert pool.entries()[N1]["state"] == "claiming"


def test_a_released_number_stops_reaching_its_old_business(tmp_path, monkeypatch):
    monkeypatch.setenv(np_mod.ENV, str(tmp_path / "pool.json"))
    clock = Clock()
    pool, registry = _setup(tmp_path, numbers=(N1,), clock=clock)
    prov = _provisioner(tmp_path, pool)
    prov.provision(_body())
    unwired = []
    assert pool.release("biz-a", registry, unwired.append)["number"] == N1
    assert unwired == [N1]
    record = registry.by_id("biz-a")
    assert record.number == "" and record.caller_id == ""
    assert pool.entries()[N1]["state"] == "cooling"
    # An old rule still naming biz-a opens nothing for that number.
    meta = json.dumps({"business_id": "biz-a"})
    participants = [SimpleNamespace(attributes={"sip.trunkPhoneNumber": N1})]
    assert lw._route_inbound(registry, participants=participants, metadata=meta,
                             caller_number=OWNER, strict=True) is None
    # Another account waits out the 90 days...
    _s, payload = prov.provision(_body("biz-b", account=OTHER_ACCOUNT))
    assert payload["phone_line"] == {"status": "pending"}
    clock.now += np_mod.COOLING_SECONDS + 1
    _s, payload = prov.provision(_body("biz-b", account=OTHER_ACCOUNT))
    assert payload["phone_line"] == {"status": "held", "number": N1}


def test_the_same_account_gets_its_old_number_back_while_cooling(tmp_path):
    pool, registry = _setup(tmp_path, numbers=(N1, N2))
    prov = _provisioner(tmp_path, pool)
    prov.provision(_body())
    pool.release("biz-a", registry, lambda _n: None)
    _s, payload = prov.provision(_body())
    assert payload["phone_line"] == {"status": "held", "number": N1}


def test_a_failed_unwire_keeps_the_number_held(tmp_path):
    pool, registry = _setup(tmp_path)
    _provisioner(tmp_path, pool).provision(_body())

    def broken(_number):
        raise RuntimeError("livekit down")

    with pytest.raises(RuntimeError):
        pool.release("biz-a", registry, broken)
    assert pool.entries()[N1]["state"] == "held"
    assert registry.by_id("biz-a").number == N1


def test_the_operator_command_lists_and_adds(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv(np_mod.ENV, str(tmp_path / "pool.json"))
    assert np_mod.main(["add", N1, N2, N1]) == 0
    assert "Added 2" in capsys.readouterr().out
    assert np_mod.main(["list"]) == 0
    out = capsys.readouterr().out
    assert N1 in out and "free" in out


# ---------------------------------------------------------------------------
# The pool is on only with multi-business and a registry


def test_no_pool_without_multi_business(tmp_path, monkeypatch):
    from mwp_voice import workspace_api

    env = {np_mod.ENV: str(tmp_path / "pool.json"),
           "MWP_BUSINESS_REGISTRY": str(tmp_path / "registry.json")}
    bridge = SimpleNamespace(root=str(tmp_path / "pilot"))
    off = workspace_api._build_provisioner(env, bridge)
    assert off._number_pool is None
    on = workspace_api._build_provisioner({**env, "MWP_MULTI_BUSINESS": "1"}, bridge)
    assert on._number_pool is not None
    _s, payload = off.provision(_body())
    assert payload["phone_line"] == {"status": "off"}


def test_a_non_boolean_number_wanted_is_refused(tmp_path):
    pool, _registry = _setup(tmp_path)
    status, payload = _provisioner(tmp_path, pool).provision(
        {**_body(), "number_wanted": "yes"})
    assert status == 400 and "number_wanted" in payload["fields"]


# ---------------------------------------------------------------------------
# The carrier: replace, never add; never take another line's number


class _Sip:
    def __init__(self, trunks=(), rules=()):
        self.trunks = list(trunks)
        self.rules = list(rules)
        self.deleted_rules = []

    async def list_sip_inbound_trunk(self, _r):
        return SimpleNamespace(items=list(self.trunks))

    async def create_sip_inbound_trunk(self, r):
        t = SimpleNamespace(name=r.trunk.name, sip_trunk_id=f"ST_{len(self.trunks) + 1}",
                            numbers=list(r.trunk.numbers))
        self.trunks.append(t)
        return t

    async def update_sip_inbound_trunk(self, r):
        for t in self.trunks:
            if t.sip_trunk_id == r.sip_trunk_id:
                t.numbers = list(r.update.numbers.set)
        return SimpleNamespace()

    async def list_sip_dispatch_rule(self, _r):
        return SimpleNamespace(items=list(self.rules))

    async def create_sip_dispatch_rule(self, r):
        rule = SimpleNamespace(name=r.dispatch_rule.name,
                               sip_dispatch_rule_id=f"SDR_{len(self.rules) + 1}",
                               trunk_ids=list(r.dispatch_rule.trunk_ids))
        self.rules.append(rule)
        return rule

    async def delete_sip_dispatch_rule(self, r):
        self.deleted_rules.append(r.sip_dispatch_rule_id)
        self.rules = [x for x in self.rules if x.sip_dispatch_rule_id != r.sip_dispatch_rule_id]
        return SimpleNamespace()


def _carrier(sip):
    from mwp_voice.provisioning import LiveKitNumberCarrier
    return LiveKitNumberCarrier(SimpleNamespace(sip=sip))


@pytest.mark.skipif(not HAS_LIVEKIT, reason="livekit API is not installed")
def test_the_carrier_replaces_a_trunks_number_instead_of_adding_one():
    sip = _Sip(trunks=[SimpleNamespace(name="mwp-inbound-biz-a", sip_trunk_id="ST_9",
                                       numbers=[N2])])
    asyncio.run(_carrier(sip).claim_number(business_id="biz-a", number=N1))
    assert sip.trunks[0].numbers == [N1]


@pytest.mark.skipif(not HAS_LIVEKIT, reason="livekit API is not installed")
def test_the_carrier_never_takes_a_number_another_line_carries():
    from mwp_voice.provisioning import CarrierConflict
    sip = _Sip(trunks=[SimpleNamespace(name="pilot-hand-made", sip_trunk_id="ST_1",
                                       numbers=["+1 555 010 0101"])])
    with pytest.raises(CarrierConflict):
        asyncio.run(_carrier(sip).claim_number(business_id="biz-a", number=N1))
    assert len(sip.trunks) == 1 and sip.rules == []


@pytest.mark.skipif(not HAS_LIVEKIT, reason="livekit API is not installed")
def test_the_carrier_refuses_while_a_catch_all_trunk_exists():
    from mwp_voice.provisioning import CarrierConflict
    sip = _Sip(trunks=[SimpleNamespace(name="catch-all", sip_trunk_id="ST_1", numbers=[])])
    with pytest.raises(CarrierConflict):
        asyncio.run(_carrier(sip).claim_number(business_id="biz-a", number=N1))


@pytest.mark.skipif(not HAS_LIVEKIT, reason="livekit API is not installed")
def test_the_carrier_refuses_while_a_catch_all_rule_exists():
    from mwp_voice.provisioning import CarrierConflict
    sip = _Sip(rules=[SimpleNamespace(name="pilot-rule", sip_dispatch_rule_id="SDR_1",
                                      trunk_ids=[])])
    with pytest.raises(CarrierConflict):
        asyncio.run(_carrier(sip).claim_number(business_id="biz-a", number=N1))


@pytest.mark.skipif(not HAS_LIVEKIT, reason="livekit API is not installed")
def test_the_carrier_rebuilds_a_rule_left_pointing_elsewhere():
    sip = _Sip(rules=[SimpleNamespace(name="mwp-route-biz-a", sip_dispatch_rule_id="SDR_OLD",
                                      trunk_ids=["ST_GONE"])])
    claimed = asyncio.run(_carrier(sip).claim_number(business_id="biz-a", number=N1))
    assert sip.deleted_rules == ["SDR_OLD"]
    assert [r.trunk_ids for r in sip.rules] == [[claimed.inbound_trunk_id]]


# ---------------------------------------------------------------------------
# The web: ask only on a trial or paid plan; keep the answer; retry


from test_web_bridge_wp44 import RunningServer, complete_wizard  # noqa: E402
import web_auth  # noqa: E402


@pytest.fixture()
def web(tmp_path):
    running = RunningServer(tmp_path)
    yield running
    running.stop()


def _set_billing(web, status):
    owner = web.service.store.get_owner("google", "google-sub-1")
    business = web.service.store.get_business(owner["id"])
    business.setdefault("billing", {})["billing_status"] = status
    web.service.store.save_business(owner["id"], business)
    return owner["id"], business


def _me(web, cookie):
    status, _h, text = web.request("GET", "/api/me", cookie=cookie)
    assert status == 200
    return json.loads(text)


def test_the_web_asks_for_a_number_only_on_a_trial_or_paid_plan(web):
    cookie = web.login()
    complete_wizard(web, cookie)
    body = web.worker.calls_to("/internal/provision")[-1][3]
    assert body["number_wanted"] is False  # no plan yet
    for status, wanted in (("trialing", True), ("active", True),
                           ("past_due", False), ("none", False)):
        _owner_id, business = _set_billing(web, status)
        assert web_auth._number_wanted(business) is wanted


def test_the_web_keeps_the_line_and_retries_while_it_is_on_its_way(web):
    cookie = web.login()
    web.worker.provision_result = (200, {"ok": True, "phone_line": {"status": "not_eligible"}})
    complete_wizard(web, cookie)
    assert _me(web, cookie)["phone_line"] == {"status": "plan_needed"}
    calls = len(web.worker.calls_to("/internal/provision"))

    # The trial starts but the pool is empty: on its way.
    _set_billing(web, "trialing")
    web.worker.provision_result = (200, {"ok": True, "phone_line": {"status": "pending"}})
    web.login()
    assert len(web.worker.calls_to("/internal/provision")) == calls + 1
    assert web.worker.calls_to("/internal/provision")[-1][3]["number_wanted"] is True
    assert _me(web, cookie)["phone_line"] == {"status": "on_its_way"}

    # Numbers arrive: the next sign-in claims one.
    web.worker.provision_result = (200, {"ok": True,
                                         "phone_line": {"status": "held", "number": N1}})
    web.login()
    assert _me(web, cookie)["phone_line"] == {"status": "ready", "number": N1}

    # Held: sign-in no longer re-provisions a finished business.
    before = len(web.worker.calls_to("/internal/provision"))
    web.login()
    assert len(web.worker.calls_to("/internal/provision")) == before


def test_a_business_never_asked_is_asked_once_and_a_failed_line_retry_keeps_it_done(web):
    cookie = web.login()
    complete_wizard(web, cookie)
    owner_id, business = _set_billing(web, "none")
    business.pop("phone_line", None)  # provisioned before this package
    web.service.store.save_business(owner_id, business)
    web.worker.provision_result = (200, {"ok": True,
                                         "phone_line": {"status": "held", "number": N3}})
    web.login()
    assert _me(web, cookie)["phone_line"] == {"status": "ready", "number": N3}
    # A line-only retry that fails leaves the business "done".
    _set_billing(web, "trialing")
    owner_id, business = _set_billing(web, "trialing")
    business["phone_line"] = {"status": "pending"}
    web.service.store.save_business(owner_id, business)
    web.worker.provision_result = (500, {"error": "busy"})
    web.login()
    assert web.business()["provisioning"]["status"] == "done"
    assert _me(web, cookie)["phone_line"] == {"status": "on_its_way"}


def test_a_refused_line_retries_unless_the_account_is_at_its_cap(web):
    cookie = web.login()
    complete_wizard(web, cookie)
    owner_id, business = _set_billing(web, "trialing")
    business["phone_line"] = {"status": "refused", "reason": "pool_unreadable"}
    assert web_auth._phone_line_due(business) is True
    # WP82c-5: a cap refusal is retried once a day (it can lift by itself).
    import time
    business["phone_line"] = {"status": "refused", "reason": "account_cap", "at": time.time()}
    assert web_auth._phone_line_due(business) is False


def test_provisioning_gets_a_longer_timeout(web):
    seen = []
    client = web_auth.WorkerApiClient(
        web_auth.WorkerApiMapping(base_url="http://w", token="t"),
        http_json=lambda m, u, t, b, timeout: seen.append(timeout) or (200, {}))
    client.provision({"business_id": "x"})
    assert seen == [web_auth.WORKER_PROVISION_TIMEOUT_SECONDS]


def test_an_older_worker_without_a_pool_shows_no_line(web):
    cookie = web.login()
    complete_wizard(web, cookie)  # the fake answers with no phone_line
    assert _me(web, cookie)["phone_line"] == {"status": "off"}


def test_a_plan_going_live_claims_the_number_at_once(web):
    cookie = web.login()
    web.worker.provision_result = (200, {"ok": True, "phone_line": {"status": "not_eligible"}})
    complete_wizard(web, cookie)
    owner_id, business = _set_billing(web, "none")
    business.setdefault("billing", {})["stripe_customer_id"] = "cus_test_1"
    web.service.store.save_business(owner_id, business)
    web.worker.provision_result = (200, {"ok": True,
                                         "phone_line": {"status": "held", "number": N2}})
    web.service.billing._apply_subscription_to(
        owner_id, business, {"customer": "cus_test_1", "id": "sub_1", "status": "trialing"},
        deleted=False)
    assert _me(web, cookie)["phone_line"] == {"status": "ready", "number": N2}


# ---------------------------------------------------------------------------
# The pages


def test_the_app_shows_the_real_line_and_promises_no_outbound_calls(web):
    _status, _h, text = web.request("GET", "/app/")
    assert "WorkPal can call your phone instead" not in text
    assert "<dt>WorkPal calls your phone</dt><dd>Coming soon. Until then, you call WorkPal.</dd>" in text
    assert "+1 973 555 0148" not in text
    # Only the phone line's own sample tag hides; other "Sample data" tags stay.
    assert "querySelectorAll('.mwp-status--sample')" not in text
    assert 'id="line-sample-tag"' in text
    assert "querySelectorAll('[data-app-key=\"phone\"]')" in text
    # The coming switch stays reachable and says why it is off.
    assert "sw.setAttribute('aria-describedby', 'job-desc-' + job.key);" in text
    assert "sw.disabled = true" not in text
    assert "Coming: WorkPal will call you when something can't wait." in text
    assert 'id="phone-line-hint"' in text and 'id="by-number"' in text
    assert "apply(me.phone_line || { status: 'off' })" in text
    assert "window.mwpPhoneLine || '+1 609 555 0148'" in text


def test_the_wizard_no_longer_offers_sample_numbers(web):
    _status, _h, text = web.request("GET", "/")
    assert 'name="wz-number"' not in text
    assert "Your business gets its own phone number. Call it and WorkPal answers. It shows in the app when it is ready." in text
    assert "number_choice: plan" not in text
