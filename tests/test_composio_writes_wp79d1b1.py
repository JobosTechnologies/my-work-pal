"""WP79d-1b-1: a new QuickBooks customer, and editing waiting QuickBooks items.

- ``quickbooks.customer_create`` (medium, switch ``quickbooks_records``):
  planned in code, read back in full, run after the yes. A name already in
  QuickBooks (active or inactive) is refused before queueing and again
  before the claim; if QuickBooks itself refuses the name (a vendor or an
  employee has it), the owner hears so and nothing was added.
- A waiting invoice, payment or new customer can be changed on the card in
  the app. The invoice stays on its customer and the payment on its invoice
  (by id); the new item is planned with the same reads and checks, and
  needs its own read-back and yes.
- More unpaid invoices per customer are read (QuickBooks' most, 1,000).
"""
from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "tests", ROOT / "shared" / "scripts", ROOT / "voice"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import action_risk  # noqa: E402
import composio_writes as cw  # noqa: E402
from test_composio_writes_wp79b import AUTHS  # noqa: E402 - WP79a-3: every app on
import state_db  # noqa: E402
import workspace_guardrails as wg  # noqa: E402
from test_composio_writes_wp79b import (  # noqa: E402,F401 - shared fixtures
    ALL, _item, _ok, _one_invoice, _yes, call, fake)
from test_composio_writes_wp79d1a import (  # noqa: E402,F401 - shared fixtures
    ACME, CUSTOMERS, DUE, _invoice, _route, qb_records_on)

NONE = _ok({"QueryResponse": {}})
PHONE = "+1 555 0100"    # a fictional number


def _customers_by_query(active_rows, inactive_rows=()):
    """Active customers for the usual query; inactive ones only when asked."""
    def answer(args):
        rows = list(inactive_rows) if "Active = false" in args["query"] else list(active_rows)
        return _ok({"QueryResponse": {"Customer": rows}} if rows else {"QueryResponse": {}})
    return answer


@pytest.fixture()
def api(call):
    from mwp_voice.workspace_api import WorkspaceApiService

    bridge, state, fake = call
    fake.answers["QUICKBOOKS_CREATE_CUSTOMER"] = _ok({"Customer": {"Id": "77",
                                                                   "DisplayName": "Oak & Ivy"}})
    return bridge, state, fake, WorkspaceApiService(bridge)


def _new_customer(state, fake, **kw):
    _route(fake, "QUICKBOOKS_QUERY_CUSTOMERS", _customers_by_query([ACME]))
    args = {"name": "Oak & Ivy", "email": "dana@example.com", "company": "Oak & Ivy LLC",
            "phone": PHONE}
    args.update(kw)
    return state.propose_customer(**args)


# -- a new customer ---------------------------------------------------------------------------


def test_a_new_customer_is_registered_like_the_other_records():
    assert action_risk.get_action_risk(cw.NEW_CUSTOMER) == "medium"
    assert cw.NEW_CUSTOMER in wg.WRITE_ACTIONS and cw.NEW_CUSTOMER in wg.SAFE_WRITE_ACTIONS
    assert state_db.final_on_failure(cw.NEW_CUSTOMER)
    assert cw.TOOLS[cw.NEW_CUSTOMER] == ("QUICKBOOKS_CREATE_CUSTOMER", "20261207_00")
    assert cw.OWN_SWITCH[cw.NEW_CUSTOMER] == "quickbooks_records"


def test_a_new_customer_is_read_back_then_added_after_the_yes(api):
    bridge, state, fake, _ = api
    reply = _new_customer(state, fake)
    assert ("Add Oak & Ivy to QuickBooks as a new customer: email dana@example.com, company "
            f"Oak & Ivy LLC, phone {PHONE}. Nothing goes to them. Add them?") in reply
    action_id = state.pending_readback_id
    item = _item(bridge, action_id)
    assert item.risk_level == "medium"
    assert item.reversal.startswith("make the customer inactive in QuickBooks")
    assert fake.executed("QUICKBOOKS_CREATE_CUSTOMER") == []
    _yes(bridge, state, action_id)
    assert state.execute(action_id).endswith(
        "Oak & Ivy is in QuickBooks. Want me to make their invoice now?")
    [made] = fake.executed("QUICKBOOKS_CREATE_CUSTOMER")
    assert made["arguments"] == {"display_name": "Oak & Ivy",
                                 "PrimaryEmailAddr": {"Address": "dana@example.com"},
                                 "CompanyName": "Oak & Ivy LLC",
                                 "PrimaryPhone": {"FreeFormNumber": PHONE}}
    assert made["version"] == "20261207_00"


def test_a_name_only_customer_sends_only_the_name(api):
    bridge, state, fake, _ = api
    reply = _new_customer(state, fake, email="", company="", phone="")
    assert "Add Oak & Ivy to QuickBooks as a customer. Nothing goes to them." in reply
    action_id = state.pending_readback_id
    _yes(bridge, state, action_id)
    state.execute(action_id)
    assert fake.executed("QUICKBOOKS_CREATE_CUSTOMER")[0]["arguments"] == {
        "display_name": "Oak & Ivy"}


@pytest.mark.parametrize("active,inactive,words", [
    ([dict(ACME, Id="12", DisplayName="Oak & Ivy")], [],
     "Oak & Ivy is already in QuickBooks, so I didn't add a second one. Want me to make their "
     "invoice?"),
    ([], [dict(ACME, Id="13", DisplayName="oak & ivy", Active=False)],   # inactive counts
     "Oak & Ivy is already in QuickBooks but marked inactive. Turn them back on in QuickBooks, "
     "then ask me again."),
])
def test_a_name_already_in_quickbooks_is_refused_before_queueing(api, active, inactive, words):
    bridge, state, fake, _ = api
    _route(fake, "QUICKBOOKS_QUERY_CUSTOMERS", _customers_by_query(active, inactive))
    reply = state.propose_customer("Oak & Ivy")
    assert reply == f"Nothing was queued. Tell the owner: {words}"
    assert bridge.queue_items() == []


@pytest.mark.parametrize("kw,words", [
    ({"email": "dana@"}, "that doesn't look like an email address."),
    ({"name": "Oak: Ivy"}, "what is the customer's name, as it should show in QuickBooks?"),
    ({"name": "x"}, "what is the customer's name"),
    ({"phone": "call me"}, "I didn't catch the phone number."),
])
def test_odd_customer_details_queue_nothing(api, kw, words):
    bridge, state, fake, _ = api
    assert words in _new_customer(state, fake, **kw)
    assert bridge.queue_items() == []


def test_a_name_added_since_the_read_back_is_not_added_twice(api):
    bridge, state, fake, _ = api
    active = [ACME]
    _route(fake, "QUICKBOOKS_QUERY_CUSTOMERS", _customers_by_query(active))
    state.propose_customer("Oak & Ivy")
    action_id = state.pending_readback_id
    _yes(bridge, state, action_id)
    active.append(dict(ACME, Id="14", DisplayName="Oak & Ivy"))
    outcome = bridge.execute(action_id)
    assert (outcome.ok, outcome.message) == (
        False, "Oak & Ivy showed up in QuickBooks after your yes, so I didn't add a second one. "
               "Nothing was added.")
    assert fake.executed("QUICKBOOKS_CREATE_CUSTOMER") == []


def test_quickbooks_refusing_the_name_says_so_plainly(api):
    bridge, state, fake, _ = api
    _new_customer(state, fake)
    action_id = state.pending_readback_id
    _yes(bridge, state, action_id)
    fake.answers["QUICKBOOKS_CREATE_CUSTOMER"] = (200, {
        "successful": False, "data": None,
        "error": "Duplicate Name Exists Error: The name supplied already exists."})
    outcome = bridge.execute(action_id)
    assert outcome.message == ("Nothing was added. QuickBooks already uses the name Oak & Ivy, "
                               "maybe for a supplier, an employee or an old customer. Want to "
                               "add them under a slightly different name?")
    assert bridge.action_state(action_id) == "failed"     # never retried on its own


def test_an_invoice_for_someone_new_offers_to_add_them_first(call, monkeypatch):
    _, state, fake = call
    fake.answers["QUICKBOOKS_QUERY_CUSTOMERS"] = NONE
    assert ("I can't find Oak & Ivy in QuickBooks, so nothing was made. If they're under "
            "another name, tell me. If they're new, want me to add them first?"
            in _invoice(state, customer="Oak & Ivy"))
    monkeypatch.setenv(cw.FLAG, "quickbooks,quickbooks_records")
    assert cw.type_on(cw.NEW_CUSTOMER)
    # A payment never offers it: someone new can't have paid an invoice.
    assert "add them" not in state.propose_payment("Oak & Ivy", "700")


# -- editing a waiting QuickBooks item in the app ---------------------------------------------


def test_an_edited_invoice_stays_on_its_customer_and_waits_for_its_own_yes(api):
    bridge, state, fake, service = api
    _invoice(state)
    old = state.pending_readback_id
    assert _item(bridge, old).card["edit"] == {
        "amount": "1200", "due": DUE, "description": "the kitchen consult",
        "note": "Thanks for your business.", "item": "Consulting",
        "lines": '[{"item_id":"1","item":"Consulting","amount":"1200",'
                 '"description":"the kitchen consult"}]'}
    assert _item(bridge, old).card["edit_note"] == ("For Acme Builders. Wrong customer? Tap "
                                                   "Reject and ask again.")
    # The customer is read by id now, never by a name match.
    fake.answers["QUICKBOOKS_QUERY_CUSTOMERS"] = _ok(CUSTOMERS)
    status, out = service.revise(old, {"fields": {"amount": "1,500", "item": "design"}})
    assert status == 200, out
    new = out["new_id"]
    assert fake.executed("QUICKBOOKS_QUERY_CUSTOMERS")[-1]["arguments"]["query"] == (
        "SELECT * FROM Customer WHERE Id = '9'")
    item = _item(bridge, new)
    assert "Invoice for Acme Builders: Design, $1,500 plus any tax" in item.readback()
    assert fake.executed("QUICKBOOKS_CREATE_INVOICE") == []
    state.read_back(new)
    _yes(bridge, state, new)
    state.execute(new)
    [made] = fake.executed("QUICKBOOKS_CREATE_INVOICE")
    assert made["arguments"]["customer_id"] == "9"
    assert made["arguments"]["lines"][0]["Amount"] == 1500.0
    assert made["arguments"]["lines"][0]["SalesItemLineDetail"] == {"ItemRef": {"value": "2"}}


def test_an_invoice_whose_customer_went_away_keeps_the_original(api):
    bridge, state, fake, service = api
    _invoice(state)
    old = state.pending_readback_id
    fake.answers["QUICKBOOKS_QUERY_CUSTOMERS"] = NONE
    status, out = service.revise(old, {"fields": {"amount": "1500"}})
    assert status == 409 and "that customer isn't in QuickBooks any more" in out["message"]
    assert bridge.action_state(old) == "requested"


def test_an_edited_payment_stays_on_its_invoice(api):
    bridge, state, fake, service = api
    state.propose_payment("acme", "700", method="check")
    old = state.pending_readback_id
    assert _item(bridge, old).card["edit"] == {
        "amount": "700", "paid_on": state_db_today(bridge), "method": "check"}
    status, out = service.revise(old, {"fields": {"amount": "900", "method": "cash"}})
    assert status == 200, out
    item = _item(bridge, out["new_id"])
    assert "Recording $900 from Acme Builders on invoice 1042, paid by cash" in item.readback()
    assert "That leaves $300 owed." in item.readback()
    assert fake.executed("QUICKBOOKS_READ_INVOICE")[-1]["arguments"] == {"invoice_id": "55"}


def test_an_edited_payment_over_the_balance_keeps_the_original(api):
    bridge, state, fake, service = api
    state.propose_payment("acme", "700")
    old = state.pending_readback_id
    status, out = service.revise(old, {"fields": {"amount": "1500"}})
    assert status == 409
    assert "Invoice 1042 only has $1,200 left, so I can't record $1,500." in out["message"]
    assert bridge.action_state(old) == "requested"


def test_a_payment_on_an_invoice_paid_since_cannot_be_edited(api):
    bridge, state, fake, service = api
    state.propose_payment("acme", "700")
    old = state.pending_readback_id
    fake.answers["QUICKBOOKS_READ_INVOICE"] = _ok(_one_invoice(Balance=0))
    status, out = service.revise(old, {"fields": {"amount": "600"}})
    assert status == 409 and "Invoice 1042 is already paid in full." in out["message"]


def test_an_edited_new_customer_is_checked_again(api):
    bridge, state, fake, service = api
    _new_customer(state, fake)
    old = state.pending_readback_id
    status, out = service.revise(old, {"fields": {"email": "hello@example.com"}})
    assert status == 200, out
    assert "hello@example.com" in _item(bridge, out["new_id"]).readback()
    status, out = service.revise(out["new_id"], {"fields": {"name": "Acme Builders"}})
    assert status == 409 and "Acme Builders is already in QuickBooks" in out["message"]


def state_db_today(bridge) -> str:
    return datetime.now(bridge.owner_timezone()).date().isoformat()


# -- more unpaid invoices, the prompt, Slack and the app --------------------------------------


def test_the_invoice_email_lookup_reads_up_to_quickbooks_most(call):
    _, state, fake = call
    state.propose_invoice_send("Acme")
    assert fake.executed("QUICKBOOKS_QUERY_INVOICES")[0]["arguments"]["query"] == (
        "SELECT * FROM Invoice WHERE Balance > '0' MAXRESULTS 1000")


def test_the_prompt_and_slack_name_the_new_customer_tool():
    from mwp_voice.app_reads import writes_line
    from mwp_voice.slack_chat import SLACK_TOOLS, _PROPOSALS

    import composio_apps as ca

    assert "propose_customer adds a new customer" in writes_line(
        {**AUTHS, ca.FLAG: "1", cw.FLAG: "quickbooks,quickbooks_records"})
    assert "propose_customer" not in writes_line({**AUTHS, ca.FLAG: "1", cw.FLAG: "quickbooks"})
    assert "propose_customer" in SLACK_TOOLS and "propose_customer" in _PROPOSALS


def test_the_app_can_edit_the_quickbooks_records():
    html = (ROOT / "ui" / "app" / "index.html").read_text(encoding="utf-8")
    for words in ("'quickbooks.create_invoice': [{ key: 'lines'",     # WP79d-1c-2a
                  "'quickbooks.record_payment': [{ key: 'amount'",
                  "'quickbooks.customer_create': [{ key: 'name'",
                  "Approve and add customer", "if (item.edit_note)"):
        assert words in html
