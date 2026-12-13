"""WP79b-2: more HubSpot writes, the owner's own stages, and the quiet rule.

Four new records (a note or a task on an open deal, a new contact, a new
deal), each planned in code, read back in full and run only after the yes
through the same guarded path as WP79b. They have their own switch name
(``hubspot_records``) on top of ``hubspot``. A note or task is two calls
(create, then link to the deal); once the first ran, any failure is final
and honest. Duplicates are refused before queueing and again before the
claim. Deal stages come from the owner's own pipelines.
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

import action_risk  # noqa: E402
import composio_apps as ca  # noqa: E402
import composio_reads as cr  # noqa: E402
import composio_writes as cw  # noqa: E402
# WP79a-3: every app's auth config set, so an app's writes are on.
AUTHS = {a.auth_env: f"ac_{a.key}01" for a in ca.APPS.values()}
import state_db  # noqa: E402
import workspace_guardrails as wg  # noqa: E402
from test_composio_writes_wp79b import (  # noqa: E402,F401 - shared fixtures
    ALL, DEALS, _deal, _item, _ok, _yes, call, fake)

RECORDS = ALL + ",hubspot_records"
FUTURE = (date.today() + timedelta(days=10)).isoformat()

PIPELINES = {"results": [
    {"id": "default", "label": "Sales Pipeline", "stages": [
        {"id": "contractsent", "label": "Contract sent", "displayOrder": 4},
        {"id": "appointmentscheduled", "label": "Appointment scheduled", "displayOrder": 0},
        {"id": "closedwon", "label": "Closed won", "displayOrder": 5}]},
    {"id": "777", "label": "Installs", "stages": [
        {"id": "98766", "label": "Fitted", "displayOrder": 1},
        {"id": "98765", "label": "Site survey", "displayOrder": 0}]},
]}

NO_CONTACTS = {"results": [], "total": 0}
DANA = {"results": [{"id": "301", "properties": {"email": "dana@example.com",
                                                 "firstname": "Dana", "lastname": "Ruiz"}}],
        "total": 1}


@pytest.fixture(autouse=True)
def records_on(monkeypatch, fake):
    monkeypatch.setenv(cw.FLAG, RECORDS)
    fake.answers.update({
        "HUBSPOT_RETRIEVE_ALL_PIPELINES_FOR_SPECIFIED_OBJECT_TYPE": _ok(PIPELINES),
        "HUBSPOT_SEARCH_CONTACTS_BY_CRITERIA": _ok(NO_CONTACTS),
        "HUBSPOT_CREATE_NOTE": _ok({"id": "9001", "properties": {}}),
        "HUBSPOT_CREATE_TASK": _ok({"id": "9002", "properties": {}}),
        "HUBSPOT_CREATE_CONTACT": _ok({"id": "9003", "properties": {}}),
        "HUBSPOT_CREATE_DEAL": _ok({"id": "9004", "properties": {}}),
        "HUBSPOT_CREATE_DEFAULT_ASSOCIATION": _ok({"status": "COMPLETE"}),
    })


# -- the switch and the registry --------------------------------------------------------------


def test_new_records_need_their_own_switch_name(call, monkeypatch):
    bridge, state, fake = call
    env = {**AUTHS, ca.FLAG: "1", cw.FLAG: "hubspot"}
    assert cw.type_on(cw.DEAL_UPDATE, env) and not cw.type_on(cw.NOTE, env)
    assert not cw.type_on(cw.NOTE, {**AUTHS, ca.FLAG: "1", cw.FLAG: "hubspot_records"})  # needs hubspot too
    assert all(cw.type_on(t, {**AUTHS, ca.FLAG: "1", cw.FLAG: "hubspot,hubspot_records"})
               for t in cw.RECORD_TYPES)
    monkeypatch.setenv(cw.FLAG, "hubspot")
    reply = state.propose_deal_note("Acme refit", "Called, they want a revised quote.")
    assert reply == "Nothing was queued. Tell the owner: I can't add records to HubSpot here yet."
    assert bridge.queue_items() == [] and fake.executed("HUBSPOT_CREATE_NOTE") == []
    assert ca.status(bridge.root)["apps"]["hubspot"]["records"] is False
    monkeypatch.setenv(cw.FLAG, RECORDS)
    assert ca.status(bridge.root)["apps"]["hubspot"]["records"] is True


def test_each_new_record_is_registered_explicitly():
    assert cw.RECORD_TYPES == ("hubspot.note", "hubspot.task", "hubspot.contact_create",
                               "hubspot.deal_create")
    for t in cw.RECORD_TYPES:
        assert action_risk.get_action_risk(t) == "medium"
        assert t in wg.WRITE_ACTIONS and t in wg.SAFE_WRITE_ACTIONS
        assert state_db.final_on_failure(t)
    assert {k: v for k, v in cw.TOOLS.items() if k in cw.RECORD_TYPES} == {
        "hubspot.note": ("HUBSPOT_CREATE_NOTE", "20261116_01"),
        "hubspot.task": ("HUBSPOT_CREATE_TASK", "20261116_01"),
        "hubspot.contact_create": ("HUBSPOT_CREATE_CONTACT", "20261116_01"),
        "hubspot.deal_create": ("HUBSPOT_CREATE_DEAL", "20261116_01")}
    assert cw.LINK_TOOL == ("HUBSPOT_CREATE_DEFAULT_ASSOCIATION", "20261116_01")


# -- a note and a task on a deal --------------------------------------------------------------


def test_a_note_is_read_back_then_added_and_linked_after_the_yes(call):
    bridge, state, fake = call
    reply = state.propose_deal_note("acme refit", "Called Dana, she wants a revised quote.")
    assert reply.startswith("Proposed, not done yet.")
    assert "add a note to the Acme refit deal in HubSpot" in reply
    assert "Called Dana, she wants a revised quote." in reply
    action_id = state.pending_readback_id
    item = _item(bridge, action_id)
    assert item.kind == "app" and item.risk_level == "medium"
    assert item.reversal == "delete the note in HubSpot by hand."
    assert fake.executed("HUBSPOT_CREATE_NOTE") == []
    _yes(bridge, state, action_id)
    assert state.execute(action_id).endswith("Done. The note is on the Acme refit deal.")
    [made] = fake.executed("HUBSPOT_CREATE_NOTE")
    assert made["arguments"]["hs_note_body"] == "Called Dana, she wants a revised quote."
    assert made["arguments"]["hs_timestamp"].endswith("Z")
    [link] = fake.executed("HUBSPOT_CREATE_DEFAULT_ASSOCIATION")
    assert link["arguments"] == {"fromObjectType": "notes", "fromObjectId": "9001",
                                 "toObjectType": "deals", "toObjectId": "101"}
    assert link["version"] == "20261116_01"
    assert bridge.action_state(action_id) == "executed"


def test_a_task_needs_a_due_date_and_is_linked_after_the_yes(call, monkeypatch):
    monkeypatch.setenv("MWP_TIMEZONE", "America/New_York")
    bridge, state, fake = call
    reply = state.propose_deal_task("Acme refit", "Send the revised quote")
    assert reply.startswith("Nothing was queued.") and "when is it due?" in reply
    assert "due date looks wrong" in state.propose_deal_task("Acme refit", "Quote", "2020-01-01")
    assert bridge.queue_items() == []
    state.propose_deal_task("Acme refit", "Send the revised quote", FUTURE)
    action_id = state.pending_readback_id
    _yes(bridge, state, action_id)
    assert "The task is on the Acme refit deal, due" in state.execute(action_id)
    [made] = fake.executed("HUBSPOT_CREATE_TASK")
    assert made["arguments"] == {"hs_task_subject": "Send the revised quote",
                                 "hs_timestamp": cw._noon_utc(date.fromisoformat(FUTURE),
                                                              "America/New_York"),
                                 "hs_task_type": "TODO", "hs_task_status": "NOT_STARTED"}
    [link] = fake.executed("HUBSPOT_CREATE_DEFAULT_ASSOCIATION")
    assert link["arguments"]["fromObjectType"] == "tasks"
    assert link["arguments"]["fromObjectId"] == "9002"


def test_a_note_made_but_not_linked_says_so_and_never_runs_again(call):
    bridge, state, fake = call
    state.propose_deal_note("Acme refit", "Left a voicemail.")
    action_id = state.pending_readback_id
    _yes(bridge, state, action_id)
    fake.answers["HUBSPOT_CREATE_DEFAULT_ASSOCIATION"] = TimeoutError("read timed out")
    outcome = bridge.execute(action_id)
    assert outcome.ok is False
    assert outcome.message == ("The note is in HubSpot, but I couldn't confirm it's on the Acme "
                               "refit deal. Please check there before asking again.")
    assert bridge.action_state(action_id) == "failed"
    assert bridge.execute(action_id).stage == "not_approved"
    assert len(fake.executed("HUBSPOT_CREATE_NOTE")) == 1


@pytest.mark.parametrize("refusal", [
    (402, {"error": {"message": "limit"}}),            # Composio refused the link call
    (200, {"successful": False, "data": {}, "error": "ASSOCIATION_FAILED"}),
])
def test_a_link_refused_after_the_note_was_made_is_never_nothing_happened(call, refusal):
    bridge, state, fake = call
    state.propose_deal_note("Acme refit", "Left a voicemail.")
    action_id = state.pending_readback_id
    _yes(bridge, state, action_id)
    fake.answers["HUBSPOT_CREATE_DEFAULT_ASSOCIATION"] = refusal
    outcome = bridge.execute(action_id)
    assert outcome.message.startswith("The note is in HubSpot, but I couldn't confirm")
    assert bridge.action_state(action_id) == "failed"


def test_a_task_made_with_no_id_back_says_check(call):
    bridge, state, fake = call
    state.propose_deal_task("Acme refit", "Call Dana", FUTURE)
    action_id = state.pending_readback_id
    _yes(bridge, state, action_id)
    fake.answers["HUBSPOT_CREATE_TASK"] = _ok({"properties": {}})
    outcome = bridge.execute(action_id)
    assert outcome.message.startswith("The task is in HubSpot, but I couldn't confirm")
    assert fake.executed("HUBSPOT_CREATE_DEFAULT_ASSOCIATION") == []
    assert bridge.action_state(action_id) == "failed"


def test_a_note_on_a_deal_closed_since_the_yes_is_not_added(call):
    bridge, state, fake = call
    state.propose_deal_note("Acme refit", "Left a voicemail.")
    action_id = state.pending_readback_id
    _yes(bridge, state, action_id)
    fake.answers["HUBSPOT_SEARCH_DEALS"] = _ok({"results": []})
    outcome = bridge.execute(action_id)
    assert (outcome.ok, outcome.stage) == (False, "invalid")
    assert outcome.message.endswith("Nothing was added.")
    assert fake.executed("HUBSPOT_CREATE_NOTE") == []
    assert bridge.action_state(action_id) == "approved"


# -- a new contact ----------------------------------------------------------------------------


def test_a_new_contact_is_checked_read_back_and_added_after_the_yes(call):
    bridge, state, fake = call
    reply = state.propose_new_contact("Dana Ruiz", "dana@example.com", "Acme Builders",
                                      "+1 555 0100")
    assert "add Dana Ruiz to HubSpot" in reply and "dana@example.com" in reply
    lookup = fake.executed("HUBSPOT_SEARCH_CONTACTS_BY_CRITERIA")
    assert lookup and fake.executed("HUBSPOT_CREATE_CONTACT") == []
    action_id = state.pending_readback_id
    assert _item(bridge, action_id).reversal == "delete the contact in HubSpot by hand."
    _yes(bridge, state, action_id)
    assert state.execute(action_id).endswith("Done. Dana Ruiz is in HubSpot.")
    [made] = fake.executed("HUBSPOT_CREATE_CONTACT")
    assert made["arguments"] == {"email": "dana@example.com", "firstname": "Dana",
                                 "lastname": "Ruiz", "company": "Acme Builders",
                                 "phone": "+1 555 0100"}
    assert fake.executed("HUBSPOT_CREATE_DEFAULT_ASSOCIATION") == []


def test_a_contact_already_there_is_never_added_twice(call):
    bridge, state, fake = call
    fake.answers["HUBSPOT_SEARCH_CONTACTS_BY_CRITERIA"] = _ok(DANA)
    reply = state.propose_new_contact("Dana Ruiz", "DANA@example.com")
    assert reply == ("Nothing was queued. Tell the owner: Dana Ruiz is already in HubSpot, so I "
                     "didn't add them again.")
    assert bridge.queue_items() == []


def test_a_contact_lookup_that_cannot_run_adds_nobody(call):
    bridge, state, fake = call
    fake.answers["HUBSPOT_SEARCH_CONTACTS_BY_CRITERIA"] = (500, {})
    reply = state.propose_new_contact("Dana Ruiz", "dana@example.com")
    assert ("I couldn't check HubSpot for Dana Ruiz, so I didn't add anyone. Try again in a "
            "few minutes.") in reply
    fake.answers["HUBSPOT_SEARCH_CONTACTS_BY_CRITERIA"] = _ok({"surprise": True})
    assert "I couldn't check HubSpot for Dana Ruiz" in state.propose_new_contact(
        "Dana Ruiz", "dana@example.com")
    assert bridge.queue_items() == []


@pytest.mark.parametrize("name,email,phone,words", [
    ("", "dana@example.com", "", "what is the person's name?"),
    ("Dana", "dana", "", "exact email address"),
    ("Dana", "dana@example.com", "call me", "didn't catch the phone number"),
])
def test_a_contact_needs_a_name_and_an_exact_address(call, name, email, phone, words):
    bridge, state, _ = call
    assert words in state.propose_new_contact(name, email, "", phone)
    assert bridge.queue_items() == []


def test_a_contact_added_since_the_yes_is_not_added_again(call):
    bridge, state, fake = call
    state.propose_new_contact("Dana Ruiz", "dana@example.com")
    action_id = state.pending_readback_id
    _yes(bridge, state, action_id)
    fake.answers["HUBSPOT_SEARCH_CONTACTS_BY_CRITERIA"] = _ok(DANA)
    outcome = bridge.execute(action_id)
    assert outcome.stage == "invalid" and "Dana Ruiz is in HubSpot now." in outcome.message
    assert fake.executed("HUBSPOT_CREATE_CONTACT") == []


# -- a new deal, on the owner's own stages ---------------------------------------------------


def test_a_new_deal_starts_at_the_first_stage_of_the_default_pipeline(call):
    bridge, state, fake = call
    reply = state.propose_new_deal("Oak kitchen", amount="$7,200", close_date=FUTURE)
    assert "create a deal in HubSpot" in reply and "Appointment scheduled" in reply
    action_id = state.pending_readback_id
    assert _item(bridge, action_id).reversal == "delete the deal in HubSpot by hand."
    _yes(bridge, state, action_id)
    assert state.execute(action_id).endswith(
        "Done. Oak kitchen is in HubSpot at Appointment scheduled.")
    [made] = fake.executed("HUBSPOT_CREATE_DEAL")
    assert made["arguments"] == {"dealname": "Oak kitchen", "pipeline": "default",
                                 "dealstage": "appointmentscheduled", "amount": "7200",
                                 "closedate": FUTURE}


def test_a_new_deal_can_start_on_the_owners_own_stage(call):
    bridge, state, fake = call
    state.propose_new_deal("Oak kitchen", stage="site survey")
    action_id = state.pending_readback_id
    _yes(bridge, state, action_id)
    state.execute(action_id)
    [made] = fake.executed("HUBSPOT_CREATE_DEAL")
    assert made["arguments"] == {"dealname": "Oak kitchen", "pipeline": "777",
                                 "dealstage": "98765"}


def test_refused_new_deals_queue_nothing(call):
    bridge, state, fake = call
    reply = state.propose_new_deal("Oak kitchen", stage="Signed")
    assert "isn't one of your HubSpot stages. They are: " in reply
    assert "Site survey" in reply
    assert "already in HubSpot" in state.propose_new_deal("acme REFIT")
    fake.answers["HUBSPOT_RETRIEVE_ALL_PIPELINES_FOR_SPECIFIED_OBJECT_TYPE"] = _ok(
        {"results": [{"id": "default", "label": "Sales"}]})            # no stages: fail closed
    assert "I couldn't read your HubSpot stages just now." in state.propose_new_deal("Oak")
    assert bridge.queue_items() == [] and fake.executed("HUBSPOT_CREATE_DEAL") == []


def test_a_deal_with_that_name_made_since_the_yes_is_not_made_twice(call):
    bridge, state, fake = call
    state.propose_new_deal("Oak kitchen")
    action_id = state.pending_readback_id
    _yes(bridge, state, action_id)
    fake.answers["HUBSPOT_SEARCH_DEALS"] = _ok({"results": DEALS["results"] + [
        _deal("106", "Oak kitchen")]})
    outcome = bridge.execute(action_id)
    assert outcome.stage == "invalid" and "An open deal called Oak kitchen" in outcome.message
    assert fake.executed("HUBSPOT_CREATE_DEAL") == []


def test_a_deal_on_its_own_pipeline_moves_by_the_owners_stage_names(call):
    bridge, state, fake = call
    install = _deal("110", "Pine install", stage="98765")
    install["properties"]["pipeline"] = "777"
    fake.answers["HUBSPOT_SEARCH_DEALS"] = _ok({"results": [install]})
    reply = state.propose_deal_update("Pine install", stage="fitted")
    assert "stage from Site survey to Fitted" in reply
    # Only that pipeline's stages count.
    assert "isn't one of the stages there" in state.propose_deal_update("Pine install",
                                                                         stage="Closed won")
    action_id = state.pending_readback_id
    _yes(bridge, state, action_id)
    state.execute(action_id)
    [sent] = fake.executed("HUBSPOT_UPDATE_DEAL")
    assert sent["arguments"] == {"dealId": "110", "properties": {"dealstage": "98766"}}


# -- the quiet rule (correction carried here) -------------------------------------------------


def test_a_deal_with_no_contact_logged_is_counted_from_creation_never_last_edit(fake, tmp_path):
    from test_composio_writes_wp79b import _connect

    _connect(tmp_path, fake, "hubspot")
    today = date(2026, 12, 4)
    deals = {"results": [
        {"id": "1", "properties": {"dealname": "Elm deck", "amount": "900", "deal_currency_code": "USD",
                                   "createdate": "2026-10-30T09:00:00Z",
                                   "hs_lastmodifieddate": "2026-12-03T09:00:00Z"}},
        {"id": "2", "properties": {"dealname": "Ash porch", "amount": "500", "deal_currency_code": "USD",
                                   "notes_last_contacted": "2026-12-01T09:00:00Z",
                                   "createdate": "2026-09-01T09:00:00Z"}},
    ], "total": 2}
    fake.answers["HUBSPOT_SEARCH_DEALS"] = _ok(deals)
    _, text = cr.run(tmp_path, "hubspot.deals", today=today)
    assert text.splitlines() == [
        "2 open deals, $1,400 in all.",
        "1 of them has gone quiet for more than 2 weeks.",
        "(1 of those has no contact logged at all.)",
        "- Elm deck, $900, no contact logged in HubSpot since it was created 5 weeks ago",
        "- Ash porch, $500",
    ]
    asked = fake.executed("HUBSPOT_SEARCH_DEALS")[-1]["arguments"]["properties"]
    assert "createdate" in asked and "hs_lastmodifieddate" not in asked


# -- the call, the prompt and Slack -----------------------------------------------------------


def test_the_invoice_offers_a_note_from_the_owner_after_the_yes(call):
    _, state, fake = call
    reply = state.propose_invoice_send("Acme")
    assert "Want me to add a short note from you by email?" in reply
    assert "A no is final." in reply
    assert fake.executed("OUTLOOK_CREATE_DRAFT") == []     # offered, never queued unasked


def test_the_prompt_names_the_record_writes_and_how_to_change_one(monkeypatch):
    from mwp_voice.app_reads import writes_line

    off = writes_line({**AUTHS, ca.FLAG: "1", cw.FLAG: "hubspot"})
    assert "propose_deal_note" not in off and "propose_deal_update" in off
    on = writes_line({**AUTHS, ca.FLAG: "1", cw.FLAG: "hubspot,hubspot_records"})
    for tool in ("propose_deal_note", "propose_deal_task", "propose_new_contact",
                 "propose_new_deal"):
        assert tool in on
    assert "cancel it and propose it again, then read the new one back in full" in on


def test_slack_can_propose_the_new_records():
    from mwp_voice.slack_chat import SLACK_TOOLS, _PROPOSALS

    for name in ("propose_deal_note", "propose_deal_task", "propose_new_contact",
                 "propose_new_deal"):
        assert name in SLACK_TOOLS and name in _PROPOSALS


def test_the_app_card_has_words_for_the_new_records():
    html = (ROOT / "ui" / "app" / "index.html").read_text(encoding="utf-8")
    for words in ("Approve and add note", "Approve and add task", "Approve and add contact",
                  "Approve and create deal", "Adds notes, tasks, contacts and deals, after "
                  "your yes"):
        assert words in html


# -- review follow-ups ------------------------------------------------------------------------


def test_switching_records_off_stops_approved_records_before_the_claim(call, monkeypatch):
    bridge, state, fake = call
    state.propose_deal_note("Acme refit", "Left a voicemail.")
    action_id = state.pending_readback_id
    _yes(bridge, state, action_id)
    monkeypatch.setenv(cw.FLAG, "hubspot")          # deal changes stay on, records go off
    outcome = bridge.execute(action_id)
    assert outcome.message == "Changes in HubSpot are switched off right now. Nothing was added."
    assert fake.executed("HUBSPOT_CREATE_NOTE") == []
    assert bridge.action_state(action_id) == "approved"


def test_the_audit_keeps_the_id_of_a_note_that_was_made_but_not_linked(call):
    bridge, state, fake = call
    state.propose_deal_note("Acme refit", "Left a voicemail.")
    action_id = state.pending_readback_id
    _yes(bridge, state, action_id)
    fake.answers["HUBSPOT_CREATE_DEFAULT_ASSOCIATION"] = TimeoutError("read timed out")
    bridge.execute(action_id)
    row = state_db.get_pending_action(bridge._config, action_id)
    assert "created 9001" in row["last_error"] and "deal 101" in row["last_error"]


def test_a_contact_search_that_may_have_missed_them_adds_nobody(call):
    bridge, state, fake = call
    others = [{"id": str(400 + i), "properties": {"email": f"p{i}@example.com"}}
              for i in range(3)]
    fake.answers["HUBSPOT_SEARCH_CONTACTS_BY_CRITERIA"] = _ok({"results": others, "total": 9})
    assert "I couldn't check HubSpot for Dana Ruiz" in state.propose_new_contact(
        "Dana Ruiz", "dana@example.com")
    assert bridge.queue_items() == []


def test_a_full_page_of_open_deals_with_no_total_is_doubt_not_no_duplicate(call):
    bridge, state, fake = call
    page = {"results": [_deal(str(1000 + i), f"Job {i}") for i in range(cw.reads.MAX_ROWS)]}
    fake.answers["HUBSPOT_SEARCH_DEALS"] = _ok(page)
    assert "couldn't check every open deal" in state.propose_new_deal("Oak kitchen")
    assert bridge.queue_items() == []


def test_a_task_is_due_at_noon_in_the_owners_own_timezone_not_utc():
    day = date(2026, 12, 12)
    assert cw._noon_utc(day, "America/New_York") == "2026-12-12T17:00:00Z"   # noon EST
    assert cw._noon_utc(day, "America/Los_Angeles") == "2026-12-12T20:00:00Z"
    assert cw._noon_utc(day, "Asia/Tokyo") == "2026-12-12T03:00:00Z"
    assert cw._noon_utc(date(2026, 7, 1), "America/New_York") == "2026-07-01T16:00:00Z"  # EDT


def test_a_task_with_a_due_time_not_from_the_plan_is_never_run():
    good = {"account": "ca_hubspot01", "deal_id": "101", "deal_name": "Acme refit",
            "subject": "Call Dana", "due": "2026-12-12", "due_at": "2026-12-12T17:00:00Z"}
    assert cw.payload_problem(cw.TASK, good) is None
    for bad in ("2026-12-20T17:00:00Z", "noon", "2026-12-12T17:00:00+05:00"):
        assert cw.payload_problem(cw.TASK, dict(good, due_at=bad)) == "it has no due date"
