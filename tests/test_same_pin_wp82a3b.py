"""WP82a-3b: an added business's setup, safely.

"Use the same PIN as Bella Salon" is judged by Bella Salon's own PIN
gate (every wrong try counts there; nothing on Bella Salon is written),
the setup starts from the first business without copying what must not
be copied, a connection or PIN reset started in one business never
finishes in another, and two trial checkouts started at once give one
trial.
"""
# ruff: noqa: F811 — the shared `bridge` fixture is imported, then requested by name.
from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "shared" / "scripts", ROOT / "voice", ROOT / "tests", ROOT):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import web_auth  # noqa: E402
import web_billing  # noqa: E402
from mwp_voice.pin_gate import PIN_CHANGE_SUBJECT  # noqa: E402
from mwp_voice.workspace_api import WorkspaceApiService  # noqa: E402
from test_app_switcher_wp82a3 import A_ID, B_ID, BASE, Recorder, Web  # noqa: E402
from test_voice_pin_wp45 import TOKEN as WORKER_TOKEN  # noqa: E402
from test_voice_pin_wp45 import serve  # noqa: E402
from test_voice_pin_wp51 import PIN, PIN_HASH, WRONG, _statuses, bridge  # noqa: E402,F401

APP = (ROOT / "ui" / "app" / "index.html").read_text(encoding="utf-8")
LANDING = (ROOT / "ui" / "landing" / "index.html").read_text(encoding="utf-8")


# -- helpers -----------------------------------------------------------------------------


def _setup(web, *, a_pin=PIN, a_provisioned=False, b_done=False):
    """Bella Salon (set up, with a PIN) and an unfinished Tony's Plumbing, B active."""
    cookie = web.login()
    owner = web.owner_id(cookie)
    web.make_first(owner, A_ID)
    a = web.service.store.business_by_id(owner, A_ID)
    if a_pin:
        a["pin_hash"] = web_auth.hash_pin(a_pin)
    a["provisioning"] = {"status": "done" if a_provisioned else "pending"}
    a.setdefault("wizard", {}).update({"wizard_complete": True, "assistant_name": "Mia",
                                       "voice": "warm", "owner_mobile": "+15550000000",
                                       "email_provider": "google"})
    a["timezone"] = "America/Chicago"
    web.service.store.save_business(owner, a)
    web.add_second(owner, B_ID, done=b_done)
    assert web.service.store.set_active_business(owner, B_ID)
    return cookie, owner


def _wizard(web, owner, payload):
    web.service.store.pin_business(owner, B_ID)
    try:
        return web.service.update_wizard(owner, payload)
    finally:
        web.service.store.clear_pin()


def _state(web, owner):
    web.service.store.pin_business(owner, B_ID)
    try:
        return web.service.wizard_state(owner)
    finally:
        web.service.store.clear_pin()


@pytest.fixture()
def unwired(tmp_path):
    running = Web(tmp_path, worker_http=Recorder(), worker_api_base="", worker_api_token="")
    yield running
    running.stop()


# -- the same PIN, judged by the first business's own record (no worker) ---------------------


def test_the_same_pin_is_copied_only_when_it_matches(unwired):
    cookie, owner = _setup(unwired)
    with pytest.raises(web_auth.SamePinRefused) as refused:
        _wizard(unwired, owner, {"pin_same_as": A_ID, "pin": WRONG})
    assert refused.value.code == "pin_incorrect"
    assert "That isn't your Bella Salon PIN" in str(refused.value)
    b = unwired.service.store.business_by_id(owner, B_ID)
    assert not b.get("pin_hash")
    # The wrong try counted against Bella Salon, as a Settings change would.
    a = unwired.service.store.business_by_id(owner, A_ID)
    assert len(a.get("pin_change_failures") or []) == 1

    _wizard(unwired, owner, {"pin_same_as": A_ID, "pin": PIN})
    b = unwired.service.store.business_by_id(owner, B_ID)
    assert web_auth.verify_pin_hash(b["pin_hash"], PIN)
    # Its own hash: changing one PIN later never changes the other.
    assert b["pin_hash"] != unwired.service.store.business_by_id(owner, A_ID)["pin_hash"]
    raw = json.dumps(unwired.service.store.business_by_id(owner, B_ID))
    assert PIN not in raw and WRONG not in raw


def test_wrong_tries_lock_the_first_business_and_its_settings_change(unwired):
    cookie, owner = _setup(unwired)
    codes = []
    for _ in range(6):
        try:
            _wizard(unwired, owner, {"pin_same_as": A_ID, "pin": WRONG})
        except web_auth.SamePinRefused as exc:
            codes.append(exc.code)
    assert codes[-1] == "pin_locked"
    with pytest.raises(web_auth.SamePinRefused) as refused:
        _wizard(unwired, owner, {"pin_same_as": A_ID, "pin": PIN})  # even the right one
    assert refused.value.code == "pin_locked"
    assert "Set a new PIN for Tony's Plumbing instead" in str(refused.value)
    a = unwired.service.store.business_by_id(owner, A_ID)
    assert a.get("pin_change_locked_until", 0) > time.time()
    # Bella Salon's own Settings change refuses during the same lock.
    assert web_auth._record_pin_change_refusal(dict(a), PIN)["code"] == "pin_locked"


def test_a_first_business_with_no_pin_offers_nothing_to_copy(unwired):
    cookie, owner = _setup(unwired, a_pin=None)
    assert "same_pin_from" not in _state(unwired, owner)
    before = unwired.service.store.business_by_id(owner, A_ID)
    with pytest.raises(web_auth.WizardError):
        _wizard(unwired, owner, {"pin_same_as": A_ID, "pin": PIN})
    assert unwired.service.store.business_by_id(owner, A_ID) == before
    assert not unwired.service.store.business_by_id(owner, B_ID).get("pin_hash")


def test_a_provisioned_first_business_is_never_judged_by_a_weaker_check(unwired):
    cookie, owner = _setup(unwired, a_provisioned=True)
    with pytest.raises(web_auth.SamePinRefused) as refused:
        _wizard(unwired, owner, {"pin_same_as": A_ID, "pin": PIN})
    assert refused.value.code == "unavailable"
    assert not unwired.service.store.business_by_id(owner, B_ID).get("pin_hash")


def test_the_same_pin_names_only_this_accounts_finished_first_business(unwired, tmp_path):
    cookie, owner = _setup(unwired)
    for bad in (B_ID, "biz_" + "c" * 32, None, 7):
        with pytest.raises(web_auth.WizardError):
            _wizard(unwired, owner, {"pin_same_as": bad, "pin": PIN})
    for short in ("12345", "1234567890123", "12a456", "\u00b2" * 6):
        with pytest.raises(web_auth.WizardError):
            _wizard(unwired, owner, {"pin_same_as": A_ID, "pin": short})


def test_switched_off_the_same_pin_is_refused(tmp_path):
    running = Web(tmp_path, worker_http=Recorder(), worker_api_base="", worker_api_token="",
                  multi_business=False)
    try:
        cookie = running.login()
        owner = running.owner_id(cookie)
        with pytest.raises(web_auth.WizardError):
            running.service.update_wizard(owner, {"pin_same_as": A_ID, "pin": PIN})
    finally:
        running.stop()


def test_a_finished_business_changes_its_pin_in_settings_not_setup(unwired):
    cookie, owner = _setup(unwired, b_done=True)
    b = unwired.service.store.business_by_id(owner, B_ID)
    b["pin_hash"] = web_auth.hash_pin("864209")
    unwired.service.store.save_business(owner, b)
    for payload in ({"pin": "111222"}, {"pin_same_as": A_ID, "pin": PIN}):
        with pytest.raises(web_auth.WizardError) as refused:
            _wizard(unwired, owner, payload)
        assert "Settings" in str(refused.value)
    assert unwired.service.store.business_by_id(owner, B_ID)["pin_hash"] == b["pin_hash"]


def test_the_refusal_comes_back_with_its_code_over_http(unwired):
    cookie, owner = _setup(unwired)
    status, body = unwired.json("PUT", "/api/wizard", cookie,
                                {"pin_same_as": A_ID, "pin": WRONG}, business=B_ID)
    assert status == 409 and body["code"] == "pin_incorrect"
    assert WRONG not in json.dumps(body)


# -- the setup starts from the first business ------------------------------------------------


def test_the_setup_prefills_from_the_first_business_and_nothing_it_must_not(unwired):
    cookie, owner = _setup(unwired)
    state = _state(unwired, owner)
    assert state["prefill_from"] == "Bella Salon"
    assert state["same_pin_from"] == {"id": A_ID, "name": "Bella Salon"}
    pre = state["prefill"]
    assert pre["assistant_name"] == "Mia" and pre["voice"] == "warm"
    assert pre["owner_mobile"] == "+15550000000" and pre["timezone"] == "America/Chicago"
    for never in ("pin_hash", "business_name", "billing", "workspace_root", "provisioning",
                  "connections", "google_token", "email"):
        assert never not in pre
    assert "pin_hash" not in json.dumps(state)


# -- a round trip finishes only in the business it started in ---------------------------------


@pytest.mark.parametrize("kind", ["google", "app", "pin_reset"])
def test_a_round_trip_switched_midway_is_refused(unwired, kind):
    cookie, owner = _setup(unwired)
    svc = unwired.service
    svc.note_round_trip(owner, kind, A_ID)
    assert svc.round_trip_ok(owner, kind, B_ID) is False
    svc.note_round_trip(owner, kind, A_ID)
    assert svc.round_trip_ok(owner, kind, A_ID) is True
    # One that started before a restart carries no record: refused with two businesses.
    assert svc.round_trip_ok(owner, kind, A_ID) is False


def test_two_round_trips_started_in_two_businesses_refuse_the_next_return(unwired):
    cookie, owner = _setup(unwired)
    svc = unwired.service
    svc.note_round_trip(owner, "google", A_ID)
    svc.note_round_trip(owner, "google", B_ID)  # the other tab
    assert svc.round_trip_ok(owner, "google", B_ID) is False
    # The refusal clears it: starting again works.
    svc.note_round_trip(owner, "google", B_ID)
    assert svc.round_trip_ok(owner, "google", B_ID) is True


def test_a_trial_hold_is_placed_with_one_business_too(tmp_path):
    store = web_auth.AccountStore(tmp_path / "a.db")
    store.create_owner_with_business(
        {"id": "own_1", "provider": "google", "provider_subject": "s", "email": "e@x",
         "name": "Ada", "created_at": "t"},
        dict(web_auth.new_business_record(business_id=A_ID, business_name="Bella Salon",
                                          workspace_root="w", owner_name="Ada")))

    def stripe(method, path, key, form):
        return 200, ({"id": "cus_1"} if path == "/v1/customers"
                     else {"id": "cs_1", "url": "https://checkout.stripe.test/cs_1"})

    billing = web_billing.BillingService(
        store=store, secret_key="sk_test", webhook_secret="whsec",
        prices={"workpal": "price_1"}, public_base_url=BASE, http=stripe)
    assert _start(store, billing, A_ID)[0] == 200
    store.add_business("own_1", web_auth.new_business_record(
        business_id=B_ID, business_name="Tony's Plumbing", workspace_root="w2",
        owner_name="Ada"), created_at="t2")
    assert billing.trial_used_on("own_1", store.business_by_id("own_1", B_ID)) == "Bella Salon"


def test_with_one_business_an_unrecorded_round_trip_still_finishes(unwired):
    cookie = unwired.login()
    owner = unwired.owner_id(cookie)
    assert unwired.service.round_trip_ok(owner, "google", A_ID) is True


def test_the_google_return_from_another_business_goes_back_with_a_plain_line(unwired):
    cookie, owner = _setup(unwired)
    unwired.service.note_round_trip(owner, "google", A_ID)
    status, headers, _ = unwired.request("GET", "/connect/google-data/callback?code=c&state=s",
                                         cookie)
    assert status in (302, 303)
    assert headers["Location"].endswith("/app/?google=switched")


# -- the trial: one per account, even when two checkouts start at once ------------------------


def _billing(tmp_path, *, offered_elsewhere=False):
    forms = []

    def stripe(method, path, key, form):
        forms.append((path, dict(form or {})))
        if path == "/v1/customers":
            return 200, {"id": "cus_new"}
        time.sleep(0.05)
        return 200, {"id": "cs_1", "url": "https://checkout.stripe.test/cs_1"}

    store = web_auth.AccountStore(tmp_path / "a.db")
    store.create_owner_with_business(
        {"id": "own_1", "provider": "google", "provider_subject": "s", "email": "e@x",
         "name": "Ada", "created_at": "t"},
        dict(web_auth.new_business_record(business_id=A_ID, business_name="Bella Salon",
                                          workspace_root="w", owner_name="Ada")))
    store.add_business("own_1", web_auth.new_business_record(
        business_id=B_ID, business_name="Tony's Plumbing", workspace_root="w2",
        owner_name="Ada"), created_at="t2")
    billing = web_billing.BillingService(
        store=store, secret_key="sk_test", webhook_secret="whsec",
        prices={"workpal": "price_1"}, public_base_url=BASE, http=stripe)
    return store, billing, forms


def _start(store, billing, business_id):
    store.pin_business("own_1", business_id)
    try:
        return billing.start_trial("own_1", {"plan": "workpal"})
    finally:
        store.clear_pin()


def test_two_checkouts_at_once_give_one_trial(tmp_path):
    store, billing, forms = _billing(tmp_path)
    threads = [threading.Thread(target=_start, args=(store, billing, bid)) for bid in (A_ID, B_ID)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    checkouts = [f for p, f in forms if p == "/v1/checkout/sessions"]
    assert len(checkouts) == 2
    assert sum("subscription_data[trial_period_days]" in f for f in checkouts) == 1
    # The Checkout holding the offer expires before the 24-hour hold does.
    trial = next(f for f in checkouts if "subscription_data[trial_period_days]" in f)
    assert int(trial["expires_at"]) <= time.time() + 24 * 3600


def test_an_expired_checkout_frees_the_trial_offer(tmp_path):
    store, billing, forms = _billing(tmp_path)
    _start(store, billing, A_ID)
    a = store.business_by_id("own_1", A_ID)
    assert a["billing"].get("trial_offered_at")
    assert billing.trial_used_on("own_1", store.business_by_id("own_1", B_ID)) == "Bella Salon"
    customer = a["billing"].get("stripe_customer_id")
    assert customer
    # An older Checkout expiring never frees the hold of the one still open.
    assert billing._apply_checkout_expired({"customer": customer, "id": "cs_old"}) is True
    assert store.business_by_id("own_1", A_ID)["billing"].get("trial_offered_at")
    assert billing._apply_checkout_expired({"customer": customer, "id": "cs_1"}) is True
    assert not store.business_by_id("own_1", A_ID)["billing"].get("trial_offered_at")
    assert billing.trial_used_on("own_1", store.business_by_id("own_1", B_ID)) is None


def test_a_failed_checkout_clears_its_hold(tmp_path):
    store = web_auth.AccountStore(tmp_path / "a.db")
    store.create_owner_with_business(
        {"id": "own_1", "provider": "google", "provider_subject": "s", "email": "e@x",
         "name": "Ada", "created_at": "t"},
        dict(web_auth.new_business_record(business_id=A_ID, business_name="Bella Salon",
                                          workspace_root="w", owner_name="Ada")))
    store.add_business("own_1", web_auth.new_business_record(
        business_id=B_ID, business_name="Tony's Plumbing", workspace_root="w2",
        owner_name="Ada"), created_at="t2")

    def down(method, path, key, form):
        if path == "/v1/customers":
            return 200, {"id": "cus_new"}
        return 500, {"error": {"message": "nope"}}

    billing = web_billing.BillingService(
        store=store, secret_key="sk_test", webhook_secret="whsec",
        prices={"workpal": "price_1"}, public_base_url=BASE, http=down)
    status, _ = _start(store, billing, A_ID)
    assert status != 200
    assert not store.business_by_id("own_1", A_ID)["billing"].get("trial_offered_at")


@pytest.mark.parametrize("once", [True, False])
def test_the_trial_rule_is_one_setting(tmp_path, monkeypatch, once):
    monkeypatch.setattr(web_billing, "TRIAL_ONCE_PER_ACCOUNT", once)
    store, billing, forms = _billing(tmp_path)
    a = store.business_by_id("own_1", A_ID)
    a["billing"]["trial_end"] = "2026-12-27T00:00:00Z"
    store.save_business("own_1", a)
    used = billing.trial_used_on("own_1", store.business_by_id("own_1", B_ID))
    assert (used == "Bella Salon") is once


# -- the worker: a copy check that writes nothing ---------------------------------------------


def test_the_worker_check_counts_wrong_tries_and_writes_nothing(bridge):
    service = WorkspaceApiService(bridge, pin_hash=PIN_HASH, env={})
    before = (bridge.root / "company.yaml").read_bytes()
    assert service.verify_pin({"pin": WRONG}) == (409, {"error": "pin_incorrect"})
    assert service.verify_pin({"pin": PIN}) == (200, {"verified": True})
    assert (bridge.root / "company.yaml").read_bytes() == before
    statuses = _statuses(bridge, PIN_CHANGE_SUBJECT)
    assert "pin_copy_failed" in statuses and "pin_copy_verified" in statuses
    assert "pin_changed" not in statuses
    trail = json.dumps(bridge.audit_trail(PIN_CHANGE_SUBJECT))
    assert PIN not in trail and WRONG not in trail


def test_the_worker_check_locks_with_the_account(bridge):
    service = WorkspaceApiService(bridge, pin_hash=PIN_HASH, env={})
    last = None
    for _ in range(6):
        last = service.verify_pin({"pin": WRONG})
    assert last[1]["error"] == "pin_locked"
    assert service.verify_pin({"pin": PIN})[1]["error"] == "pin_locked"
    # A Settings change on the same workspace is refused by the same lock.
    status, body = service.update_pin({"pin_hash": PIN_HASH, "current_pin": PIN})
    assert (status, body["error"]) == (409, "pin_locked")


def test_the_worker_check_refuses_what_it_cannot_judge(bridge):
    assert WorkspaceApiService(bridge, pin_hash=PIN_HASH, env={}).verify_pin(
        {"pin": "12345"}) == (400, {"error": "invalid_pin"})
    env = {"MWP_OWNER_PIN_HASH": PIN_HASH}
    assert WorkspaceApiService(bridge, pin_hash=PIN_HASH, env=env).verify_pin(
        {"pin": PIN})[1]["error"] == "support_managed"


def test_the_same_pin_over_the_real_worker(bridge, tmp_path):
    service = WorkspaceApiService(bridge, pin_hash=PIN_HASH, env={})
    server, port = serve(service)
    running = Web(tmp_path / "web", worker_http=None,
                  worker_api_base=f"http://127.0.0.1:{port}", worker_api_token=WORKER_TOKEN)
    try:
        cookie, owner = _setup(running, a_provisioned=True)
        with pytest.raises(web_auth.SamePinRefused) as refused:
            _wizard(running, owner, {"pin_same_as": A_ID, "pin": WRONG})
        assert refused.value.code == "pin_incorrect"
        assert "pin_copy_failed" in _statuses(bridge, PIN_CHANGE_SUBJECT)
        _wizard(running, owner, {"pin_same_as": A_ID, "pin": PIN})
        assert web_auth.verify_pin_hash(
            running.service.store.business_by_id(owner, B_ID)["pin_hash"], PIN)
    finally:
        running.stop()
        server.shutdown()
        server.server_close()


# -- the pages ---------------------------------------------------------------------------------


def test_the_pages_say_the_agreed_words():
    assert "Use the same PIN as " in LANDING
    assert "Filled in from " in LANDING and "Change anything." in LANDING
    assert "Sign in with this business\\u2019s email." in LANDING
    assert "Checking\\u2026" in LANDING
    assert "You switched business during sign-in, so no PIN was changed." in APP
    assert "You switched business while connecting, so nothing was connected." in APP
    assert "'Current PIN for ' + current" in APP and "' only.'" in APP
    assert "+ Add another business" in APP
    assert "'Approval for ' + bn + ': '" in APP


def test_the_card_pin_box_takes_what_settings_allows():
    assert "pinInput.maxLength = 12;" in APP
    assert "pin.length < 6 || pin.length > 12" in APP
    assert "pinInput.maxLength = 6;" not in APP
