"""WP79c-2: the owner's own brief questions, on a call and in Slack.

* check_brief_question runs the read now (the WP79c-1 checks) and holds
  the checked question while it is read back; nothing is kept yet;
* add_brief_question takes no words: it adds exactly what was read
  back, once, within ten minutes, re-checking room and repeats;
* refusals keep nothing and say why; a request is noted as a brief card;
* list and remove by the owner's words, with a question when unclear;
* Slack: the same tools, "slack" on the record, its own prompt line;
* the switch off (or no reads): the prompt is unchanged, the tools refuse;
* an unverified caller can't use them.
"""
from __future__ import annotations

import sys
import time
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "tests", ROOT / "shared" / "scripts", ROOT / "voice"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from test_composio_apps_wp79a import _connect, fake  # noqa: E402,F401

from mwp_voice import brief_questions as bq  # noqa: E402
from mwp_voice import connect_cards as cc  # noqa: E402

GOOD = "Oak & Ivy owes $2,000 on invoice 1042."


class Model:
    def __init__(self, text=GOOD):
        self.text, self.calls = text, 0

    async def step(self, messages, tools):
        assert tools == {}
        self.calls += 1
        return {"text": self.text}


@pytest.fixture()
def call(tmp_path, monkeypatch, fake):
    from mwp_voice.foundation_bridge import VoiceBridge
    from mwp_voice.free_conversation import FreeCallState

    monkeypatch.setenv("CHIEF_OF_STAFF_HERMES_HOME", str(tmp_path / "standin-home"))
    monkeypatch.setenv(bq.FLAG, "1")
    model = Model()
    monkeypatch.setattr(bq, "_model", lambda env: model)
    with VoiceBridge.sample(tmp_path / "ws") as bridge:
        _connect(Path(bridge.root), fake)
        state = FreeCallState(bridge, owner_name="Demo Owner")
        state.model = model
        yield state, Path(bridge.root)


def test_check_reads_back_and_keeps_nothing_until_the_yes(call):
    state, root = call
    out = state.check_brief_question("Who owes me the most?", "app:quickbooks.owed")
    assert ("\"Each morning I'll check QuickBooks and answer: 'Who owes me the most?' Today: "
            + GOOD + " Shall I add it?\"") in out
    assert "Only after a yes, call add_brief_question" in out
    assert bq.load(root) == []
    if sys.platform != "win32":
        assert (root / bq.PENDING).stat().st_mode & 0o777 == 0o600
    # The model can't add in the same turn, or on an unclear answer: the owner's own yes.
    assert state.add_brief_question().startswith("Nothing was added yet: it needs the owner's")
    state.note_owner_utterance("sure")
    assert state.add_brief_question().startswith("Nothing was added yet")
    state.note_owner_utterance("yes, add it")
    assert state.add_brief_question() == (
        "Added. Say: \"Done. You'll hear 'Who owes me the most?' in tomorrow's brief.\"")
    kept = bq.load(root)
    assert [(q["question"], q["source"], q["via"]) for q in kept] == [
        ("Who owes me the most?", "app:quickbooks.owed", "call")]
    # A second yes adds nothing: what was read back is taken once.
    assert state.add_brief_question().startswith("Nothing was added: there is no question waiting")
    assert len(bq.load(root)) == 1


def test_a_held_question_goes_stale_after_ten_minutes(call, monkeypatch):
    state, root = call
    state.check_brief_question("Who owes me the most?", "app:quickbooks.owed")
    later = time.time() + bq.PENDING_SECONDS + 5
    monkeypatch.setattr(time, "time", lambda: later)
    state.note_owner_utterance("yes")
    assert state.add_brief_question().startswith("Nothing was added")
    assert bq.load(root) == []


def test_add_checks_room_and_repeats_again(call):
    state, root = call
    state.check_brief_question("Who owes me the most?", "app:quickbooks.owed")
    held = bq.take(root, time.time())
    bq.add(root, held, via="app", today=date(2026, 12, 4))
    bq.hold(root, held, time.time())  # the same question, held again
    state.note_owner_utterance("yes")
    assert state.add_brief_question().startswith(
        "Nothing was added. Say: \"That's already in your brief, as 'Who owes me the most?'")


def test_a_refusal_keeps_nothing_and_notes_a_brief_card(call):
    state, root = call
    out = state.check_brief_question("Which deals closed?", "app:salesforce.deals")
    assert out.startswith("Nothing was added. Say: \"None of your connected apps can answer")
    assert [c.get("brief") for c in cc.recent_notices(root)] == [True]
    assert not (root / bq.PENDING).exists()
    assert state.add_brief_question().startswith("Nothing was added")


def test_an_outage_is_try_again_and_notes_nothing(call, fake):
    state, root = call
    fake.tool_answer = (500, {})
    out = state.check_brief_question("Who owes me the most?", "app:quickbooks.owed")
    assert "I couldn't reach QuickBooks just now" in out
    assert cc.recent_notices(root) == []


def test_list_and_remove_by_the_owners_words(call):
    state, root = call
    assert state.brief_questions() == (
        "Say: You haven't added any brief questions yet. Just say 'add to my brief' and "
        "the question.")
    for question in ("Who owes me the most?", "Which customer owes the most this month?"):
        state.check_brief_question(question, "app:quickbooks.owed")
        state.note_owner_utterance("yes")
        assert state.add_brief_question().startswith("Added")
        if question.startswith("Who"):
            (root / bq.FILE).write_text((root / bq.FILE).read_text().replace(
                '"query": ""', '"query": "x"'), encoding="utf-8")  # let the second one in
    assert state.brief_questions() == (
        "Say: You have two: 'Who owes me the most?' from QuickBooks, and "
        "'Which customer owes the most this month?' from QuickBooks.")
    assert state.remove_brief_question("owes the most") == (
        "Say: \"Which one: 'Who owes me the most?' or "
        "'Which customer owes the most this month?'?\"")
    # Not the exact words: asked first, nothing removed.
    out = state.remove_brief_question("the one about this month")
    assert out.startswith("Nothing was removed yet. Ask: \"Remove 'Which customer owes the "
                          "most this month?'?\"")
    assert len(bq.load(root)) == 2
    assert state.remove_brief_question("Which customer owes the most this month?") == (
        "Say: \"Removed 'Which customer owes the most this month?'. It's out of your brief "
        "from tomorrow.\"")
    assert [q["question"] for q in bq.load(root)] == ["Who owes me the most?"]
    assert state.remove_brief_question("payroll") == (
        "Say: \"I couldn't find that one. Which one: 'Who owes me the most?'?\"")
    assert state.remove_brief_question("who owes me the most") == (
        "Say: \"Removed 'Who owes me the most?'. It's out of your brief from tomorrow.\"")
    assert state.remove_brief_question("anything") == (
        "Say: \"You don't have any brief questions to remove.\"")


def test_the_switch_off_refuses_and_reads_nothing(call, monkeypatch, fake):
    state, root = call
    monkeypatch.delenv(bq.FLAG)
    before = len(fake.calls)
    for out in (state.brief_questions(),
                state.check_brief_question("Who owes me the most?", "app:quickbooks.owed"),
                state.add_brief_question(), state.remove_brief_question("x")):
        assert out == state._BRIEF_OFF
    assert len(fake.calls) == before and not (root / bq.PENDING).exists()


def test_an_unverified_caller_cannot_use_them(tmp_path, monkeypatch, fake):
    from mwp_voice.foundation_bridge import VoiceBridge
    from mwp_voice.free_conversation import FreeCallState

    monkeypatch.setenv("CHIEF_OF_STAFF_HERMES_HOME", str(tmp_path / "standin-home"))
    monkeypatch.setenv(bq.FLAG, "1")
    with VoiceBridge.sample(tmp_path / "ws") as bridge:
        state = FreeCallState(bridge, owner_name="Demo Owner", caller_verified=False)
        assert state.brief_questions() == state._LIMITED_REFUSAL
        assert state.check_brief_question("Who?", "app:quickbooks.owed") == state._LIMITED_REFUSAL
        assert state.add_brief_question() == state._LIMITED_REFUSAL
        assert not (Path(bridge.root) / bq.PENDING).exists()


# -- Slack ------------------------------------------------------------------------------------


def test_slack_runs_the_same_check_then_add(call):
    from mwp_voice.slack_chat import SLACK_TOOLS, SlackOwnerChat

    state, root = call
    chat = SlackOwnerChat(state._bridge, assistant_name="Pal", business_name="B",
                          owner_name="Ada")
    # add takes no words: the model can't change what was read back.
    assert SLACK_TOOLS["add_brief_question"]["parameters"]["properties"] == {}
    out = chat.call_tool("check_brief_question", {"question": "Who owes me the most?",
                                                  "source": "app:quickbooks.owed"})
    assert "Shall I add it?" in out
    # A yes on the call doesn't add what was read back in Slack.
    state.note_owner_utterance("yes")
    assert state.add_brief_question().startswith("Nothing was added: there is no question")
    # A new message is a new chat: what was read back is held on disk, not in memory.
    chat = SlackOwnerChat(state._bridge, assistant_name="Pal", business_name="B",
                          owner_name="Ada")
    chat._state.heard_owner("Yes please")
    assert chat.call_tool("add_brief_question", {"question": "something else"}).startswith("Added")
    assert [(q["question"], q["via"]) for q in bq.load(root)] == [("Who owes me the most?", "slack")]


# -- the prompts ------------------------------------------------------------------------------


def test_the_prompts_change_only_with_the_switch_and_reads_on(monkeypatch, fake):
    from mwp_voice.free_conversation import build_instructions
    from mwp_voice.slack_chat import slack_instructions

    names = dict(assistant_name="Pal", business_name="Sample Co", owner_name="Demo Owner")
    monkeypatch.delenv(bq.FLAG, raising=False)
    assert "check_brief_question" not in build_instructions(**names)
    assert "check_brief_question" not in slack_instructions(**names)
    monkeypatch.setenv(bq.FLAG, "1")
    call_text, slack_text = build_instructions(**names), slack_instructions(**names)
    assert "say \"One moment, I'll see if I can answer that.\", then call check_brief_question" in call_text
    assert "Call add_brief_question only after a clear yes" in call_text
    assert "the owner's typed yes is enough for it" in slack_text
    assert "One moment" not in slack_text
    monkeypatch.delenv("MWP_COMPOSIO_APPS")  # no reads: nothing to answer from
    for k in ("MWP_HUB_READS",):
        monkeypatch.delenv(k, raising=False)
    assert "check_brief_question" not in build_instructions(**names)


def test_a_held_question_is_taken_once_by_concurrent_takers(call):
    # Threads stand in for the call and Slack processes: the claim is an
    # atomic rename of the file, the same across processes.
    import threading

    state, root = call
    state.check_brief_question("Who owes me the most?", "app:quickbooks.owed")
    got, gate = [], threading.Barrier(4)

    def one():
        gate.wait()
        got.append(bq.take(root, time.time()))

    threads = [threading.Thread(target=one) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(1 for g in got if g is not None) == 1
    assert not list(root.glob(bq.PENDING + "*"))  # no claimed copies left behind
