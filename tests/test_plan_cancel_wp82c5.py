"""WP82c-5: a plan set to cancel, and two retry fixes.

1. Stripe's cancel_at_period_end / cancel_at are read; an older update for
   the same subscription never undoes a newer one; Home and Settings warn
   that the number goes on hold.
2. A cap refusal is retried once a day.
3. The week-long wait clock survives pending -> refused -> pending.

Numbers are fictional 555-01xx.
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

from test_number_lifecycle_wp82c2 import (  # noqa: F401 - fixtures
    N1, _carrier_reset, _held_trial, _ids_of, _me, web,
)

import web_auth
import web_billing

SOON = 4_000_000_000  # a fixed future Unix time


def _sub(**extra):
    return {"id": "sub_A", "customer": "cus_1", "status": "trialing",
            "trial_end": SOON, **extra}


def _event(web, owner_id, business, sub, created, deleted=False):
    latest = web.service.store.business_by_id(owner_id, business["business_id"])
    web.service.billing._apply_subscription_to(owner_id, latest, sub, deleted=deleted,
                                               event_at=created)
    return web.service.store.business_by_id(owner_id, business["business_id"])["billing"]


# -- 1. reading "set to cancel" ---------------------------------------------

def test_set_to_cancel_is_stored_and_cleared(web):
    _cookie, owner_id, business = _held_trial(web)
    billing = _event(web, owner_id, business, _sub(cancel_at_period_end=True), 100)
    assert billing["cancel_at_period_end"] is True
    assert web_billing.plan_ends(billing) == billing["trial_end"]
    billing = _event(web, owner_id, business, _sub(cancel_at_period_end=False), 200)
    assert billing["cancel_at_period_end"] is False
    assert web_billing.plan_set_to_cancel(billing) is False


def test_a_cancel_date_alone_counts(web):
    _cookie, owner_id, business = _held_trial(web)
    billing = _event(web, owner_id, business,
                     _sub(status="active", trial_end=None, cancel_at=SOON + 86400), 100)
    assert web_billing.plan_set_to_cancel(billing) is True
    assert web_billing.plan_ends(billing) == billing["cancel_at"]


def test_an_older_update_never_undoes_a_newer_one(web):
    # Security review: cancel, then renew a minute later, delivered in
    # reverse order. The renew (newer) must win.
    _cookie, owner_id, business = _held_trial(web)
    _event(web, owner_id, business, _sub(cancel_at_period_end=False), 200)  # renew, arrives first
    billing = _event(web, owner_id, business, _sub(cancel_at_period_end=True), 100)  # cancel, late
    assert billing["cancel_at_period_end"] is False


def test_a_delete_clears_it_and_rebuilds_keep_it(web):
    _cookie, owner_id, business = _held_trial(web)
    _event(web, owner_id, business, _sub(cancel_at_period_end=True), 100)
    billing_svc = web.service.billing
    billing_svc._apply_payment_failed({"customer": "cus_1"})
    kept = _ids_of(web)[1]["billing"]
    assert kept["cancel_at_period_end"] is True  # a rebuild keeps it
    billing = _event(web, owner_id, business, _sub(status="canceled"), 300, deleted=True)
    assert billing["cancel_at_period_end"] is False and billing["cancel_at"] is None


def test_a_canceled_status_update_clears_it(web):
    _cookie, owner_id, business = _held_trial(web)
    _event(web, owner_id, business, _sub(cancel_at_period_end=True), 100)
    billing = _event(web, owner_id, business, _sub(status="canceled", cancel_at_period_end=True), 200)
    assert billing["cancel_at_period_end"] is False


def test_a_period_end_on_the_item_is_read(web):
    _cookie, owner_id, business = _held_trial(web)
    billing = _event(web, owner_id, business, _sub(
        status="active", trial_end=None, cancel_at_period_end=True,
        items={"data": [{"current_period_end": SOON, "price": {"id": "price_x"}}]}), 100)
    assert billing["current_period_end"]
    assert web_billing.plan_ends(billing) == billing["current_period_end"]


def test_the_billing_summary_says_when_it_ends(web):
    _cookie, owner_id, business = _held_trial(web)
    _event(web, owner_id, business, _sub(cancel_at_period_end=True), 100)
    summary = web.service.billing.summary(_ids_of(web)[1], owner_id)
    assert summary["set_to_cancel"] is True and summary["ends"]


def test_the_phone_line_warns_when_set_to_cancel():
    end = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()
    business = {"billing": {"billing_status": "trialing", "trial_end": end,
                            "cancel_at_period_end": True},
                "phone_line": {"status": "held", "number": N1}}
    view = web_auth.public_phone_line(business)
    assert view["plan_ending"] is True and view["ends"] == end
    assert "trial_ends" not in view  # the reassuring line gives way
    business["billing"]["cancel_at_period_end"] = False
    view = web_auth.public_phone_line(business)
    assert "plan_ending" not in view and view["trial_ends"] == end


def test_without_a_date_it_still_warns():
    business = {"billing": {"billing_status": "active", "cancel_at_period_end": True},
                "phone_line": {"status": "held", "number": N1}}
    view = web_auth.public_phone_line(business)
    assert view["plan_ending"] is True and "ends" not in view


def test_the_app_carries_the_warning_and_the_button_only_navigates(web):
    _s, _h, text = web.request("GET", "/app/")
    assert "Then your number goes on hold." in text
    assert ("After that we hold this number for 90 days, then it can go to someone else. "
            "Keep your plan to keep it.") in text
    assert "You won't be charged." in text and "You won't be charged again." in text
    assert "showState('Ends', b.ends)" in text
    start = text.index("var keep = document.getElementById('plan-ending-keep');")
    handler = text[start:text.index("})();", start)]
    assert "go(" not in handler and "fetch(" not in handler  # navigation only


# -- 2. the daily cap retry -------------------------------------------------

def _cap_line(at):
    line = {"status": "refused", "reason": "account_cap"}
    if at is not None:
        line["at"] = at
    return {"billing": {"billing_status": "trialing"}, "phone_line": line}


def test_a_cap_refusal_is_retried_once_a_day():
    now = time.time()
    assert web_auth._phone_line_due(_cap_line(now - 3600)) is False
    assert web_auth._phone_line_due(_cap_line(now - 2 * 86400)) is True
    assert web_auth._phone_line_due(_cap_line(None)) is True  # refused before this
    other = {"billing": {"billing_status": "trialing"},
             "phone_line": {"status": "refused", "reason": "pool_unreadable"}}
    assert web_auth._phone_line_due(other) is True


def test_every_refused_try_restamps_the_day(web):
    _cookie, owner_id, business = _held_trial(web)
    business["phone_line"] = {"status": "refused", "reason": "account_cap", "at": 1.0}
    web.service.store.save_business(owner_id, business)
    web.worker.provision_result = (200, {"ok": True, "phone_line": {
        "status": "refused", "reason": "account_cap"}})
    web.service.retry_phone_line(owner_id, business["business_id"])
    line = _ids_of(web)[1]["phone_line"]
    assert line["at"] > 1.0 and web_auth._phone_line_due(_ids_of(web)[1]) is False


def test_an_unreachable_worker_still_counts_as_todays_try(web):
    _cookie, owner_id, business = _held_trial(web)
    business["phone_line"] = {"status": "refused", "reason": "account_cap", "at": 1.0}
    web.service.store.save_business(owner_id, business)
    web.worker.unreachable = True
    web.service.retry_phone_line(owner_id, business["business_id"])
    line = _ids_of(web)[1]["phone_line"]
    assert line["status"] == "refused" and line["at"] > 1.0


def test_the_sweep_retries_a_cap_refusal_once_due(web):
    _cookie, owner_id, business = _held_trial(web)
    business["phone_line"] = {"status": "refused", "reason": "account_cap", "at": 1.0}
    web.service.store.save_business(owner_id, business)
    web.worker.provision_result = (200, {"ok": True, "phone_line": {
        "status": "held", "number": N1}})
    web.service.sweep_phone_lines()
    assert _ids_of(web)[1]["phone_line"] == {"status": "held", "number": N1}


# -- 3. the wait clock ------------------------------------------------------

def test_the_wait_clock_survives_pending_refused_pending(web):
    _cookie, owner_id, business = _held_trial(web)
    business["phone_line"] = {"status": "pending", "since": 1000.0}
    web.service.store.save_business(owner_id, business)
    web.worker.provision_result = (200, {"ok": True, "phone_line": {
        "status": "refused", "reason": "pool_unreadable"}})
    web.service.retry_phone_line(owner_id, business["business_id"])
    assert _ids_of(web)[1]["phone_line"]["since"] == 1000.0
    web.worker.provision_result = (200, {"ok": True, "phone_line": {"status": "pending"}})
    web.service.retry_phone_line(owner_id, business["business_id"])
    line = _ids_of(web)[1]["phone_line"]
    assert line["status"] == "pending" and line["since"] == 1000.0


def test_the_api_me_refresh_retries_only_a_due_cap_refusal(web):
    started = []
    web.service.retry_phone_line = lambda o, b: started.append(b)
    web.service._refreshed.clear()
    now = time.time()
    for line, expect in (
            ({"status": "refused", "reason": "pool_unreadable"}, False),
            ({"status": "refused", "reason": "account_cap", "at": now}, False),
            ({"status": "refused", "reason": "account_cap", "at": now - 2 * 86400}, True)):
        started.clear()
        web.service._refreshed.clear()
        business = {"business_id": "biz-x", "billing": {"billing_status": "trialing"},
                    "phone_line": line}
        web.service.refresh_phone_line("owner-x", business)
        import threading
        for _ in range(50):
            if started:
                break
            threading.Event().wait(0.01)
        assert bool(started) is expect, line


# -- the real webhook path (security review) --------------------------------

def _post(web, event):
    import hashlib
    import hmac
    import json as _json
    billing = web.service.billing
    billing._webhook_secret = "whsec_" + "test"
    body = _json.dumps(event).encode("utf-8")
    t = str(int(time.time()))
    sig = hmac.new(billing._webhook_secret.encode(), f"{t}.".encode() + body,
                   hashlib.sha256).hexdigest()
    return billing.handle_webhook(body, f"t={t},v1={sig}")


def _updated(created, **sub):
    return {"type": "customer.subscription.updated", "created": created,
            "data": {"object": _sub(**sub)}}


def test_through_the_webhook_a_late_cancel_never_beats_a_renew(web):
    _cookie, owner_id, business = _held_trial(web)
    assert _post(web, _updated(200, cancel_at_period_end=False))[0] == 200  # renew first
    assert _post(web, _updated(100, cancel_at_period_end=True))[0] == 200   # the late cancel
    assert _ids_of(web)[1]["billing"]["cancel_at_period_end"] is False


def test_through_the_webhook_an_older_delete_still_applies(web):
    _cookie, owner_id, business = _held_trial(web)
    _post(web, _updated(200, cancel_at_period_end=True))
    _post(web, {"type": "customer.subscription.deleted", "created": 100,
                "data": {"object": _sub(status="canceled")}})
    billing = _ids_of(web)[1]["billing"]
    assert billing["billing_status"] == "none" and billing["cancel_at_period_end"] is False


def test_a_past_due_plan_set_to_cancel_shows_the_past_due_words_not_the_warning():
    business = {"billing": {"billing_status": "past_due", "cancel_at_period_end": True},
                "phone_line": {"status": "held", "number": N1}}
    assert "plan_ending" not in web_auth.public_phone_line(business)


def test_the_sweep_leaves_a_fresh_cap_refusal_alone(web):
    _cookie, owner_id, business = _held_trial(web)
    business["phone_line"] = {"status": "refused", "reason": "account_cap", "at": time.time()}
    web.service.store.save_business(owner_id, business)
    before = len(web.worker.calls_to("/internal/provision"))
    web.service.sweep_phone_lines()
    assert len(web.worker.calls_to("/internal/provision")) == before
