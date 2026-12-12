"""WP79d-1b-2: another invoice or another address on the invoice email card.

The waiting ``quickbooks.send_invoice`` item has an Edit form in the app:
- **Invoice:** only the same customer's unpaid invoices, read fresh from
  QuickBooks when Edit opens. The customer is the old invoice's, read fresh,
  never one the form names.
- **Send to:** an address on the customer's record (the invoice's billing
  email, the customer's own email), or one the owner types. Whether it's on
  the record is worked out on the server from a fresh read. A typed one
  says so in the read-back and on the card, and isn't compared before the
  claim (it is the owner's own choice, approved with the PIN).
Items queued in the WP79d-1a shape still run.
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
from test_composio_writes_wp79b import (  # noqa: E402,F401 - shared fixtures
    INVOICES, _item, _ok, _one_invoice, _yes, call, fake)

JUNIPER_1050 = INVOICES["QueryResponse"]["Invoice"][1]
JUNIPER_1051 = INVOICES["QueryResponse"]["Invoice"][2]
CAFE = {"Id": "10", "DisplayName": "Juniper Cafe", "Active": True,
        "PrimaryEmailAddr": {"Address": "owner@juniper.example"}}


def _invoice_by_id(rows):
    """READ_INVOICE answers for the invoice id asked."""
    def answer(args):
        row = next(r for r in rows if r["Id"] == args["invoice_id"])
        return _ok({"Invoice": row, "time": "2026-12-12T10:00:00Z"})
    return answer


def _route(fake, slug, answer):
    before = fake.request

    def request(method, url, *, json_body=None, **kw):
        if url.endswith("/tools/execute/" + slug):
            fake.calls.append({"method": method, "url": url, "json": json_body})
            return answer(json_body["arguments"])
        return before(method, url, json_body=json_body, **kw)

    fake.request = request


@pytest.fixture()
def juniper(call):
    """A waiting invoice email for Juniper Cafe's invoice 1050."""
    from mwp_voice.workspace_api import WorkspaceApiService

    bridge, state, fake = call
    rows = [dict(JUNIPER_1050, BillEmail={"Address": "cafe@example.com"}),
            dict(JUNIPER_1051, BillEmail={"Address": "cafe@example.com"}),
            dict(INVOICES["QueryResponse"]["Invoice"][0])]          # Acme's, not theirs
    _route(fake, "QUICKBOOKS_READ_INVOICE", _invoice_by_id(rows))
    fake.answers["QUICKBOOKS_QUERY_CUSTOMERS"] = _ok({"QueryResponse": {"Customer": [CAFE]}})
    state.propose_invoice_send("Juniper", "1050")
    old = state.pending_readback_id
    return bridge, state, fake, WorkspaceApiService(bridge), old, rows


# -- the pick lists ---------------------------------------------------------------------------


def test_the_pick_lists_hold_only_this_customers_unpaid_invoices_and_addresses(juniper):
    bridge, state, fake, service, old, _ = juniper
    item = _item(bridge, old)
    assert item.card["edit"] == {"invoice": "56", "send_to": "cafe@example.com",
                                 "invoice_number": ""}
    assert item.card["edit_labels"] == {"invoice": "1050 · $300 · due Dec 20"}
    status, out = service.edit_options(old)
    assert status == 200
    assert out["options"] == {
        "customer": "Juniper Cafe",
        "invoice": [{"value": "56", "label": "1050 · $300 · due Dec 20"},
                    {"value": "57", "label": "1051 · $80 · due Dec 22"}],
        "send_to": ["cafe@example.com", "owner@juniper.example"]}
    asked = fake.executed("QUICKBOOKS_QUERY_INVOICES")[-1]["arguments"]["query"]
    assert asked == ("SELECT * FROM Invoice WHERE CustomerRef = '10' AND Balance > '0' "
                     "ORDERBY TxnDate DESC MAXRESULTS 1000")      # newest first (WP79d-1c)
    assert fake.executed("QUICKBOOKS_SEND_INVOICE") == []         # reading only


def test_options_are_only_for_a_waiting_item(juniper):
    bridge, state, fake, service, old, _ = juniper
    _yes(bridge, state, old)
    status, out = service.edit_options(old)
    assert (status, out["error"], out["state"]) == (409, "not_waiting", "approved")
    assert service.edit_options("nope")[0] == 404


def test_options_are_refused_with_the_apps_changes_switched_off(juniper, monkeypatch):
    bridge, state, fake, service, old, _ = juniper
    monkeypatch.setenv(cw.FLAG, "hubspot")
    status, out = service.edit_options(old)
    assert status == 409 and "switched off" in out["message"]
    assert bridge.action_state(old) == "requested"


def test_an_invoice_moved_to_another_customer_offers_nothing_and_changes_nothing(juniper):
    bridge, state, fake, service, old, rows = juniper
    rows[0]["CustomerRef"] = {"value": "11", "name": "Acme Corp"}
    status, out = service.edit_options(old)
    assert status == 409 and "on Acme Corp in QuickBooks now, not Juniper Cafe" in out["message"]
    status, out = service.revise(old, {"fields": {"invoice": "57", "send_to": ""}})
    assert status == 409 and "on Acme Corp in QuickBooks now" in out["message"]
    assert bridge.action_state(old) == "requested"


# -- another invoice --------------------------------------------------------------------------


def test_another_of_their_invoices_is_read_back_and_sent_after_the_pin(juniper, monkeypatch):
    from mwp_voice.pin_gate import PinGate, hash_pin
    from mwp_voice.workspace_api import WorkspaceApiService

    bridge, state, fake, service, old, _ = juniper
    status, out = service.revise(old, {"fields": {"invoice": "57"}})
    assert status == 200, out
    new = out["new_id"]
    item = _item(bridge, new)
    assert item.readback() == ("To confirm: QuickBooks will email invoice 1051 to "
                               "cafe@example.com: $80, due December 22. This one reaches your "
                               "customer.")
    assert item.risk_level == "high"
    monkeypatch.setattr(bridge, "make_pin_gate", lambda h: PinGate(h, audit=bridge.note_pin_audit))
    pinned = WorkspaceApiService(bridge, pin_hash=hash_pin("135790"), env={})
    ok = {"readback_confirmed": True}
    assert pinned.approve(new, ok)[1]["error"] == "pin_required"
    assert pinned.approve(new, {**ok, "pin": "135790"})[1]["state"] == "executed"
    [sent] = fake.executed("QUICKBOOKS_SEND_INVOICE")
    assert sent["arguments"] == {"invoice_id": "57", "send_to": "cafe@example.com"}


def test_another_customers_invoice_is_refused_and_the_original_kept(juniper):
    bridge, state, fake, service, old, _ = juniper
    status, out = service.revise(old, {"fields": {"invoice": "55"}})     # Acme's
    assert status == 409
    assert "that invoice isn't Juniper Cafe's. Pick one of theirs." in out["message"]
    assert bridge.action_state(old) == "requested"


def test_a_paid_invoice_cannot_be_picked(juniper):
    bridge, state, fake, service, old, rows = juniper
    rows[1]["Balance"] = 0
    status, out = service.revise(old, {"fields": {"invoice": "57"}})
    assert status == 409 and "Invoice 1051 is paid now. Pick another." in out["message"]


# -- another address --------------------------------------------------------------------------


def test_the_customers_own_email_is_on_record_and_checked_again_before_the_claim(juniper):
    bridge, state, fake, service, old, _ = juniper
    status, out = service.revise(old, {"fields": {"send_to": "owner@juniper.example"}})
    assert status == 200, out
    new = out["new_id"]
    row = __import__("state_db").get_pending_action(bridge._config, new)
    assert "on_record" not in row["payload"]                 # the WP79d-1a shape
    item = _item(bridge, new)
    assert "isn't on" not in item.readback()
    state.read_back(new)
    _yes(bridge, state, new)
    fake.answers["QUICKBOOKS_QUERY_CUSTOMERS"] = _ok({"QueryResponse": {"Customer": [
        dict(CAFE, PrimaryEmailAddr={"Address": "new@juniper.example"})]}})
    outcome = bridge.execute(new)
    assert outcome.message == ("Invoice 1050's billing email changed in QuickBooks since you "
                               "approved this. Ask me again. Nothing was sent.")
    assert fake.executed("QUICKBOOKS_SEND_INVOICE") == []


def test_a_typed_address_says_so_and_goes_there_after_the_yes(juniper):
    bridge, state, fake, service, old, rows = juniper
    status, out = service.revise(old, {"fields": {"send_to": "accounts@juniper.example"}})
    assert status == 200, out
    new = out["new_id"]
    row = __import__("state_db").get_pending_action(bridge._config, new)
    assert row["payload"]["on_record"] is False
    item = _item(bridge, new)
    assert ("QuickBooks will email invoice 1050 to accounts@juniper.example, an address "
            "that isn't on Juniper Cafe's record: $300") in item.readback()
    assert ["Check", "Not on Juniper Cafe's record. Check the spelling. Only this invoice goes "
                     "there. Their record isn't changed."] in item.card["rows"]
    state.read_back(new)
    _yes(bridge, state, new)
    rows[0]["BillEmail"] = {"Address": "changed@example.com"}   # not compared for a typed one
    assert state.execute(new).endswith(
        "Sent. QuickBooks emailed invoice 1050 to accounts@juniper.example.")
    [sent] = fake.executed("QUICKBOOKS_SEND_INVOICE")
    assert sent["arguments"] == {"invoice_id": "56", "send_to": "accounts@juniper.example"}


@pytest.mark.parametrize("fields,words", [
    ({"send_to": "accounts@"}, "that doesn't look like an email address."),
    ({"on_record": "true"}, "I didn't get the changes."),          # never from the form
    ({"invoice": "57; DROP"}, "I didn't get the invoice."),
])
def test_odd_edits_change_nothing(juniper, fields, words):
    bridge, state, fake, service, old, _ = juniper
    status, out = service.revise(old, {"fields": fields})
    assert status == 409 and words in out["message"]
    assert bridge.action_state(old) == "requested"


# -- the item's shapes ------------------------------------------------------------------------


def test_both_shapes_are_owned_and_only_false_marks_a_typed_address():
    old = {"account": "ca_quickbooks01", "invoice_id": "55", "number": "1042",
           "customer": "Acme Builders", "balance": "1200", "currency": "USD",
           "due": "2026-11-20", "send_to": "billing@example.com"}
    assert cw.owns(cw.SEND_INVOICE, old) and cw.payload_problem(cw.SEND_INVOICE, old) is None
    typed = dict(old, on_record=False)
    assert cw.owns(cw.SEND_INVOICE, typed) and cw.payload_problem(cw.SEND_INVOICE, typed) is None
    assert cw.payload_problem(cw.SEND_INVOICE, dict(old, on_record=True)) is not None
    assert not cw.owns(cw.SEND_INVOICE, dict(old, extra=1))


# -- the web road and the app -----------------------------------------------------------------


def test_the_web_road_carries_options():
    import serve_web
    from web_auth import WORKER_APPROVE_TIMEOUT_SECONDS, AuthService, WorkerApiClient, \
        WorkerApiMapping

    assert serve_web._QUEUE_ACTION.match("/api/queue/a1/options").group(2) == "options"
    sent = []

    def http(method, url, token, body, timeout):
        sent.append((method, url, body, timeout))
        return 200, {"id": "a 1", "options": {}}

    client = WorkerApiClient(WorkerApiMapping("https://worker.example", "tok"), http_json=http)
    assert client.edit_options("a 1") == (200, {"id": "a 1", "options": {}})
    assert sent == [("POST", "https://worker.example/internal/queue/a%201/options", {},
                     WORKER_APPROVE_TIMEOUT_SECONDS)]

    class Service:
        def _queue_action(self, owner_id, call):
            return call(client)

    assert AuthService.edit_options_for(Service(), "owner", "a 1")[0] == 200


def test_the_worker_route_takes_options():
    from mwp_voice.workspace_api import _ACTION_ROUTE

    assert _ACTION_ROUTE.match("/internal/queue/a1/options").group(2) == "options"


def test_the_app_has_the_pick_lists_and_the_typed_address_note():
    html = (ROOT / "ui" / "app" / "index.html").read_text(encoding="utf-8")
    for words in ("'quickbooks.send_invoice': [{ key: 'invoice', label: 'Invoice', type: 'select', other: ",
                  "Another address\\u2026", "/options'",
                  "\\u2019s record. Check the spelling. Only this invoice goes here, after "
                  "your PIN. Their QuickBooks record isn\\u2019t changed.",
                  "That doesn\\u2019t look like an email address.",
                  "\\u2019s unpaid invoices, newest first.",
                  # The current invoice is never switched quietly when the list loads.
                  "if (!found && kept && keep !== OTHER) inv.appendChild(kept);",
                  # Focus stays put when the list loads.
                  "showOther(to.value === OTHER, false)",
                  "Getting your unpaid invoices from QuickBooks\\u2026",
                  "You can still save with the ones shown, or tap Cancel, then Edit, to try again."):
        assert words in html
