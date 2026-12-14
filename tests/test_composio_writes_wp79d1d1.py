"""WP79d-1d-1: after an invoice went to a typed address, offer to save it.

The owner's decision (2026-12-12): after a successful send to an address
they typed, offer "Save this as the customer's billing email in
QuickBooks?", showing the customer, their current email and the new one.
It needs its own approval (with the PIN). Skipped, the record is unchanged.

WP79d-1d-1 builds the offer, the item, its card and read-back, and the
check before the claim. The customer change itself is WP79d-1d-2's: the
type has no entry in ``TOOLS``, so it is never offered or run, whatever
the switches say. Tests that walk the whole road add the entry themselves.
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
from test_composio_writes_wp79b import ALL, _item, _ok, _yes, call, fake  # noqa: E402,F401
from test_composio_writes_wp79d1b2 import CAFE, juniper  # noqa: E402,F401

TYPED = "accounts@juniper.example"
SWITCHED = ALL + ",quickbooks_customers"


@pytest.fixture()
def sent(juniper, monkeypatch):
    """Invoice 1050 emailed to a typed address, with the customer change
    able to run (as WP79d-1d-2 will make it)."""
    bridge, state, fake, service, old, rows = juniper
    monkeypatch.setenv(cw.FLAG, SWITCHED)
    monkeypatch.setitem(cw.TOOLS, cw.BILLING_EMAIL, ("QUICKBOOKS_WP79D1D2_TOOL", "x"))
    customer = dict(CAFE, SyncToken="3")
    fake.answers["QUICKBOOKS_QUERY_CUSTOMERS"] = _ok({"QueryResponse": {"Customer": [customer]}})
    status, out = service.revise(old, {"fields": {"send_to": TYPED}})
    assert status == 200, out
    new = out["new_id"]
    state.read_back(new)
    _yes(bridge, state, new)
    said = state.execute(new)
    return bridge, state, fake, service, new, customer, said


def _approve_in_app(bridge, action_id, monkeypatch):
    """The yes in the app, with the PIN (a spoken yes is for the item being read)."""
    from mwp_voice.pin_gate import PinGate, hash_pin
    from mwp_voice.workspace_api import WorkspaceApiService

    monkeypatch.setattr(bridge, "make_pin_gate", lambda h: PinGate(h, audit=bridge.note_pin_audit))
    pinned = WorkspaceApiService(bridge, pin_hash=hash_pin("135790"), env={})
    return pinned.approve(action_id, {"readback_confirmed": True, "pin": "135790"})


def _save(bridge, sent_id):
    action = bridge.propose_billing_email(sent_id)
    return action["id"], state_db.get_pending_action(bridge._config, action["id"])


def test_after_a_typed_send_the_offer_is_said_once_and_queues_nothing(sent):
    bridge, state, fake, _, sent_id, _, said = sent
    assert said.endswith(f"Sent. QuickBooks emailed invoice 1050 to {TYPED}. Save {TYPED} as "
                         "Juniper Cafe's billing email in QuickBooks? That needs its own yes. "
                         "If not, their record stays as it is.")
    assert [a for a in state_db.list_pending_actions(bridge._config)
            if a["type"] == cw.BILLING_EMAIL] == []                    # nothing unasked


def test_saving_it_is_its_own_item_showing_both_emails_with_the_pin(sent):
    bridge, state, fake, _, sent_id, _, _ = sent
    new, row = _save(bridge, sent_id)
    assert row["payload"] == {
        "account": "ca_quickbooks01", "customer_id": "10", "customer": "Juniper Cafe",
        "current_email": "owner@juniper.example", "proposed_email": TYPED, "sync_token": "3",
        "source_action_id": sent_id}
    item = _item(bridge, new)
    assert item.risk_level == "high"
    assert item.readback() == (
        "Change Juniper Cafe's billing email in QuickBooks from owner@juniper.example to "
        f"{TYPED}? New invoices, statements and receipts go there; old invoices keep theirs. "
        "Nothing is sent. Change it?")
    assert row["summary"] == "Change Juniper Cafe's billing email in QuickBooks"
    assert item.card["rows"] == [
        ["Customer", "Juniper Cafe"], ["Current email", "owner@juniper.example"],
        ["New email", TYPED],
        ["Applies to", "New invoices, statements and receipts for Juniper Cafe go to this "
                       "address; invoices already made keep theirs."],
        ["Sent to customer", "No"]]
    assert "edit" not in item.card                                     # nothing to change
    assert cw.readback_marks(cw.BILLING_EMAIL, row["payload"]) == (
        "Juniper Cafe", TYPED, "owner@juniper.example")


def test_it_is_offered_once_per_send(sent):
    bridge, *_ = sent
    sent_id = sent[4]
    assert bridge.billing_offer(sent_id)
    _save(bridge, sent_id)
    assert not bridge.billing_offer(sent_id)
    with pytest.raises(cw.WriteRefused, match="already waiting for your approval, or done"):
        bridge.propose_billing_email(sent_id)


def test_two_taps_at_once_queue_one_change(sent):
    import threading

    bridge, *_ = sent
    sent_id, results = sent[4], []

    def tap():
        try:
            results.append(bridge.propose_billing_email(sent_id)["id"])
        except cw.WriteRefused:
            results.append(None)

    taps = [threading.Thread(target=tap) for _ in range(4)]
    for t in taps:
        t.start()
    for t in taps:
        t.join()
    assert len([r for r in results if r]) == 1
    assert len([a for a in state_db.list_pending_actions(bridge._config)
                if a["type"] == cw.BILLING_EMAIL]) == 1


def test_an_error_checking_the_offer_never_fails_the_send(juniper, monkeypatch):
    bridge, state, fake, service, old, _ = juniper
    monkeypatch.setenv(cw.FLAG, SWITCHED)
    monkeypatch.setitem(cw.TOOLS, cw.BILLING_EMAIL, ("QUICKBOOKS_WP79D1D2_TOOL", "x"))

    def broken(*a, **k):
        raise RuntimeError("store unreadable")

    monkeypatch.setattr(bridge, "_billing_saves", broken)
    status, out = service.revise(old, {"fields": {"send_to": TYPED}})
    new = out["new_id"]
    state.read_back(new)
    _yes(bridge, state, new)
    assert state.execute(new).endswith(f"emailed invoice 1050 to {TYPED}.")   # sent, no offer
    assert not bridge.billing_offer(new)


def test_an_invoice_now_on_another_customer_is_refused(sent, juniper):
    bridge, state, fake, _, sent_id, _, _ = sent
    rows = juniper[5]
    for r in rows:
        r["CustomerRef"] = {"value": "10", "name": "Acme Corp"}
    with pytest.raises(cw.WriteRefused, match="belongs to Acme Corp in QuickBooks now"):
        bridge.propose_billing_email(sent_id)
    assert [a for a in state_db.list_pending_actions(bridge._config)
            if a["type"] == cw.BILLING_EMAIL] == []


def test_a_rejected_save_can_be_asked_again(sent):
    bridge, state, fake, service, sent_id, _, _ = sent
    new, _ = _save(bridge, sent_id)
    assert service.reject(new)[0] == 200
    assert bridge.billing_offer(sent_id)


def test_the_customer_moved_after_the_read_back_stops_it(sent, monkeypatch):
    bridge, state, fake, _, sent_id, customer, _ = sent
    new, _ = _save(bridge, sent_id)
    customer["SyncToken"] = "4"                    # changed in QuickBooks since
    status, out = _approve_in_app(bridge, new, monkeypatch)
    assert status == 200 and not out["execution"]["ok"]
    assert out["execution"]["message"].startswith(
        "Juniper Cafe changed in QuickBooks since I read this back. Ask me again.")
    assert fake.executed("QUICKBOOKS_WP79D1D2_TOOL") == []


def test_until_1d2_nothing_ever_writes_the_customer(sent, monkeypatch):
    bridge, state, fake, _, sent_id, _, _ = sent
    new, _ = _save(bridge, sent_id)
    status, out = _approve_in_app(bridge, new, monkeypatch)   # the check passes
    assert status == 200 and not out["execution"]["ok"]
    assert "Nothing was changed." in out["execution"]["message"]
    assert fake.executed("QUICKBOOKS_WP79D1D2_TOOL") == []


def test_dark_without_its_tool_whatever_the_switch_says(juniper, monkeypatch):
    bridge, state, fake, service, old, _ = juniper
    monkeypatch.setenv(cw.FLAG, SWITCHED)
    assert cw.BILLING_EMAIL not in cw.TOOLS
    assert not cw.type_on(cw.BILLING_EMAIL)
    assert cw.BILLING_EMAIL not in cw.offered(bridge._root)
    status, out = service.revise(old, {"fields": {"send_to": TYPED}})
    new = out["new_id"]
    state.read_back(new)
    _yes(bridge, state, new)
    assert state.execute(new).endswith(f"emailed invoice 1050 to {TYPED}.")   # no offer
    with pytest.raises(cw.WriteRefused, match="can't change QuickBooks customers here yet"):
        bridge.propose_billing_email(new)
    payload = {"account": "ca_quickbooks01", "customer_id": "10", "customer": "Juniper Cafe",
               "current_email": "", "proposed_email": TYPED, "sync_token": "3",
               "source_action_id": new}
    writer = cw.AppWriter(bridge._root, bridge._config)
    assert writer.check({"type": cw.BILLING_EMAIL, "payload": payload}) == (
        "Changing QuickBooks customers isn't on yet. Nothing was changed.")


def test_only_a_sent_typed_invoice_email_can_be_saved(juniper, monkeypatch):
    bridge, state, fake, service, old, _ = juniper
    monkeypatch.setenv(cw.FLAG, SWITCHED)
    monkeypatch.setitem(cw.TOOLS, cw.BILLING_EMAIL, ("QUICKBOOKS_WP79D1D2_TOOL", "x"))
    with pytest.raises(cw.WriteRefused, match="I can only save an address you typed"):
        bridge.propose_billing_email(old)                      # on the record
    status, out = service.revise(old, {"fields": {"send_to": TYPED}})
    with pytest.raises(cw.WriteRefused, match="hasn't gone out"):
        bridge.propose_billing_email(out["new_id"])            # not sent yet
    with pytest.raises(cw.WriteRefused, match="can't find that invoice email"):
        bridge.propose_billing_email("no-such-id")
    assert not bridge.billing_offer(old)


def test_the_same_address_already_on_the_customer_changes_nothing(sent):
    bridge, state, fake, _, sent_id, customer, _ = sent
    customer["PrimaryEmailAddr"] = {"Address": TYPED.upper()}
    with pytest.raises(cw.WriteRefused, match="is already Juniper Cafe's email in QuickBooks"):
        bridge.propose_billing_email(sent_id)


def test_a_customer_with_no_email_reads_back_plainly(sent):
    bridge, state, fake, _, sent_id, customer, _ = sent
    customer.pop("PrimaryEmailAddr")
    new, _ = _save(bridge, sent_id)
    item = _item(bridge, new)
    assert item.readback() == (
        f"Add {TYPED} as Juniper Cafe's billing email in QuickBooks? They have none today. "
        "New invoices, statements and receipts go there; old invoices keep theirs. Nothing is "
        "sent. Add it?")
    assert ["Current email", "none in QuickBooks"] in item.card["rows"]


GOOD = {"account": "ca_quickbooks01", "customer_id": "10", "customer": "Juniper Cafe",
        "current_email": "owner@juniper.example", "proposed_email": TYPED, "sync_token": "3",
        "source_action_id": "act-1"}


@pytest.mark.parametrize("change", [
    {"proposed_email": "not an email"}, {"current_email": "nope"},
    {"proposed_email": "owner@juniper.example"},                 # changes nothing
    {"customer_id": "10; DROP"}, {"customer": ""}, {"sync_token": "x"},
    {"source_action_id": "a b"}, {"extra": "1"},
])
def test_a_save_in_another_shape_never_runs(change):
    assert cw.payload_problem(cw.BILLING_EMAIL, GOOD) is None
    assert cw.payload_problem(cw.BILLING_EMAIL, dict(GOOD, **change)) is not None


def test_the_app_approve_says_offer_and_the_button_queues_it(juniper, monkeypatch):
    from mwp_voice.pin_gate import PinGate, hash_pin
    from mwp_voice.workspace_api import WorkspaceApiService

    bridge, state, fake, service, old, _ = juniper
    monkeypatch.setenv(cw.FLAG, SWITCHED)
    monkeypatch.setitem(cw.TOOLS, cw.BILLING_EMAIL, ("QUICKBOOKS_WP79D1D2_TOOL", "x"))
    fake.answers["QUICKBOOKS_QUERY_CUSTOMERS"] = _ok({"QueryResponse": {"Customer": [
        dict(CAFE, SyncToken="3")]}})
    status, out = service.revise(old, {"fields": {"send_to": TYPED}})
    new = out["new_id"]
    monkeypatch.setattr(bridge, "make_pin_gate", lambda h: PinGate(h, audit=bridge.note_pin_audit))
    pinned = WorkspaceApiService(bridge, pin_hash=hash_pin("135790"), env={})
    status, out = pinned.approve(new, {"readback_confirmed": True, "pin": "135790"})
    assert status == 200 and out["state"] == "executed" and out["offer"] == "billing_email"
    status, out = pinned.save_email(new)
    assert status == 200 and out["new_id"]
    assert _item(bridge, out["new_id"]).risk_level == "high"
    status, again = pinned.save_email(new)
    assert status == 409 and again["message"] == (
        "Nothing was queued: that change is already waiting for your approval, or done.")


def test_the_web_and_worker_roads_carry_save_email():
    import serve_web
    from mwp_voice.workspace_api import _ACTION_ROUTE
    from web_auth import WORKER_APPROVE_TIMEOUT_SECONDS, AuthService, WorkerApiClient, \
        WorkerApiMapping

    assert serve_web._QUEUE_ACTION.match("/api/queue/a1/save_email").group(2) == "save_email"
    assert _ACTION_ROUTE.match("/internal/queue/a1/save_email").group(2) == "save_email"
    sent = []

    def http(method, url, token, body, timeout):
        sent.append((method, url, body, timeout))
        return 200, {"id": "a 1", "new_id": "b2"}

    client = WorkerApiClient(WorkerApiMapping("https://worker.example", "tok"), http_json=http)
    assert client.save_email("a 1") == (200, {"id": "a 1", "new_id": "b2"})
    assert sent == [("POST", "https://worker.example/internal/queue/a%201/save_email", {},
                     WORKER_APPROVE_TIMEOUT_SECONDS)]

    class Service:
        def _queue_action(self, owner_id, call):
            return call(client)

    assert AuthService.save_email_for(Service(), "owner", "a 1")[0] == 200


def test_the_call_and_slack_take_only_the_sent_items_id():
    from mwp_voice.free_conversation import FreeCallState
    from mwp_voice.slack_chat import SLACK_TOOLS, _PROPOSALS

    spec = SLACK_TOOLS["propose_billing_email"]["parameters"]
    assert set(spec["properties"]) == {"action_id"}          # never an address
    assert "propose_billing_email" in _PROPOSALS
    assert hasattr(FreeCallState, "propose_billing_email")
    text = (ROOT / "voice" / "mwp_voice" / "livekit_worker.py").read_text(encoding="utf-8")
    assert "async def propose_billing_email(self, action_id: str) -> str:" in text
    assert "If the owner says no or moves on, don't call it and don't ask again." in text


def test_the_app_has_the_offer_button_and_the_cards_words():
    html = (ROOT / "ui" / "app" / "index.html").read_text(encoding="utf-8")
    for words in ("'Save as billing email'", "path: 'save_email'",  # WP79d-2b-2: one OFFERS table
                  "o.offer && !o.refused ? 'Not now' : 'Dismiss'",
                  "o.offer ? 'mwp-panel' : 'mwp-panel mwp-panel--attention'",
                  "save.setAttribute('aria-describedby', metaId);",
                  "busy(!!o.pending);", "if (res.status === 401){",
                  "WorkPal couldn\\u2019t confirm that just now. Check your queue before trying again.",
                  ".ds [data-outcome] .mwp-btn { min-height: 44px; }",
                  "if (res.data.offer === 'billing_email' || res.data.offer === 'booking_link'){",
                  "'quickbooks.customer_email': { approve: 'Approve and save email'"):
        assert words in html


def test_registered_with_the_pin_and_the_guardrail():
    import action_risk
    import workspace_guardrails

    assert cw.BILLING_EMAIL in action_risk.HIGH_RISK_TYPES
    assert cw.BILLING_EMAIL in workspace_guardrails.WRITE_ACTIONS
    assert cw.BILLING_EMAIL in workspace_guardrails.DESTRUCTIVE_ACTIONS
    assert state_db.final_on_failure(cw.BILLING_EMAIL)
