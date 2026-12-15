"""WP82c-8c: the app says which number needs checking again and why (a
year on, a new phone, the carrier), and which number WorkPal calls from
until then; the setup screen warns before a new mobile is saved; a number
verified before WP82c-8b still gets its lapse email. Fictional 555-01xx
numbers only; Telnyx and email are fakes.
"""
from __future__ import annotations

import dataclasses
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "shared" / "scripts", ROOT / "voice", ROOT / "tests"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import web_auth  # noqa: E402
from test_own_caller_id_web_wp82c8 import _owner, web  # noqa: E402,F401
from test_own_caller_id_wp82c8 import ACCOUNT, OWN  # noqa: E402
from test_own_number_lapse_wp82c8b import EMAIL, world  # noqa: E402,F401

APP = (ROOT / "ui" / "app" / "index.html").read_text(encoding="utf-8")
LANDING = (ROOT / "ui" / "landing" / "index.html").read_text(encoding="utf-8")


def _status(world):
    return world.own.status({"business_id": "tony", "account": ACCOUNT})[1]


# -- the worker says which number, why, and what WorkPal calls from ----------

def test_status_names_the_lapsed_number_and_the_reason(world):
    world.reg.register(dataclasses.replace(world.reg.by_id("tony"), owner_phone="+16095550144"))
    world.own.recheck()
    s = _status(world)
    assert s["lapsed_number"] == OWN and s["lapsed_why"] == "phone"
    assert s["calls_from"] == "+16095550148"  # WorkPal's line, the real fallback


def test_status_says_when_workpal_won_t_call(world):
    world.own._env = {**world.env, "MWP_CALLING_LINE_NUMBER": ""}
    world.reg.register(dataclasses.replace(world.reg.by_id("tony"), owner_phone="+16095550144"))
    world.own.recheck()
    assert _status(world)["calls_from"] == ""


def test_status_names_the_own_number_while_it_is_in_use(world):
    s = _status(world)
    assert s["calls_from"] == OWN and s["lapsed_number"] == ""


def test_an_older_verification_gets_its_email_from_the_workspace(world, tmp_path):
    rec = world.reg.by_id("tony")
    v = dict(rec.own_caller_id["verified"])
    v.pop("email")  # verified before WP82c-8b kept an address
    world.reg.register(dataclasses.replace(rec, own_caller_id={"verified": v}))
    root = Path(rec.workspace_root)
    root.mkdir(parents=True, exist_ok=True)
    (root / "company.yaml").write_text(f"user:\n  name: Tony\n  email: {EMAIL}\n",
                                       encoding="utf-8")
    world.reg.register(dataclasses.replace(world.reg.by_id("tony"), owner_phone="+16095550144"))
    world.own.recheck()
    assert [m["to"] for m in world.mails] == [EMAIL]


def test_no_address_anywhere_still_lapses_without_an_email(world):
    rec = world.reg.by_id("tony")
    v = dict(rec.own_caller_id["verified"])
    v.pop("email")
    world.reg.register(dataclasses.replace(rec, own_caller_id={"verified": v},
                                           owner_phone="+16095550144"))
    assert world.own.recheck()["lapsed"] == 1 and world.mails == []


# -- the web keeps a yes/no for the setup screen -----------------------------

def test_the_setup_screen_knows_a_number_is_verified(web):
    owner_id, _ = _owner(web, "active")
    store = web.service.store
    assert web_auth._public_wizard_state(store.get_business(owner_id))["own_number_verified"] is False
    web.worker.answer = (200, {"status": "verified", "number": OWN})
    web.service.own_number_for(owner_id, {"action": "verify", "code": "123456"})
    business = store.get_business(owner_id)
    assert web_auth._public_wizard_state(business)["own_number_verified"] is True
    assert OWN not in repr(business)  # a yes/no, never the number
    web.worker.answer = (200, {"available": True, "verified_number": OWN, "in_use": False})
    web.service.own_number_for(owner_id, {"action": "status"})
    assert store.get_business(owner_id)["own_number_verified"] is False  # lapsed
    web.worker.answer = (200, {"status": "removed"})
    web.service.own_number_for(owner_id, {"action": "remove"})
    assert store.get_business(owner_id)["own_number_verified"] is False


def test_a_wrong_code_changes_nothing(web):
    owner_id, _ = _owner(web, "active")
    web.worker.answer = (200, {"status": "wrong_code", "tries_left": 4})
    web.service.own_number_for(owner_id, {"action": "verify", "code": "000000"})
    assert not web.service.store.get_business(owner_id).get("own_number_verified")


# -- the pages ----------------------------------------------------------------

def test_the_app_names_each_reason():
    for words in ("It's been a year since you verified ",
                  "You changed your mobile number, so ",
                  "The phone company WorkPal uses can no longer confirm ",
                  " Until then, WorkPal calls you from its own line, ",
                  " Until then, WorkPal calls you from ",
                  " Until then, WorkPal won't call you."):
        assert words in APP
    assert "state.calls_from" in APP and "state.lapsed_number" in APP


def test_the_setup_screen_warns_before_a_new_mobile_is_saved():
    assert 'id="wz-mobile-own" role="status" aria-live="polite"></p>' in LANDING
    assert 'aria-describedby="wz-mobile-own"' in LANDING
    assert "Changing your mobile means verifying your business number again in Settings" in LANDING
    assert ".slice(-10)" in LANDING  # +1 and spacing never trip the note
    assert "state.own_number_verified" in LANDING


def test_the_flag_clears_when_the_plan_ends_or_the_worker_refuses(web):
    owner_id, _ = _owner(web, "active")
    store = web.service.store
    web.worker.answer = (200, {"status": "verified", "number": OWN})
    web.service.own_number_for(owner_id, {"action": "verify", "code": "123456"})
    assert store.get_business(owner_id)["own_number_verified"] is True
    web.worker.answer = (409, {"error": "pilot"})
    web.service.own_number_for(owner_id, {"action": "status"})
    assert store.get_business(owner_id)["own_number_verified"] is False
    web.worker.answer = (200, {"status": "verified", "number": OWN})
    web.service.own_number_for(owner_id, {"action": "verify", "code": "123456"})
    business = store.get_business(owner_id)
    business["billing"] = {"billing_status": "canceled"}
    store.save_business(owner_id, business)
    assert web.service.own_number_for(owner_id, {"action": "status"})[1]["reason"] == "plan_needed"
    assert store.get_business(owner_id)["own_number_verified"] is False
