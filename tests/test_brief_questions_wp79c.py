"""WP79c-1: the owner's own morning-brief questions, in the app.

* a question is kept only after its read runs now and the answer passes
  the WP67b checks (every number from the data, a name or number from
  the data); Composio-shaped QuickBooks data drives the real read path;
* refusals keep nothing: too short, a repeat, a fixed brief line, the
  fourth question, no app that covers it, a failed read or an unchecked
  sentence; the last three note the request as a brief card;
* the brief: the owner's lines after QuickBooks and before HubSpot and
  the hub, in the same spoken cap, with their own day cache;
* the switch: MWP_BRIEF_QUESTIONS=1 on the worker and the web, else 404;
* the worker and web routes, and the app card's words.
"""
from __future__ import annotations

import json
import sys
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "tests", ROOT / "shared" / "scripts", ROOT / "voice"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import composio_reads as cr  # noqa: E402
from test_composio_apps_wp79a import INVOICES, _connect, _invoice, fake  # noqa: E402,F401

from mwp_voice import brief_questions as bq  # noqa: E402
from mwp_voice import connect_cards as cc  # noqa: E402
from mwp_voice import hub_brief  # noqa: E402

TODAY = date(2026, 12, 4)
NOW = datetime(2026, 12, 4, 13, 0, tzinfo=timezone.utc)
APP = ROOT / "ui" / "app" / "index.html"


class Model:
    """The one model turn: says ``text``; records what it was shown."""

    def __init__(self, text):
        self.text, self.seen = text, []

    async def step(self, messages, tools):
        assert tools == {}
        self.seen.append(messages[-1]["content"])
        return {"text": self.text}


GOOD = "Oak & Ivy owes $2,000 on invoice 1042."


def _json(value):
    return json.dumps(value).encode("utf-8")


@pytest.fixture()
def on(fake, monkeypatch, tmp_path):
    monkeypatch.setenv(bq.FLAG, "1")
    _connect(tmp_path, fake)
    return tmp_path


def _check(root, question="Who owes me the most?", source="app:quickbooks.owed", query="",
           text=GOOD, notes=None, **kw):
    model = Model(text)
    noted = notes if notes is not None else []
    checked = bq.check({}, root, question, source, query, today=TODAY,
                       model_factory=lambda: model,
                       note_request=lambda app, q: noted.append((app, q)), **kw)
    return checked, model


# -- checking and keeping ---------------------------------------------------------------------


def test_a_question_is_kept_only_after_its_read_answers_it(on, fake):
    checked, model = _check(on)
    assert checked.answer == GOOD and checked.source.name == "QuickBooks"
    # The model saw the code-built answer from the real QuickBooks read.
    assert "Oak & Ivy" in model.seen[0] and "1042" in model.seen[0]
    assert bq.load(on) == []  # checking keeps nothing
    q = bq.add(on, checked, via="app", today=TODAY)
    assert bq.load(on) == [{"id": q["id"], "question": "Who owes me the most?",
                            "source": "app:quickbooks.owed", "query": "", "name": "QuickBooks",
                            "added": "2026-12-04", "via": "app"}]
    assert bq.added_line(checked) == ("Added. Today's answer: " + GOOD
                                      + " You'll hear it in tomorrow's brief.")
    if sys.platform != "win32":
        assert (on / bq.FILE).stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("text", [
    "Oak & Ivy owes $9,999.",                 # a number not in the data
    "Someone owes about two thousand.",       # number words, nothing from the data
    "See https://example.com for invoice 1042.",
])
def test_an_unchecked_answer_keeps_nothing_and_notes_the_request(on, text):
    notes = []
    with pytest.raises(bq.QuestionRefused) as exc:
        _check(on, text=text, notes=notes)
    assert str(exc.value) == ("I can't answer that from QuickBooks yet, so I didn't add it. "
                              "I've noted that you asked, and we'll let you know when it's ready.")
    assert notes == [("QuickBooks", "Who owes me the most?")]
    assert bq.load(on) == []


def test_a_failed_read_keeps_nothing_and_notes_nothing(on, fake):
    fake.tool_answer = (500, {})
    notes = []
    with pytest.raises(bq.QuestionRefused) as exc:
        _check(on, notes=notes)
    assert str(exc.value) == ("I couldn't reach QuickBooks just now, so I didn't add it. "
                              "Try again in a few minutes.")
    assert notes == [] and bq.load(on) == []


def test_two_wordings_of_the_same_read_are_one_question(on):
    first, second = _check(on)[0], _check(on, question="Who is behind on paying?")[0]
    bq.add(on, first, via="app", today=TODAY)
    with pytest.raises(bq.QuestionRefused, match=r"as 'Who owes me the most\?'"):
        bq.add(on, second, via="app", today=TODAY)


def test_nothing_today_is_a_pass(on):
    checked, _ = _check(on, text="NONE")
    assert checked.answer == ""
    assert bq.added_line(checked) == ("Added. Today: nothing to report. "
                                      "You'll hear it in tomorrow's brief.")


def test_no_app_that_covers_it_is_a_plain_refusal_and_a_noted_request(on):
    notes = []
    with pytest.raises(bq.QuestionRefused) as exc:
        _check(on, source="app:salesforce.deals", notes=notes)
    assert str(exc.value).startswith("None of your connected apps can answer that yet")
    assert notes == [(bq.ANY_APP, "Who owes me the most?")]


def test_the_fixed_brief_lines_repeats_and_the_cap_are_refused(on, fake):
    owed = fake.tool_answer
    with pytest.raises(bq.QuestionRefused, match="'which invoices are overdue'"):
        _check(on, question="Overdue invoices?", source="app:quickbooks.overdue")
    for i, (question, source, query) in enumerate([
            ("Who owes me the most?", "app:quickbooks.owed", ""),
            ("How is Oak & Ivy doing?", "app:quickbooks.customer", "Oak & Ivy"),
            ("How is Birch Studio doing?", "app:quickbooks.customer", "Birch Studio")]):
        fake.tool_answer = owed if i == 0 else (200, {"successful": True, "data": {
            "QueryResponse": {"Customer": [{"DisplayName": "Oak & Ivy", "Balance": 2000}]}}})
        bq.add(on, _check(on, question, source, query, text="Oak & Ivy owes $2,000.")[0],
               via="app", today=TODAY)
    with pytest.raises(bq.QuestionRefused, match="already in your brief, as 'Who owes me the most"):
        _check(on, question="who owes me the most")
    with pytest.raises(bq.QuestionRefused, match="already in your brief"):
        _check(on, question="Oak?", source="app:quickbooks.customer", query="oak & ivy")
    with pytest.raises(bq.QuestionRefused) as full:
        _check(on, question="Anything else?", source="app:quickbooks.customer", query="Cedar")
    assert str(full.value) == (
        "Your brief already has three: 'Who owes me the most?', 'How is Oak & Ivy doing?' and "
        "'How is Birch Studio doing?'. Which one should I swap out?")
    with pytest.raises(bq.QuestionRefused, match="What should I check"):
        _check(on, question=" ?? ")


def test_a_read_that_needs_words_asks_for_them(on):
    with pytest.raises(bq.QuestionRefused, match=r"What should I look for in QuickBooks\?"):
        _check(on, source="app:quickbooks.customer")


def test_remove_and_a_damaged_store(on):
    q = bq.add(on, _check(on)[0], via="call", today=TODAY)
    assert q["via"] == "call"
    assert bq.remove(on, "q-nope") is None
    assert bq.remove(on, q["id"])["id"] == q["id"] and bq.load(on) == []
    (on / bq.FILE).write_text("{not json", encoding="utf-8")
    assert bq.load(on) == []


# -- the request card -------------------------------------------------------------------------


def test_the_noted_request_is_a_brief_card_that_names_the_app_not_the_question(tmp_path, monkeypatch):
    from mwp_voice.foundation_bridge import VoiceBridge

    monkeypatch.setenv("CHIEF_OF_STAFF_HERMES_HOME", str(tmp_path / "standin-home"))
    with VoiceBridge.sample(tmp_path / "ws") as bridge:
        assert bridge.note_tool_request("QuickBooks", "secret plan numbers", brief=True) == "noted"
        bridge.note_tool_request("QuickBooks", "x")  # a plain tool card stays its own card
        cards = cc.recent_notices(bridge._root)
        raw = (bridge._root / cc.FILENAME).read_text(encoding="utf-8")
    assert [c.get("brief", False) for c in cards] == [True, False]
    assert cards[0]["all_apps"] is False
    assert cards[0]["tool"] == "QuickBooks" and "secret plan" not in raw
    page = APP.read_text(encoding="utf-8")
    assert "n.brief" in page and "can’t answer that brief question yet" in page


# -- the morning brief ------------------------------------------------------------------------


def test_the_owner_lines_come_after_quickbooks_and_before_the_rest(on, monkeypatch):
    bq.add(on, _check(on)[0], via="app", today=TODAY)
    model = Model(GOOD)
    monkeypatch.setattr(bq, "_model", lambda env: model)
    monkeypatch.setattr(hub_brief, "hubspot_lines", lambda *a, **k: (["From HubSpot: h."],
                                                                    ["From HubSpot: h."]))
    monkeypatch.setattr(hub_brief, "lines", lambda *a, **k: (["From the sheet: s."],
                                                            ["From the sheet: s."]))
    spoken, full = hub_brief.start({}, on, now=NOW, tz=timezone.utc)(5.0)
    assert spoken[0].startswith("From QuickBooks: 2 overdue invoices")
    # Oak & Ivy's debt is in QuickBooks' line: the owner's line stays in the app.
    assert spoken[1:] == ["From HubSpot: h.", "From the sheet: s."]
    assert full[1] == "From QuickBooks: " + GOOD and len(full) == 4
    other = "You have 3 unpaid invoices."
    monkeypatch.setattr(bq, "_model", lambda env: Model(other))
    (on / bq.CACHE).unlink()
    (on / hub_brief.CACHE_FILE).unlink(missing_ok=True)
    spoken = hub_brief.start({}, on, now=NOW, tz=timezone.utc)(5.0)[0]
    assert spoken[1:] == ["From QuickBooks: " + other, "From HubSpot: h."]
    model = Model(other)
    monkeypatch.setattr(bq, "_model", lambda env: model)
    # The day's answers are kept: a second brief doesn't read or ask again.
    assert bq.lines({}, on, now=NOW, tz=timezone.utc)[0] == ["From QuickBooks: " + other]
    assert model.seen == []


def test_an_unanswerable_morning_shows_in_the_app_only_and_is_not_kept(on, monkeypatch, fake):
    bq.add(on, _check(on)[0], via="app", today=TODAY)
    monkeypatch.setattr(bq, "_model", lambda env: Model("Oak & Ivy owes $5."))
    assert bq.lines({}, on, now=NOW, tz=timezone.utc) == (
        [], ["Couldn't answer 'Who owes me the most?' today. I'll try again tomorrow."])
    assert not (on / bq.CACHE).exists()
    monkeypatch.setattr(bq, "_model", lambda env: Model("NONE"))
    assert bq.lines({}, on, now=NOW, tz=timezone.utc) == (
        [], ["Who owes me the most?: nothing today."])


def test_the_switch_off_means_no_lines_and_no_reads(on, monkeypatch, fake):
    bq.add(on, _check(on)[0], via="app", today=TODAY)
    monkeypatch.delenv(bq.FLAG)
    before = len(fake.calls)
    assert bq.lines({}, on, now=NOW, tz=timezone.utc) == ([], [])
    assert len(fake.calls) == before


# -- the worker routes ------------------------------------------------------------------------


@pytest.fixture()
def service(tmp_path, monkeypatch, fake):
    from mwp_voice.foundation_bridge import VoiceBridge
    from mwp_voice.workspace_api import WorkspaceApiService

    monkeypatch.setenv("CHIEF_OF_STAFF_HERMES_HOME", str(tmp_path / "standin-home"))
    monkeypatch.setenv(bq.FLAG, "1")
    monkeypatch.setattr(bq, "_model", lambda env: Model(GOOD))
    with VoiceBridge.sample(tmp_path / "ws") as bridge:
        _connect(Path(bridge.root), fake)
        yield WorkspaceApiService(bridge), Path(bridge.root)


def test_worker_lists_adds_and_removes(service):
    svc, root = service
    status, out = svc.brief_questions()
    assert status == 200 and out["questions"] == [] and out["max"] == 3
    ids = [s["id"] for s in out["sources"]]
    assert "app:quickbooks.owed" in ids and "app:quickbooks.overdue" not in ids
    customer = next(s for s in out["sources"] if s["id"] == "app:quickbooks.customer")
    assert customer["needs_query"] is True and customer["hint"] == "the customer's name"
    status, added = svc.change_brief_questions({"action": "add", "question": "Who owes me the most?",
                                                "source": "app:quickbooks.owed"})
    assert status == 200 and added["message"].startswith("Added. Today's answer: Oak & Ivy")
    assert svc.brief_questions()[1]["questions"] == [
        {"id": added["added"]["id"], "question": "Who owes me the most?", "name": "QuickBooks",
         "source": "app:quickbooks.owed"}]
    status, again = svc.change_brief_questions({"action": "add", "question": "Who owes me the most?",
                                                "source": "app:quickbooks.owed"})
    assert status == 409 and again["message"].startswith("That's already in your brief")
    assert svc.change_brief_questions({"action": "remove", "id": added["added"]["id"]}) == (
        200, {"removed": added["added"]["id"], "message": "Removed."})
    assert svc.change_brief_questions({"action": "remove", "id": "q-nope"})[0] == 404
    assert svc.change_brief_questions({"action": "wipe"})[0] == 400


def test_worker_refusal_notes_a_brief_card(service):
    svc, root = service
    status, out = svc.change_brief_questions({"action": "add", "question": "Which deals closed?",
                                              "source": "app:salesforce.deals"})
    assert status == 409 and out["message"].startswith("None of your connected apps")
    assert [(c.get("brief"), c.get("all_apps")) for c in cc.recent_notices(root)] == [(True, True)]
    log = root / ".audit" / "workspace.log"
    entries = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines() if x.strip()]
    noted = [e for e in entries if "tool.requested" in json.dumps(e)]
    assert noted and '"brief": true' in json.dumps(noted[-1])
    assert bq.load(root) == []


def test_worker_routes_are_404_with_the_switch_off(service, monkeypatch):
    svc, root = service
    monkeypatch.delenv(bq.FLAG)
    assert svc.brief_questions()[0] == 404
    assert svc.change_brief_questions({"action": "add", "question": "Who owes me?",
                                       "source": "app:quickbooks.owed"})[0] == 404
    assert not (root / bq.FILE).exists()


def test_the_worker_dispatches_both_routes():
    text = (ROOT / "voice" / "mwp_voice" / "workspace_api.py").read_text(encoding="utf-8")
    assert 'path == "/internal/brief-questions"' in text
    assert "service.change_brief_questions(body)" in text


# -- the web half -----------------------------------------------------------------------------


@pytest.fixture()
def web(tmp_path):
    from test_web_bridge_wp44 import RunningServer, WorkerFake

    class BriefWorker(WorkerFake):
        def __init__(self):
            super().__init__()
            self.answer = (200, {"enabled": True, "max": 3, "questions": [], "sources": []})
            self.timeouts = []

        def __call__(self, method, url, token, body, timeout):
            if url.endswith("/internal/brief-questions"):
                self.calls.append((method, url, token, body))
                self.timeouts.append(timeout)
                return self.answer
            return super().__call__(method, url, token, body, timeout)

        def sent(self):
            return [c[3] for c in self.calls if c[1].endswith("/internal/brief-questions")]

    servers = {}
    for name, flag in (("on", True), ("off", False)):
        (tmp_path / name).mkdir()
        running = RunningServer(tmp_path / name, brief_questions=flag)
        running.worker = BriefWorker()
        running.service._worker_http = running.worker
        servers[name] = running
    yield servers
    for running in servers.values():
        running.stop()


def test_web_forwards_only_with_the_switch_on(web):
    off = web["off"]
    cookie = off.login()
    assert off.request("GET", "/api/brief-questions", cookie=cookie)[0] == 404
    assert off.worker.sent() == []
    on = web["on"]
    cookie = on.login()
    status, _, body = on.request("GET", "/api/brief-questions", cookie=cookie)
    assert status == 200 and json.loads(body)["questions"] == []
    assert on.request("GET", "/api/brief-questions")[0] == 401


def test_web_passes_only_text_and_gives_the_check_time(web):
    on = web["on"]
    cookie = on.login()
    on.worker.answer = (409, {"error": "refused", "message": "That's already in your brief."})
    status, _, body = on.request("POST", "/api/brief-questions", cookie=cookie, body=_json({
        "action": "add", "question": "Who owes me?", "source": "app:quickbooks.owed",
        "query": "", "extra": "dropped"}))
    assert status == 409 and json.loads(body)["message"] == "That's already in your brief."
    assert on.worker.sent()[-1] == {"action": "add", "question": "Who owes me?",
                                    "source": "app:quickbooks.owed", "query": ""}
    assert on.worker.timeouts[-1] >= 60
    assert on.request("POST", "/api/brief-questions", cookie=cookie,
                      body=_json({"action": "add", "question": 5}))[0] == 400
    assert on.request("POST", "/api/brief-questions", cookie=cookie,
                      body=_json({"action": "wipe"}))[0] == 400


# -- the app card -----------------------------------------------------------------------------


def test_the_app_card_words_and_safety():
    page = APP.read_text(encoding="utf-8")
    for words in ("Morning brief questions",
                  "Up to three things WorkPal checks for you each morning, in your own words.",
                  "Your question", "Answer it from", "Choose an app", "Look for",
                  "Add question", "Checking…",
                  "No questions yet. Add one below, or say ‘add to my brief’ on a call.",
                  "You have three. Remove one to add another.",
                  "Connect an app to add your own questions.", "Removed “",
                  "isn’t connected, so this is skipped.", "This can take a few seconds."):
        assert words in page, words
    start = page.index("// WP79c: the owner's own morning-brief questions.")
    script = page[start:page.index("</script>", start)]
    assert "innerHTML = ''" in script and ".innerHTML =" not in script.replace("innerHTML = ''", "")
    # A fixed brief line as the example would be refused.
    assert 'placeholder="e.g. Which invoices are overdue?"' not in page
