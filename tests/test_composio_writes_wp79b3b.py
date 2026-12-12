"""WP79b-3b: change a waiting app item in the app, before the yes.

The new item is planned in code first (same reads and checks as a new
proposal); the old one is cancelled only while it is still waiting,
checked and set in one step, so an item approved meanwhile (on a call)
is never cancelled; the new one is queued for its own read-back and yes.
Nothing runs on an edit.
"""
from __future__ import annotations

import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "tests", ROOT / "shared" / "scripts", ROOT / "voice"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import composio_writes as cw  # noqa: E402
import state_db  # noqa: E402
from test_composio_writes_wp79b import (  # noqa: E402,F401 - shared fixtures
    ALL, _deal, _item, _ok, _one_invoice, _yes, call, fake)

FUTURE = (date.today() + timedelta(days=10)).isoformat()


@pytest.fixture()
def api(call, monkeypatch):
    from mwp_voice.workspace_api import WorkspaceApiService

    bridge, state, fake = call
    monkeypatch.setenv(cw.FLAG, ALL + ",hubspot_records")
    fake.answers.update({
        "HUBSPOT_SEARCH_CONTACTS_BY_CRITERIA": _ok({"results": [], "total": 0}),
        "HUBSPOT_CREATE_NOTE": _ok({"id": "9001"}),
        "HUBSPOT_CREATE_DEFAULT_ASSOCIATION": _ok({"status": "COMPLETE"}),
    })
    audits = []
    real = state_db._audit_action
    monkeypatch.setattr(state_db, "_audit_action",
                        lambda cfg, action, status, extra=None: (
                            audits.append((status, action.get("id"), extra)),
                            real(cfg, action, status, extra)))
    return bridge, state, fake, WorkspaceApiService(bridge), audits


def _draft(state):
    state.propose_outlook_draft("dana@example.com", "Refit quote", "Hi Dana, the quote.")
    return state.pending_readback_id


# -- the safe cancel --------------------------------------------------------------------------


def test_the_waiting_only_cancel_never_cancels_an_approved_item(call):
    bridge, state, _ = call
    action_id = _draft(state)
    _yes(bridge, state, action_id)
    assert state_db.cancel_waiting_action(bridge._config, action_id, reason="x") is None
    assert bridge.action_state(action_id) == "approved"


def test_the_waiting_only_cancel_cancels_a_waiting_item(call):
    bridge, state, _ = call
    action_id = _draft(state)
    assert state_db.cancel_waiting_action(bridge._config, action_id, reason="x") is not None
    assert bridge.action_state(action_id) == "cancelled"


# -- an edit ----------------------------------------------------------------------------------


def test_an_edited_draft_replaces_the_old_item_and_waits_for_its_own_yes(api):
    bridge, state, fake, service, audits = api
    old = _draft(state)
    status, out = service.revise(old, {"fields": {"subject": "Revised quote"}})
    assert status == 200 and out["state"] == "cancelled"
    new = out["new_id"]
    assert bridge.action_state(old) == "cancelled"
    assert bridge.action_state(new) == "requested"
    row = state_db.get_pending_action(bridge._config, old)
    assert row["cancel_reason"] == "changed in the app; replaced by a new item"
    assert ("revised", new, {"revised_from": old}) in audits
    item = _item(bridge, new)
    assert "subject 'Revised quote'" in item.readback()
    assert item.card["edit"] == {"to": "dana@example.com", "subject": "Revised quote",
                                 "body": "Hi Dana, the quote."}
    assert fake.executed("OUTLOOK_CREATE_DRAFT") == []           # nothing runs on an edit
    state.read_back(new)
    _yes(bridge, state, new)
    state.execute(new)
    [sent] = fake.executed("OUTLOOK_CREATE_DRAFT")
    assert sent["arguments"]["subject"] == "Revised quote"


def test_an_edit_that_cannot_be_planned_keeps_the_original(api):
    bridge, state, fake, service, _ = api
    state.propose_deal_update("Acme refit", stage="won")
    old = state.pending_readback_id
    status, out = service.revise(old, {"fields": {"stage": "Site walk"}})
    assert status == 409 and out["error"] == "not_changed"
    assert out["message"].startswith("Couldn't make that change: “Site walk” isn't one of the "
                                     "stages there.")
    assert out["message"].endswith("Your original is still here, unchanged.")
    assert bridge.action_state(old) == "requested"
    assert [i.action_id for i in bridge.queue_items()] == [old]


def test_an_item_approved_meanwhile_is_never_changed(api):
    bridge, state, fake, service, _ = api
    old = _draft(state)
    _yes(bridge, state, old)
    status, out = service.revise(old, {"fields": {"subject": "Revised"}})
    assert (status, out["error"], out["state"]) == (409, "not_waiting", "approved")
    assert bridge.action_state(old) == "approved"
    assert [a["id"] for a in state_db.list_pending_actions(bridge._config)] == [old]


def test_approval_landing_between_plan_and_cancel_wins(api, monkeypatch):
    bridge, state, fake, service, _ = api
    old = _draft(state)
    real = cw.revise

    def approve_during_planning(*a, **k):
        out = real(*a, **k)
        _yes(bridge, state, old)          # the phone says yes while the app is saving
        return out

    monkeypatch.setattr(cw, "revise", approve_during_planning)
    status, out = service.revise(old, {"fields": {"subject": "Revised"}})
    assert (status, out["error"]) == (409, "not_waiting")
    assert bridge.action_state(old) == "approved"
    assert [a["id"] for a in state_db.list_pending_actions(bridge._config)] == [old]


@pytest.mark.parametrize("fields,words", [
    ({"subject": "Refit quote"}, "nothing was changed"),
    ({"subject": 5}, "I didn't get the changes"),
    ({"cc": "x@example.com"}, "I didn't get the changes"),
    ({"to": "dana"}, "one exact email address"),
])
def test_odd_or_empty_edits_change_nothing(api, fields, words):
    bridge, state, _, service, _ = api
    old = _draft(state)
    status, out = service.revise(old, {"fields": fields})
    assert status == 409 and words in out["message"]
    assert bridge.action_state(old) == "requested"


def test_the_invoice_email_is_editable_since_wp79d_1b_2(api):
    bridge, state, _, service, _ = api
    state.propose_invoice_send("Acme")
    old = state.pending_readback_id
    status, out = service.revise(old, {"fields": {}})
    assert status == 409 and "nothing was changed" in out["message"]
    assert _item(bridge, old).card["edit"] == {"invoice": "55",
                                               "send_to": "billing@example.com",
                                               "invoice_number": ""}


def test_an_edit_with_the_apps_changes_switched_off_changes_nothing(api, monkeypatch):
    bridge, state, _, service, _ = api
    old = _draft(state)
    monkeypatch.setenv(cw.FLAG, "hubspot")
    status, out = service.revise(old, {"fields": {"subject": "Revised"}})
    assert status == 409 and "switched off" in out["message"]
    assert bridge.action_state(old) == "requested"


def test_unknown_and_lost_items_are_said_plainly(api, monkeypatch):
    bridge, state, _, service, _ = api
    assert service.revise("nope", {"fields": {}})[0] == 404
    old = _draft(state)

    def boom(*a, **k):
        raise RuntimeError("disk full")

    monkeypatch.setattr(bridge, "_queue_app_write", boom)
    status, out = service.revise(old, {"fields": {"subject": "Revised"}})
    assert (status, out["error"]) == (409, "not_requeued")
    assert bridge.action_state(old) == "cancelled"        # said plainly, nothing will run


# -- HubSpot edits stay on the same deal ---------------------------------------------------


def test_a_deal_change_edit_stays_on_the_deal_by_id(api):
    bridge, state, fake, service, _ = api
    state.propose_deal_update("Acme refit", stage="won", amount="4500")
    old = state.pending_readback_id
    item = _item(bridge, old)
    assert item.card["edit"] == {"stage": "Closed won", "amount": "4500", "close_date": ""}
    assert item.card["on_deal"] == "Acme refit"
    status, out = service.revise(old, {"fields": {"amount": "5000"}})
    assert status == 200
    new = _item(bridge, out["new_id"])
    assert "amount from $4,000 to $5,000" in new.readback()
    lookup = fake.executed("HUBSPOT_SEARCH_DEALS")[-1]["arguments"]
    assert lookup["filterGroups"][0]["filters"] == [
        {"propertyName": "hs_object_id", "operator": "EQ", "value": "101"}]


def test_a_note_edit_on_a_deal_closed_since_changes_nothing(api):
    bridge, state, fake, service, _ = api
    state.propose_deal_note("Acme refit", "Left a voicemail.")
    old = state.pending_readback_id
    assert _item(bridge, old).card["edit"] == {"body": "Left a voicemail."}
    fake.answers["HUBSPOT_SEARCH_DEALS"] = _ok({"results": []})
    status, out = service.revise(old, {"fields": {"body": "Called, no answer."}})
    assert status == 409 and "that deal isn't open in HubSpot any more" in out["message"]
    assert bridge.action_state(old) == "requested"


def test_a_task_edit_moves_the_due_date_and_keeps_noon_local(api, monkeypatch):
    monkeypatch.setenv("MWP_TIMEZONE", "America/New_York")
    bridge, state, fake, service, _ = api
    state.propose_deal_task("Acme refit", "Call Dana", FUTURE)
    old = state.pending_readback_id
    later = (date.fromisoformat(FUTURE) + timedelta(days=2)).isoformat()
    status, out = service.revise(old, {"fields": {"due": later}})
    assert status == 200
    payload = state_db.get_pending_action(bridge._config, out["new_id"])["payload"]
    assert payload["due"] == later
    assert payload["due_at"] == cw._noon_utc(date.fromisoformat(later), "America/New_York")


def test_a_new_contact_edit_rechecks_for_duplicates(api):
    bridge, state, fake, service, _ = api
    state.propose_new_contact("Dana Ruiz", "dana@example.com")
    old = state.pending_readback_id
    assert _item(bridge, old).card["edit"]["name"] == "Dana Ruiz"
    fake.answers["HUBSPOT_SEARCH_CONTACTS_BY_CRITERIA"] = _ok({"results": [
        {"id": "7", "properties": {"email": "sam@example.com"}}], "total": 1})
    status, out = service.revise(old, {"fields": {"email": "sam@example.com"}})
    assert status == 409 and "already in HubSpot" in out["message"]


# -- the web road and the app --------------------------------------------------------------


def test_the_web_passes_only_string_fields():
    from web_auth import AuthService

    for bad in (None, {"fields": "x"}, {"fields": {"subject": 5}}, {"fields": {1: "x"}}):
        assert AuthService.revise_for(None, "owner", "a1", bad) == (400, {"error": "bad_fields"})


def test_the_web_route_takes_revise():
    import serve_web

    assert serve_web._QUEUE_ACTION.match("/api/queue/a1/revise").group(2) == "revise"


def test_the_app_card_offers_edit_with_the_owners_words():
    html = (ROOT / "ui" / "app" / "index.html").read_text(encoding="utf-8")
    for words in ("'Edit'", "Change it before you say yes", "Save changes",
                  "Wrong deal? Tap Reject and ask again.", "Changed. Check it, then approve.",
                  "This was already approved, so it can\\u2019t be changed. Nothing new was "
                  "added.", "/revise'"):
        assert words in html


# -- WP79b-3a review note -------------------------------------------------------------------


def test_an_invoice_whose_balance_went_up_since_the_yes_is_not_sent(call):
    bridge, state, fake = call
    state.propose_invoice_send("Acme")
    action_id = state.pending_readback_id
    _yes(bridge, state, action_id)
    fake.answers["QUICKBOOKS_READ_INVOICE"] = _ok(_one_invoice(Balance=1500))
    outcome = bridge.execute(action_id)
    assert outcome.message == ("Invoice 1042 now has $1,500 left to pay, not the $1,200 I read "
                               "back. Ask me again to send it for $1,500. Nothing was sent.")
    assert fake.executed("QUICKBOOKS_SEND_INVOICE") == []


# -- review follow-ups ------------------------------------------------------------------------


def test_the_web_client_sends_the_fields_with_the_approval_minute():
    from web_auth import WORKER_APPROVE_TIMEOUT_SECONDS, WorkerApiClient, WorkerApiMapping

    sent = []

    def http(method, url, token, body, timeout):
        sent.append((method, url, body, timeout))
        return 200, {"id": "a 1", "state": "cancelled", "new_id": "b2"}

    client = WorkerApiClient(WorkerApiMapping("https://worker.example", "tok"), http_json=http)
    assert client.revise("a 1", {"subject": "Revised"}) == (
        200, {"id": "a 1", "state": "cancelled", "new_id": "b2"})
    assert sent == [("POST", "https://worker.example/internal/queue/a%201/revise",
                     {"fields": {"subject": "Revised"}}, WORKER_APPROVE_TIMEOUT_SECONDS)]


def test_the_web_passes_a_good_revise_through_to_the_worker():
    from web_auth import AuthService

    class Worker:
        def revise(self, action_id, fields):
            return 200, {"id": action_id, "new_id": "b2", "fields": fields}

    class Service:
        def _queue_action(self, owner_id, call):
            return call(Worker())

    status, out = AuthService.revise_for(Service(), "owner", "a1",
                                         {"fields": {"subject": "Revised"}})
    assert (status, out["new_id"], out["fields"]) == (200, "b2", {"subject": "Revised"})


def test_an_expired_item_is_never_given_a_new_life_by_an_edit(api, monkeypatch):
    bridge, state, fake, service, _ = api
    old = _draft(state)
    monkeypatch.setattr(state_db, "_is_expired", lambda action: True)
    status, out = service.revise(old, {"fields": {"subject": "Revised"}})
    assert (status, out["error"], out["state"]) == (409, "not_waiting", "expired")
    assert bridge.action_state(old) == "expired"
    assert [a["id"] for a in state_db.list_pending_actions(bridge._config)] == [old]
