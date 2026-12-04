"""WP72: Docs, Sheets and Drive on a call.

Covers the escaped Drive query (the model's words never shape Google's
query language), the switch, the reads on the sample workspace, and the
whole write road: propose -> exact read-back -> yes -> execute through
the guarded path, with the refusals that must happen before anything is
claimed and the "check" wording once Google may have been reached.
"""
from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "shared" / "scripts", ROOT / "skills" / "daily-briefing" / "scripts", ROOT / "voice"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from mwp_voice import google_files as gf  # noqa: E402
from mwp_voice.foundation_bridge import VoiceBridge  # noqa: E402
from mwp_voice.free_conversation import FreeCallState, build_instructions  # noqa: E402

SHEET = "sheetQ4leads0001"
DOC = "docProposal0001"


# -- the pure rules ----------------------------------------------------------


def test_drive_query_is_escaped_and_keeps_its_shape():
    q = gf.drive_query("Q4 leads")
    assert q == "name contains 'Q4 leads' and trashed = false"
    # A quote or backslash in the words can never close the string early.
    evil = gf.drive_query("x' or name contains '")
    assert evil == "name contains 'x\\' or name contains \\'' and trashed = false"
    assert gf.drive_query("a\\b") == "name contains 'a\\\\b' and trashed = false"
    assert gf.drive_query("leads", "sheet").endswith(f"mimeType = '{gf.SHEET_MIME}'")
    assert gf.drive_query("leads", "folder").endswith("trashed = false")  # unknown kind ignored
    assert gf.drive_query("   ") is None
    assert len(gf.drive_query("x" * 500)) < 120  # capped


def test_switch_is_off_unless_exactly_one():
    assert not gf.enabled({})
    assert not gf.enabled({gf.FLAG: "true"})
    assert gf.enabled({gf.FLAG: "1"})


def test_file_ids_are_checked():
    assert gf.file_id_ok(SHEET)
    for bad in ("", "short", "../etc/passwd", "a b c d e f g h", "x" * 200):
        assert not gf.file_id_ok(bad)


def test_found_text_never_invents_and_asks_when_unsure():
    assert "never guess a file" in gf.found_text("nope", [])
    one = gf.found_text("q4", [{"id": SHEET, "name": "Q4 Leads", "mimeType": gf.SHEET_MIME}])
    assert f"id {SHEET}" in one and "(sheet," in one and "ask the owner which" not in one
    two = gf.found_text("q", [{"id": SHEET, "name": "A"}, {"id": DOC, "name": "B"}])
    assert "ask the owner which" in two
    assert "bad" not in gf.found_text("q", [{"id": "bad", "name": "bad"}])


def test_sheet_and_doc_text_are_capped():
    rows = [[f"r{i}", "x" * 500] + ["c"] * 20 for i in range(40)]
    text = gf.sheet_text("Big", {"values": rows})
    assert "40 rows" in text and f"first {gf.MAX_ROWS} of 40" in text
    assert "r25" not in text and "x" * 61 not in text
    long = gf.doc_text({"title": "T", "text": "word " * 1000})
    assert long.endswith("(That is the start; the doc goes on.)")
    assert gf.sheet_text("E", {}) == "The sheet 'E' is empty."


@pytest.mark.parametrize("meta,values,words", [
    ({"mimeType": gf.DOC_MIME, "name": "D"}, ["a"], "not a Google Sheet"),
    ({"mimeType": gf.SHEET_MIME, "name": "S"}, ["", " "], "nothing to put"),
    ({"mimeType": gf.SHEET_MIME, "name": "S"}, ["v"] * 13, "at most 12"),
])
def test_sheet_row_refusals_are_sentences(meta, values, words):
    with pytest.raises(gf.FileRefused, match=words):
        gf.plan_sheet_row(SHEET, meta, values)


def test_doc_refusals():
    for title, body, words in (("", "b", "needs a title"), ("T", " ", "needs something"),
                               ("T", "x" * (gf.MAX_DOC_BODY + 1), "too long")):
        with pytest.raises(gf.FileRefused, match=words):
            gf.plan_doc(title, body)


def test_readback_golden_and_marks():
    plan = gf.plan_sheet_row(SHEET, {"mimeType": gf.SHEET_MIME, "name": "Q4 Leads"},
                             ["Dana Ruiz", "1200", "paid"])
    p = plan.payload()
    assert gf.readback(gf.SHEETS_APPEND, p) == (
        "To confirm: I'll add a new row at the bottom of your 'Q4 Leads' sheet: "
        "Dana Ruiz, 1200, paid."
    )
    assert gf.readback_marks(gf.SHEETS_APPEND, p) == ("Q4 Leads", "Dana Ruiz", "1200", "paid")
    d = gf.plan_doc("Notes", "Short body.").payload()
    assert gf.readback(gf.DOCS_CREATE, d) == (
        "To confirm: I'll create a new Google Doc called 'Notes' in your Drive, saying: Short body."
    )
    # The whole doc is read back, so its first and last words are marks.
    body = "First line here.\n\nMiddle " + "word " * 100 + "and the very last words."
    marks = gf.readback_marks(gf.DOCS_CREATE, gf.plan_doc("Notes", body).payload())
    assert marks[0] == "Notes" and marks[1].startswith("First line here. Middle")
    assert marks[2].endswith("and the very last words.")


def test_payload_problem():
    assert gf.payload_problem(gf.SHEETS_APPEND, {"spreadsheet_id": "x", "title": "T", "values": ["a"]}) == "it names no sheet"
    assert gf.payload_problem(gf.SHEETS_APPEND, {"spreadsheet_id": SHEET, "title": "T", "values": []}) == "it has no values"
    assert gf.payload_problem(gf.DOCS_CREATE, {"title": "T", "body": ""}) == "it has no text"
    assert gf.payload_problem(gf.DOCS_CREATE, {"title": "T", "body": "x" * 1001}) == "its text is too long to read back"
    assert "not set up on a call" in gf.payload_problem("drive.delete", {})
    assert gf.payload_problem(gf.DOCS_CREATE, {"title": "T", "body": "b"}) is None


# -- the sample workspace ----------------------------------------------------


@pytest.fixture()
def call(tmp_path, monkeypatch):
    monkeypatch.setenv("CHIEF_OF_STAFF_HERMES_HOME", str(tmp_path / "standin-home"))
    monkeypatch.setenv(gf.FLAG, "1")
    with VoiceBridge.sample(tmp_path / "ws") as bridge:
        yield bridge, FreeCallState(bridge, owner_name="Demo Owner")


def test_switched_off_every_file_tool_says_so_and_queues_nothing(call, monkeypatch):
    bridge, state = call
    monkeypatch.delenv(gf.FLAG)
    before = len(bridge.queue_items())
    for reply in (state.find_files("leads"), state.read_sheet(SHEET), state.read_doc(DOC),
                  state.propose_sheet_row(SHEET, ["a"]), state.propose_doc("T", "b")):
        assert "I can't open your Drive files yet" in reply
    assert len(bridge.queue_items()) == before


def test_reads_on_the_sample_workspace(call):
    bridge, state = call
    found = state.find_files("Q4 lea'ds", "sheet")
    assert f"id {SHEET}" in found
    assert bridge._mailbox.queries[-1] == (
        f"name contains 'Q4 lea\\'ds' and trashed = false and mimeType = '{gf.SHEET_MIME}'"
    )
    sheet = state.read_sheet(SHEET)
    assert "The sheet 'Q4 Leads'" in sheet and "Dana | 1200 | paid" in sheet
    assert "isn't a Google Sheet" in state.read_sheet(DOC)
    assert "haven't found that sheet" in state.read_sheet("../x")
    assert "three shoots" in state.read_doc(DOC)


def test_a_failed_read_is_plain_and_never_raw(call):
    bridge, state = call
    with patch.object(bridge._mailbox, "sheets_read", side_effect=RuntimeError("SCOPE_NOT_GRANTED: x")):
        assert "doesn't include that yet" in state.read_sheet(SHEET)
    with patch.object(bridge._mailbox, "docs_read", side_effect=RuntimeError("boom 500 secret-ish")):
        reply = state.read_doc(DOC)
    assert reply == "I couldn't open that just now."


def test_sheet_row_reads_back_then_yes_adds_through_the_guarded_path(call):
    bridge, state = call
    reply = state.propose_sheet_row(SHEET, ["Dana Ruiz", "1200", "paid"])
    assert reply.startswith("Proposed, not added.")
    assert "sheet: Dana Ruiz, 1200, paid." in reply
    action_id = state.pending_readback_id
    assert bridge.action_state(action_id) == "requested"
    assert getattr(bridge._mailbox, "rows", []) == []  # nothing changed yet
    item = next(i for i in bridge.queue_items() if i.action_id == action_id)
    assert item.kind == "sheet" and item.to is None

    # Leaving out one value means the read-back was not delivered.
    assert not state.note_spoken("I'll add Dana Ruiz, 1200 to your 'Q4 Leads' sheet.")
    assert state.note_spoken(item.readback())
    assert state.note_owner_utterance("Yes, go ahead") == action_id
    done = state.execute(action_id)
    assert "Done. The row is in your 'Q4 Leads' sheet." in done
    assert bridge.action_state(action_id) == "executed"
    assert bridge._mailbox.rows == [(SHEET, ["Dana Ruiz", "1200", "paid"])]


def test_doc_reads_back_then_yes_creates(call):
    bridge, state = call
    reply = state.propose_doc("Acme follow-up", "Thanks for the call. Next steps below.")
    assert reply.startswith("Proposed, not created.")
    action_id = state.pending_readback_id
    item = next(i for i in bridge.queue_items() if i.action_id == action_id)
    assert item.kind == "doc"
    assert state.note_spoken(item.readback())
    assert state.note_owner_utterance("yes") == action_id
    assert "Done. Your new doc 'Acme follow-up' is in your Drive." in state.execute(action_id)
    assert bridge._mailbox.docs == ["Acme follow-up"]


def test_refused_proposals_queue_nothing(call):
    bridge, state = call
    before = len(bridge.queue_items())
    assert state.propose_sheet_row(DOC, ["a"]).startswith("Nothing was queued.")
    assert state.propose_sheet_row("made-up", ["a"]).startswith("Nothing was queued.")
    assert state.propose_doc("", "b").startswith("Nothing was queued.")
    assert len(bridge.queue_items()) == before


def test_malformed_item_is_refused_before_claim(call):
    import state_db

    bridge, _ = call
    action = state_db.create_pending_action(
        bridge._config, gf.SHEETS_APPEND, "demo", "x",
        {"spreadsheet_id": "x", "title": "T", "values": ["a"]}, summary="Add a row",
    )
    assert bridge.action_problem(action["id"]) == "it names no sheet"
    bridge.gateway.confirm(action["id"], "clear_yes", "owner")
    outcome = bridge.execute(action["id"])
    assert (outcome.ok, outcome.stage) == (False, "invalid")
    assert bridge.action_state(action["id"]) == "approved"  # nothing claimed
    assert getattr(bridge._mailbox, "rows", []) == []


@pytest.mark.parametrize("kind,method,where", [
    ("sheet", "sheets_append_row", "your 'T' sheet"),
    ("doc", "docs_create", "your Drive"),
])
def test_failure_after_google_may_have_been_reached_says_check(call, kind, method, where):
    bridge, state = call
    if kind == "sheet":
        bridge._mailbox.files[SHEET] = dict(bridge._mailbox.files[SHEET], name="T")
        state.propose_sheet_row(SHEET, ["a"])
    else:
        state.propose_doc("T", "b")
    action_id = state.pending_readback_id
    bridge.gateway.confirm(action_id, "clear_yes", "owner")
    with patch.object(type(bridge._mailbox), method, side_effect=TimeoutError("read timed out")):
        outcome = bridge.execute(action_id)
    assert outcome.ok is False
    assert outcome.message == f"I couldn't confirm that went through. Please check {where} first, so we don't add it twice."
    assert bridge.action_state(action_id) == "failed"
    assert bridge.execute(action_id).stage == "not_approved"  # never re-run


def test_app_queue_carries_the_card_fields(call):
    from mwp_voice.workspace_api import WorkspaceApiService

    bridge, state = call
    state.propose_sheet_row(SHEET, ["Dana", "1200"])
    state.propose_doc("Notes", "Body text.")
    status, data = WorkspaceApiService(bridge).queue()
    assert status == 200
    sheet = next(i for i in data["items"] if i["kind"] == "sheet")
    assert sheet["file_title"] == "Q4 Leads" and sheet["row"] == ["Dana", "1200"]
    doc = next(i for i in data["items"] if i["kind"] == "doc")
    assert doc["file_title"] == "Notes"
    assert doc["body"] == "Body text."  # the card shows the doc's full text
    assert sheet["body"] == ""


def test_prompt_carries_the_files_rule():
    text = build_instructions(assistant_name="WorkPal", business_name="Demo Co", owner_name="Demo Owner")
    assert "find_files" in text and "propose_sheet_row" in text
    assert "Never make up a file or an id" in text


def test_app_card_has_its_own_words_per_kind():
    html = (ROOT / "ui" / "app" / "index.html").read_text(encoding="utf-8")
    for words in ("Yes, add it", "Approve and add", "Yes, create it", "Approve and create",
                  "'Added'", "'Created'", r"'your \u2018' + (item.file_title || '') + '\u2019 sheet'", "'your Drive'",
                  "'Nothing is ' + (kind === 'sheet' ? 'added' : 'created') + ' until you approve."):
        assert words in html


def test_a_sheet_or_doc_settling_mid_call_is_never_called_an_email():
    from mwp_voice.item_watch import settled_line

    assert settled_line({"state": "executed", "type": "sheets.append"}) == "That row is in your sheet."
    assert settled_line({"state": "executed", "type": "docs.create"}) == "Your new doc is in your Drive."
    failed = settled_line({"state": "failed", "type": "sheets.append", "error": "timeout"})
    assert "check the sheet first" in failed and "email" not in failed
    assert settled_line({"state": "approved", "type": "docs.create"}) is None


# -- code review fixes --------------------------------------------------------


@pytest.mark.parametrize("action_type,payload", [
    # The engine's document-preparer shapes: a tab range, a folder, no title.
    (gf.SHEETS_APPEND, {"spreadsheet_id": SHEET, "values": ["a"], "range": "Sheet2!A:C"}),
    (gf.SHEETS_APPEND, {"spreadsheet_id": SHEET, "title": "Q4 Leads", "values": ["a"], "range": "Sheet2!A:C"}),
    (gf.DOCS_CREATE, {"title": "T", "body": "b", "parent_id": "folder0000001"}),
])
def test_an_item_queued_elsewhere_is_never_run_from_the_call(call, action_type, payload):
    import state_db

    bridge, _ = call
    assert not gf.owns(action_type, payload)
    action = state_db.create_pending_action(
        bridge._config, action_type, "demo", "t", payload, summary="engine item",
    )
    item = next(i for i in bridge.queue_items() if i.action_id == action["id"])
    assert item.kind not in ("sheet", "doc")  # never a sheet/doc card with 'None'
    bridge.gateway.confirm(action["id"], "clear_yes", "owner")
    outcome = bridge.execute(action["id"])
    assert (outcome.ok, outcome.stage) == (False, "unsupported")
    assert bridge.action_state(action["id"]) == "approved"  # never claimed
    assert getattr(bridge._mailbox, "rows", []) == [] and getattr(bridge._mailbox, "docs", []) == []


def test_a_doc_is_read_back_in_full_and_skipping_the_body_does_not_count(call):
    bridge, state = call
    body = "Thanks for the call today.\nNext steps: send the quote by Friday."
    state.propose_doc("Acme follow-up", body)
    action_id = state.pending_readback_id
    item = next(i for i in bridge.queue_items() if i.action_id == action_id)
    assert "Next steps: send the quote by Friday." in item.readback()
    assert not state.note_spoken("I'll create a new Google Doc called 'Acme follow-up' in your Drive.")
    assert state.note_spoken(item.readback().replace(" ", "  "))  # spacing never decides it
    assert state.propose_doc("Long", "word " * 300).startswith("Nothing was queued.")


def test_a_sheet_reconnect_is_never_recorded_as_email(call):
    bridge, state = call
    state.propose_sheet_row(SHEET, ["a"])
    action_id = state.pending_readback_id
    bridge.gateway.confirm(action_id, "clear_yes", "owner")
    with patch.object(bridge, "_note_connection_problem") as noted, \
            patch.object(type(bridge._mailbox), "sheets_append_row",
                         side_effect=RuntimeError("NOT_AUTHENTICATED: token expired")):
        outcome = bridge.execute(action_id)
    assert (outcome.ok, outcome.stage) == (False, "reconnect")
    assert "Nothing was changed." in outcome.message and "sent" not in outcome.message
    noted.assert_not_called()


def test_an_outlook_business_never_gets_the_file_tools(call, monkeypatch):
    bridge, state = call
    monkeypatch.setattr(bridge, "_provider", "m365")
    assert not bridge.files_supported()
    for reply in (state.find_files("leads"), state.propose_doc("T", "b")):
        assert "I can't open your Drive files yet" in reply


def test_a_sheet_that_cannot_be_opened_is_not_called_the_wrong_kind(call, monkeypatch):
    bridge, state = call
    monkeypatch.setattr(bridge._mailbox, "files_get", lambda file_id: {})
    reply = state.propose_sheet_row(SHEET, ["a"])
    assert reply == "Nothing was queued. Tell the owner: I couldn't open that sheet just now."
