"""WP82c-8 (web half): the app relays the owner's own-number choice to the
worker, bound to its business, for trial and paid plans; removal is open on
any plan; the Settings page carries the choice and the inbound caveat.
Fictional 555-01xx numbers only.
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

OWN = "+16095550131"

# -- the web relay -----------------------------------------------------------------

import web_auth  # noqa: E402
from test_web_bridge_wp44 import RunningServer, WorkerFake, complete_wizard  # noqa: E402


class OwnWorker(WorkerFake):
    def __init__(self):
        super().__init__()
        self.own = []
        self.answer = (200, {"status": "code_sent", "method": "call", "number": OWN})

    def __call__(self, method, url, token, body, timeout):
        if "/internal/own-number/" in url:
            self.own.append((url.rsplit("/", 1)[1], dict(body)))
            return self.answer
        if url.endswith("/internal/calls-gate"):
            return (200, {"changed": True})
        return super().__call__(method, url, token, body, timeout)


@pytest.fixture()
def web(tmp_path):
    running = RunningServer(tmp_path)
    running.worker = OwnWorker()
    running.service._worker_http = running.worker
    running.service.config = dataclasses.replace(running.service.config, own_caller_id=True)
    yield running
    running.stop()


def _owner(web, status):
    cookie = web.login()
    complete_wizard(web, cookie)
    owner = web.service.store.get_owner("google", "google-sub-1")
    business = web.service.store.get_business(owner["id"])
    business["billing"] = {"billing_status": status}
    web.service.store.save_business(owner["id"], business)
    web.worker.own.clear()
    return owner["id"], business["business_id"]


def test_the_web_relays_for_a_trial_bound_to_its_business(web):
    owner_id, bid = _owner(web, "trialing")
    status, body = web.service.own_number_for(
        owner_id, {"action": "start", "number": "(609) 555-0131", "method": "call",
                   "business_id": "someone-else"})
    assert status == 200 and body["status"] == "code_sent"
    action, sent = web.worker.own[-1]
    assert action == "start" and sent["business_id"] == bid and sent["account"]
    assert sent["number"] == "(609) 555-0131" and sent["method"] == "call"
    web.service.own_number_for(owner_id, {"action": "verify", "code": " 123456 "})
    action, sent_verify = web.worker.own[-1]
    assert action == "verify" and sent_verify["code"] == "123456"
    assert sent_verify["business_id"] == bid and sent_verify["account"] == sent["account"]
    # WP82c-8b: the owner's own address, for the one lapse email.
    assert sent_verify["owner_email"] == web.service.store.get_owner_by_id(owner_id)["email"]


def test_free_never_reaches_the_worker(web):
    owner_id, _ = _owner(web, "")
    assert web.service.own_number_for(owner_id, {"action": "status"}) == (
        200, {"available": False, "reason": "plan_needed"})
    assert web.service.own_number_for(owner_id, {"action": "start", "number": OWN})[1] == {
        "status": "plan_needed"}
    assert web.worker.own == []


def test_off_on_the_web_is_not_found(web):
    owner_id, _ = _owner(web, "active")
    web.service.config = dataclasses.replace(web.service.config, own_caller_id=False)
    assert web.service.own_number_for(owner_id, {"action": "status"})[0] == 404


def test_a_worker_refusal_says_nothing_more(web):
    owner_id, _ = _owner(web, "active")
    web.worker.answer = (403, {"error": "account_mismatch"})
    assert web.service.own_number_for(owner_id, {"action": "start", "number": OWN}) == (
        200, {"status": "not_available"})
    assert web.service.own_number_for(owner_id, {"action": "status"}) == (
        200, {"available": False, "reason": "not_available"})


def test_the_settings_page_carries_the_choice_and_the_inbound_caveat():
    page = (ROOT / "ui" / "app" / "index.html").read_text(encoding="utf-8")
    assert 'id="own-number" hidden' in page
    assert "Customers who call it still reach you as today." in page
    assert "Move your number to WorkPal</span> <span class=\"mwp-badge\">Coming</span>" in page
    assert "Your own number comes with the trial and paid plans." in page




def test_removing_works_whatever_the_plan(web):
    owner_id, _ = _owner(web, "past_due")
    web.worker.answer = (200, {"status": "removed"})
    assert web.service.own_number_for(owner_id, {"action": "remove"}) == (200, {"status": "removed"})


def test_a_phone_change_after_setup_reaches_the_worker(web):
    """WP82c-8b: a finished business is sent to the worker again when the
    owner's mobile changes, so its drivers and own-number checks see it."""
    owner_id, bid = _owner(web, "active")
    provisions = lambda: [c for c in web.worker.calls if c[1].endswith("/internal/provision")]  # noqa: E731
    before = len(provisions())
    web.service._attempt_provisioning(owner_id)
    assert len(provisions()) == before  # nothing changed: nothing sent
    business = web.service.store.get_business(owner_id)
    business["wizard"]["owner_mobile"] = "+16095550144"
    web.service.store.save_business(owner_id, business)
    web.service._attempt_provisioning(owner_id)
    assert len(provisions()) == before + 1
    assert provisions()[-1][3]["owner_mobile"] == "+16095550144"
    web.service._attempt_provisioning(owner_id)
    assert len(provisions()) == before + 1  # sent once
