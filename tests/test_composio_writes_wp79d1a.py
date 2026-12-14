"""WP79d-1a: a new QuickBooks invoice and a payment on one invoice, after the yes.

Both are planned in code from the owner's words (the customer, item and
invoice found by a read, never an id the model typed), read back in full and
run only after the yes, on the same gate as every app write. They have their
own switch name (``quickbooks_records``) on top of ``quickbooks``.

- A new invoice sends nothing. A second invoice for the same customer and
  amount made since the read-back stops it before the claim.
- A payment is money the customer already paid: never a charge
  (``process_payment`` is always false), never more than the balance, and
  re-checked against the balance before the claim. It is high risk (the PIN).
"""
from __future__ import annotations

import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "tests", ROOT / "shared" / "scripts", ROOT / "voice"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import action_risk  # noqa: E402
import composio_apps as ca  # noqa: E402
import composio_writes as cw  # noqa: E402
# WP79a-3: every app's auth config set, so an app's writes are on.
AUTHS = {a.auth_env: f"ac_{a.key}01" for a in ca.APPS.values()}
import state_db  # noqa: E402
import workspace_guardrails as wg  # noqa: E402
from test_composio_writes_wp79b import (  # noqa: E402,F401 - shared fixtures
    ALL, INVOICES, _item, _ok, _one_invoice, _yes, call, fake)

RECORDS = ALL + ",quickbooks_records"


def _today(bridge) -> date:
    # The bridge's day: the owner's time zone (the sample workspace's).
    return datetime.now(bridge.owner_timezone()).date()


DUE = (date.today() + timedelta(days=20)).isoformat()


def _long(day: str) -> str:
    d = date.fromisoformat(day)
    return f"{d.strftime('%B')} {d.day}"


ACME = {"Id": "9", "DisplayName": "Acme Builders", "Active": True,
        "PrimaryEmailAddr": {"Address": "billing@example.com"}, "CurrencyRef": {"value": "USD"}}
CUSTOMERS = {"QueryResponse": {"Customer": [ACME], "startPosition": 1, "maxResults": 1}}


def _items(*rows):
    return {"QueryResponse": {"Item": [
        {"Id": i, "Name": n, "Type": t, "Active": True} for i, n, t in rows]}}


ITEMS = _items(("1", "Consulting", "Service"), ("2", "Design", "Service"),
               ("3", "Materials", "NonInventory"), ("4", "Widgets", "Inventory"))

CREATED = {"Invoice": {"Id": "88", "DocNumber": "1043", "TotalAmt": 1296,
                       "CustomerRef": {"value": "9", "name": "Acme Builders"}}}


def _acme_invoice(inv_id, amount, item="1", txn="2026-11-01"):
    return {"Id": inv_id, "DocNumber": f"10{inv_id}", "Balance": 0, "TotalAmt": amount,
            "TxnDate": txn, "CustomerRef": {"value": "9", "name": "Acme Builders"},
            "Line": [{"DetailType": "SalesItemLineDetail", "Amount": amount,
                      "SalesItemLineDetail": {"ItemRef": {"value": item}}},
                     {"DetailType": "SubTotalLineDetail", "Amount": amount}]}


def _route(fake, slug: str, answer) -> None:
    """Answer one tool by its arguments (the fake answers by tool name only)."""
    before = fake.request

    def request(method, url, *, json_body=None, **kw):
        if url.endswith("/tools/execute/" + slug):
            fake.calls.append({"method": method, "url": url, "json": json_body})
            return answer(json_body["arguments"])
        return before(method, url, json_body=json_body, **kw)

    fake.request = request


def _invoices_by_query(customer_rows):
    """Unpaid-invoice reads get INVOICES; a customer's invoices get these."""
    def answer(args):
        if "CustomerRef" in args["query"]:
            return _ok({"QueryResponse": {"Invoice": customer_rows}} if customer_rows else
                       {"QueryResponse": {}})
        return _ok(INVOICES)
    return answer


@pytest.fixture(autouse=True)
def qb_records_on(monkeypatch, fake):
    monkeypatch.setenv(cw.FLAG, RECORDS)
    fake.answers.update({
        "QUICKBOOKS_QUERY_CUSTOMERS": _ok(CUSTOMERS),
        "QUICKBOOKS_QUERY_ITEMS": _ok(ITEMS),
        "QUICKBOOKS_CREATE_INVOICE": _ok(CREATED),
        "QUICKBOOKS_CREATE_PAYMENT": _ok({"Payment": {"Id": "501", "TotalAmt": 700}}),
    })


def _invoice(state, **kw):
    args = {"customer": "acme", "amount": "$1,200", "due_date": DUE,
            "description": "the kitchen consult", "item": "consulting",
            "note": "Thanks for your business."}
    args.update(kw)
    return state.propose_invoice(**args)


# -- the switch and the registry --------------------------------------------------------------


def test_the_new_records_are_registered_with_their_own_switch():
    assert action_risk.get_action_risk(cw.NEW_INVOICE) == "medium"
    assert action_risk.get_action_risk(cw.PAYMENT) == "high"          # the PIN
    for t in cw.QB_RECORD_TYPES:
        assert t in wg.WRITE_ACTIONS and state_db.final_on_failure(t)
    assert cw.NEW_INVOICE in wg.SAFE_WRITE_ACTIONS and cw.PAYMENT in wg.DESTRUCTIVE_ACTIONS
    assert {t: cw.TOOLS[t] for t in (cw.NEW_INVOICE, cw.PAYMENT)} == {
        "quickbooks.create_invoice": ("QUICKBOOKS_CREATE_INVOICE", "20261207_00"),
        "quickbooks.record_payment": ("QUICKBOOKS_CREATE_PAYMENT", "20261207_00")}
    env = {**AUTHS, ca.FLAG: "1", cw.FLAG: "quickbooks"}
    assert cw.type_on(cw.SEND_INVOICE, env) and not cw.type_on(cw.NEW_INVOICE, env)
    assert not cw.type_on(cw.PAYMENT, {**AUTHS, ca.FLAG: "1", cw.FLAG: "quickbooks_records"})
    assert cw.records_on("quickbooks", {**AUTHS, ca.FLAG: "1", cw.FLAG: "quickbooks,quickbooks_records"})
    assert not cw.records_on("hubspot", {**AUTHS, ca.FLAG: "1", cw.FLAG: "quickbooks,quickbooks_records"})


def test_switched_off_nothing_is_queued(call, monkeypatch):
    bridge, state, fake = call
    monkeypatch.setenv(cw.FLAG, "quickbooks")
    assert _invoice(state) == ("Nothing was queued. Tell the owner: I can't add records to "
                               "QuickBooks here yet.")
    assert "I can't add records" in state.propose_payment("acme", "700")
    assert bridge.queue_items() == [] and fake.executed() == []
    assert ca.status(bridge.root)["apps"]["quickbooks"]["records"] is False


# -- a new invoice ----------------------------------------------------------------------------


def test_an_invoice_is_read_back_then_made_after_the_yes_and_sends_nothing(call):
    bridge, state, fake = call
    reply = _invoice(state)
    assert (f"Invoice for Acme Builders: Consulting, $1,200 plus any tax QuickBooks adds, for "
            f"the kitchen consult, due {_long(DUE)}. Your note on it: 'Thanks for your "
            "business.' Billing email: billing@example.com. I'll create it in QuickBooks and "
            "send nothing. Create it?") in reply
    action_id = state.pending_readback_id
    item = _item(bridge, action_id)
    assert item.risk_level == "medium"
    assert item.reversal == "void or delete the invoice in QuickBooks."
    assert fake.executed("QUICKBOOKS_CREATE_INVOICE") == []
    _yes(bridge, state, action_id)
    assert state.execute(action_id).endswith(
        "Invoice 1043 is in QuickBooks, $1,296 with tax. Want me to email it to Acme Builders? "
        "That needs your PIN.")
    [made] = fake.executed("QUICKBOOKS_CREATE_INVOICE")
    assert made["arguments"] == {
        "customer_id": "9", "due_date": DUE,
        "lines": [{"DetailType": "SalesItemLineDetail", "Amount": 1200.0,
                   "Description": "the kitchen consult",
                   "SalesItemLineDetail": {"ItemRef": {"value": "1"}}}],
        "customer_memo": {"value": "Thanks for your business."},
        "bill_email": {"Address": "billing@example.com"}}
    assert made["version"] == "20261207_00"
    assert fake.executed("QUICKBOOKS_SEND_INVOICE") == []            # offered, never sent


def test_a_no_makes_nothing(call):
    bridge, state, fake = call
    _invoice(state)
    action_id = state.pending_readback_id
    state.cancel(action_id)
    assert bridge.execute(action_id).ok is False
    assert fake.executed("QUICKBOOKS_CREATE_INVOICE") == []


def test_with_no_note_the_note_line_is_left_out(call):
    _, state, _ = call
    reply = _invoice(state, note="", description="")
    assert "Your note" not in reply and f"adds, due {_long(DUE)}." in reply


def test_which_item_is_asked_with_last_time_first(call):
    bridge, state, fake = call
    assert ("Tell the owner: Which QuickBooks item: Consulting, Design or Materials?"
            in _invoice(state, item=""))                    # never a stock item
    _route(fake, "QUICKBOOKS_QUERY_INVOICES", _invoices_by_query(
        [_acme_invoice("70", 900, item="1", txn="2026-10-01"),
         _acme_invoice("71", 400, item="2", txn="2026-11-01")]))
    assert ("Which QuickBooks item: Design, like last time? Or Consulting, or Materials?"
            in _invoice(state, item=""))
    assert bridge.queue_items() == []


def test_more_than_three_items_say_there_are_others(call):
    _, state, fake = call
    fake.answers["QUICKBOOKS_QUERY_ITEMS"] = _ok(_items(
        ("1", "Consulting", "Service"), ("2", "Design", "Service"),
        ("3", "Materials", "NonInventory"), ("5", "Travel", "Service")))
    assert ("Which QuickBooks item: Consulting, Design or Materials? Or say another."
            in _invoice(state, item=""))
    assert "I can't find that item in QuickBooks. Which QuickBooks item" in _invoice(
        state, item="plumbing")


def test_one_item_is_used_without_asking(call):
    bridge, state, fake = call
    fake.answers["QUICKBOOKS_QUERY_ITEMS"] = _ok(_items(("3", "Materials", "NonInventory")))
    assert "Invoice for Acme Builders: Materials, $1,200" in _invoice(state, item="")


@pytest.mark.parametrize("answers,kw,words", [
    ({"QUICKBOOKS_QUERY_ITEMS": _ok({"QueryResponse": {}})}, {},
     "your QuickBooks has no items to bill with. Add one there, then ask me again. Nothing was "
     "made."),
    ({"QUICKBOOKS_QUERY_CUSTOMERS": _ok({"QueryResponse": {}})}, {"customer": "Oak & Ivy"},
     "I can't find Oak & Ivy in QuickBooks, so nothing was made. If they're under another name, "
     "tell me."),
    ({"QUICKBOOKS_QUERY_CUSTOMERS": _ok({"QueryResponse": {"Customer": [
        ACME, dict(ACME, Id="12", DisplayName="Acme Builders West")]}})}, {"customer": "acme"},
     "QuickBooks has more than one customer like that: Acme Builders or Acme Builders West. "
     "Which one?"),
    ({}, {"due_date": ""}, "when is it due? Tell me the date."),
    ({}, {"due_date": "2020-01-01"}, "that due date has passed."),
    ({}, {"amount": "0"}, "how much is the invoice for?"),
    ({}, {"note": "x" * 1001}, "that note is too long for QuickBooks."),
])
def test_refused_invoices_queue_nothing(call, answers, kw, words):
    bridge, state, fake = call
    fake.answers.update(answers)
    reply = _invoice(state, **kw)
    assert reply.startswith("Nothing was queued.") and words in reply
    assert bridge.queue_items() == [] and fake.executed("QUICKBOOKS_CREATE_INVOICE") == []


def test_an_invoice_made_since_the_read_back_stops_a_second_one(call):
    bridge, state, fake = call
    # An older $1,200 invoice is fine (a monthly bill); a new one is not.
    old = [_acme_invoice("70", 1200)]
    _route(fake, "QUICKBOOKS_QUERY_INVOICES", _invoices_by_query(old))
    _invoice(state)
    action_id = state.pending_readback_id
    assert _item(bridge, action_id) is not None
    _yes(bridge, state, action_id)
    old.append(_acme_invoice("71", 1200, txn="2026-12-12"))
    outcome = bridge.execute(action_id)
    assert (outcome.ok, outcome.message) == (
        False, "A new $1,200 invoice for Acme Builders appeared in QuickBooks after I read "
               "this back. Check QuickBooks before asking again. Nothing was made.")
    assert fake.executed("QUICKBOOKS_CREATE_INVOICE") == []


def test_asking_twice_before_either_yes_makes_one(call):
    bridge, state, fake = call
    rows: list[dict[str, Any]] = []
    _route(fake, "QUICKBOOKS_QUERY_INVOICES", _invoices_by_query(rows))
    _invoice(state)
    first = state.pending_readback_id
    _yes(bridge, state, first)
    _invoice(state)                       # asked again before the first one ran
    second = state.pending_readback_id
    assert first != second
    _yes(bridge, state, second)
    assert bridge.execute(first).ok
    rows.append(_acme_invoice("88", 1200, txn=_today(bridge).isoformat()))   # the one just made
    assert bridge.execute(second).message.endswith("Nothing was made.")
    assert len(fake.executed("QUICKBOOKS_CREATE_INVOICE")) == 1


def test_one_already_dated_today_is_said_in_the_read_back(call):
    bridge, state, fake = call
    today = _today(bridge).isoformat()
    _route(fake, "QUICKBOOKS_QUERY_INVOICES", _invoices_by_query(
        [dict(_acme_invoice("88", 1200, txn=today), DocNumber="1043")]))
    reply = _invoice(state)
    assert ("Acme Builders already has a $1,200 invoice dated today: 1043. This makes another. "
            "Invoice for Acme Builders:") in reply


def test_tax_on_a_new_invoice_still_counts_as_a_second_one(call):
    bridge, state, fake = call
    rows: list[dict[str, Any]] = []
    _route(fake, "QUICKBOOKS_QUERY_INVOICES", _invoices_by_query(rows))
    _invoice(state)
    action_id = state.pending_readback_id
    _yes(bridge, state, action_id)
    rows.append(dict(_acme_invoice("72", 1200), TotalAmt=1296))   # $1,200 before tax
    assert bridge.execute(action_id).message.endswith("Nothing was made.")


def test_an_invoice_with_no_billing_email_says_so(call):
    bridge, state, fake = call
    fake.answers["QUICKBOOKS_QUERY_CUSTOMERS"] = _ok({"QueryResponse": {"Customer": [
        dict(ACME, PrimaryEmailAddr=None)]}})
    reply = _invoice(state)
    assert "Acme Builders has no billing email in QuickBooks." in reply
    action_id = state.pending_readback_id
    _yes(bridge, state, action_id)
    assert state.execute(action_id).endswith(
        "Acme Builders has no billing email in QuickBooks. Add one there before I can email "
        "it.")
    assert "bill_email" not in fake.executed("QUICKBOOKS_CREATE_INVOICE")[0]["arguments"]


# -- a payment --------------------------------------------------------------------------------


def test_a_payment_is_read_back_then_recorded_and_never_charges(call):
    bridge, state, fake = call
    reply = state.propose_payment("acme", "700", method="check")
    today = _today(bridge).isoformat()
    assert (f"Recording $700 from Acme Builders on invoice 1042, paid by check on "
            f"{_long(today)}. That leaves $500 owed. No card is charged and nothing goes to "
            "Acme Builders. Record it?") in reply
    action_id = state.pending_readback_id
    item = _item(bridge, action_id)
    assert item.risk_level == "high"
    assert item.reversal == "delete the payment in QuickBooks; the invoice's balance goes back."
    _yes(bridge, state, action_id)
    assert state.execute(action_id).endswith("Recorded. $500 is still owed on invoice 1042.")
    [paid] = fake.executed("QUICKBOOKS_CREATE_PAYMENT")
    assert paid["arguments"] == {
        "customer_id": "9", "total_amt": 700.0, "txn_date": today,
        "lines": [{"Amount": 700.0, "LinkedTxn": [{"TxnId": "55", "TxnType": "Invoice"}]}],
        "private_note": "Recorded by WorkPal: check", "process_payment": False}
    assert paid["version"] == "20261207_00"


def test_the_whole_balance_pays_it_in_full(call):
    bridge, state, _ = call
    reply = state.propose_payment("acme", "1200", paid_on="yesterday")
    assert "That pays it in full." in reply
    action_id = state.pending_readback_id
    _yes(bridge, state, action_id)
    assert state.execute(action_id).endswith("Recorded. Invoice 1042 is paid in full.")


def test_more_than_the_balance_is_refused(call):
    bridge, state, _ = call
    reply = state.propose_payment("acme", "1500")
    assert ("Invoice 1042 only has $1,200 left, so I can't record $1,500. Nothing was "
            "recorded. Record $1,200 instead?") in reply
    assert bridge.queue_items() == []


JUNIPER = {"QueryResponse": {"Customer": [{"Id": "10", "DisplayName": "Juniper Cafe",
                                            "Active": True}]}}


def test_more_than_one_unpaid_invoice_asks_which_was_paid(call):
    bridge, state, fake = call
    fake.answers["QUICKBOOKS_QUERY_CUSTOMERS"] = _ok(JUNIPER)
    reply = state.propose_payment("Juniper", "80")
    assert ("Juniper Cafe has 2 unpaid invoices: 1050, $300, due December 20; and 1051, $80, "
            "due December 22. Which one did they pay?") in reply
    assert "invoice 1051" in state.propose_payment("Juniper", "80", "1051")


def test_an_invoice_already_paid_says_so(call):
    bridge, state, fake = call
    paid = dict(INVOICES["QueryResponse"]["Invoice"][0], DocNumber="1039", Balance=0, Id="40")

    def answer(args):
        if "DocNumber" in args["query"]:
            return _ok({"QueryResponse": {"Invoice": [paid]}})
        return _ok(INVOICES)

    _route(fake, "QUICKBOOKS_QUERY_INVOICES", answer)
    reply = state.propose_payment("acme", "700", "1039")
    assert "Invoice 1039 is already paid in full. Nothing was recorded." in reply
    assert bridge.queue_items() == []


def test_a_payment_looks_up_the_customer_first_and_only_their_invoices(call):
    bridge, state, fake = call
    state.propose_payment("acme", "700")
    asked = fake.executed("QUICKBOOKS_QUERY_INVOICES")[-1]["arguments"]["query"]
    assert asked == ("SELECT * FROM Invoice WHERE CustomerRef = '9' AND Balance > '0' "
                     "ORDERBY TxnDate DESC MAXRESULTS 1000")      # WP79d-1b: QuickBooks' most in one read
    fake.answers["QUICKBOOKS_QUERY_CUSTOMERS"] = _ok({"QueryResponse": {}})
    assert ("I can't find Al in QuickBooks, so nothing was recorded. If they're under another "
            "name, tell me.") in state.propose_payment("Al", "700")


def test_a_customer_s_invoices_are_read_newest_first(call):
    _, state, fake = call
    _invoice(state)
    queries = [c["arguments"]["query"] for c in fake.executed("QUICKBOOKS_QUERY_INVOICES")]
    assert "SELECT * FROM Invoice WHERE CustomerRef = '9' ORDERBY MetaData.CreateTime DESC " \
           "MAXRESULTS 100" in queries


def test_a_future_day_is_refused(call):
    _, state, _ = call
    later = (date.today() + timedelta(days=5)).isoformat()
    assert "that day hasn't come yet" in state.propose_payment("acme", "700", paid_on=later)


@pytest.mark.parametrize("balance,words", [
    (500, "Invoice 1042 changed since I read it back. It now has $500 left. Tell me the amount "
          "again. Nothing was recorded."),
    (0, "Invoice 1042 is already paid in full. Nothing was recorded."),
])
def test_a_balance_changed_since_the_yes_records_nothing(call, balance, words):
    bridge, state, fake = call
    state.propose_payment("acme", "700")
    action_id = state.pending_readback_id
    _yes(bridge, state, action_id)
    fake.answers["QUICKBOOKS_READ_INVOICE"] = _ok(_one_invoice(Balance=balance))
    outcome = bridge.execute(action_id)
    assert (outcome.ok, outcome.message) == (False, words)
    assert fake.executed("QUICKBOOKS_CREATE_PAYMENT") == []


def test_a_payment_failure_once_called_says_check_and_never_runs_twice(call):
    bridge, state, fake = call
    state.propose_payment("acme", "700")
    action_id = state.pending_readback_id
    _yes(bridge, state, action_id)
    fake.answers["QUICKBOOKS_CREATE_PAYMENT"] = TimeoutError("read timed out")
    outcome = bridge.execute(action_id)
    assert outcome.message == ("I couldn't confirm the payment was recorded. Please check invoice "
                               "1042 in QuickBooks before asking again, so it isn't recorded "
                               "twice.")
    assert bridge.action_state(action_id) == "failed"
    assert bridge.execute(action_id).stage == "not_approved"
    assert len(fake.executed("QUICKBOOKS_CREATE_PAYMENT")) == 1


def test_switched_off_after_the_yes_records_nothing(call, monkeypatch):
    bridge, state, fake = call
    state.propose_payment("acme", "700")
    action_id = state.pending_readback_id
    _yes(bridge, state, action_id)
    monkeypatch.setenv(cw.FLAG, "quickbooks")
    outcome = bridge.execute(action_id)
    assert outcome.message == ("Changes in QuickBooks are switched off right now. Nothing was "
                               "recorded.")
    assert fake.executed("QUICKBOOKS_CREATE_PAYMENT") == []


def test_a_payment_needs_the_pin_in_the_app(call, monkeypatch):
    from mwp_voice.pin_gate import PinGate, hash_pin
    from mwp_voice.workspace_api import WorkspaceApiService

    bridge, state, fake = call
    monkeypatch.setattr(bridge, "make_pin_gate", lambda h: PinGate(h, audit=bridge.note_pin_audit))
    state.propose_payment("acme", "700")
    action_id = state.pending_readback_id
    service = WorkspaceApiService(bridge, pin_hash=hash_pin("135790"), env={})
    ok = {"readback_confirmed": True}
    assert service.approve(action_id, ok)[1]["error"] == "pin_required"
    assert fake.executed("QUICKBOOKS_CREATE_PAYMENT") == []
    status, payload = service.approve(action_id, {**ok, "pin": "135790"})
    assert (status, payload["state"]) == (200, "executed")
    assert len(fake.executed("QUICKBOOKS_CREATE_PAYMENT")) == 1


@pytest.mark.parametrize("change", [
    {"amount": "1300"},                    # more than the balance read back
    {"amount": "abc"},
    {"invoice_id": "55; DROP"},
    {"method": "x" * 41},
    {"extra": "1"},
])
def test_a_payment_in_another_shape_never_runs(change):
    payload = {"account": "ca_quickbooks01", "invoice_id": "55", "number": "1042",
               "customer_id": "9", "customer": "Acme Builders", "amount": "700",
               "balance": "1200", "currency": "USD", "paid_on": "2026-12-10", "method": "check"}
    assert cw.payload_problem(cw.PAYMENT, payload) is None
    assert cw.payload_problem(cw.PAYMENT, dict(payload, **change)) is not None


def test_an_invoice_in_another_shape_never_runs():
    payload = {"account": "ca_quickbooks01", "customer_id": "9", "customer": "Acme Builders",
               "item_id": "1", "item": "Consulting", "amount": "1200", "currency": "USD",
               "description": "", "due": "2026-12-31", "memo": "", "bill_email": "",
               "seen": ["70"], "today_numbers": []}
    assert cw.payload_problem(cw.NEW_INVOICE, payload) is None
    assert cw.payload_problem(cw.PAYMENT, {**{
        "account": "ca_quickbooks01", "invoice_id": "55", "number": "", "customer_id": "9",
        "customer": "A", "balance": "1", "currency": "USD", "paid_on": "2026-12-10",
        "method": ""}, "amount": "NaN"}) == "it names no amount"
    for change in ({"seen": "70"}, {"today_numbers": [""]}, {"memo": "x" * 1001},
                   {"bill_email": "nope"},
                   {"item_id": ""}, {"due": "soon"}, {"amount": "0"}):
        assert cw.payload_problem(cw.NEW_INVOICE, dict(payload, **change)) is not None


# -- the app, the prompt and Slack ------------------------------------------------------------


def test_the_app_cards_show_no_ids_and_say_no_card_is_charged(call):
    from mwp_voice.workspace_api import WorkspaceApiService

    bridge, state, _ = call
    state.propose_payment("acme", "700", method="check")
    _invoice(state)
    status, data = WorkspaceApiService(bridge).queue()
    cards = {i["app_action"]: i for i in data["items"]}
    pay = cards["quickbooks.record_payment"]
    assert ["Card charged", "No"] in pay["rows"] and ["Still owed", "$500"] in pay["rows"]
    assert ["Paid", f"{_long(_today(bridge).isoformat())}, by check"] in pay["rows"]
    new = cards["quickbooks.create_invoice"]
    assert ["Sent to customer", "No"] in new["rows"]
    assert ["Amount", "$1,200 plus any tax"] in new["rows"]
    for card in (pay, new):
        assert "55" not in str(card["rows"]) and "'9'" not in str(card["rows"])
        assert "edit" in card                        # WP79d-1b: changed on the card


def test_the_prompt_names_the_new_tools_only_when_on():
    from mwp_voice.app_reads import writes_line

    off = writes_line({**AUTHS, ca.FLAG: "1", cw.FLAG: "quickbooks"})
    assert "propose_invoice_send" in off and "propose_invoice " not in off
    assert "propose_payment" not in off
    on = writes_line({**AUTHS, ca.FLAG: "1", cw.FLAG: RECORDS})
    assert "propose_invoice creates" in on and "propose_payment records" in on
    assert "never charges a card" in on


def test_slack_can_propose_the_new_records():
    from mwp_voice.slack_chat import SLACK_TOOLS, _PROPOSALS

    for name in ("propose_invoice", "propose_payment"):
        assert name in SLACK_TOOLS and name in _PROPOSALS


def test_the_app_has_words_for_the_new_records():
    html = (ROOT / "ui" / "app" / "index.html").read_text(encoding="utf-8")
    for words in ("Approve and create invoice", "Approve and record payment",
                  "Records payments your customers already made, after your yes and your PIN"):
        assert words in html
