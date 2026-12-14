"""WP79b-3a: trust fixes from the WP79b review.

- The invoice is checked for its amount before it is emailed: a part
  payment since the yes stops it.
- Several open deals with the same name are told apart (amount, stage,
  close date) and picked by number or amount; the read-back names which.
- The owner's own names for HubSpot's stages, on writes (read fresh) and
  in the quiet-deals answer (cached 10 minutes, built-in names if the read
  fails: it only changes words).
- On a call, "draft" is said only where it is a draft (Outlook).
"""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "tests", ROOT / "shared" / "scripts", ROOT / "voice"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import composio_apps as ca  # noqa: E402
import composio_reads as cr  # noqa: E402
import composio_writes as cw  # noqa: E402
# WP79a-3: every app's auth config set, so an app's writes are on.
AUTHS = {a.auth_env: f"ac_{a.key}01" for a in ca.APPS.values()}
from test_composio_writes_wp79b import (  # noqa: E402,F401 - shared fixtures
    ALL, DEALS, _connect, _deal, _item, _ok, _one_invoice, _yes, call, fake)

PIPES = "HUBSPOT_RETRIEVE_ALL_PIPELINES_FOR_SPECIFIED_OBJECT_TYPE"


def _renamed():
    names = dict(cw.STAGES, contractsent="Proposal sent", closedwon="Signed")
    return _ok({"results": [{"id": "default", "label": "Sales", "stages": [
        {"id": sid, "label": label, "displayOrder": i}
        for i, (sid, label) in enumerate(names.items())]}]})


# -- the invoice amount -----------------------------------------------------------------------


def test_an_invoice_part_paid_since_the_yes_is_not_sent(call):
    bridge, state, fake = call
    state.propose_invoice_send("Acme")
    action_id = state.pending_readback_id
    _yes(bridge, state, action_id)
    fake.answers["QUICKBOOKS_READ_INVOICE"] = _ok(_one_invoice(Balance=700))
    outcome = bridge.execute(action_id)
    assert (outcome.ok, outcome.stage) == (False, "invalid")
    assert outcome.message == ("Invoice 1042 now has $700 left to pay, not the $1,200 I read "
                               "back. Ask me again to send it for $700. Nothing was sent.")
    assert fake.executed("QUICKBOOKS_SEND_INVOICE") == []
    assert bridge.action_state(action_id) == "approved"


def test_an_unchanged_invoice_still_goes(call):
    bridge, state, fake = call
    state.propose_invoice_send("Acme")
    action_id = state.pending_readback_id
    _yes(bridge, state, action_id)
    fake.answers["QUICKBOOKS_READ_INVOICE"] = _ok(_one_invoice(Balance="1200.00"))
    assert bridge.execute(action_id).ok is True
    assert len(fake.executed("QUICKBOOKS_SEND_INVOICE")) == 1


# -- same-name deals ------------------------------------------------------------------------


@pytest.fixture()
def twins(call):
    bridge, state, fake = call
    fake.answers["HUBSPOT_SEARCH_DEALS"] = _ok({"results": [
        _deal("205", "Acme refit", "900", stage="qualifiedtobuy", close=None),
        _deal("101", "Acme refit", "4000"),
        _deal("102", "Birch fit-out", "2500")]})
    return bridge, state, fake


def test_same_name_deals_are_told_apart_and_nothing_is_queued(twins):
    bridge, state, _ = twins
    reply = state.propose_deal_update("Acme refit", stage="won")
    assert reply == ("Nothing was queued. Tell the owner: You have 2 open deals called Acme "
                     "refit. One: $4,000, Contract sent, closes December 12. Two: $900, "
                     "Qualified to buy, no close date. Which one?")
    assert bridge.queue_items() == []


@pytest.mark.parametrize("said", ["Acme refit #2", "acme refit # 2", "Acme refit $900"])
def test_the_owner_picks_by_number_or_amount_and_hears_which(twins, said):
    bridge, state, fake = twins
    reply = state.propose_deal_update(said, stage="won")
    assert "the Acme refit ($900, Qualified to buy, no close date) deal in HubSpot" in reply
    action_id = state.pending_readback_id
    assert _item(bridge, action_id).card["rows"][0] == ["HubSpot deal",
                                                        "Acme refit ($900, Qualified to buy, no close date)"]
    _yes(bridge, state, action_id)
    state.execute(action_id)
    [sent] = fake.executed("HUBSPOT_UPDATE_DEAL")
    assert sent["arguments"]["dealId"] == "205"


def test_a_pick_that_matches_none_asks_again(twins):
    _, state, _ = twins
    assert "Which one?" in state.propose_deal_update("Acme refit #9", stage="won")
    assert "Which one?" in state.propose_deal_update("Acme refit $5", stage="won")


def test_a_note_on_a_same_name_deal_is_picked_the_same_way(twins, monkeypatch):
    bridge, state, fake = twins
    monkeypatch.setenv(cw.FLAG, ALL + ",hubspot_records")
    assert "Which one?" in state.propose_deal_note("Acme refit", "Called back.")
    reply = state.propose_deal_note("Acme refit #1", "Called back.")
    assert "the Acme refit ($4,000, Contract sent, closes December 12) deal" in reply


def test_more_than_five_say_how_many_more(call):
    bridge, state, fake = call
    fake.answers["HUBSPOT_SEARCH_DEALS"] = _ok({"results": [
        _deal(str(300 + i), "Oak deck", str(100 * (i + 1))) for i in range(8)]})
    reply = state.propose_deal_update("Oak deck", stage="won")
    assert "You have 8 open deals called Oak deck." in reply
    assert "Five: $500" in reply and "Six" not in reply
    assert reply.endswith("…and 3 more. Tell me the amount of the one you mean.")


def test_differently_named_matches_still_list_names(call):
    _, state, fake = call
    fake.answers["HUBSPOT_SEARCH_DEALS"] = _ok({"results": [
        _deal("104", "Birch fit-out"), _deal("105", "Fit-out two")]})
    assert ("more than one open deal matches: Birch fit-out; Fit-out two. Which one?"
            in state.propose_deal_update("fit-out", stage="won"))


# -- the owner's own stage names -----------------------------------------------------------


def test_a_renamed_built_in_stage_is_said_in_the_owners_words(call):
    bridge, state, fake = call
    fake.answers[PIPES] = _renamed()
    reply = state.propose_deal_update("Acme refit", stage="signed")
    assert "stage from Proposal sent to Signed" in reply
    assert "to Signed" in state.propose_deal_update("Acme refit", stage="won")


def test_writes_read_the_stages_fresh_every_time(call):
    _, state, fake = call
    state.propose_deal_update("Acme refit", stage="won")
    state.propose_deal_update("Birch fit-out", stage="won")
    assert len(fake.executed(PIPES)) >= 2


def test_writes_fail_closed_when_stages_cannot_be_read(call):
    bridge, state, fake = call
    fake.answers[PIPES] = (500, {})
    assert "I couldn't reach HubSpot just now." in state.propose_deal_update("Acme refit",
                                                                             stage="won")
    assert bridge.queue_items() == []


def test_the_quiet_deals_answer_uses_the_owners_names_cached(fake, tmp_path):
    _connect(tmp_path, fake, "hubspot")
    fake.answers["HUBSPOT_SEARCH_DEALS"] = _ok(DEALS)
    fake.answers[PIPES] = _renamed()
    _, text = cr.run(tmp_path, "hubspot.deals", today=date(2026, 12, 4))
    assert "Acme refit, $4,000, Proposal sent" in text
    cr.run(tmp_path, "hubspot.deals", today=date(2026, 12, 4))
    assert len(fake.executed(PIPES)) == 1           # the second read used the cache


def test_the_quiet_deals_answer_falls_back_to_built_in_names(fake, tmp_path):
    _connect(tmp_path, fake, "hubspot")
    fake.answers["HUBSPOT_SEARCH_DEALS"] = _ok(DEALS)
    fake.answers[PIPES] = _ok({"surprise": True})
    _, text = cr.run(tmp_path, "hubspot.deals", today=date(2026, 12, 4))
    assert "Acme refit, $4,000, contract sent" in text


# -- "draft" only where it is one ----------------------------------------------------------


def test_the_call_says_draft_only_for_outlook():
    from mwp_voice.app_reads import writes_line

    gmail_only = writes_line({**AUTHS, ca.FLAG: "1", cw.FLAG: "hubspot"})
    assert ("Want me to write them a follow-up? I'll read it to you, and it only goes out "
            "after your yes.") in gmail_only
    assert "never call that one a draft" in gmail_only
    assert "Outlook drafts" not in gmail_only
    both = writes_line({**AUTHS, ca.FLAG: "1", cw.FLAG: "hubspot,outlook"})
    assert "I'll save it in your Outlook drafts for you to send." in both
    assert '"Acme refit #2"' in both and '"Acme refit $900"' in both


# -- review follow-ups ------------------------------------------------------------------------


@pytest.mark.parametrize("said,deal_id", [("Unit #4", "102"), ("Unit", "101")])
def test_a_deal_really_named_with_a_number_is_found_by_its_whole_name(call, said, deal_id):
    bridge, state, fake = call
    fake.answers["HUBSPOT_SEARCH_DEALS"] = _ok({"results": [
        _deal("101", "Unit", "4000"), _deal("102", "Unit #4", "4000")]})
    reply = state.propose_deal_update(said, amount="5000")
    assert reply.startswith("Proposed"), reply
    action_id = state.pending_readback_id
    _yes(bridge, state, action_id)
    state.execute(action_id)
    assert fake.executed("HUBSPOT_UPDATE_DEAL")[-1]["arguments"]["dealId"] == deal_id


def test_deals_named_with_numbers_can_each_be_picked(call):
    _, state, fake = call
    fake.answers["HUBSPOT_SEARCH_DEALS"] = _ok({"results": [
        _deal("101", "Phase #2"), _deal("102", "Phase #3")]})
    assert "the Phase #3 deal" in state.propose_deal_update("Phase #3", amount="5000")


def test_a_same_name_deal_with_an_unreadable_amount_still_gets_the_question(call):
    _, state, fake = call
    fake.answers["HUBSPOT_SEARCH_DEALS"] = _ok({"results": [
        _deal("101", "Acme refit", "lots"), _deal("102", "Acme refit", "900")]})
    reply = state.propose_deal_update("Acme refit $900", stage="won")
    assert "the Acme refit ($900," in reply
    assert "One: no amount" in state.propose_deal_update("Acme refit", stage="won")


def test_a_pick_past_the_five_described_is_asked_again(call):
    _, state, fake = call
    fake.answers["HUBSPOT_SEARCH_DEALS"] = _ok({"results": [
        _deal(str(300 + i), "Oak deck", str(100 * (i + 1))) for i in range(8)]})
    assert "Tell me the amount" in state.propose_deal_update("Oak deck #7", stage="won")
    assert "Oak deck ($700," in state.propose_deal_update("Oak deck $700", stage="won")


def test_odd_stage_order_values_never_break_the_quiet_deals_answer(fake, tmp_path):
    _connect(tmp_path, fake, "hubspot")
    fake.answers["HUBSPOT_SEARCH_DEALS"] = _ok(DEALS)
    fake.answers[PIPES] = _ok({"results": [{"id": "default", "label": "Sales", "stages": [
        {"id": "contractsent", "label": "Proposal sent", "displayOrder": "2"},
        {"id": "closedwon", "label": "Signed", "displayOrder": 1},
        {"id": "closedlost", "label": "Lost", "displayOrder": None}]}]})
    _, text = cr.run(tmp_path, "hubspot.deals", today=date(2026, 12, 4))
    assert "Proposal sent" in text
