"""WP82c-8b: an owner's own number is confirmed again when it lapses at
Telnyx, a year after it was verified, or when the owner's phone changes,
and the owner gets one email saying so (never when Telnyx just couldn't be
reached). Fictional 555-01xx numbers only; Telnyx and email are fakes.
"""
from __future__ import annotations

import dataclasses
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "shared" / "scripts", ROOT / "voice", ROOT / "tests"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from mwp_voice import own_caller_id as oc  # noqa: E402
from mwp_voice.business_registry import BusinessRecord, FileBusinessRegistry  # noqa: E402
from mwp_voice.own_caller_id import OwnCallerId  # noqa: E402
from mwp_voice.scheduler_driver import outbound_caller_id  # noqa: E402
from mwp_voice.support_alert import build_owner_number_message  # noqa: E402
from test_own_caller_id_wp82c8 import ACCOUNT, CODE, OWN, Clock, FakeTelnyx, _rec  # noqa: E402

EMAIL = "tony@example.org"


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
    telnyx, clock, mails = FakeTelnyx(), Clock(), []
    own = OwnCallerId(reg, env=env, telnyx=lambda: telnyx, served_business_id="pilot",
                      notify=lambda **kw: mails.append(kw) or True, clock=clock)
    own.start({"business_id": "tony", "account": ACCOUNT, "number": OWN})
    assert own.verify({"business_id": "tony", "account": ACCOUNT, "code": CODE,
                       "owner_email": EMAIL})[1]["status"] == "verified"

    class W:
        pass

    w = W()
    w.env, w.reg, w.telnyx, w.clock, w.own, w.mails = env, reg, telnyx, clock, own, mails
    return w


def test_verify_keeps_the_owner_s_phone_and_address(world):
    verified = world.reg.by_id("tony").own_caller_id["verified"]
    assert verified["owner_phone"] == "+16095550142" and verified["email"] == EMAIL


def test_a_lapse_at_telnyx_emails_the_owner_once(world):
    world.clock.t += 13 * 3600
    world.telnyx.verified.discard(OWN)
    assert world.own.recheck()["lapsed"] == 1
    assert world.own.recheck()["lapsed"] == 0  # nothing left to lapse
    assert len(world.mails) == 1
    mail = world.mails[0]
    assert mail["kind"] == "own_lapsed" and mail["to"] == EMAIL and mail["number"] == OWN
    assert mail["calling_line"] == "+16095550148"


def test_telnyx_unreachable_sends_no_email(world):
    world.clock.t += 13 * 3600
    world.telnyx.check_error = 503
    world.own.recheck()
    assert world.mails == []


def test_a_new_owner_phone_needs_confirming_again(world):
    rec = world.reg.by_id("tony")
    moved = dataclasses.replace(rec, owner_phone="+16095550144")
    assert oc.verified_own_number(moved, world.env, now=world.clock()) == ""
    world.reg.register(moved)
    assert world.own.recheck()["lapsed"] == 1
    own = world.reg.by_id("tony").own_caller_id
    assert own["lapsed_why"] == "phone" and "verified" not in own
    assert ("delete", OWN) in world.telnyx.calls  # so it can be verified again
    assert world.mails[0]["kind"] == "own_lapsed_phone"


def test_a_year_on_it_needs_confirming_again(world):
    rec = world.reg.by_id("tony")
    year_on = world.clock() + oc.YEAR_SECONDS
    assert oc.verified_own_number(rec, world.env, now=year_on - 60) == ""  # stale anyway
    fresh_but_old = dataclasses.replace(rec, own_caller_id={"verified": {
        **rec.own_caller_id["verified"], "verified_at": world.clock() - oc.YEAR_SECONDS}})
    assert oc.verified_own_number(fresh_but_old, world.env, now=world.clock()) == ""
    world.reg.register(fresh_but_old)
    assert world.own.recheck()["lapsed"] == 1
    assert world.mails[0]["kind"] == "own_lapsed_year"
    assert outbound_caller_id(world.reg.by_id("tony"), world.env)[1] != "verified_own"


def test_it_can_be_verified_again_after_a_lapse(world):
    world.reg.register(dataclasses.replace(world.reg.by_id("tony"), owner_phone="+16095550144"))
    world.own.recheck()
    world.clock.t += 2 * 3600  # past the hourly send cap
    assert world.own.start({"business_id": "tony", "account": ACCOUNT, "number": OWN})[1][
        "status"] == "code_sent"
    assert world.own.verify({"business_id": "tony", "account": ACCOUNT, "code": CODE})[1][
        "status"] == "verified"
    assert world.own.status({"business_id": "tony", "account": ACCOUNT})[1]["lapsed_at"] == 0


def test_an_older_verification_without_the_new_fields_still_works(world):
    rec = world.reg.by_id("tony")
    v = dict(rec.own_caller_id["verified"])
    v.pop("owner_phone"), v.pop("email")
    world.reg.register(dataclasses.replace(rec, own_caller_id={"verified": v}))
    assert outbound_caller_id(world.reg.by_id("tony"), world.env) == (OWN, "verified_own")


@pytest.mark.parametrize("line", ["+16095550148", ""])
def test_the_emails_say_the_truth_about_calls(line):
    def build(kind):
        return build_owner_number_message(kind=kind, to=EMAIL, number=OWN, hold_until="",
                                          sender="x", calling_line=line,
                                          support="help@example.org")
    lapsed, year, phone = build("own_lapsed"), build("own_lapsed_year"), build("own_lapsed_phone")
    for msg in (lapsed, year, phone):
        assert "Settings > Business" in msg["text"]
        assert CODE not in msg["text"]
    assert "Didn't change your phone? Email help@example.org." in phone["text"]
    assert "Didn't change your phone" not in lapsed["text"] + year["text"]
    if line:
        assert lapsed["subject"] == "WorkPal is calling from its own line for now"
        assert year["subject"] == "Confirm your number for WorkPal"
        assert phone["subject"] == "You changed your phone: confirm your number again"
        assert "switched back to +1 609 555 0148" in lapsed["text"]
        assert "Your calls haven't stopped." in lapsed["text"] + year["text"]
        assert "haven't stopped" not in phone["text"]
    else:
        for msg in (lapsed, year, phone):
            assert msg["subject"] == "Your number needs checking again"
            assert "haven't stopped" not in msg["text"]
            assert "won't call you from it" in msg["text"]


def test_a_phone_change_gets_its_own_email(world):
    world.reg.register(dataclasses.replace(world.reg.by_id("tony"), owner_phone="+16095550144"))
    world.own.recheck()
    assert world.mails[0]["kind"] == "own_lapsed_phone"


def test_the_email_names_the_number_workpal_really_calls_from(world):
    rec = world.reg.by_id("tony")
    # An operator-set dial-out number wins over the calling line.
    world.reg.register(dataclasses.replace(rec, caller_id="+16095550177",
                                           owner_phone="+16095550144"))
    world.own.recheck()
    assert world.mails[0]["calling_line"] == "+16095550177"


def test_no_number_to_call_from_says_so(world, monkeypatch):
    world.own._env = {**world.env, "MWP_CALLING_LINE_NUMBER": ""}
    world.reg.register(dataclasses.replace(world.reg.by_id("tony"), owner_phone="+16095550144"))
    world.own.recheck()
    assert world.mails[0]["calling_line"] == ""


def test_the_address_is_refreshed_when_the_page_loads(world):
    world.own.status({"business_id": "tony", "account": ACCOUNT, "owner_email": "new@example.org"})
    assert world.reg.by_id("tony").own_caller_id["verified"]["email"] == "new@example.org"


def test_a_failing_email_never_stops_the_lapse(world):
    def boom(**kw):
        raise RuntimeError("mail down")

    world.own._notify = boom
    world.reg.register(dataclasses.replace(world.reg.by_id("tony"), owner_phone="+16095550144"))
    assert world.own.recheck()["lapsed"] == 1


def test_a_sister_business_keeps_its_verification_after_a_year_lapse(world, tmp_path):
    world.reg.register(_rec(tmp_path, "bella"))
    world.clock.t += 2 * 3600
    world.own.start({"business_id": "bella", "account": ACCOUNT, "number": OWN})
    world.own.verify({"business_id": "bella", "account": ACCOUNT, "code": CODE})
    rec = world.reg.by_id("tony")
    world.reg.register(dataclasses.replace(rec, own_caller_id={"verified": {
        **rec.own_caller_id["verified"], "verified_at": world.clock() - oc.YEAR_SECONDS}}))
    world.own.recheck()
    assert ("delete", OWN) not in world.telnyx.calls


def test_the_worker_wires_the_owner_email(tmp_path):
    from types import SimpleNamespace

    from mwp_voice import support_alert, workspace_api

    prov = SimpleNamespace(registry=FileBusinessRegistry(tmp_path / "r.json"),
                           _served_business_id="pilot")
    own = workspace_api.own_caller_id_service(prov)
    assert own._notify is support_alert.send_owner_number_email
