"""WP79b: changes in the owner's connected apps, only after their yes.

Covers the three writes (an Outlook draft, a HubSpot deal change, QuickBooks
emailing an invoice again): each is planned in code from the owner's words
(the deal and invoice found by a read, never an id the model typed), queued,
read back in full, and run only after the yes through the one guarded path.
Before the claim the item is checked against the app again, and a failure
once Composio was called says "check", is final, and never runs twice.
The switch is per app.
"""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "tests", ROOT / "shared" / "scripts",
           ROOT / "skills" / "daily-briefing" / "scripts", ROOT / "voice"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import action_risk  # noqa: E402
import composio_apps as ca  # noqa: E402
import composio_bridge as cb  # noqa: E402
import composio_writes as cw  # noqa: E402
# WP79a-3: every app's auth config set, so an app's writes are on.
AUTHS = {a.auth_env: f"ac_{a.key}01" for a in ca.APPS.values()}
import state_db  # noqa: E402
import workspace_guardrails as wg  # noqa: E402

KEY = "ck_" + "test-key-never-shown"
TODAY = date(2026, 12, 4)
ALL = "outlook,hubspot,quickbooks"


def _deal(deal_id, name, amount="4000", stage="contractsent", close="2026-12-12T00:00:00Z"):
    return {"id": deal_id, "properties": {"dealname": name, "amount": amount, "dealstage": stage,
                                          "closedate": close, "deal_currency_code": "USD"}}


DEALS = {"results": [_deal("101", "Acme refit"), _deal("102", "Birch fit-out", "2500"),
                     _deal("103", "Cedar signage", None, stage="98765")], "total": 3}

INVOICES = {"QueryResponse": {"Invoice": [
    {"Id": "55", "DocNumber": "1042", "Balance": 1200, "DueDate": "2026-11-20",
     "CustomerRef": {"value": "9", "name": "Acme Builders"}, "CurrencyRef": {"value": "USD"},
     "BillEmail": {"Address": "billing@example.com"}},
    {"Id": "56", "DocNumber": "1050", "Balance": 300, "DueDate": "2026-12-20",
     "CustomerRef": {"value": "10", "name": "Juniper Cafe"}, "CurrencyRef": {"value": "USD"}},
    {"Id": "57", "DocNumber": "1051", "Balance": 80, "DueDate": "2026-12-22",
     "CustomerRef": {"value": "10", "name": "Juniper Cafe"}, "CurrencyRef": {"value": "USD"}},
], "startPosition": 1, "maxResults": 3}}


def _one_invoice(**changes):
    row = dict(INVOICES["QueryResponse"]["Invoice"][0], **changes)
    return {"Invoice": row, "time": "2026-12-04T10:00:00Z"}


class FakeComposio:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.toolkit = "hubspot"
        self.answers: dict[str, Any] = {}

    def request(self, method, url, *, params=None, json_body=None, data=None, headers=None,
                timeout=45):
        self.calls.append({"method": method, "url": url, "json": json_body})
        path = url.split("/api/v3.1", 1)[-1]
        if path == "/connected_accounts/link":
            return 201, {"redirect_url": "https://connect.composio.dev/link/lk_3",
                         "connected_account_id": f"ca_{self.toolkit}01"}
        if path.startswith("/connected_accounts/") and method == "GET":
            return 200, {"id": path.rsplit("/", 1)[1], "status": "ACTIVE", "user_id": "biz-1",
                         "toolkit": {"slug": self.toolkit}}
        if path.startswith("/connected_accounts/") and method == "DELETE":
            return 200, {}
        if path.startswith("/tools/execute/"):
            answer = self.answers.get(path.rsplit("/", 1)[1], (500, {}))
            if isinstance(answer, Exception):
                raise answer
            return answer
        return 404, {}

    def executed(self, slug: str | None = None) -> list[dict[str, Any]]:
        out = [dict(c["json"], slug=c["url"].rsplit("/", 1)[1]) for c in self.calls
               if "/tools/execute/" in c["url"]]
        return [c for c in out if slug is None or c["slug"] == slug]


def _ok(data):
    return 200, {"successful": True, "data": data, "error": None}


@pytest.fixture()
def fake(monkeypatch):
    f = FakeComposio()
    monkeypatch.setattr(cb, "_default_http", f)
    for k in ("MWP_HUB_READS", "MWP_ACTIVEPIECES_MCP_URL", "MWP_ACTIVEPIECES_MCP_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    for k, v in {ca.FLAG: "1", cb.KEY_ENV: KEY, cw.FLAG: ALL,
                 "MWP_COMPOSIO_AUTH_HUBSPOT": "ac_hubspot01",
                 "MWP_COMPOSIO_AUTH_OUTLOOK": "ac_outlook01",
                 "MWP_COMPOSIO_AUTH_QUICKBOOKS": "ac_quickbooks01"}.items():
        monkeypatch.setenv(k, v)
    f.answers.update({
        "HUBSPOT_SEARCH_DEALS": _ok(DEALS),
        "HUBSPOT_RETRIEVE_ALL_PIPELINES_FOR_SPECIFIED_OBJECT_TYPE": _ok({"results": [
            {"id": "default", "label": "Sales Pipeline", "stages": [
                {"id": sid, "label": label, "displayOrder": i}
                for i, (sid, label) in enumerate(cw.STAGES.items())]}]}),
        "QUICKBOOKS_QUERY_INVOICES": _ok(INVOICES),
        "QUICKBOOKS_READ_INVOICE": _ok(_one_invoice()),
        # WP79d-1b-2: the customer's own email is read when the address isn't
        # the invoice's billing email; none here.
        "QUICKBOOKS_QUERY_CUSTOMERS": _ok({"QueryResponse": {}}),
        "OUTLOOK_CREATE_DRAFT": _ok({"id": "AAMkDraft1"}),
        "HUBSPOT_UPDATE_DEAL": _ok({"id": "101", "properties": {}}),
        "QUICKBOOKS_SEND_INVOICE": _ok({"Invoice": {"Id": "55", "EmailStatus": "EmailSent"}}),
    })
    return f


def _connect(root: Path, fake, app: str) -> None:
    fake.toolkit = app
    out = ca.start_connection(root, app, "biz-1", "https://myworkpal.jobos.us/connect/app/callback")
    ca.finish_connection(root, app, "biz-1", f"ca_{app}01", out["state"])


@pytest.fixture()
def call(tmp_path, monkeypatch, fake):
    from mwp_voice.foundation_bridge import VoiceBridge
    from mwp_voice.free_conversation import FreeCallState

    monkeypatch.setenv("CHIEF_OF_STAFF_HERMES_HOME", str(tmp_path / "standin-home"))
    with VoiceBridge.sample(tmp_path / "ws") as bridge:
        for app in ("outlook", "hubspot", "quickbooks"):
            _connect(bridge.root, fake, app)
        yield bridge, FreeCallState(bridge, owner_name="Demo Owner"), fake


def _item(bridge, action_id):
    return next(i for i in bridge.queue_items() if i.action_id == action_id)


def _yes(bridge, state, action_id):
    item = _item(bridge, action_id)
    assert state.note_spoken(item.readback())
    bridge.gateway.confirm(action_id, "clear_yes", "owner")


# -- the switch and the registry --------------------------------------------------------------


def test_the_switch_is_per_app_and_needs_the_apps_switch(monkeypatch):
    env = {**AUTHS, ca.FLAG: "1", cw.FLAG: "hubspot, Outlook ,nope"}
    assert cw.apps_on(env) == {"hubspot", "outlook"}
    assert cw.apps_on({**AUTHS, ca.FLAG: "1", cw.FLAG: "1"}) == frozenset()   # "1" names no app
    assert cw.apps_on({cw.FLAG: ALL}) == frozenset()                  # apps switch off


def test_each_write_is_registered_explicitly():
    assert {t: action_risk.get_action_risk(t) for t in cw.WRITE_TYPES[:3]} == {
        "outlook.draft": "medium", "hubspot.deal_update": "medium",
        "quickbooks.send_invoice": "high"}
    for t in cw.WRITE_TYPES:
        assert t in wg.WRITE_ACTIONS and t in action_risk.ACTION_RISK_MAP
        assert state_db.final_on_failure(t)
    assert "outlook.draft" in wg.SAFE_WRITE_ACTIONS
    assert {"hubspot.deal_update", "quickbooks.send_invoice"} <= wg.DESTRUCTIVE_ACTIONS
    # Only these three tools ever run, each at the version it was written against.
    assert {k: v for k, v in cw.TOOLS.items() if k in cw.WRITE_TYPES[:3]} == {
        "outlook.draft": ("OUTLOOK_CREATE_DRAFT", "20261204_00"),
        "hubspot.deal_update": ("HUBSPOT_UPDATE_DEAL", "20261116_01"),
        "quickbooks.send_invoice": ("QUICKBOOKS_SEND_INVOICE", "20261120_00")}


def test_switched_off_nothing_is_offered_or_queued(call, monkeypatch):
    bridge, state, fake = call
    monkeypatch.setenv(cw.FLAG, "hubspot")
    assert bridge.app_writes() == ("hubspot.deal_update",)
    reply = state.propose_outlook_draft("dana@example.com", "Hi", "Hello there.")
    assert reply == "Nothing was queued. Tell the owner: I can't save Outlook drafts here yet."
    assert "I can't send QuickBooks invoices here yet." in state.propose_invoice_send("Acme")
    assert bridge.queue_items() == [] and fake.executed() == []


# -- Outlook: a draft -------------------------------------------------------------------------


def test_an_outlook_draft_reads_back_then_saves_after_the_yes(call):
    bridge, state, fake = call
    reply = state.propose_outlook_draft("dana@example.com", "Refit quote",
                                        "Hi Dana,\nThe quote is attached.\nAda")
    assert reply.startswith("Proposed, not done yet.")
    assert ("To confirm: I'll save a draft in your Outlook to dana@example.com, subject "
            "'Refit quote', saying: Hi Dana, The quote is attached. Ada It won't be sent.") in reply
    action_id = state.pending_readback_id
    item = _item(bridge, action_id)
    assert item.kind == "app" and item.risk_level == "medium"
    assert item.reversal == "delete the draft in Outlook."
    assert fake.executed() == []                      # nothing saved before the yes
    assert not state.note_spoken("I'll save a draft to dana@example.com about the refit.")
    _yes(bridge, state, action_id)
    done = state.execute(action_id)
    assert done.endswith("Saved in your Outlook drafts. It hasn't been sent. Send it from "
                         "Outlook when you're ready.")
    [sent] = fake.executed("OUTLOOK_CREATE_DRAFT")
    assert sent["arguments"] == {"to_recipients": ["dana@example.com"], "subject": "Refit quote",
                                 "body": "Hi Dana,\nThe quote is attached.\nAda", "is_html": False}
    assert sent["connected_account_id"] == "ca_outlook01" and sent["version"] == "20261204_00"
    assert bridge.action_state(action_id) == "executed"


@pytest.mark.parametrize("to,words", [
    ("dana", "one exact email address"), ("a@b.example, c@d.example", "one exact email address")])
def test_a_draft_needs_one_exact_address(call, to, words):
    _, state, _ = call
    assert words in state.propose_outlook_draft(to, "Hi", "Hello")


# -- HubSpot: a deal's stage, amount or close date ----------------------------------------------


def test_a_deal_change_is_found_by_name_read_back_and_run_after_the_yes(call):
    bridge, state, fake = call
    reply = state.propose_deal_update("acme refit", stage="Closed won", amount="$4,500")
    assert ("To confirm: I'll change the Acme refit deal in HubSpot: stage from Contract sent to "
            "Closed won, amount from $4,000 to $4,500.") in reply
    action_id = state.pending_readback_id
    item = _item(bridge, action_id)
    assert item.card["rows"] == [["HubSpot deal", "Acme refit"],
                                 ["Stage", "from Contract sent to Closed won"],
                                 ["Amount", "from $4,000 to $4,500"]]
    assert item.reversal == ("set the stage back to Contract sent, the amount back to "
                             "$4,000 in HubSpot.")
    assert fake.executed("HUBSPOT_UPDATE_DEAL") == []
    _yes(bridge, state, action_id)
    assert state.execute(action_id).endswith("Done. The Acme refit deal is updated in HubSpot.")
    [sent] = fake.executed("HUBSPOT_UPDATE_DEAL")
    assert sent["arguments"] == {"dealId": "101",
                                 "properties": {"dealstage": "closedwon", "amount": "4500"}}


def test_a_stage_only_change_says_the_new_stage(call):
    bridge, state, fake = call
    state.propose_deal_update("Birch fit-out", stage="won")
    action_id = state.pending_readback_id
    _yes(bridge, state, action_id)
    assert state.execute(action_id).endswith("Done. Birch fit-out is now Closed won in HubSpot.")


@pytest.mark.parametrize("deal,kwargs,words", [
    ("Zebra", {"stage": "won"}, "no open deal in HubSpot has that name."),
    ("fit", {"stage": "won"}, None),
    ("Acme refit", {}, "what should change"),
    ("Acme refit", {"stage": "Signed"}, "isn't one of the stages there"),
    ("Acme refit", {"amount": "lots"}, "didn't catch the amount"),
    ("Acme refit", {"amount": "4000"}, "already has those values"),
    ("Acme refit", {"close_date": "2026-12-12"}, "already has those values"),
    ("Acme refit", {"close_date": "next week"}, "close date as a date"),
])
def test_refused_deal_changes_queue_nothing(call, deal, kwargs, words):
    bridge, state, fake = call
    if words is None:   # "fit" names one deal only
        fake.answers["HUBSPOT_SEARCH_DEALS"] = _ok({"results": [
            _deal("101", "Acme kitchen"), _deal("104", "Birch fit-out"), _deal("105", "Fit-out two")]})
        words = "more than one open deal matches: Birch fit-out; Fit-out two. Which one?"
    reply = state.propose_deal_update(deal, **kwargs)
    assert reply.startswith("Nothing was queued.") and words in reply
    assert bridge.queue_items() == []


def test_a_deal_changed_since_the_yes_is_refused_before_the_claim(call):
    bridge, state, fake = call
    state.propose_deal_update("Acme refit", stage="Closed won")
    action_id = state.pending_readback_id
    _yes(bridge, state, action_id)
    fake.answers["HUBSPOT_SEARCH_DEALS"] = _ok({"results": [
        _deal("101", "Acme refit", stage="decisionmakerboughtin")]})
    outcome = bridge.execute(action_id)
    assert (outcome.ok, outcome.stage) == (False, "invalid")
    assert outcome.message == ("The Acme refit deal changed in HubSpot since you approved this. "
                               "Ask me again. Nothing was changed.")
    assert fake.executed("HUBSPOT_UPDATE_DEAL") == []
    assert bridge.action_state(action_id) == "approved"    # never claimed
    # The re-check asks for that one deal by id.
    recheck = fake.executed("HUBSPOT_SEARCH_DEALS")[-1]["arguments"]
    assert recheck["filterGroups"][0]["filters"] == [
        {"propertyName": "hs_object_id", "operator": "EQ", "value": "101"}]


# -- QuickBooks: an unpaid invoice emailed again ----------------------------------------------


def test_an_invoice_is_read_back_with_its_address_and_sent_after_the_yes(call):
    bridge, state, fake = call
    reply = state.propose_invoice_send("acme")
    assert ("To confirm: QuickBooks will email invoice 1042 to billing@example.com: "
            "$1,200, due November 20. This one reaches your customer.") in reply
    action_id = state.pending_readback_id
    item = _item(bridge, action_id)
    assert item.risk_level == "high"                      # the PIN applies
    assert item.reversal == "can't be unsent once it goes."
    assert fake.executed("QUICKBOOKS_SEND_INVOICE") == []
    _yes(bridge, state, action_id)
    assert state.execute(action_id).endswith(
        "Sent. QuickBooks emailed invoice 1042 to billing@example.com.")
    [sent] = fake.executed("QUICKBOOKS_SEND_INVOICE")
    # Sent to exactly the address that was read back, never QuickBooks' later choice.
    assert sent["arguments"] == {"invoice_id": "55", "send_to": "billing@example.com"}


def test_more_than_one_unpaid_invoice_asks_which(call):
    bridge, state, fake = call
    reply = state.propose_invoice_send("Juniper")
    assert ("they have more than one unpaid invoice: invoice 1050, $300, due December 20; "
            "invoice 1051, $80, due December 22. Which one?") in reply
    assert bridge.queue_items() == []
    fake.answers["QUICKBOOKS_READ_INVOICE"] = _ok(_one_invoice(
        Id="57", DocNumber="1051", Balance=80, BillEmail={"Address": "cafe@example.com"}))
    assert "invoice 1051 to cafe@example.com" in state.propose_invoice_send("Juniper", "1051")


def test_an_invoice_with_no_billing_email_is_refused(call):
    bridge, state, fake = call
    fake.answers["QUICKBOOKS_READ_INVOICE"] = _ok(_one_invoice(Id="56", BillEmail=None))
    reply = state.propose_invoice_send("Juniper", "1050")
    assert "no billing email in QuickBooks" in reply and bridge.queue_items() == []


@pytest.mark.parametrize("changed,words", [
    ({"Balance": 0}, "Invoice 1042 is paid now. Nothing was sent."),
    ({"BillEmail": {"Address": "new@example.com"}},
     "Invoice 1042's billing email changed in QuickBooks since you approved this. Ask me again. "
     "Nothing was sent."),
])
def test_an_invoice_paid_or_readdressed_since_the_yes_is_not_sent(call, changed, words):
    bridge, state, fake = call
    state.propose_invoice_send("Acme")
    action_id = state.pending_readback_id
    _yes(bridge, state, action_id)
    fake.answers["QUICKBOOKS_READ_INVOICE"] = _ok(_one_invoice(**changed))
    outcome = bridge.execute(action_id)
    assert (outcome.ok, outcome.message) == (False, words)
    assert fake.executed("QUICKBOOKS_SEND_INVOICE") == []


# -- the one gate -----------------------------------------------------------------------------


def test_a_failure_once_composio_was_called_says_check_and_never_runs_twice(call):
    bridge, state, fake = call
    state.propose_invoice_send("Acme")
    action_id = state.pending_readback_id
    _yes(bridge, state, action_id)
    fake.answers["QUICKBOOKS_SEND_INVOICE"] = TimeoutError("read timed out")
    outcome = bridge.execute(action_id)
    assert outcome.ok is False
    assert outcome.message == ("I couldn't confirm the invoice went out. Please check invoice 1042 "
                               "in QuickBooks before sending again, so Acme Builders doesn't get "
                               "it twice.")
    assert bridge.action_state(action_id) == "failed"
    assert bridge.execute(action_id).stage == "not_approved"
    assert len(fake.executed("QUICKBOOKS_SEND_INVOICE")) == 1


def test_the_app_refusing_the_tool_is_a_check_not_a_success(call):
    bridge, state, fake = call
    state.propose_deal_update("Acme refit", stage="won")
    action_id = state.pending_readback_id
    _yes(bridge, state, action_id)
    fake.answers["HUBSPOT_UPDATE_DEAL"] = (200, {"successful": False, "data": {},
                                                 "error": "PROPERTY_DOESNT_EXIST"})
    outcome = bridge.execute(action_id)
    assert outcome.message.startswith("I couldn't confirm the change. Please check the Acme refit")
    assert bridge.action_state(action_id) == "failed"


def test_composio_refusing_before_the_tool_ran_changed_nothing(call):
    bridge, state, fake = call
    state.propose_outlook_draft("dana@example.com", "Hi", "Hello.")
    action_id = state.pending_readback_id
    _yes(bridge, state, action_id)
    fake.answers["OUTLOOK_CREATE_DRAFT"] = (429, {"error": {"message": "slow down"}})
    outcome = bridge.execute(action_id)
    assert outcome.message == "It didn't go through. Nothing was saved."
    assert bridge.action_state(action_id) != "executing"   # settled, and nothing ran


@pytest.mark.parametrize("what", ["switched_off", "disconnected", "reconnected"])
def test_the_world_is_checked_again_before_the_claim(call, monkeypatch, what):
    bridge, state, fake = call
    state.propose_outlook_draft("dana@example.com", "Hi", "Hello.")
    action_id = state.pending_readback_id
    _yes(bridge, state, action_id)
    if what == "switched_off":
        monkeypatch.setenv(cw.FLAG, "hubspot")
        words = "Changes in Outlook are switched off right now."
    elif what == "disconnected":
        ca.remove_connection(bridge.root, "outlook")
        words = "Outlook isn't connected any more."
    else:
        fake.toolkit = "outlook"
        out = ca.start_connection(bridge.root, "outlook", "biz-1", "https://x.example/cb")
        fake.calls.clear()
        import json
        attempt = ca._attempt_path(bridge.root, ca.APPS["outlook"])
        data = json.loads(attempt.read_text(encoding="utf-8"))
        data["connected_account_id"] = "ca_outlook02"
        attempt.write_text(json.dumps(data), encoding="utf-8")
        ca.finish_connection(bridge.root, "outlook", "biz-1", "ca_outlook02", out["state"])
        words = "Outlook was reconnected since you approved this. Ask me again."
    outcome = bridge.execute(action_id)
    assert outcome.message == f"{words} Nothing was saved."
    assert fake.executed("OUTLOOK_CREATE_DRAFT") == []
    assert bridge.action_state(action_id) == "approved"


def test_the_guardrail_grant_must_allow_the_write(call, monkeypatch):
    bridge, state, fake = call
    state.propose_outlook_draft("dana@example.com", "Hi", "Hello.")
    action_id = state.pending_readback_id
    _yes(bridge, state, action_id)
    monkeypatch.setattr(wg, "confirm_action", lambda *a, **k: False)
    outcome = bridge.execute(action_id)
    assert outcome.message == "It didn't go through. Nothing was saved."
    assert fake.executed("OUTLOOK_CREATE_DRAFT") == []


def test_an_item_in_another_shape_is_never_run(call):
    bridge, state, fake = call
    action = state_db.create_pending_action(
        bridge._config, cw.OUTLOOK_DRAFT, "composio", "x@example.com",
        {"to": "x@example.com", "subject": "s", "body": "b"}, summary="queued elsewhere")
    assert bridge.action_problem(action["id"]) is not None
    bridge.gateway.confirm(action["id"], "clear_yes", "owner")
    outcome = bridge.execute(action["id"])
    assert outcome.stage == "invalid" and fake.executed("OUTLOOK_CREATE_DRAFT") == []


# -- the app and the prompt -------------------------------------------------------------------


def test_the_app_queue_carries_the_app_card(call):
    from mwp_voice.workspace_api import WorkspaceApiService

    bridge, state, _ = call
    state.propose_invoice_send("Acme")
    status, data = WorkspaceApiService(bridge).queue()
    [item] = data["items"]
    assert item["kind"] == "app" and item["app_action"] == "quickbooks.send_invoice"
    assert item["rows"][-1] == ["Send to", "billing@example.com"]
    assert "55" not in str(item["rows"])            # never an id on the card


def test_the_status_says_which_apps_can_change(call, monkeypatch):
    bridge, _, _ = call
    monkeypatch.setenv(cw.FLAG, "hubspot")
    apps = ca.status(bridge.root)["apps"]
    assert {k: v["writes"] for k, v in apps.items()} == {
        "quickbooks": False, "hubspot": True, "outlook": False,
        "calendly": False}


def test_the_prompt_names_only_the_writes_switched_on(monkeypatch):
    from mwp_voice.app_reads import writes_line

    assert writes_line({ca.FLAG: "1"}) == ""
    line = writes_line({**AUTHS, ca.FLAG: "1", cw.FLAG: "hubspot"})
    assert "propose_deal_update" in line and "propose_invoice_send" not in line
    assert "offer to write a follow-up" in line and "never guess an address" in line
    assert "propose_outlook_draft" in writes_line({**AUTHS, ca.FLAG: "1", cw.FLAG: ALL})


def test_slack_can_propose_but_never_approve():
    from mwp_voice.slack_chat import SLACK_TOOLS, _PROPOSALS

    for name in ("propose_outlook_draft", "propose_deal_update", "propose_invoice_send"):
        assert name in SLACK_TOOLS and name in _PROPOSALS
    assert not {"execute_action", "read_back", "cancel_action"} & set(SLACK_TOOLS)


def test_the_app_card_has_words_per_app():
    html = (ROOT / "ui" / "app" / "index.html").read_text(encoding="utf-8")
    for words in ("Approve and save draft", "Approve and update", "Approve and send invoice",
                  "Saves email drafts for your yes",
                  "Emails an invoice to your customer again, after your yes and your PIN"):
        assert words in html


# -- review follow-ups ------------------------------------------------------------------------


def test_no_key_on_the_service_at_run_time_is_nothing_happened(call, monkeypatch):
    bridge, state, fake = call
    state.propose_outlook_draft("dana@example.com", "Hi", "Hello.")
    action_id = state.pending_readback_id
    _yes(bridge, state, action_id)
    monkeypatch.delenv(cb.KEY_ENV)
    outcome = bridge.execute(action_id)
    assert outcome.message == "It didn't go through. Nothing was saved."   # never "check"
    assert fake.executed("OUTLOOK_CREATE_DRAFT") == []


def test_a_billing_email_cleared_since_the_yes_is_not_sent(call):
    bridge, state, fake = call
    state.propose_invoice_send("Acme")
    action_id = state.pending_readback_id
    _yes(bridge, state, action_id)
    fake.answers["QUICKBOOKS_READ_INVOICE"] = _ok(_one_invoice(BillEmail=None))
    assert bridge.execute(action_id).message.endswith("Nothing was sent.")
    assert fake.executed("QUICKBOOKS_SEND_INVOICE") == []


def test_a_deal_closed_since_the_yes_is_not_changed(call):
    bridge, state, fake = call
    state.propose_deal_update("Acme refit", amount="4500")
    action_id = state.pending_readback_id
    _yes(bridge, state, action_id)
    closed = _deal("101", "Acme refit", stage="closedlost")
    closed["properties"]["hs_is_closed"] = "true"
    fake.answers["HUBSPOT_SEARCH_DEALS"] = _ok({"results": [closed]})
    assert bridge.execute(action_id).message.endswith("Ask me again. Nothing was changed.")
    assert fake.executed("HUBSPOT_UPDATE_DEAL") == []


def test_the_invoice_amount_must_be_said_before_the_yes(call):
    bridge, state, _ = call
    state.propose_invoice_send("Acme")
    item = _item(bridge, state.pending_readback_id)
    assert not item.readback_spoken_in(
        "QuickBooks will email invoice 1042 again to billing@example.com.")
    assert item.readback_spoken_in(item.readback())


def test_the_invoice_email_needs_the_pin_in_the_app(call, monkeypatch):
    from mwp_voice.pin_gate import PinGate, hash_pin
    from mwp_voice.workspace_api import WorkspaceApiService

    bridge, state, fake = call
    monkeypatch.setattr(bridge, "make_pin_gate", lambda h: PinGate(h, audit=bridge.note_pin_audit))
    state.propose_invoice_send("Acme")
    action_id = state.pending_readback_id
    service = WorkspaceApiService(bridge, pin_hash=hash_pin("135790"), env={})
    ok = {"readback_confirmed": True}
    assert service.approve(action_id, ok)[1]["error"] == "pin_required"
    assert fake.executed("QUICKBOOKS_SEND_INVOICE") == []
    status, payload = service.approve(action_id, {**ok, "pin": "135790"})
    assert (status, payload["state"]) == (200, "executed")
    assert len(fake.executed("QUICKBOOKS_SEND_INVOICE")) == 1
