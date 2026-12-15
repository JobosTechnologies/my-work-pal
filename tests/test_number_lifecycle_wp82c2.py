"""WP82c-2: a business number's whole life.

Proven here on the real registry, pool, provisioner, worker API handler and
web services (LiveKit, Stripe and email faked at their seams; 555-01xx only):

* registry writes are serialised across writers; LiveKit lists are read to
  the end, and a list that never ends refuses rather than deciding on part;
* (later commits) release when a plan ends, the on-hold line and email, the
  waiting list filled by the worker, and the "number ready" email.
"""
from __future__ import annotations

import asyncio
import dataclasses
import json
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "voice", ROOT / "tests"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from mwp_voice.business_registry import BusinessRecord, FileBusinessRegistry, file_lock  # noqa: E402

try:
    from livekit import api as _lk_api  # noqa: F401
    HAS_LIVEKIT = True
except Exception:  # noqa: BLE001
    HAS_LIVEKIT = False

N1 = "+15550100101"
N2 = "+15550100102"
OWNER = "+15550100190"


def _rec(business_id, number=""):
    return BusinessRecord(business_id=business_id, business_name=business_id,
                          workspace_root=f"/ws/{business_id}", owner_phone=OWNER,
                          number=number, caller_id=number)


# ---------------------------------------------------------------------------
# Commit 1: one writer at a time; lists read to the end


def test_many_threads_registering_never_lose_a_business(tmp_path):
    registry = FileBusinessRegistry(tmp_path / "registry.json")
    threads = [threading.Thread(target=registry.register, args=(_rec(f"biz-{i}"),))
               for i in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(r.business_id for r in registry.all()) == sorted(f"biz-{i}" for i in range(20))


def test_another_process_waits_for_the_registry_lock(tmp_path):
    path = tmp_path / "registry.json"
    registry = FileBusinessRegistry(path)
    registry.register(_rec("biz-a"))
    script = (
        "import sys; sys.path.insert(0, sys.argv[1]);"
        "from mwp_voice.business_registry import FileBusinessRegistry, BusinessRecord;"
        "r = FileBusinessRegistry(sys.argv[2]);"
        "r.register(BusinessRecord(business_id='biz-b', business_name='b',"
        " workspace_root='/ws/b', owner_phone='+15550100190'))"
    )
    with file_lock(path):
        child = subprocess.Popen([sys.executable, "-c", script, str(ROOT / "voice"), str(path)])
        with pytest.raises(subprocess.TimeoutExpired):
            child.wait(timeout=1.5)  # blocked while we hold the lock
        assert [r.business_id for r in registry.all()] == ["biz-a"]
    assert child.wait(timeout=20) == 0
    assert sorted(r.business_id for r in registry.all()) == ["biz-a", "biz-b"]


def test_the_lock_is_reentrant_in_one_thread(tmp_path):
    registry = FileBusinessRegistry(tmp_path / "registry.json")
    with file_lock(registry.path):
        registry.register(_rec("biz-a"))  # takes the same lock again: no deadlock
    assert registry.by_id("biz-a") is not None


class _PagedSip:
    """Serves trunks a page at a time, honouring after_id and limit."""

    def __init__(self, count, ignore_paging=False):
        self.trunks = [SimpleNamespace(name=f"t{i}", sip_trunk_id=f"ST_{i:04d}",
                                       numbers=[f"+1555010{i:04d}"]) for i in range(count)]
        self.ignore_paging = ignore_paging
        self.calls = 0

    async def list_sip_inbound_trunk(self, request):
        self.calls += 1
        if self.ignore_paging:
            return SimpleNamespace(items=list(self.trunks))
        after = request.page.after_id
        start = 0
        if after:
            start = [t.sip_trunk_id for t in self.trunks].index(after) + 1
        return SimpleNamespace(items=self.trunks[start:start + request.page.limit])


@pytest.mark.skipif(not HAS_LIVEKIT, reason="livekit API is not installed")
def test_lists_are_read_past_the_first_page(monkeypatch):
    from mwp_voice import provisioning
    monkeypatch.setattr(provisioning, "PAGE_SIZE", 3)
    sip = _PagedSip(8)
    got = asyncio.run(provisioning._all_trunks(SimpleNamespace(sip=sip)))
    assert [t.sip_trunk_id for t in got.items] == [t.sip_trunk_id for t in sip.trunks]


@pytest.mark.skipif(not HAS_LIVEKIT, reason="livekit API is not installed")
def test_a_server_that_ignores_paging_is_read_once(monkeypatch):
    from mwp_voice import provisioning
    monkeypatch.setattr(provisioning, "PAGE_SIZE", 3)
    sip = _PagedSip(5, ignore_paging=True)
    got = asyncio.run(provisioning._all_trunks(SimpleNamespace(sip=sip)))
    assert len(got.items) == 5


@pytest.mark.skipif(not HAS_LIVEKIT, reason="livekit API is not installed")
def test_a_catch_all_past_the_first_page_still_refuses(monkeypatch):
    from mwp_voice import provisioning
    monkeypatch.setattr(provisioning, "PAGE_SIZE", 2)
    sip = _PagedSip(5)
    sip.trunks[4].numbers = []  # a catch-all on the last page
    sip.rules = []

    async def no_rules(_r):
        return SimpleNamespace(items=[])
    sip.list_sip_dispatch_rule = no_rules
    carrier = provisioning.LiveKitNumberCarrier(SimpleNamespace(sip=sip))
    with pytest.raises(provisioning.CarrierConflict):
        asyncio.run(carrier.claim_number(business_id="biz-a", number=N1))


@pytest.mark.skipif(not HAS_LIVEKIT, reason="livekit API is not installed")
def test_a_list_that_never_ends_refuses(monkeypatch):
    from mwp_voice import provisioning
    monkeypatch.setattr(provisioning, "PAGE_SIZE", 1)
    monkeypatch.setattr(provisioning, "MAX_PAGES", 3)
    sip = _PagedSip(10)
    with pytest.raises(RuntimeError, match="page cap"):
        asyncio.run(provisioning._all_trunks(SimpleNamespace(sip=sip)))


# ---------------------------------------------------------------------------
# Commit 2: the number goes back when a plan ends (worker side)

from mwp_voice import number_pool as np_mod  # noqa: E402
from mwp_voice.number_pool import NumberPool  # noqa: E402
from mwp_voice.workspace_provision import WorkspaceProvisioner  # noqa: E402

ACCOUNT = "a" * 24
PILOT = "biz-pilot"


class Carrier:
    released: list = []
    gate: threading.Event | None = None
    fail_release = False

    async def claim_number(self, *, business_id, number=None, area_code=None):
        return SimpleNamespace(number=number)

    async def release_number(self, *, business_id, number):
        if Carrier.fail_release:
            raise RuntimeError("livekit down")
        if Carrier.gate is not None:
            await asyncio.get_running_loop().run_in_executor(None, Carrier.gate.wait, 5)
        Carrier.released.append((business_id, number))

    async def aclose(self):
        return None


@pytest.fixture(autouse=True)
def _carrier_reset():
    Carrier.released = []
    Carrier.gate = None
    Carrier.fail_release = False
    yield


class Opener:
    def __init__(self):
        self.sent = []

    def __call__(self, request, timeout=None):
        self.sent.append(json.loads(request.data.decode("utf-8")))
        return SimpleNamespace(status=200, __enter__=lambda s: s, __exit__=lambda *a: None,
                               getcode=lambda: 200)


class _Resp:
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return None

    def getcode(self):
        return 200


class Mailer:
    def __init__(self):
        self.sent = []

    def __call__(self, request, timeout=None):
        self.sent.append(json.loads(request.data.decode("utf-8")))
        return _Resp()


MAIL_ENV = {"RESEND_API_KEY": "re_" + "test", "MWP_ALERT_FROM": "WorkPal <noreply@workpal.test>"}


def _world(tmp_path, numbers=(N1, N2)):
    pool = NumberPool(tmp_path / "pool.json")
    pool.add(list(numbers))
    prov = WorkspaceProvisioner(
        registry_path=tmp_path / "registry.json", workspaces_root=tmp_path / "ws",
        default_root=tmp_path / "pilot", number_pool=pool, carrier_factory=Carrier,
        served_business_id=PILOT)
    return pool, prov, FileBusinessRegistry(tmp_path / "registry.json")


def _signup(prov, business_id="biz-a", account=ACCOUNT):
    status, payload = prov.provision({
        "business_id": business_id, "business_name": "Ada's Bakery", "owner_mobile": OWNER,
        "account": account, "number_wanted": True})
    assert status == 200
    return payload["phone_line"]


def _release(prov, business_id="biz-a", **extra):
    body = {"business_id": business_id, "account": ACCOUNT,
            "ended_at": 4_000_000_000.0, "owner_email": "ada@bakery.test", **extra}
    mailer = Mailer()
    status, payload = prov.release_phone_line(body, env=MAIL_ENV, opener=mailer)
    return status, payload, mailer


def test_a_released_number_is_unwired_cleared_held_and_the_owner_told_once(tmp_path):
    pool, prov, registry = _world(tmp_path)
    assert _signup(prov) == {"status": "held", "number": N1}
    status, payload, mailer = _release(prov)
    assert status == 200 and payload["released"] is True and payload["number"] == N1
    assert Carrier.released == [("biz-a", N1)]
    record = registry.by_id("biz-a")
    assert record.number == "" and record.caller_id == ""
    entry = pool.entries()[N1]
    assert entry["state"] == "cooling"
    # The date the owner is told is the date the code holds it until.
    from datetime import datetime, timezone
    held_until = datetime.fromtimestamp(entry["cooling_until"], timezone.utc)
    assert payload["hold_until"] == held_until.replace(microsecond=0).isoformat()
    assert len(mailer.sent) == 1
    mail = mailer.sent[0]
    assert mail["to"] == ["ada@bakery.test"]
    assert mail["subject"] == "Your WorkPal number is on hold"
    assert f"until {held_until:%B} {held_until.day}" in mail["text"]
    assert "+1 555 010 0101" in mail["text"]
    # Asking again changes nothing and sends nothing.
    status, payload, mailer = _release(prov)
    assert payload == {"released": False, "reason": "nothing_held"} and mailer.sent == []


@pytest.mark.parametrize("case,expected", [
    ("pilot", "served_business"),
    ("unknown", "unknown_business"),
    ("hand_made", "hand_made"),
    ("other_account", "account_mismatch"),
    ("stale", "stale"),
])
def test_refusals_are_final_and_touch_nothing(tmp_path, case, expected):
    pool, prov, registry = _world(tmp_path)
    _signup(prov)
    extra = {}
    business_id = "biz-a"
    if case == "pilot":
        business_id = PILOT
        registry.register(_rec(PILOT, number="+15550100177"))
    elif case == "unknown":
        business_id = "biz-nobody"
    elif case == "hand_made":
        registry.register(dataclasses.replace(registry.by_id("biz-a"), number=N2, caller_id=N2))
    elif case == "other_account":
        extra = {"account": "b" * 24}
    elif case == "stale":
        extra = {"ended_at": 1.0}  # decided before the plan last asked for it
    status, payload, mailer = _release(prov, business_id, **extra)
    assert status == 200 and payload == {"released": False, "reason": expected}
    assert Carrier.released == [] and mailer.sent == []
    assert pool.entries()[N1]["state"] == "held"


def test_a_release_needs_a_business_and_a_time(tmp_path):
    _pool, prov, _registry = _world(tmp_path)
    assert prov.release_phone_line({"ended_at": 1.0})[0] == 400
    assert prov.release_phone_line({"business_id": "biz-a"})[0] == 400


def test_without_the_served_business_set_nothing_is_released(tmp_path):
    pool = NumberPool(tmp_path / "pool.json")
    prov = WorkspaceProvisioner(
        registry_path=tmp_path / "registry.json", workspaces_root=tmp_path / "ws",
        default_root=tmp_path / "pilot", number_pool=pool, carrier_factory=Carrier)
    # A config gap is never a final "no": the web keeps the release due.
    assert prov.release_phone_line({"business_id": "biz-a", "ended_at": 1.0}) == (
        503, {"error": "not_configured"})


def test_a_failed_unwire_keeps_the_number_held_and_asks_for_a_retry(tmp_path):
    pool, prov, registry = _world(tmp_path)
    _signup(prov)
    Carrier.fail_release = True
    status, payload, mailer = _release(prov)
    assert status == 503 and mailer.sent == []
    assert pool.entries()[N1]["state"] == "held"
    assert registry.by_id("biz-a").number == N1


def test_a_claim_during_a_release_waits_then_gets_the_number_back(tmp_path):
    pool, prov, registry = _world(tmp_path, numbers=(N1,))
    _signup(prov)
    Carrier.gate = threading.Event()
    done = {}
    t = threading.Thread(target=lambda: done.setdefault("release", _release(prov)))
    t.start()
    for _ in range(100):  # wait until the release is underway
        if pool.entries()[N1]["state"] == "releasing":
            break
        threading.Event().wait(0.02)
    assert pool.entries()[N1]["state"] == "releasing"
    # Another business can't take it, and this business's claim waits.
    claim = {}
    c = threading.Thread(target=lambda: claim.setdefault("line", _signup(prov)))
    c.start()
    c.join(0.5)
    assert c.is_alive()  # held back by the business lock
    Carrier.gate.set()
    t.join(10)
    c.join(10)
    assert done["release"][1]["released"] is True
    # The same account gets its number straight back, wired afresh.
    assert claim["line"] == {"status": "held", "number": N1}
    assert registry.by_id("biz-a").number == N1


def test_the_worker_route_never_falls_back_to_its_own_business(tmp_path, monkeypatch):
    import urllib.request
    from http.server import ThreadingHTTPServer
    from mwp_voice.foundation_bridge import VoiceBridge
    from mwp_voice.workspace_api import WorkspaceApiService, make_handler

    monkeypatch.setenv("CHIEF_OF_STAFF_HERMES_HOME", str(tmp_path / "home"))
    _pool, prov, _registry = _world(tmp_path)
    with VoiceBridge.sample(tmp_path / "ws-pilot") as bridge:
        service = WorkspaceApiService(bridge, pin_configured=False, provisioner=prov,
                                      env={"MWP_PILOT_BUSINESS_ID": PILOT})
        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(service, "tok"))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            def post(body):
                req = urllib.request.Request(
                    f"http://127.0.0.1:{server.server_address[1]}/internal/phone-line/release",
                    data=json.dumps(body).encode(), method="POST",
                    headers={"Authorization": "Bearer tok", "Content-Type": "application/json"})
                try:
                    with urllib.request.urlopen(req, timeout=10) as resp:
                        return resp.status, json.loads(resp.read())
                except urllib.error.HTTPError as exc:
                    return exc.code, json.loads(exc.read())
            import urllib.error
            assert post({"ended_at": 1.0}) == (400, {"error": "business_id_required"})
            assert post({"business_id": PILOT, "ended_at": 1.0}) == (
                200, {"released": False, "reason": "served_business"})
        finally:
            server.shutdown()
            server.server_close()


# ---------------------------------------------------------------------------
# Commit 2: the number goes back when a plan ends (web side)

import web_auth  # noqa: E402
from test_web_bridge_wp44 import RunningServer, WorkerFake, complete_wizard  # noqa: E402


class Worker(WorkerFake):
    def __init__(self):
        super().__init__()
        self.release_result = (200, {"released": True, "number": N1,
                                     "hold_until": "2027-03-14T00:00:00+00:00"})
        self.during_provision = None

    def __call__(self, method, url, token, body, timeout):
        if url.endswith("/internal/phone-line/release"):
            self.calls.append((method, url, token, body))
            if self.unreachable:
                raise web_auth.WorkerApiUnreachable("no answer")
            return self.release_result
        if url.endswith("/internal/provision") and self.during_provision is not None:
            hook, self.during_provision = self.during_provision, None
            hook()
        return super().__call__(method, url, token, body, timeout)


@pytest.fixture()
def web(tmp_path):
    running = RunningServer(tmp_path)
    running.worker = Worker()
    running.service._worker_http = running.worker
    yield running
    running.stop()


def _ids_of(web):
    owner = web.service.store.get_owner("google", "google-sub-1")
    business = web.service.store.get_business(owner["id"])
    return owner["id"], business


def _held_trial(web):
    cookie = web.login()
    web.worker.provision_result = (200, {"ok": True, "phone_line": {"status": "held", "number": N1}})
    complete_wizard(web, cookie)
    owner_id, business = _ids_of(web)
    business["billing"] = {"billing_status": "trialing", "stripe_customer_id": "cus_1",
                           "stripe_subscription_id": "sub_A"}
    business["phone_line"] = {"status": "held", "number": N1}
    web.service.store.save_business(owner_id, business)
    return cookie, owner_id, business


def _stripe(web, subscriptions):
    web.service.billing._secret_key = "sk_" + "test"
    web.service.billing._http = lambda m, p, k, f: (200, {"data": subscriptions})


def _me(web, cookie):
    _s, _h, text = web.request("GET", "/api/me", cookie=cookie)
    return json.loads(text)


def _wait_for(check, tries=250):
    for _ in range(tries):
        if check():
            return True
        threading.Event().wait(0.02)
    return check()


def _webhook(web, owner_id, business, sub, deleted):
    web.service.billing._apply_subscription_to(owner_id, business, sub, deleted=deleted)


def test_a_cancelled_plan_puts_the_number_on_hold(web):
    cookie, owner_id, business = _held_trial(web)
    _stripe(web, [{"id": "sub_A", "status": "canceled"}])
    _webhook(web, owner_id, business, {"id": "sub_A", "customer": "cus_1", "status": "canceled"},
             deleted=True)
    # WP82c-3: the release runs in the background, after the webhook.
    _wait_for(lambda: _ids_of(web)[1]["phone_line"]["status"] == "on_hold")
    calls = web.worker.calls_to("/internal/phone-line/release")
    assert len(calls) == 1
    sent = calls[0][3]
    assert sent["business_id"] == business["business_id"]
    assert sent["owner_email"] == "ada@example.com" and isinstance(sent["ended_at"], float)
    assert sent["account"] == web_auth._account_tag(owner_id)
    line = _me(web, cookie)["phone_line"]
    assert line == {"status": "on_hold", "number": N1, "hold_until": "2027-03-14T00:00:00+00:00"}


def test_a_late_event_for_an_old_subscription_never_touches_the_live_one(web):
    _cookie, owner_id, business = _held_trial(web)
    _stripe(web, [{"id": "sub_A", "status": "trialing"}])
    _webhook(web, owner_id, business, {"id": "sub_OLD", "customer": "cus_1", "status": "canceled"},
             deleted=True)
    assert web.worker.calls_to("/internal/phone-line/release") == []
    _owner, after = _ids_of(web)
    assert after["billing"]["billing_status"] == "trialing"


def test_a_late_update_for_an_ended_subscription_never_revives_it(web):
    cookie, owner_id, business = _held_trial(web)
    _stripe(web, [])
    _webhook(web, owner_id, business, {"id": "sub_A", "customer": "cus_1", "status": "canceled"},
             deleted=True)
    _owner, business = _ids_of(web)
    _webhook(web, owner_id, business, {"id": "sub_A", "customer": "cus_1", "status": "trialing"},
             deleted=False)
    _owner, after = _ids_of(web)
    assert after["billing"]["billing_status"] == "none"
    assert _me(web, cookie)["phone_line"]["status"] == "on_hold"


def test_an_event_for_another_business_is_ignored(web):
    _cookie, owner_id, business = _held_trial(web)
    _webhook(web, owner_id, business,
             {"id": "sub_A", "customer": "cus_1", "status": "canceled",
              "metadata": {"business_id": "biz-someone-else"}}, deleted=True)
    assert web.worker.calls_to("/internal/phone-line/release") == []


def test_a_live_subscription_in_stripe_keeps_the_number(web):
    cookie, owner_id, _business = _held_trial(web)
    _stripe(web, [{"id": "sub_B", "status": "active"}])
    assert web.service.release_phone_line(owner_id, _business["business_id"]) == "kept"
    assert web.worker.calls_to("/internal/phone-line/release") == []
    # The same number is claimed again (re-wired) in the background.
    for _ in range(100):
        if _me(web, cookie)["phone_line"] == {"status": "ready", "number": N1}:
            break
        threading.Event().wait(0.02)
    assert _me(web, cookie)["phone_line"] == {"status": "ready", "number": N1}


def test_an_unreachable_worker_leaves_the_release_due_until_it_lands(web):
    cookie, owner_id, business = _held_trial(web)
    _stripe(web, [])
    web.worker.unreachable = True
    _webhook(web, owner_id, business, {"id": "sub_A", "customer": "cus_1", "status": "canceled"},
             deleted=True)
    _owner, after = _ids_of(web)
    assert after["phone_line"]["status"] == "release_due"
    assert _me(web, cookie)["phone_line"]["status"] == "on_hold"  # same words for the owner
    # A due release is never re-claimed.
    assert web_auth._phone_line_due(after) is False
    web.worker.unreachable = False
    web.service.sweep_phone_lines()  # the owner never came back
    _owner, after = _ids_of(web)
    assert after["phone_line"]["status"] == "on_hold"


def test_a_token_mismatch_keeps_the_release_due(web):
    _cookie, owner_id, business = _held_trial(web)
    _stripe(web, [])
    for code in (401, 403):
        web.worker.release_result = (code, {"error": "unauthorized"})
        assert web.service.release_phone_line(owner_id, business["business_id"]) == "due"
        _owner, after = _ids_of(web)
        assert after["phone_line"]["status"] == "release_due"


def test_a_final_refusal_stops_asking(web):
    _cookie, owner_id, business = _held_trial(web)
    _stripe(web, [])
    web.worker.release_result = (200, {"released": False, "reason": "hand_made"})
    assert web.service.release_phone_line(owner_id, business["business_id"]) == "final"
    _owner, after = _ids_of(web)
    assert after["phone_line"] == {"status": "not_eligible"}
    web.service.sweep_phone_lines()
    assert len(web.worker.calls_to("/internal/phone-line/release")) == 1


def test_a_slow_claim_never_writes_back_over_a_release(web):
    cookie, owner_id, business = _held_trial(web)
    business["phone_line"] = {"status": "pending"}
    web.service.store.save_business(owner_id, business)

    def plan_ends_meanwhile():
        latest = web.service.store.business_by_id(owner_id, business["business_id"])
        latest["billing"]["billing_status"] = "none"
        latest["phone_line"] = {"status": "on_hold", "number": N1}
        web.service.store.save_business(owner_id, latest)

    web.worker.during_provision = plan_ends_meanwhile
    web.worker.provision_result = (200, {"ok": True, "phone_line": {"status": "held", "number": N1}})
    web.service.retry_phone_line(owner_id, business["business_id"])
    _owner, after = _ids_of(web)
    assert after["billing"]["billing_status"] == "none"  # never written back
    assert after["phone_line"]["status"] == "release_due"  # and the number goes back


def test_a_hold_that_has_run_out_shows_the_plan_line(web):
    cookie, owner_id, business = _held_trial(web)
    business["billing"]["billing_status"] = "none"
    business["phone_line"] = {"status": "on_hold", "number": N1,
                              "hold_until": "2020-01-01T00:00:00+00:00"}
    web.service.store.save_business(owner_id, business)
    assert _me(web, cookie)["phone_line"] == {"status": "plan_needed"}


def test_restarting_the_plan_brings_the_number_back(web):
    cookie, owner_id, business = _held_trial(web)
    business["billing"]["billing_status"] = "trialing"
    business["phone_line"] = {"status": "on_hold", "number": N1,
                              "hold_until": "2099-01-01T00:00:00+00:00"}
    web.service.store.save_business(owner_id, business)
    web.service.retry_phone_line(owner_id, business["business_id"])
    assert _me(web, cookie)["phone_line"] == {"status": "ready", "number": N1}


def test_api_me_refreshes_at_most_every_five_minutes(web, monkeypatch):
    cookie, owner_id, business = _held_trial(web)
    business["phone_line"] = {"status": "pending"}
    web.service.store.save_business(owner_id, business)
    started = []
    monkeypatch.setattr(web.service, "retry_phone_line",
                        lambda o, b: started.append(b))
    _me(web, cookie)
    _me(web, cookie)
    for _ in range(50):
        if started:
            break
        threading.Event().wait(0.02)
    assert started == [business["business_id"]]


def test_the_app_tells_the_owner_their_number_is_on_hold(web):
    _s, _h, text = web.request("GET", "/app/")
    assert "We're holding " in text
    assert "Restart your plan and it's yours again." in text
    assert "Restart your plan to keep it." in text
    assert "data-restart-plan" in text
    assert "line.status === 'on_hold' ? 'On hold'" in text


def test_a_used_trial_is_still_remembered_after_a_later_stripe_update(web):
    _cookie, owner_id, business = _held_trial(web)
    _webhook(web, owner_id, business, {"id": "sub_A", "customer": "cus_1", "status": "trialing",
                                       "trial_end": 4_000_000_000}, deleted=False)
    _owner, business = _ids_of(web)
    assert business["billing"]["trial_used"] is True
    _webhook(web, owner_id, business, {"id": "sub_A", "customer": "cus_1", "status": "active"},
             deleted=False)
    _owner, business = _ids_of(web)
    assert business["billing"].get("trial_used") is True


def test_a_claim_that_lands_after_the_plan_ended_always_goes_back(web):
    # Security review: the release found nothing held and said "final"; the
    # claim finished afterwards. It must still give the number back.
    _cookie, owner_id, business = _held_trial(web)
    business["phone_line"] = {"status": "pending"}
    web.service.store.save_business(owner_id, business)

    def plan_ends_meanwhile():
        latest = web.service.store.business_by_id(owner_id, business["business_id"])
        latest["billing"]["billing_status"] = "none"
        latest["phone_line"] = {"status": "not_eligible"}
        web.service.store.save_business(owner_id, latest)

    web.worker.during_provision = plan_ends_meanwhile
    web.worker.provision_result = (200, {"ok": True, "phone_line": {"status": "held", "number": N1}})
    web.service.retry_phone_line(owner_id, business["business_id"])
    _owner, after = _ids_of(web)
    assert after["phone_line"]["status"] == "release_due"
    assert after["phone_line"]["number"] == N1


def test_a_waiting_business_whose_plan_ends_is_taken_off_the_list(web):
    _cookie, owner_id, business = _held_trial(web)
    business["phone_line"] = {"status": "refused"}  # the pool was unreadable
    web.service.store.save_business(owner_id, business)
    _stripe(web, [])
    web.worker.release_result = (200, {"released": False, "reason": "nothing_held"})
    assert web.service.release_phone_line(owner_id, business["business_id"]) == "final"
    assert len(web.worker.calls_to("/internal/phone-line/release")) == 1


def test_a_live_plan_after_all_re_claims_the_number(web):
    _cookie, owner_id, business = _held_trial(web)
    _stripe(web, [{"id": "sub_A", "status": "active"}])
    assert web.service.release_phone_line(owner_id, business["business_id"]) == "kept"
    _owner, after = _ids_of(web)
    assert after["phone_line"]["status"] in ("pending", "held")  # re-claimed in the background


def test_a_final_answer_never_wipes_an_on_hold_line(web):
    _cookie, owner_id, business = _held_trial(web)
    _stripe(web, [])

    def released_meanwhile(*_a, **_k):
        latest = web.service.store.business_by_id(owner_id, business["business_id"])
        latest["phone_line"] = {"status": "on_hold", "number": N1}
        web.service.store.save_business(owner_id, latest)
        return (200, {"released": False, "reason": "nothing_held"})

    inner = web.worker.__call__

    original = web.worker

    def call(method, url, token, body, timeout):
        if url.endswith("/internal/phone-line/release"):
            original.calls.append((method, url, token, body))
            return released_meanwhile()
        return inner(method, url, token, body, timeout)
    web.service._worker_http = call
    assert web.service.release_phone_line(owner_id, business["business_id"]) == "final"
    _owner, after = _ids_of(web)
    assert after["phone_line"]["status"] == "on_hold"


def test_a_checkout_and_a_failed_payment_keep_the_trial_memory(web):
    _cookie, owner_id, business = _held_trial(web)
    business["billing"]["trial_used"] = True
    business["billing"]["ended_subscription_ids"] = ["sub_old"]
    web.service.store.save_business(owner_id, business)
    billing = web.service.billing
    billing._apply_checkout_completed({"customer": "cus_1", "subscription": "sub_B"})
    _owner, after = _ids_of(web)
    assert after["billing"]["trial_used"] is True
    assert after["billing"]["ended_subscription_ids"] == ["sub_old"]
    billing._apply_payment_failed({"customer": "cus_1"})
    _owner, after = _ids_of(web)
    assert after["billing"]["trial_used"] is True
    assert after["billing"]["ended_subscription_ids"] == ["sub_old"]


# ---------------------------------------------------------------------------
# Commit 3: waiting businesses get their number when numbers arrive


def _empty_world(tmp_path):
    return _world(tmp_path, numbers=())


def _signup_with_email(prov, business_id, email, account=ACCOUNT):
    status, payload = prov.provision({
        "business_id": business_id, "business_name": business_id, "owner_mobile": OWNER,
        "owner_email": email, "account": account, "number_wanted": True})
    assert status == 200
    return payload["phone_line"]


def test_waiting_businesses_are_filled_oldest_first_and_told_once(tmp_path):
    pool, prov, registry = _empty_world(tmp_path)
    assert _signup_with_email(prov, "biz-first", "first@bakery.test") == {"status": "pending"}
    assert _signup_with_email(prov, "biz-second", "second@bakery.test", account="b" * 24) == {
        "status": "pending"}
    assert [b for b, _e in pool.waiting()] == ["biz-first", "biz-second"]
    pool.add([N1])  # the operator lists one number
    mailer = Mailer()
    assert prov.fill_waiting(env=MAIL_ENV, opener=mailer) == 1
    assert registry.by_id("biz-first").number == N1
    assert registry.by_id("biz-second").number == ""
    assert [b for b, _e in pool.waiting()] == ["biz-second"]
    assert len(mailer.sent) == 1
    mail = mailer.sent[0]
    assert mail["to"] == ["first@bakery.test"]
    assert mail["subject"] == "Your WorkPal number is ready"
    assert mail["text"] == ("Your WorkPal number is ready: +1 555 010 0101. Call it any time "
                            "and WorkPal answers. Save it in your phone as WorkPal.")
    # Filling again sends nothing more.
    again = Mailer()
    prov.fill_waiting(env=MAIL_ENV, opener=again)
    assert again.sent == []


def test_a_number_at_signup_sends_no_email_and_nothing_waits(tmp_path):
    pool, prov, _registry = _world(tmp_path)
    assert _signup_with_email(prov, "biz-a", "ada@bakery.test")["status"] == "held"
    assert pool.waiting() == []
    mailer = Mailer()
    assert prov.fill_waiting(env=MAIL_ENV, opener=mailer) == 0
    assert mailer.sent == []


def test_a_waiting_business_whose_plan_ends_stops_waiting(tmp_path):
    pool, prov, _registry = _empty_world(tmp_path)
    _signup_with_email(prov, "biz-a", "ada@bakery.test")
    status, payload, _mailer = _release(prov)
    assert payload == {"released": False, "reason": "nothing_held"}
    assert pool.waiting() == []


def test_a_long_wait_keeps_waiting_and_support_hears_once(tmp_path):
    pool, prov, registry = _empty_world(tmp_path)
    _signup_with_email(prov, "biz-a", "ada@bakery.test")
    pool._clock = lambda: 1e12  # 30 days and more later
    mailer = Mailer()
    assert prov.fill_waiting(env=MAIL_ENV, opener=mailer) == 0
    assert [b for b, _e in pool.waiting()] == ["biz-a"]  # still waiting
    assert [m["subject"] for m in mailer.sent] == [
        "A paying business has waited 30 days for a number"]
    assert "ada@bakery.test" not in json.dumps(mailer.sent)
    again = Mailer()
    prov.fill_waiting(env=MAIL_ENV, opener=again)
    assert again.sent == []
    # Numbers arrive: it still gets one, and its owner is told.
    pool.add([N1])
    ready = Mailer()
    assert prov.fill_waiting(env=MAIL_ENV, opener=ready) == 1
    assert registry.by_id("biz-a").number == N1
    assert [m["subject"] for m in ready.sent] == ["Your WorkPal number is ready"]


def test_no_ready_email_to_a_bad_address_or_without_a_key(tmp_path):
    pool, prov, registry = _empty_world(tmp_path)
    _signup_with_email(prov, "biz-a", "not an address")
    pool.add([N1])
    mailer = Mailer()
    assert prov.fill_waiting(env=MAIL_ENV, opener=mailer) == 1
    assert mailer.sent == [] and registry.by_id("biz-a").number == N1


def test_the_pool_file_keeps_its_waiting_list_through_other_writes(tmp_path):
    pool, prov, _registry = _empty_world(tmp_path)
    _signup_with_email(prov, "biz-a", "ada@bakery.test")
    pool.add([N1, N2])  # a write of the numbers
    assert [b for b, _e in pool.waiting()] == ["biz-a"]
    raw = json.loads((tmp_path / "pool.json").read_text(encoding="utf-8"))
    assert "biz-a" in raw["waiting"]
