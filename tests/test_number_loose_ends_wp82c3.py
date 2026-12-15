"""WP82c-3: a business number's loose ends.

1. The release leaves the Stripe webhook path (background, marked first).
2. A release left half-done heals: a live plan's claim re-wires the same
   number; the waiting-list fill never does.
3. A cooling number comes back only to the business that held it.
4. The owner is told when a number takes longer than a week.
5. A trial ending within 3 days says the number stays while the plan runs.

Numbers are fictional 555-01xx.
"""
from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone

import pytest

import test_number_lifecycle_wp82c2 as base
from test_number_lifecycle_wp82c2 import (  # noqa: F401 - fixtures
    ACCOUNT, N1, N2, Carrier, _carrier_reset, _held_trial, _ids_of, _me, _release,
    _signup, _stripe, _wait_for, _webhook, _world, web,
)

import web_auth
from mwp_voice import number_pool as np_mod


def _half_release(pool, business_id="biz-a"):
    """What a worker crash mid-release leaves: the entry in 'releasing'."""
    with np_mod._locked(pool.path):
        data = pool._read()
        for number, entry in data.items():
            if entry.get("business_id") == business_id:
                entry["state"] = "releasing"
                data[number] = entry
        pool._write(data)


# -- 2. a release left half-done --------------------------------------------

def test_a_live_plan_takes_back_a_half_released_number_and_rewires_it(tmp_path):
    pool, prov, registry = _world(tmp_path)
    assert _signup(prov) == {"status": "held", "number": N1}
    _half_release(pool)
    claims = []
    original = Carrier.claim_number

    async def claim(self, *, business_id, number=None, area_code=None):
        claims.append((business_id, number))
        return await original(self, business_id=business_id, number=number)
    Carrier.claim_number = claim
    try:
        assert _signup(prov) == {"status": "held", "number": N1}  # the plan restarted
    finally:
        Carrier.claim_number = original
    assert claims == [("biz-a", N1)]  # re-wired, the same number
    assert pool.entries()[N1]["state"] == "held"
    # A release from before the restart is fenced; a later one works.
    status, payload, _m = _release(prov, ended_at=1.0)
    assert payload == {"released": False, "reason": "stale"}
    status, payload, _m = _release(prov)
    assert payload["released"] is True and payload["number"] == N1


def test_the_waiting_list_fill_never_takes_back_a_half_released_number(tmp_path):
    pool, prov, registry = _world(tmp_path)
    assert _signup(prov) == {"status": "held", "number": N1}
    _half_release(pool)
    pool.add_waiting("biz-a", ACCOUNT, "ada@bakery.test")  # a stale waiting entry
    assert prov.fill_waiting(env={}, opener=None) == 0
    assert pool.entries()[N1]["state"] == "releasing"
    # The web's due release still finishes it.
    status, payload, _m = _release(prov)
    assert payload["released"] is True


def test_the_fill_fences_by_when_the_wait_began(tmp_path):
    pool, prov, registry = _world(tmp_path, numbers=())
    pool._clock = lambda: 1000.0
    assert _signup(prov) == {"status": "pending"}
    pool._clock = lambda: 5000.0
    pool.add([N1])
    assert prov.fill_waiting(env={}, opener=None) == 1
    assert pool.entries()[N1]["wanted_at"] == 1000.0  # not the fill time
    # A plan that ended after the wait began (but before the fill) still
    # gets its number back.
    status, payload, _m = _release(prov, ended_at=2000.0)
    assert payload["released"] is True


# -- 3. a cooling number waits for its own business --------------------------

def test_a_sister_business_gets_a_fresh_number_and_the_old_one_comes_back(tmp_path):
    pool, prov, registry = _world(tmp_path)
    assert _signup(prov, "biz-a") == {"status": "held", "number": N1}
    status, payload, _m = _release(prov, "biz-a")
    assert payload["released"] is True
    assert _signup(prov, "biz-b") == {"status": "held", "number": N2}  # same account
    status, payload, _m = _release(prov, "biz-b")
    assert _signup(prov, "biz-a") == {"status": "held", "number": N1}


def test_after_the_hold_a_number_is_free_for_anyone(tmp_path):
    pool, prov, registry = _world(tmp_path, numbers=(N1,))
    assert _signup(prov, "biz-a") == {"status": "held", "number": N1}
    _release(prov, "biz-a")
    assert _signup(prov, "biz-b") == {"status": "pending"}  # held for biz-a
    later = pool._clock() + np_mod.COOLING_SECONDS + 60
    pool._clock = lambda: later
    assert _signup(prov, "biz-c", account="c" * 24) == {"status": "held", "number": N1}


def test_numbers_cooling_for_sister_businesses_count_toward_the_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(np_mod, "MAX_NUMBERS_PER_ACCOUNT", 1)
    pool, prov, registry = _world(tmp_path)
    assert _signup(prov, "biz-a") == {"status": "held", "number": N1}
    _release(prov, "biz-a")
    assert _signup(prov, "biz-b") == {"status": "refused", "reason": "account_cap"}
    # The business that held it still gets it back.
    assert _signup(prov, "biz-a") == {"status": "held", "number": N1}


# -- 1. the release leaves the webhook path ---------------------------------

def test_the_webhook_answers_before_the_release_runs(web):
    cookie, owner_id, business = _held_trial(web)
    _stripe(web, [{"id": "sub_A", "status": "canceled"}])
    gate = threading.Event()
    inner = web.worker

    def worker(method, url, token, body, timeout):
        if url.endswith("/internal/phone-line/release"):
            gate.wait(5)
        return inner(method, url, token, body, timeout)
    web.service._worker_http = worker
    _webhook(web, owner_id, business, {"id": "sub_A", "customer": "cus_1", "status": "canceled"},
             deleted=True)
    _owner, now = _ids_of(web)
    assert now["phone_line"]["status"] == "release_due"  # marked before the webhook answered
    gate.set()
    assert _wait_for(lambda: _ids_of(web)[1]["phone_line"]["status"] == "on_hold")
    assert len(inner.calls_to("/internal/phone-line/release")) == 1


def test_a_second_ended_event_leaves_an_on_hold_line_alone(web):
    _cookie, owner_id, business = _held_trial(web)
    business["phone_line"] = {"status": "on_hold", "number": N1,
                              "hold_until": "2027-03-14T00:00:00+00:00"}
    web.service.store.save_business(owner_id, business)
    web.service.plan_ended(owner_id, business["business_id"], ended_at=10.0)
    _owner, after = _ids_of(web)
    assert after["phone_line"]["status"] == "on_hold"
    assert web.worker.calls_to("/internal/phone-line/release") == []


def test_a_late_claim_never_keeps_a_cancelled_business_wired(web):
    # Security review: a slow provision stamped "wanted" after the plan
    # ended, so the worker answers "stale". Stripe says no plan is live, so
    # the release is retried from now and the next try gives it back.
    _cookie, owner_id, business = _held_trial(web)
    _stripe(web, [])
    business["phone_line"] = {"status": "release_due", "number": N1, "ended_at": 1.0}
    web.service.store.save_business(owner_id, business)
    web.worker.release_result = (200, {"released": False, "reason": "stale"})
    assert web.service.release_phone_line(owner_id, business["business_id"]) == "due"
    _owner, after = _ids_of(web)
    assert after["phone_line"]["status"] == "release_due"
    assert after["phone_line"]["ended_at"] > 1.0
    web.worker.release_result = (200, {"released": True, "number": N1,
                                       "hold_until": "2027-03-14T00:00:00+00:00"})
    web.service.sweep_phone_lines()
    assert _ids_of(web)[1]["phone_line"]["status"] == "on_hold"


def test_a_real_restart_keeps_the_number(web):
    _cookie, owner_id, business = _held_trial(web)
    business["phone_line"] = {"status": "release_due", "number": N1, "ended_at": 1.0}
    web.service.store.save_business(owner_id, business)
    _stripe(web, [{"id": "sub_B", "status": "active"}])
    assert web.service.release_phone_line(owner_id, business["business_id"]) == "kept"
    assert web.worker.calls_to("/internal/phone-line/release") == []


def test_a_late_failed_payment_or_checkout_never_writes_back_an_old_phone_line(web):
    _cookie, owner_id, business = _held_trial(web)
    latest = web.service.store.business_by_id(owner_id, business["business_id"])
    latest["phone_line"] = {"status": "on_hold", "number": N1}
    web.service.store.save_business(owner_id, latest)
    billing = web.service.billing
    billing._find = lambda _c: (owner_id, dict(business))  # an old copy
    billing._apply_payment_failed({"customer": "cus_1"})
    billing._apply_checkout_completed({"customer": "cus_1"})
    assert _ids_of(web)[1]["phone_line"]["status"] == "on_hold"


def test_a_late_webhook_never_writes_back_an_old_phone_line(web):
    _cookie, owner_id, business = _held_trial(web)
    stale = dict(business)  # what a late webhook handler loaded
    latest = web.service.store.business_by_id(owner_id, business["business_id"])
    latest["phone_line"] = {"status": "on_hold", "number": N1}
    web.service.store.save_business(owner_id, latest)
    web.service.billing._apply_subscription_to(
        owner_id, stale, {"id": "sub_A", "customer": "cus_1", "status": "past_due"},
        deleted=False)
    _owner, after = _ids_of(web)
    assert after["phone_line"]["status"] == "on_hold"


# -- 4. taking longer than a week ------------------------------------------

def test_a_pending_line_keeps_the_day_it_started_waiting(web):
    _cookie, owner_id, business = _held_trial(web)
    business["phone_line"] = {"status": "pending"}
    web.service.store.save_business(owner_id, business)
    web.worker.provision_result = (200, {"ok": True, "phone_line": {"status": "pending"}})
    web.service.retry_phone_line(owner_id, business["business_id"])
    first = _ids_of(web)[1]["phone_line"]["since"]
    web.service.retry_phone_line(owner_id, business["business_id"])
    assert _ids_of(web)[1]["phone_line"]["since"] == first


@pytest.mark.parametrize("days,slow", [(6, False), (8, True)])
def test_after_a_week_the_owner_is_told_it_is_taking_longer(days, slow):
    import time
    business = {"billing": {"billing_status": "trialing"},
                "phone_line": {"status": "pending", "since": time.time() - days * 86400}}
    view = web_auth.public_phone_line(business)
    assert view["status"] == "on_its_way"
    assert view.get("slow", False) is slow


# -- 5. the trial heads-up -------------------------------------------------

@pytest.mark.parametrize("days,shown", [(2, True), (5, False)])
def test_a_trial_ending_soon_says_the_number_stays(days, shown):
    end = (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()
    business = {"billing": {"billing_status": "trialing", "trial_end": end},
                "phone_line": {"status": "held", "number": N1}}
    view = web_auth.public_phone_line(business)
    assert view["status"] == "ready"
    assert ("trial_ends" in view) is shown


def test_no_number_no_trial_line():
    end = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
    business = {"billing": {"billing_status": "trialing", "trial_end": end},
                "phone_line": {"status": "pending"}}
    assert "trial_ends" not in web_auth.public_phone_line(business)


def test_the_app_carries_the_new_lines(web):
    _s, _h, text = web.request("GET", "/app/")
    assert ("Your number is taking longer than usual. Nothing to do on your side. "
            "Until it comes, call WorkPal from the app.") in text
    assert "Taking longer than usual." in text
    assert "While your plan runs, this number stays yours." in text


def test_two_releases_at_once_end_on_hold_with_one_worker_call(web):
    _cookie, owner_id, business = _held_trial(web)
    _stripe(web, [])
    gate = threading.Event()
    entered = threading.Event()
    inner = web.worker

    def worker(method, url, token, body, timeout):
        if url.endswith("/internal/phone-line/release"):
            entered.set()
            gate.wait(5)
        return inner(method, url, token, body, timeout)
    web.service._worker_http = worker
    results = []
    first = threading.Thread(target=lambda: results.append(
        web.service.release_phone_line(owner_id, business["business_id"])))
    first.start()
    assert entered.wait(5)
    # The sweep (or /api/me) asks while the first is still with the worker.
    results.append(web.service.release_phone_line(owner_id, business["business_id"]))
    gate.set()
    first.join(5)
    assert sorted(results) == ["due", "released"]
    assert len(inner.calls_to("/internal/phone-line/release")) == 1
    assert _ids_of(web)[1]["phone_line"]["status"] == "on_hold"


def test_two_plan_end_events_at_once_make_one_release(web):
    _cookie, owner_id, business = _held_trial(web)
    _stripe(web, [])
    gate = threading.Event()
    entered = threading.Event()
    inner = web.worker

    def worker(method, url, token, body, timeout):
        if url.endswith("/internal/phone-line/release"):
            entered.set()
            gate.wait(5)
        return inner(method, url, token, body, timeout)
    web.service._worker_http = worker
    web.service.plan_ended(owner_id, business["business_id"], ended_at=10.0)
    assert entered.wait(5)
    web.service.plan_ended(owner_id, business["business_id"], ended_at=11.0)
    gate.set()
    assert _wait_for(lambda: _ids_of(web)[1]["phone_line"]["status"] == "on_hold")
    threading.Event().wait(0.2)
    assert len(inner.calls_to("/internal/phone-line/release")) == 1
