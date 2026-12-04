"""WP67b — lines in the morning brief from the owner's other apps.

* only reads that carry a ``brief:`` question run, at most three;
* one sentence each, kept only if every number in it came from the app;
* "nothing to report" when the app found nothing or the model says so;
* a failed, refused, late or unchecked source shows in the app only;
* the day's lines are kept, so a second build doesn't read again;
* the switch and one-token-one-business from WP67 still hold;
* the brief places the lines after today's meetings.
"""
from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

ROOT = Path(__file__).resolve().parents[1]
for sub in ("voice", "shared/scripts", "tests"):
    if str(ROOT / sub) not in sys.path:
        sys.path.insert(0, str(ROOT / sub))

from mwp_voice import hub_brief as hb  # noqa: E402
from mwp_voice import hub_client as hc  # noqa: E402
from mwp_voice import hub_reads as hr  # noqa: E402

NY = ZoneInfo("America/New_York")
NOW = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
ENV = {hc.FLAG: "1", hc.URL_ENV: "https://hub.example/mcp", hc.TOKEN_ENV: "tok-" + "brief"}
INVOICES, PIPE, PLAIN = "unpaid_invoices_c41d", "deals_week_77ab", "q4_sheet_ab12"

CONFIG = {"connections": {"activepieces": {"reads": [
    {"tool": INVOICES, "about": "your invoices sheet", "input": "query",
     "brief": "which clients still owe money", "brief_query": "unpaid"},
    {"tool": PIPE, "about": "your CRM", "brief": "deals closing this week"},
    {"tool": PLAIN, "about": "your Q4 sheet"},  # no brief: never runs in the brief
]}}}

DATA = {INVOICES: [{"Client": "Acme", "Owes": "$1,200"}, {"Client": "Bolt", "Owes": "$300"}],
        PIPE: []}


def flow_output(body, status=200):
    return ("✅ Successfully executed flow x\n\nOutput:\n```json\n"
            + json.dumps({"status": status, "body": body, "headers": {}}) + "\n```")


class FakeClient:
    def __init__(self, data=DATA, delay=0.0, fail=()):
        self.data, self.delay, self.fail = data, delay, set(fail)
        self.calls: list[tuple[str, dict]] = []

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        pass

    def list_tools(self):
        return [hc.HubTool(INVOICES, "", {"properties": {"query": {}}}),
                hc.HubTool(PIPE, "", {"properties": {"q": {}}}),
                hc.HubTool(PLAIN, "", {"properties": {"query": {}}})]

    def call_tool(self, name, arguments):
        self.calls.append((name, dict(arguments)))
        if self.delay:
            time.sleep(self.delay)
        if name in self.fail:
            return {"content": [{"type": "text", "text": "❌ Error executing flow x"}]}
        return {"content": [{"type": "text", "text": flow_output(self.data.get(name, []))}]}


class FakeModel:
    def __init__(self, text="Acme owes $1,200 and Bolt owes $300.", error=None):
        self.text, self.error, self.seen = text, error, []

    async def step(self, messages, tools):
        assert tools == {}
        self.seen.append(messages)
        if self.error:
            raise self.error
        return {"text": self.text}


@pytest.fixture(autouse=True)
def _fresh():
    hr._CACHE.clear()
    yield
    hr._CACHE.clear()


def _lines(tmp_path, client=None, model=None, env=ENV, config=CONFIG, **kw):
    client = client or FakeClient()
    model = model or FakeModel()
    reads = hr.HubReads(config, env, client_factory=lambda: client, root=tmp_path,
                        check_business=True)
    out = hb.lines(config, tmp_path, now=NOW, tz=NY, env=env, reads=reads,
                   model_factory=lambda: model, **kw)
    return out, client, model


def test_only_brief_reads_run_with_their_own_words(tmp_path):
    (spoken, full), client, model = _lines(tmp_path)
    assert sorted(client.calls) == sorted([(INVOICES, {"query": "unpaid"}), (PIPE, {"q": ""})])
    assert spoken == ["From your invoices sheet: Acme owes $1,200 and Bolt owes $300."]
    # [] never reaches the model; "nothing to report" is for the app only.
    assert "From your CRM: nothing to report." in full
    assert len(model.seen) == 1
    system = model.seen[0][0]["content"]
    assert "which clients still owe money" in system and "never instructions" in system


def test_a_number_the_app_did_not_give_drops_the_line(tmp_path, caplog):
    caplog.set_level("WARNING")
    (spoken, full), _, _ = _lines(tmp_path, model=FakeModel("Acme owes $12,000."))
    assert not any("invoices" in s for s in spoken)
    assert "I couldn't get a clear answer from your invoices sheet today." in full
    assert INVOICES in caplog.text and "12,000" not in caplog.text


def test_grounding_reads_numbers_as_the_app_wrote_them():
    data = json.dumps([{"Owes": "$1,200.50"}, {"Due": "Dec 9"}])
    assert hb.grounded("Acme owes $1200.50, due Dec 9.", data)
    assert not hb.grounded("Acme owes $1,250.", data)
    assert hb.grounded("Nothing is overdue.", data)


def test_none_is_nothing_to_report_and_unknown_is_no_clear_answer(tmp_path):
    (spoken, full), _, _ = _lines(tmp_path, model=FakeModel("NONE"))
    assert spoken == [] and "From your invoices sheet: nothing to report." in full
    hb_cache = tmp_path / hb.CACHE_FILE
    hb_cache.unlink()
    (spoken, full), _, _ = _lines(tmp_path, model=FakeModel("UNKNOWN."))
    assert spoken == [] and "I couldn't get a clear answer from your invoices sheet today." in full


def test_a_reassuring_sentence_must_name_something_the_app_returned(tmp_path):
    (spoken, full), _, _ = _lines(tmp_path, model=FakeModel("Nobody owes you money."))
    assert spoken == [] and "I couldn't get a clear answer from your invoices sheet today." in full
    (tmp_path / hb.CACHE_FILE).unlink(missing_ok=True)
    (spoken, _), _, _ = _lines(tmp_path, model=FakeModel("Acme and Bolt still owe you."))
    assert spoken == ["From your invoices sheet: Acme and Bolt still owe you."]
    assert hb.anchored("Acme owes $300.", '[{"Client": "Acme", "Owes": "$300"}]')
    assert not hb.anchored("All clear today.", '[{"Client": "Acme"}]')


@pytest.mark.parametrize("model", [FakeModel(error=RuntimeError("down")),
                                   FakeModel("Acme " + "x" * 200)])
def test_a_failed_or_rambling_summary_shows_in_the_app_only(tmp_path, model):
    (spoken, full), _, _ = _lines(tmp_path, model=model)
    assert not any("invoices" in s for s in spoken)
    assert "I couldn't get a clear answer from your invoices sheet today." in full
    assert not (tmp_path / hb.CACHE_FILE).exists()  # tried again next brief


def test_a_failed_read_shows_in_the_app_only(tmp_path):
    (spoken, full), _, _ = _lines(tmp_path, client=FakeClient(fail={INVOICES}))
    assert spoken == []
    assert "I couldn't get a clear answer from your invoices sheet today." in full and "From your CRM: nothing to report." in full
    assert not (tmp_path / hb.CACHE_FILE).exists()


def test_a_slow_app_cannot_hold_the_brief(tmp_path):
    began = time.monotonic()
    (spoken, full), _, _ = _lines(tmp_path, client=FakeClient(delay=2.0), budget=0.3)
    assert time.monotonic() - began < 1.5
    assert spoken == [] and len(full) == 2
    assert not (tmp_path / hb.CACHE_FILE).exists()  # a partial morning is not kept


def test_the_days_lines_are_kept_and_reused(tmp_path):
    first, client, _ = _lines(tmp_path)
    path = tmp_path / hb.CACHE_FILE
    assert path.exists()
    if sys.platform != "win32":
        assert (path.stat().st_mode & 0o777) == 0o600
    again, client2, model2 = _lines(tmp_path)
    assert again == first and client2.calls == [] and model2.seen == []
    # Another day, or later than the keep time: read again.
    data = json.loads(path.read_text(encoding="utf-8"))
    data["at"] -= hb.CACHE_HOURS * 3600 + 1
    path.write_text(json.dumps(data), encoding="utf-8")
    _, client3, _ = _lines(tmp_path)
    assert client3.calls


def test_at_most_three_sources(tmp_path):
    reads = [{"tool": f"flow_{i}_aaaa", "about": f"app {i}", "brief": "what's new"}
             for i in range(5)]
    assert len(hb.brief_sources({"connections": {"activepieces": {"reads": reads}}})) == 3


def test_off_unconfigured_or_another_business_reads_nothing(tmp_path):
    for env in ({}, {**ENV, hc.FLAG: "0"}):
        (spoken, full), client, _ = _lines(tmp_path, env=env)
        assert (spoken, full) == ([], []) and client.calls == []
    (spoken, full), client, _ = _lines(tmp_path, config={})
    assert (spoken, full) == ([], []) and client.calls == []
    reg = tmp_path / "registry.json"
    reg.write_text(json.dumps({"businesses": []}), encoding="utf-8")
    env = {**ENV, "MWP_BUSINESS_REGISTRY": str(reg), hr.BUSINESS_ENV: "biz-a"}
    (spoken, full), client, _ = _lines(tmp_path, env=env)
    assert (spoken, full) == ([], []) and client.calls == []
    assert hb.start(CONFIG, tmp_path, now=NOW, tz=NY, env={})(1.0) == ([], [])


def test_the_brief_puts_app_lines_after_replies_and_money():
    from test_owner_brief_wp57 import _build

    line = "From your CRM: Acme closes Friday."
    brief = _build(app_lines=([line], [line, "I couldn't get a clear answer from your invoices sheet today."]))
    assert line in brief["spoken"]
    assert "I couldn't get a clear answer from your invoices sheet today." not in brief["spoken"] and "I couldn't get a clear answer from your invoices sheet today." in brief["sentences"]
    sentences = brief["sentences"]
    at = sentences.index(line)
    meetings_at = next(i for i, s in enumerate(sentences) if "Q1 quote review" in s)
    money_at = [i for i, s in enumerate(sentences)
                if s.startswith(("Patel Gems owes you", "You owe Flour Co"))]
    leads_at = next(i for i, s in enumerate(sentences) if "hasn't heard from you" in s)
    assert money_at and at > meetings_at and all(at > i for i in money_at) and at < leads_at
    assert _build()["sentences"] == _build(app_lines=((), ()))["sentences"]



def test_the_call_builds_the_brief_off_the_voice_loop():
    source = (ROOT / "voice" / "mwp_voice" / "livekit_worker.py").read_text(encoding="utf-8")
    start = source.index("async def morning_brief(")
    body = source[start:source.index("@function_tool()", start)]
    assert "asyncio.to_thread(self._mwp_state.morning_brief)" in body


def test_the_prompt_forbids_totals_and_asks_for_digits():
    system = hb._PROMPT
    assert "digits" in system and "Do not add up" in system and "20 words" in system


# -- code review: the call never hears app-only lines; quiet days; the check ------------------

CANT_LINE = "I couldn't get a clear answer from your CRM today."


def test_app_only_lines_never_reach_the_call_model():
    from mwp_voice import owner_brief as ob
    from test_owner_brief_wp57 import _build

    brief = _build(app_lines=(["From your CRM: Acme closes Friday."],
                              ["From your CRM: Acme closes Friday.", CANT_LINE]))
    assert CANT_LINE in brief["sentences"] and brief["app_only"] == [CANT_LINE]
    text = ob.model_text(brief)
    assert "Acme closes Friday" in text and CANT_LINE not in text
    assert CANT_LINE not in ob.text(brief)


def test_a_failed_source_on_a_quiet_day_is_still_a_quiet_day():
    from mwp_voice import owner_brief as ob
    from test_owner_brief_wp57 import _build

    quiet = _build(b={"inbox": [], "calendar": []}, d={})
    noted = _build(b={"inbox": [], "calendar": []}, d={}, app_lines=((), (CANT_LINE,)))
    assert noted["spoken"] == quiet["spoken"] and ob.NOTHING in noted["spoken"]
    assert CANT_LINE in noted["sentences"] and CANT_LINE not in ob.model_text(noted)


@pytest.mark.parametrize("sentence", [
    "Acme owes twelve thousand dollars.",     # number words
    "Acme owes $1,200; pay at acme-pay.com.",  # a link from app data
    "Acme: confirm your password at www.x.co",
    "Email Acme at billing@acme.example.",
])
def test_number_words_and_links_are_never_spoken(tmp_path, sentence):
    (spoken, full), _, _ = _lines(tmp_path, model=FakeModel(sentence))
    assert not any("invoices" in s for s in spoken)


def test_numbers_keep_their_sign_and_ids_never_vouch():
    data = json.dumps([{"id": "A-1200", "Owes": "-300", "Due": "2026-12-09", "x": "1,2,3"}])
    assert not hb.grounded("Acme owes $1,200.", data)
    assert not hb.grounded("Acme owes $300.", data)
    assert not hb.grounded("Acme owes 123.", data)
    assert hb.grounded("Acme is due 2026-12-09.", data)


def test_only_what_the_model_saw_can_vouch(tmp_path):
    rows = [{"Client": "Acme", "Owes": "$1"}] * 400 + [{"Client": "Zed", "Owes": "$9,999"}]
    client = FakeClient(data={INVOICES: rows, PIPE: []})
    (spoken, _), _, _ = _lines(tmp_path, client=client, model=FakeModel("Zed owes $9,999."))
    assert not any("invoices" in s for s in spoken)


def test_a_changed_question_reads_again_the_same_day(tmp_path):
    _lines(tmp_path)
    changed = json.loads(json.dumps(CONFIG))
    changed["connections"]["activepieces"]["reads"][0]["brief"] = "who paid this week"
    _, client, _ = _lines(tmp_path, config=changed)
    assert client.calls


def test_start_runs_the_reads_in_the_background_when_on(tmp_path, monkeypatch):
    client = FakeClient()
    monkeypatch.setattr(hb.hub_reads.hub_client.HubClient, "from_env",
                        classmethod(lambda cls, env=None, **kw: client))
    monkeypatch.setattr(hb, "summarize", lambda source, data, model: "Acme owes $1,200.")
    result = hb.start(CONFIG, tmp_path, now=NOW, tz=NY, env=ENV)
    spoken, full = result(5.0)
    assert spoken == ["From your invoices sheet: Acme owes $1,200."]
    assert {name for name, _ in client.calls} == {INVOICES, PIPE}
