"""WP79d-1c-3a: the owner's message on an existing QuickBooks invoice.

QuickBooks invoices carry one message to the customer (``CustomerMemo``)
and no private note (RoseDen's sandbox probe, 2026-12-12). So this is a
message the customer sees on the invoice: high risk, the PIN, its own
switch (``quickbooks_messages``). The read-back speaks the whole message,
what it replaces, and whether the invoice was already emailed. Before the
claim the invoice is read again: unpaid, the same version, the same
message, or it stops. The call is a sparse update of that message only.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "tests", ROOT / "shared" / "scripts", ROOT / "voice"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import composio_writes as cw  # noqa: E402
import state_db  # noqa: E402
from test_composio_writes_wp79b import (  # noqa: E402,F401 - shared fixtures
    ALL, INVOICES, _item, _ok, _yes, call, fake)
from test_composio_writes_wp79d1b2 import _route  # noqa: E402

SWITCHED = ALL + ",quickbooks_messages"
SAID = "Thanks for the quick turnaround. Card payments are fine."
TOOL = "QUICKBOOKS_UPDATE_SPARSE_INVOICE"


@pytest.fixture()
def qb(call, monkeypatch):
    """Juniper Cafe's two unpaid invoices, read fresh by id, the message on."""
    bridge, state, fake = call
    monkeypatch.setenv(cw.FLAG, SWITCHED)
    rows = [dict(r, SyncToken="3", EmailStatus="NotSet")
            for r in INVOICES["QueryResponse"]["Invoice"]]

    def by_id(args):
        row = next(r for r in rows if r["Id"] == args["invoice_id"])
        return _ok({"Invoice": row, "time": "2026-12-12T10:00:00Z"})

    _route(fake, "QUICKBOOKS_READ_INVOICE", by_id)
    fake.answers[TOOL] = _ok({"Id": "56", "SyncToken": "4"})
    return bridge, state, fake, {r["Id"]: r for r in rows}


def _queue(bridge, text=SAID, number="1050"):
    action = bridge.propose_invoice_message("Juniper", text, number)
    return action["id"], state_db.get_pending_action(bridge._config, action["id"])


def _run(bridge, state, action_id):
    state.read_back(action_id)
    _yes(bridge, state, action_id)
    return state.execute(action_id)


def test_dark_until_its_own_switch_even_with_quickbooks_records_on(call, monkeypatch):
    bridge, state, fake = call
    monkeypatch.setenv(cw.FLAG, ALL + ",quickbooks_records")
    assert not cw.type_on(cw.INVOICE_MESSAGE)
    assert cw.INVOICE_MESSAGE not in cw.offered(bridge._root)
    with pytest.raises(cw.WriteRefused, match="can't put messages on QuickBooks invoices"):
        bridge.propose_invoice_message("Juniper", SAID, "1050")
    monkeypatch.setenv(cw.FLAG, SWITCHED)
    assert cw.type_on(cw.INVOICE_MESSAGE)


def test_the_item_reads_back_the_whole_message_with_the_pin(qb):
    bridge, state, fake, rows = qb
    new, row = _queue(bridge)
    assert row["payload"] == {
        "account": "ca_quickbooks01", "invoice_id": "56", "number": "1050",
        "customer": "Juniper Cafe", "balance": "300", "currency": "USD", "sync_token": "3",
        "current_message": "", "message": SAID, "emailed": False}
    assert row["summary"] == "Add a message for Juniper Cafe on invoice 1050 in QuickBooks"
    item = _item(bridge, new)
    assert item.risk_level == "high"
    assert item.readback() == (
        f"Invoice 1050 for Juniper Cafe. Juniper Cafe will see this message on it: \"{SAID}\". "
        "They'll see it when the invoice is sent. I won't email them now. Put it on?")
    assert item.card["rows"] == [
        ["Invoice", "Invoice 1050 for Juniper Cafe"], ["New message", SAID],
        ["Current message", "none"], ["Who sees it", "Juniper Cafe, on the invoice"],
        ["Sends an email", "No"]]
    assert "edit" not in item.card
    mid = len(SAID) // 2
    assert cw.readback_marks(cw.INVOICE_MESSAGE, row["payload"]) == (
        "1050", "Juniper Cafe", SAID[:40].strip(), SAID[mid - 20:mid + 20].strip(),
        SAID[-40:].strip())


def test_it_says_what_it_replaces_and_that_an_emailed_invoice_shows_it_at_once(qb):
    bridge, state, fake, rows = qb
    rows["56"]["CustomerMemo"] = {"value": "Thank you for your business."}
    rows["56"]["EmailStatus"] = "EmailSent"
    new, _ = _queue(bridge)
    text = _item(bridge, new).readback()
    assert 'It replaces: "Thank you for your business.".' in text
    assert ("They already got this invoice by email, so they can see the change from their "
            "link right away. I won't email them. Put it on?") in text
    assert cw.undo_line(cw.INVOICE_MESSAGE, _row(bridge, new)["payload"]).startswith(
        "ask me to put the old message back")


def _row(bridge, action_id):
    return state_db.get_pending_action(bridge._config, action_id)


def test_after_the_yes_only_the_message_changes_on_that_version(qb):
    bridge, state, fake, rows = qb
    new, _ = _queue(bridge)
    said = _run(bridge, state, new)
    assert said.endswith("Done. Invoice 1050 for Juniper Cafe shows your message now.")
    [sent] = fake.executed(TOOL)
    assert sent["arguments"] == {"invoice": {"Id": "56", "SyncToken": "3", "sparse": True,
                                             "CustomerMemo": {"value": SAID}}}
    assert fake.executed("QUICKBOOKS_SEND_INVOICE") == []            # nothing is emailed


@pytest.mark.parametrize("change, said", [
    ({"SyncToken": "4"}, "Invoice 1050 changed in QuickBooks since I read this back."),
    ({"CustomerMemo": {"value": "Someone else's words"}},
     "Invoice 1050 changed in QuickBooks since I read this back."),
    ({"Balance": 0}, "Invoice 1050 is paid now, so I left it as it is."),
])
def test_a_change_in_quickbooks_after_the_read_back_stops_it(qb, change, said):
    bridge, state, fake, rows = qb
    new, _ = _queue(bridge)
    rows["56"].update(change)
    assert said in _run(bridge, state, new)
    assert fake.executed(TOOL) == []


def test_an_answer_that_never_came_is_checked_not_retried(qb):
    bridge, state, fake, rows = qb
    fake.answers[TOOL] = TimeoutError("read timed out")
    new, _ = _queue(bridge)
    said = _run(bridge, state, new)
    assert "I couldn't confirm the message was saved." in said
    assert _row(bridge, new)["state"] == "failed"                    # final: it may have landed
    assert state_db.final_on_failure(cw.INVOICE_MESSAGE)


@pytest.mark.parametrize("text, words", [
    ("", "what should the message on the invoice say"),
    ("x" * 1001, "QuickBooks takes 1000"),
])
def test_an_empty_or_too_long_message_is_refused(qb, text, words):
    bridge, *_ = qb
    with pytest.raises(cw.WriteRefused, match=words):
        bridge.propose_invoice_message("Juniper", text, "1050")


def test_the_same_message_or_a_paid_invoice_is_refused(qb):
    bridge, state, fake, rows = qb
    rows["56"]["CustomerMemo"] = {"value": SAID}
    with pytest.raises(cw.WriteRefused, match="already says that"):
        bridge.propose_invoice_message("Juniper", SAID, "1050")
    rows["56"]["Balance"] = 0
    with pytest.raises(cw.WriteRefused, match="paid now"):
        bridge.propose_invoice_message("Juniper", "Something new", "1050")


def test_two_unpaid_invoices_need_the_number(qb):
    bridge, *_ = qb
    with pytest.raises(cw.WriteRefused, match="more than one unpaid invoice"):
        bridge.propose_invoice_message("Juniper", SAID)


GOOD = {"account": "ca_quickbooks01", "invoice_id": "56", "number": "1050",
        "customer": "Juniper Cafe", "balance": "300", "currency": "USD", "sync_token": "3",
        "current_message": "", "message": SAID, "emailed": False}


def test_a_long_old_message_is_on_the_card_not_read_aloud(qb):
    bridge, state, fake, rows = qb
    old = "Payment terms: net 30. " * 8
    rows["56"]["CustomerMemo"] = {"value": old}
    new, _ = _queue(bridge)
    text = _item(bridge, new).readback()
    assert "It replaces the message on it now." in text and "net 30" not in text
    assert ["Current message", old.strip()] in _item(bridge, new).card["rows"]


def test_line_breaks_are_kept_so_the_old_message_can_go_back_as_it_was(qb):
    bridge, state, fake, rows = qb
    rows["56"]["CustomerMemo"] = {"value": "Thank you!\r\nPayment terms: net 30"}
    new, row = _queue(bridge, "Thanks again.\n  Card is fine  ")
    assert row["payload"]["current_message"] == "Thank you!\nPayment terms: net 30"
    assert row["payload"]["message"] == "Thanks again.\nCard is fine"
    _run(bridge, state, new)
    [sent] = fake.executed(TOOL)
    assert sent["arguments"]["invoice"]["CustomerMemo"] == {"value": "Thanks again.\nCard is fine"}


def test_switched_off_or_reconnected_after_the_yes_it_never_runs(qb, monkeypatch):
    bridge, state, fake, rows = qb
    new, row = _queue(bridge)
    writer = cw.AppWriter(bridge._root, bridge._config)
    action = {"type": cw.INVOICE_MESSAGE, "payload": row["payload"]}
    monkeypatch.setenv(cw.FLAG, ALL + ",quickbooks_records")
    assert writer.check(action) == "Changes in QuickBooks are switched off right now."
    monkeypatch.setenv(cw.FLAG, SWITCHED)
    moved = {**row["payload"], "account": "ca_quickbooks99"}
    assert writer.check({"type": cw.INVOICE_MESSAGE, "payload": moved}) == (
        "QuickBooks was reconnected since you approved this. Ask me again.")
    assert fake.executed(TOOL) == []


@pytest.mark.parametrize("change", [
    {"message": ""}, {"message": "x" * 1001}, {"message": "tab\there"},
    {"message": " padded "}, {"current_message": "bell\a"},
    {"current_message": SAID},                                     # changes nothing
    {"invoice_id": "56; DROP"}, {"sync_token": "x"}, {"emailed": "no"}, {"balance": "lots"},
    {"extra": "1"},
])
def test_a_message_in_another_shape_never_runs(change):
    assert cw.payload_problem(cw.INVOICE_MESSAGE, GOOD) is None
    assert cw.payload_problem(cw.INVOICE_MESSAGE, {**GOOD, **change}) is not None


def test_registered_with_the_pin_the_guardrail_and_its_own_switch():
    import action_risk
    import workspace_guardrails

    assert cw.INVOICE_MESSAGE in action_risk.HIGH_RISK_TYPES
    assert cw.INVOICE_MESSAGE in workspace_guardrails.WRITE_ACTIONS
    assert cw.INVOICE_MESSAGE in workspace_guardrails.DESTRUCTIVE_ACTIONS
    assert cw.OWN_SWITCH[cw.INVOICE_MESSAGE] == "quickbooks_messages"
    assert cw.TOOLS[cw.INVOICE_MESSAGE] == (TOOL, "20261207_00")


def test_the_call_slack_and_app_carry_it():
    from mwp_voice.free_conversation import FreeCallState
    from mwp_voice.slack_chat import SLACK_TOOLS, _PROPOSALS

    spec = SLACK_TOOLS["propose_invoice_message"]["parameters"]
    assert set(spec["properties"]) == {"customer", "message", "invoice_number"}
    assert "propose_invoice_message" in _PROPOSALS
    assert hasattr(FreeCallState, "propose_invoice_message")
    worker = (ROOT / "voice" / "mwp_voice" / "livekit_worker.py").read_text(encoding="utf-8")
    assert "async def propose_invoice_message(self, customer: str, message: str" in worker
    html = (ROOT / "ui" / "app" / "index.html").read_text(encoding="utf-8")
    assert "'quickbooks.invoice_message': { approve: 'Approve and add message'" in html
