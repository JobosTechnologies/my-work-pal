"""WP79d-1c: one payment over several invoices, invoices found by number.

- **One payment, several invoices.** The owner names the invoices ("1050 and
  1051"), or the amount is exactly everything the customer owes. The money
  goes oldest due first, each invoice paid in full until it runs out, so only
  the last may be part paid. Every split is read back. More than the invoices
  have left, or money that runs out before an invoice the owner named, is
  refused. It is one QuickBooks payment (it can't be half recorded); every
  invoice is read again before the claim, and any that moved stops it all.
- **Found by number, directly.** A named invoice is read by its number for
  that customer, not looked for in a list, so it doesn't matter how many
  they have. The invoice email's Edit form takes an invoice number for one
  past the pick list.
- **A typed address is for that invoice only.** The customer's QuickBooks
  record is never changed on the send path.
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

import composio_writes as cw  # noqa: E402
from test_composio_writes_wp79b import (  # noqa: E402,F401 - shared fixtures
    ALL, INVOICES, _item, _ok, _yes, call, fake)
from test_composio_writes_wp79d1b2 import _invoice_by_id, _route  # noqa: E402

RECORDS = ALL + ",quickbooks_records"
JUNIPER = {"Id": "10", "DisplayName": "Juniper Cafe", "Active": True,
           "PrimaryEmailAddr": {"Address": "owner@juniper.example"}}


def _long_today(bridge) -> str:
    d = datetime.now(bridge.owner_timezone()).date()
    return f"{d.strftime('%B')} {d.day}"


@pytest.fixture()
def juniper(call, monkeypatch):
    """Juniper Cafe owes on 1050 ($300, due Dec 20) and 1051 ($80, due Dec 22)."""
    from mwp_voice.workspace_api import WorkspaceApiService

    bridge, state, fake = call
    monkeypatch.setenv(cw.FLAG, RECORDS)
    rows = [dict(r) for r in INVOICES["QueryResponse"]["Invoice"]]
    _route(fake, "QUICKBOOKS_READ_INVOICE", _invoice_by_id(rows))
    fake.answers.update({
        "QUICKBOOKS_QUERY_CUSTOMERS": _ok({"QueryResponse": {"Customer": [JUNIPER]}}),
        "QUICKBOOKS_CREATE_PAYMENT": _ok({"Payment": {"Id": "601", "TotalAmt": 350}}),
    })
    return bridge, state, fake, WorkspaceApiService(bridge), rows


def _numbers_asked(fake) -> list[str]:
    return [c["arguments"]["query"] for c in fake.executed("QUICKBOOKS_QUERY_INVOICES")
            if "DocNumber" in c["arguments"]["query"]]


# -- one payment over several invoices ---------------------------------------------------------


def test_one_payment_over_two_named_invoices_is_split_oldest_due_first(juniper):
    bridge, state, fake, _, _ = juniper
    reply = state.propose_payment("Juniper", "350", "1051 and 1050", method="check")
    assert (f"Recording $350 from Juniper Cafe, paid by check on {_long_today(bridge)}, over 2 "
            "invoices, oldest due first: $300 on invoice 1050, paying it in full; $50 on "
            "invoice 1051, leaving $30 owed. No card is charged and nothing goes to Juniper "
            "Cafe. Record it?") in reply
    # Each number was read directly, for this customer only.
    assert _numbers_asked(fake) == [
        "SELECT * FROM Invoice WHERE DocNumber = '1051' AND CustomerRef = '10' MAXRESULTS 10",
        "SELECT * FROM Invoice WHERE DocNumber = '1050' AND CustomerRef = '10' MAXRESULTS 10"]
    action_id = state.pending_readback_id
    item = _item(bridge, action_id)
    assert item.risk_level == "high"
    assert item.reversal == "delete the payment in QuickBooks; every invoice's balance goes back."
    assert item.card["rows"] == [
        ["Payment from", "Juniper Cafe"], ["Amount", "$350"],
        ["Paid", f"{_long_today(bridge)}, by check"],
        ["Invoice 1050", "$300, paid in full"], ["Invoice 1051", "$50 paid, $30 still owed"],
        ["Card charged", "No"]]
    _yes(bridge, state, action_id)
    assert state.execute(action_id).endswith(
        "Recorded over 2 invoices. $30 is still owed on invoice 1051.")
    [paid] = fake.executed("QUICKBOOKS_CREATE_PAYMENT")
    args = paid["arguments"]
    assert args["total_amt"] == 350.0 and args["process_payment"] is False
    assert args["lines"] == [
        {"Amount": 300.0, "LinkedTxn": [{"TxnId": "56", "TxnType": "Invoice"}]},
        {"Amount": 50.0, "LinkedTxn": [{"TxnId": "57", "TxnType": "Invoice"}]}]


def test_the_amount_of_everything_owed_pays_them_all_without_numbers(juniper):
    bridge, state, fake, _, _ = juniper
    reply = state.propose_payment("Juniper", "380")
    assert "over 2 invoices, oldest due first: $300 on invoice 1050, paying it in full; $80 on " \
           "invoice 1051, paying it in full." in reply
    action_id = state.pending_readback_id
    _yes(bridge, state, action_id)
    assert state.execute(action_id).endswith("Recorded. Both invoices are paid in full.")


def test_another_amount_without_numbers_asks_which_and_says_more_than_one_is_fine(juniper):
    bridge, state, _, _, _ = juniper
    reply = state.propose_payment("Juniper", "200")
    assert "Which one did they pay? If it covers more than one, tell me each number." in reply
    assert bridge.queue_items() == []


@pytest.mark.parametrize("amount,numbers,words", [
    ("400", "1050, 1051", "those invoices only have $380 left together, so I can't record $400. "
                          "Nothing was recorded. Is another invoice part of it? Tell me its "
                          "number, or record the extra $20 in QuickBooks yourself."),
    ("300", "1050 & 1051", "$300 covers invoice 1050 and leaves nothing for invoice 1051. "
                           "Nothing was recorded. Tell me just the invoices it's for."),
    ("300", "9999", "QuickBooks shows no invoice 9999 for Juniper Cafe. Nothing was recorded."),
    ("300", ",".join(str(n) for n in range(2000, 2011)),
     "One payment can cover up to 10 invoices. Tell me the first 10 and what was paid on them, "
     "then the rest. Nothing was recorded."),
    ("300", "1050, 9999", "QuickBooks shows no invoice 9999 for Juniper Cafe. Nothing was "
                          "recorded."),
    ("300", "1050, 1050", None),     # the same invoice twice is one invoice
])
def test_odd_splits_record_nothing(juniper, amount, numbers, words):
    bridge, state, fake, _, _ = juniper
    reply = state.propose_payment("Juniper", amount, numbers)
    if words is None:
        assert "on invoice 1050" in reply and "over 2" not in reply
        return
    assert words in reply
    assert bridge.queue_items() == []


def test_a_paid_invoice_among_them_is_refused(juniper):
    bridge, state, fake, _, rows = juniper
    paid = dict(rows[2], Id="58", DocNumber="1049", Balance=0)
    fake.answers["QUICKBOOKS_QUERY_INVOICES"] = _ok({"QueryResponse": {
        "Invoice": rows + [paid]}})
    reply = state.propose_payment("Juniper", "300", "1050, 1049")
    assert "Invoice 1049 is already paid in full. Nothing was recorded." in reply
    assert bridge.queue_items() == []


def test_different_currencies_are_refused(juniper):
    bridge, state, fake, _, rows = juniper
    rows[2]["CurrencyRef"] = {"value": "CAD"}
    fake.answers["QUICKBOOKS_QUERY_INVOICES"] = _ok({"QueryResponse": {"Invoice": rows}})
    reply = state.propose_payment("Juniper", "380", "1050, 1051")
    assert "those invoices are in different currencies. Record each one on its own." in reply


def test_any_invoice_that_moved_after_the_yes_stops_the_whole_payment(juniper):
    bridge, state, fake, _, rows = juniper
    state.propose_payment("Juniper", "350", "1050, 1051")
    action_id = state.pending_readback_id
    _yes(bridge, state, action_id)
    rows[2]["Balance"] = 40          # 1051 was part paid in QuickBooks meanwhile
    outcome = bridge.execute(action_id)
    assert outcome.message == ("Invoice 1051 changed since I read it back. It now has $40 left. "
                               "Tell me the amount again. Nothing was recorded.")
    assert fake.executed("QUICKBOOKS_CREATE_PAYMENT") == []


def test_an_edit_in_the_app_re_splits_over_the_same_invoices(juniper):
    bridge, state, fake, service, _ = juniper
    state.propose_payment("Juniper", "350", "1050, 1051")
    old = state.pending_readback_id
    item = _item(bridge, old)
    assert item.card["edit"] == {"amount": "350", "paid_on": item.card["edit"]["paid_on"],
                                 "method": ""}
    assert item.card["edit_note"] == ("Over invoices 1050 and 1051 for Juniper Cafe, oldest due "
                                      "first. Other invoices? Tap Reject and ask again.")
    status, out = service.revise(old, {"fields": {"amount": "320"}})
    assert status == 200, out
    new = _item(bridge, out["new_id"])
    assert [r for r in new.card["rows"] if r[0].startswith("Invoice")] == [
        ["Invoice 1050", "$300, paid in full"], ["Invoice 1051", "$20 paid, $60 still owed"]]
    status, out = service.revise(out["new_id"], {"fields": {"amount": "250"}})
    assert status == 409 and (
        "$250 covers invoice 1050 and leaves nothing for invoice 1051. Nothing was recorded. "
        "Reject it and ask again.") in out["message"]


def test_a_payment_over_several_invoices_needs_the_pin_in_the_app(juniper, monkeypatch):
    from mwp_voice.pin_gate import PinGate, hash_pin
    from mwp_voice.workspace_api import WorkspaceApiService

    bridge, state, fake, _, _ = juniper
    monkeypatch.setattr(bridge, "make_pin_gate", lambda h: PinGate(h, audit=bridge.note_pin_audit))
    state.propose_payment("Juniper", "380", "1050, 1051")
    action_id = state.pending_readback_id
    service = WorkspaceApiService(bridge, pin_hash=hash_pin("135790"), env={})
    ok = {"readback_confirmed": True}
    assert service.approve(action_id, ok)[1]["error"] == "pin_required"
    assert fake.executed("QUICKBOOKS_CREATE_PAYMENT") == []
    status, payload = service.approve(action_id, {**ok, "pin": "135790"})
    assert (status, payload["state"]) == (200, "executed")
    assert len(fake.executed("QUICKBOOKS_CREATE_PAYMENT")) == 1


SPLIT = {"account": "ca_quickbooks01", "customer_id": "10", "customer": "Juniper Cafe",
         "amount": "350", "currency": "USD", "paid_on": "2026-12-10", "method": "check",
         "splits": [{"invoice_id": "56", "number": "1050", "balance": "300", "amount": "300"},
                    {"invoice_id": "57", "number": "1051", "balance": "80", "amount": "50"}]}


@pytest.mark.parametrize("change", [
    {"amount": "360"},                                                     # parts don't add up
    {"splits": SPLIT["splits"][:1]},                                       # one is the old shape
    {"splits": [SPLIT["splits"][0]] * 2},                                  # the same invoice twice
    {"splits": [SPLIT["splits"][0], dict(SPLIT["splits"][1], amount="90")]},   # over its balance
    {"splits": [SPLIT["splits"][0], dict(SPLIT["splits"][1], amount="0")]},
    {"splits": [SPLIT["splits"][0], dict(SPLIT["splits"][1], amount="NaN")]},
    {"splits": [SPLIT["splits"][0], dict(SPLIT["splits"][1], extra="1")]},
    {"splits": [SPLIT["splits"][0], dict(SPLIT["splits"][1], invoice_id="57; DROP")]},
    {"splits": [dict(SPLIT["splits"][1], invoice_id=str(i), amount="1") for i in range(11)]},
    {"splits": "56"},
    {"currency": "usd!"},
    {"invoice_id": "56"},                                                   # mixed shapes
])
def test_a_split_payment_in_another_shape_never_runs(change):
    assert cw.owns(cw.PAYMENT, SPLIT)
    assert cw.payload_problem(cw.PAYMENT, SPLIT) is None
    assert cw.payload_problem(cw.PAYMENT, dict(SPLIT, **change)) is not None


def test_the_one_invoice_shape_still_runs():
    old = {"account": "ca_quickbooks01", "invoice_id": "55", "number": "1042",
           "customer_id": "9", "customer": "Acme Builders", "amount": "700",
           "balance": "1200", "currency": "USD", "paid_on": "2026-12-10", "method": "check"}
    assert cw.payload_problem(cw.PAYMENT, old) is None
    assert cw.planned(cw.PAYMENT, old).target == "55"
    assert cw.planned(cw.PAYMENT, SPLIT).target == "10"


def test_the_owner_can_say_the_numbers_many_ways():
    assert cw._numbers("1050 and 1051") == ["1050", "1051"]
    assert cw._numbers("#1050, #1051 & 1052") == ["1050", "1051", "1052"]
    assert cw._numbers("invoices 1050; 1051") == ["1050", "1051"]
    assert cw._numbers("1050 1051") == ["1050", "1051"]          # digits apart by a space
    assert cw._numbers("INV-7") == ["INV-7"]
    assert cw._numbers("2024/15") == ["2024/15"]                 # marks QuickBooks allows
    assert cw._numbers("A.7 and INV 12") == ["A.7", "INV 12"]
    assert cw._numbers("10'50\\") == ["1050"]                   # nothing can leave the quotes
    assert cw._numbers("") == []


def test_a_number_with_marks_is_found_and_a_loose_one_by_the_old_match(juniper):
    bridge, state, fake, _, rows = juniper
    rows[1]["DocNumber"] = "2024/15"
    fake.answers["QUICKBOOKS_QUERY_INVOICES"] = _ok({"QueryResponse": {"Invoice": rows}})
    assert "on invoice 2024/15" in state.propose_payment("Juniper", "100", "2024/15")
    assert _numbers_asked(fake)[-1] == ("SELECT * FROM Invoice WHERE DocNumber = '2024/15' AND "
                                        "CustomerRef = '10' MAXRESULTS 10")
    _yes(bridge, state, state.pending_readback_id)
    # Said "2024 15": no exact match, then found among their unpaid invoices.
    assert "on invoice 2024/15" in state.propose_payment("Juniper", "100", "2024-15")


def test_a_customer_with_more_than_a_thousand_unpaid_still_finds_one_by_number(juniper):
    bridge, state, fake, _, rows = juniper
    many = [dict(rows[1], Id=str(5000 + i), DocNumber=str(5000 + i), Balance=10)
            for i in range(1000)]
    target = dict(rows[1], Id="40", DocNumber="0907", Balance=25)

    def answer(args):
        q = args["query"]
        if "DocNumber = '0907'" in q:
            return _ok({"QueryResponse": {"Invoice": [target]}})
        return _ok({"QueryResponse": {"Invoice": many}})      # the list stops at 1,000
    _route(fake, "QUICKBOOKS_QUERY_INVOICES", answer)
    reply = state.propose_payment("Juniper", "25", "0907")
    assert "Recording $25 from Juniper Cafe on invoice 0907" in reply
    assert len(bridge.queue_items()) == 1
    # With no number, it never claims to have counted them all.
    _yes(bridge, state, state.pending_readback_id)
    assert ("Juniper Cafe has more than 10 unpaid invoices. Which ones did they pay? Tell me "
            "the invoice numbers.") in state.propose_payment("Juniper", "99")


def test_the_order_is_due_date_then_invoice_date_then_id():
    def row(i, due, made):
        return {"Id": i, "DocNumber": f"N{i}", "Balance": 10, "DueDate": due, "TxnDate": made,
                "CustomerRef": {"value": "10"}}
    rows = [row("9", "2026-12-20", "2026-11-02"), row("12", "2026-12-20", "2026-11-01"),
            row("3", "2026-12-20", "2026-11-01"), row("7", "", "2026-12-01"),
            row("5", "2026-12-25", "2026-10-01")]
    assert [r["Id"] for r in sorted(rows, key=cw._pay_order)] == ["7", "3", "12", "9", "5"]


def test_four_or_more_are_read_back_short_and_the_card_shows_each(juniper):
    bridge, state, fake, _, rows = juniper
    extra = [dict(rows[1], Id=str(60 + i), DocNumber=str(1060 + i), Balance=100,
                  DueDate=f"2026-11-0{i + 1}") for i in range(4)]
    fake.answers["QUICKBOOKS_QUERY_INVOICES"] = _ok({"QueryResponse": {"Invoice": rows + extra}})
    rows.extend(extra)
    reply = state.propose_payment("Juniper", "350", "1060, 1061, 1062, 1063")
    assert ("over 4 invoices, oldest due first: 1060, 1061 and 1062 paid in full, and $50 on "
            "invoice 1063, leaving $50 owed.") in reply
    item = _item(bridge, state.pending_readback_id)
    assert len([r for r in item.card["rows"] if r[0].startswith("Invoice")]) == 4
    assert item.readback_spoken_in(item.readback())


def test_an_invoice_with_no_number_is_never_split(juniper):
    bridge, state, fake, _, rows = juniper
    rows[2]["DocNumber"] = ""
    fake.answers["QUICKBOOKS_QUERY_INVOICES"] = _ok({"QueryResponse": {"Invoice": rows}})
    reply = state.propose_payment("Juniper", "380")
    assert ("one of Juniper Cafe's unpaid invoices has no number in QuickBooks, so I can't tell "
            "them apart when I read it back.") in reply
    assert bridge.queue_items() == []


# -- the invoice email: another invoice by its number --------------------------------------------


@pytest.fixture()
def emailing(call):
    from mwp_voice.workspace_api import WorkspaceApiService

    bridge, state, fake = call
    rows = [dict(r) for r in INVOICES["QueryResponse"]["Invoice"]]
    rows[1]["BillEmail"] = {"Address": "cafe@example.com"}
    old_one = dict(rows[2], Id="40", DocNumber="0907", DueDate="2025-01-10", Balance=25,
                   BillEmail={"Address": "cafe@example.com"})
    paid_one = dict(rows[2], Id="41", DocNumber="0001", Balance=0)
    rows.extend([old_one, paid_one])
    _route(fake, "QUICKBOOKS_READ_INVOICE", _invoice_by_id(rows))
    fake.answers["QUICKBOOKS_QUERY_CUSTOMERS"] = _ok({"QueryResponse": {"Customer": [JUNIPER]}})
    fake.answers["QUICKBOOKS_QUERY_INVOICES"] = _ok({"QueryResponse": {"Invoice": rows}})
    state.propose_invoice_send("Juniper", "1050")
    return bridge, state, fake, WorkspaceApiService(bridge), state.pending_readback_id


def test_an_invoice_past_the_list_can_be_picked_by_its_number(emailing):
    bridge, state, fake, service, old = emailing
    status, out = service.revise(old, {"fields": {"invoice": "56", "invoice_number": "0907"}})
    assert status == 200, out
    new = _item(bridge, out["new_id"])
    assert "QuickBooks will email invoice 0907 to cafe@example.com" in new.readback()
    assert _numbers_asked(fake)[-1] == ("SELECT * FROM Invoice WHERE DocNumber = '0907' AND "
                                        "CustomerRef = '10' MAXRESULTS 10")
    assert new.risk_level == "high"


@pytest.mark.parametrize("number,words", [
    ("4444", "Juniper Cafe has no invoice 4444 in QuickBooks. Check the number."),
    ("1042", "Juniper Cafe has no invoice 1042 in QuickBooks. Check the number."),   # Acme's
    ("0001", "Invoice 0001 is paid now. Pick another."),
])
def test_an_unknown_or_someone_elses_number_changes_nothing(emailing, number, words):
    bridge, state, fake, service, old = emailing
    status, out = service.revise(old, {"fields": {"invoice_number": number}})
    assert status == 409 and words in out["message"]
    assert bridge.action_state(old) == "requested"


def test_a_typed_address_is_for_this_invoice_only(emailing, monkeypatch):
    from mwp_voice.pin_gate import PinGate, hash_pin
    from mwp_voice.workspace_api import WorkspaceApiService

    bridge, state, fake, service, old = emailing
    status, out = service.revise(old, {"fields": {"send_to": "accounts@juniper.example"}})
    assert status == 200, out
    new = out["new_id"]
    item = _item(bridge, new)
    assert item.readback().endswith("Only this invoice goes there. Their record isn't changed. "
                                    "Check that address before your PIN.")
    fake.answers["QUICKBOOKS_SEND_INVOICE"] = _ok({"Invoice": {"Id": "56"}})
    monkeypatch.setattr(bridge, "make_pin_gate", lambda h: PinGate(h, audit=bridge.note_pin_audit))
    app = WorkspaceApiService(bridge, pin_hash=hash_pin("135790"), env={})
    status, payload = app.approve(new, {"readback_confirmed": True, "pin": "135790"})
    assert (status, payload["state"]) == (200, "executed"), payload
    assert fake.executed("QUICKBOOKS_SEND_INVOICE")[0]["arguments"]["send_to"] == \
        "accounts@juniper.example"
    # Nothing but reads and the one send: the customer record is never written.
    slugs = {c["url"].rsplit("/", 1)[-1] for c in fake.calls if "/tools/execute/" in c["url"]}
    assert slugs <= {"QUICKBOOKS_READ_INVOICE", "QUICKBOOKS_QUERY_INVOICES",
                     "QUICKBOOKS_QUERY_CUSTOMERS", "QUICKBOOKS_SEND_INVOICE"}


# -- the call, Slack and the app ------------------------------------------------------------------


def test_the_call_and_slack_know_a_payment_can_cover_several_invoices():
    for path in ("voice/mwp_voice/livekit_worker.py", "voice/mwp_voice/slack_chat.py"):
        text = (ROOT / path).read_text(encoding="utf-8")
        assert "one or more of their unpaid" in text and "1050, 1051" in text


def test_the_app_has_the_invoice_number_box():
    html = (ROOT / "ui" / "app" / "index.html").read_text(encoding="utf-8")
    for words in ("other: 'Another invoice number\\u2026', otherLabel: 'Invoice number'",
                  "fields.invoice_number = num;", "setNote('Type the invoice number.');",
                  "Their QuickBooks record isn\\u2019t changed.",
                  "invOther.setAttribute('aria-invalid', 'true');",
                  '.ds .mwp-edit__input[aria-invalid="true"]'):
        assert words in html
