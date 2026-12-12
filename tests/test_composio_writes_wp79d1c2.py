"""WP79d-1c-2a: a QuickBooks invoice with more than one line.

- On a call or in Slack, ``propose_invoice`` takes the first line as today
  and ``more_lines``, one "amount | item | what it's for" per extra line (up
  to 10 lines in all). Each line's item is matched against the owner's
  active service items, as for one line.
- Every line is read back, with the total. One line keeps the WP79d-1a
  shape, so items queued before the deploy still run.
- In the app, the invoice is edited as a list of lines: an item picked from
  QuickBooks (by id, checked again), an amount, what it's for. An older
  page can never fold a several-line invoice into one line.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "tests", ROOT / "shared" / "scripts", ROOT / "voice"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import composio_writes as cw  # noqa: E402
from test_composio_writes_wp79b import (  # noqa: E402,F401 - shared fixtures
    ALL, _item, _ok, _yes, call, fake)
from test_composio_writes_wp79d1a import CREATED, CUSTOMERS, DUE, ITEMS, _long  # noqa: E402

RECORDS = ALL + ",quickbooks_records"


@pytest.fixture()
def acme(call, monkeypatch):
    from mwp_voice.workspace_api import WorkspaceApiService

    bridge, state, fake = call
    monkeypatch.setenv(cw.FLAG, RECORDS)
    fake.answers.update({
        "QUICKBOOKS_QUERY_CUSTOMERS": _ok(CUSTOMERS),
        "QUICKBOOKS_QUERY_ITEMS": _ok(ITEMS),
        "QUICKBOOKS_CREATE_INVOICE": _ok(CREATED),
    })
    return bridge, state, fake, WorkspaceApiService(bridge)


def _three(state, **kw):
    args = {"customer": "acme", "amount": "1200", "due_date": DUE,
            "description": "the kitchen consult", "item": "consulting", "note": "",
            "more_lines": ["300 | design", "120 | materials | tiles | grout"]}
    args.update(kw)
    return state.propose_invoice(**args)


def test_an_invoice_with_three_lines_is_read_back_line_by_line_and_made_once(acme):
    bridge, state, fake, _ = acme
    reply = _three(state)
    assert (f"Invoice for Acme Builders, 3 lines: Consulting, $1,200, for the kitchen consult; "
            f"Design, $300; Materials, $120, for tiles | grout. $1,620 plus any tax QuickBooks "
            f"adds, due {_long(DUE)}.") in reply
    action_id = state.pending_readback_id
    item = _item(bridge, action_id)
    assert item.card["rows"][:5] == [
        ["New invoice for", "Acme Builders"],
        ["Line 1", "Consulting, $1,200, for the kitchen consult"],
        ["Line 2", "Design, $300"], ["Line 3", "Materials, $120, for tiles | grout"],
        ["Total", "$1,620 plus any tax"]]
    assert ["Sent to customer", "No"] in item.card["rows"]
    _yes(bridge, state, action_id)
    state.execute(action_id)
    [made] = fake.executed("QUICKBOOKS_CREATE_INVOICE")
    assert [(x["SalesItemLineDetail"]["ItemRef"]["value"], x["Amount"], x.get("Description"))
            for x in made["arguments"]["lines"]] == [
        ("1", 1200.0, "the kitchen consult"), ("2", 300.0, None), ("3", 120.0, "tiles | grout")]
    assert fake.executed("QUICKBOOKS_SEND_INVOICE") == []          # nothing is emailed


def test_one_line_keeps_the_old_shape(acme):
    bridge, state, _, _ = acme
    _three(state, more_lines=None)
    payload = __import__("state_db").get_pending_action(bridge._config,
                                                        state.pending_readback_id)["payload"]
    assert set(payload) == cw._KEYS[cw.NEW_INVOICE] and "lines" not in payload


@pytest.mark.parametrize("more,words", [
    (["300"], "Which QuickBooks item for line 2, the $300 one: Consulting, Design or "
              "Materials?"),
    (["| design"], "I didn't catch line 2. Say it as the amount, the item, then what it's for."),
    (["0 | design"], "line 2 has to be more than zero."),
    (["-100 | design"], "line 2 has to be more than zero. I can't put a discount or credit on "
                        "an invoice yet. Nothing was made."),
    (["300 | widgets"], "I can't find that item in QuickBooks."),          # stock isn't billed
    (["10 | design"] * 10, "an invoice here can have up to 10 lines. Nothing was made. Split "
                           "it into two invoices, or combine some lines."),
    ("300 | design", "I didn't catch the other lines."),
])
def test_odd_lines_make_nothing(acme, more, words):
    bridge, state, _, _ = acme
    reply = _three(state, more_lines=more)
    assert words in reply
    assert bridge.queue_items() == []


def test_a_same_total_invoice_made_after_the_yes_stops_it(acme):
    bridge, state, fake, _ = acme
    _three(state)
    action_id = state.pending_readback_id
    _yes(bridge, state, action_id)
    fake.answers["QUICKBOOKS_QUERY_INVOICES"] = _ok({"QueryResponse": {"Invoice": [
        {"Id": "99", "DocNumber": "1099", "Balance": 1620, "TotalAmt": 1620,
         "CustomerRef": {"value": "9", "name": "Acme Builders"}}]}})
    outcome = bridge.execute(action_id)
    assert outcome.message.startswith("A new $1,620 invoice for Acme Builders appeared in "
                                      "QuickBooks after I read this back.")
    assert fake.executed("QUICKBOOKS_CREATE_INVOICE") == []


LINES = {"account": "ca_quickbooks01", "customer_id": "9", "customer": "Acme Builders",
         "amount": "1500", "currency": "USD", "due": "2026-12-31", "memo": "",
         "bill_email": "", "seen": [], "today_numbers": [],
         "lines": [{"item_id": "1", "item": "Consulting", "amount": "1200", "description": ""},
                   {"item_id": "2", "item": "Design", "amount": "300", "description": "logo"}]}


def test_a_swapped_split_with_the_same_total_is_never_heard_as_the_read_back():
    marks = cw.readback_marks(cw.NEW_INVOICE, LINES)
    said = ("Invoice for Acme Builders, 2 lines: Consulting, $300; Design, $1,200, for logo. "
            "$1,500 plus any tax QuickBooks adds, due December 31.")
    assert "Consulting, $1,200" in marks and "Design, $300" in marks
    assert not all(m in said for m in marks)
    right = said.replace("Consulting, $300", "Consulting, $1,200").replace(
        "Design, $1,200", "Design, $300")
    assert all(m in right for m in marks)


@pytest.mark.parametrize("change", [
    {"amount": "1400"},                                               # lines don't add up
    {"lines": LINES["lines"][:1]},                                    # one line is the old shape
    {"lines": [dict(LINES["lines"][0], item_id="1; DROP"), LINES["lines"][1]]},
    {"lines": [dict(LINES["lines"][0], amount="0"), dict(LINES["lines"][1], amount="1500")]},
    {"lines": [dict(LINES["lines"][0], amount="NaN"), LINES["lines"][1]]},
    {"lines": [LINES["lines"][0], dict(LINES["lines"][1], description="x" * 201)]},
    {"lines": [LINES["lines"][0], dict(LINES["lines"][1], extra="1")]},
    {"lines": [dict(LINES["lines"][0], amount="100")] * 11 + []},
    {"lines": "1,2"},
    {"item_id": "1"},                                                 # mixed shapes
    {"lines": [dict(LINES["lines"][0], amount=1200), LINES["lines"][1]]},  # not as written
    # The checks every new invoice has still run with lines.
    {"due": "x"}, {"seen": "x"}, {"bill_email": "bad"}, {"memo": "x" * 1001},
    {"today_numbers": [1]},
])
def test_an_invoice_with_lines_in_another_shape_never_runs(change):
    assert cw.owns(cw.NEW_INVOICE, LINES)
    assert cw.payload_problem(cw.NEW_INVOICE, LINES) is None
    assert cw.payload_problem(cw.NEW_INVOICE, dict(LINES, **change)) is not None


# -- editing the lines in the app ------------------------------------------------------------------


def _lines(*rows):
    return json.dumps([{"item_id": i, "item": n, "amount": a, "description": d}
                       for i, n, a, d in rows])


def test_the_line_list_reads_its_items_fresh_and_edits_every_line(acme):
    bridge, state, fake, service = acme
    _three(state)
    old = state.pending_readback_id
    item = _item(bridge, old)
    assert json.loads(item.card["edit"]["lines"]) == [
        {"item_id": "1", "item": "Consulting", "amount": "1200",
         "description": "the kitchen consult"},
        {"item_id": "2", "item": "Design", "amount": "300", "description": ""},
        {"item_id": "3", "item": "Materials", "amount": "120", "description": "tiles | grout"}]
    status, out = service.edit_options(old)
    assert status == 200 and out["options"] == {"item": [
        {"value": "1", "label": "Consulting"}, {"value": "2", "label": "Design"},
        {"value": "3", "label": "Materials"}]}
    # Drop line 3, change line 2, add a line.
    status, out = service.revise(old, {"fields": {"lines": _lines(
        ("1", "Consulting", "1200", "the kitchen consult"), ("2", "Design", "350", "logo"),
        ("1", "Consulting", "80", "travel"))}})
    assert status == 200, out
    new = _item(bridge, out["new_id"])
    assert [r for r in new.card["rows"] if r[0].startswith("Line")] == [
        ["Line 1", "Consulting, $1,200, for the kitchen consult"],
        ["Line 2", "Design, $350, for logo"], ["Line 3", "Consulting, $80, for travel"]]
    assert ["Total", "$1,630 plus any tax"] in new.card["rows"]
    assert bridge.action_state(old) != "requested"


def test_the_same_lines_written_another_way_change_nothing(acme):
    bridge, state, _, service = acme
    _three(state)
    old = state.pending_readback_id
    same = json.dumps(json.loads(_item(bridge, old).card["edit"]["lines"]), indent=2)
    status, out = service.revise(old, {"fields": {"lines": same}})
    assert status == 409 and "nothing was changed" in out["message"]


@pytest.mark.parametrize("fields,words", [
    ({"amount": "1700"}, "this page is out of date. Reload it to change this invoice."),
    ({"lines": _lines(("4", "Widgets", "10", ""), ("1", "Consulting", "5", ""))},
     "the item on line 1 isn't active in QuickBooks any more. Pick another. Nothing was "
     "changed."),
    ({"lines": "[{\"item_id\": \"1\", \"amount\": \"5\", \"evil\": \"x\"}]"},
     "I couldn't read those lines. Reload the page and try again."),
    ({"lines": _lines(*[("1", "Consulting", "5", "")] * 11)},
     "an invoice here can have up to 10 lines. Remove one, then save."),
    ({"lines": "x" * 8001}, "I didn't get the changes."),
])
def test_odd_line_edits_change_nothing(acme, fields, words):
    bridge, state, _, service = acme
    _three(state)
    old = state.pending_readback_id
    status, out = service.revise(old, {"fields": fields})
    assert status == 409 and words in out["message"], out
    assert bridge.action_state(old) == "requested"


def test_a_one_line_invoice_can_become_two_and_old_fields_still_edit_one(acme):
    bridge, state, _, service = acme
    _three(state, more_lines=None)
    old = state.pending_readback_id
    status, out = service.revise(old, {"fields": {"amount": "1300"}})     # an older page
    assert status == 200, out
    one = out["new_id"]
    assert ["Amount", "$1,300 plus any tax"] in _item(bridge, one).card["rows"]
    status, out = service.revise(one, {"fields": {"lines": _lines(
        ("1", "Consulting", "1300", "the kitchen consult"), ("2", "Design", "200", ""))}})
    assert status == 200, out
    assert "lines" in __import__("state_db").get_pending_action(
        bridge._config, out["new_id"])["payload"]


# -- the call, Slack and the app -------------------------------------------------------------------


def test_the_call_and_slack_can_say_more_lines():
    from mwp_voice.slack_chat import SLACK_TOOLS

    spec = SLACK_TOOLS["propose_invoice"]["parameters"]
    assert spec["properties"]["more_lines"] == {"type": "array", "items": {"type": "string"}}
    assert "more_lines" not in spec["required"]
    text = (ROOT / "voice" / "mwp_voice" / "livekit_worker.py").read_text(encoding="utf-8")
    assert "more_lines: list[str] | None = None" in text
    assert "amount (the first line's amount, a number, not the total)" in text


def test_the_app_edits_an_invoice_as_a_line_list():
    html = (ROOT / "ui" / "app" / "index.html").read_text(encoding="utf-8")
    for words in ("'quickbooks.create_invoice': [{ key: 'lines', label: 'Lines', type: 'lines' }",
                  "'Add a line'", "var MAX_LINES = 10;", "fields.lines = editLines.value();",
                  "' needs a product or service.'", "' needs an amount.'",
                  "No products or services in QuickBooks yet.", "Total before tax: $",
                  "editLines.failed();", "'Up to 10 lines.'",
                  "if (editLines && o.item) editLines.setItems(o.item);",
                  "f.type === 'lines'; });"):
        assert words in html
