"""WP38: the template's core five, reconnected to the call and the app.

Briefing, review queue, pipeline, bookkeeper and notes/knowledge were
the Chief of Staff template's daily value; until WP38 the worker only
reached the briefing and bookkeeper counts. These tests pin the
reconnection:

* the pipeline section names stale deals (the pipeline manager's own
  staleness logic), renders an honest "none" for a set-up but quiet
  pipeline, and renders unavailable for a workspace with no pipeline;
* the bookkeeper section names overdue invoices with amounts and the
  money-due total, from the same records the panel counts;
* deadlines from the template's engine appear by name and COUNT
  toward the daily loop's urgency tally;
* open todos reach the one-thing computation;
* the knowledge run writes a change-log entry under the wiki and
  surfaces in the brief as exactly one line — "Notes updated" — with
  none of the day's note content leaking into the brief;
* the brief renders the template's 8 sections in order, on the text
  render and in the workspace API payload the app home reads;
* the one thing is deterministic: same inputs, same pick, and an
  overdue deadline outranks a routine queue item.
"""
from __future__ import annotations

import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "shared" / "scripts", ROOT / "skills" / "daily-briefing" / "scripts", ROOT / "voice"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import config_loader  # noqa: E402
import state_db  # noqa: E402
from mwp_voice import core_five  # noqa: E402
from mwp_voice.daily_loop import STATUS_RAN, run_daily_once  # noqa: E402
from mwp_voice.free_conversation import build_instructions  # noqa: E402
from mwp_voice.workspace_api import WorkspaceApiService  # noqa: E402

TODAY = date(2026, 11, 30)
NOW = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)


def make_workspace(tmp_path, *, sales_stages: bool = True, deadlines: bool = True):
    """A real on-disk workspace: company.yaml + loaded config."""
    root = tmp_path / "ws"
    root.mkdir()
    stages = (
        "sales_stages: [Lead, Proposal Sent, Contract Signed, Invoiced, Paid]\n"
        "stale_threshold_days: 14\n"
        if sales_stages
        else ""
    )
    dl = (
        "deadlines:\n"
        "  custom:\n"
        '    - name: "VAT return"\n'
        '      due: "2026-11-20"\n'
        '    - name: "Insurance renewal"\n'
        '      due: "2026-12-05"\n'
        if deadlines
        else ""
    )
    (root / "company.yaml").write_text(
        "company:\n"
        '  name: "Test Co"\n'
        "  jurisdiction: US\n"
        '  incorporation_date: "2026-07-01"\n'
        '  financial_year_end: "31 Dec"\n'
        "  currency: USD\n"
        "paths:\n"
        f'  project_root: "{root}"\n'
        '  wiki_path: "./wiki"\n'
        f"{stages}{dl}"
    )
    config = config_loader.load_config(root / "company.yaml")
    assert config is not None
    return root, config


@pytest.fixture()
def hermes_home(tmp_path, monkeypatch):
    home = tmp_path / "standin-home"
    home.mkdir()
    monkeypatch.setenv("CHIEF_OF_STAFF_HERMES_HOME", str(home))
    return home


def seed_pipeline(config, deals):
    with state_db._open_db(config) as db:  # noqa: SLF001 — the test seeding seam
        db.put_kv("pipeline", {"deals": deals})


def seed_todos(config, todos):
    with state_db._open_db(config) as db:  # noqa: SLF001
        db.put_kv("todos", {"todos": todos})


STALE_DEAL = {
    "id": "D1",
    "client_name": "Acme Ltd",
    "stage": "Proposal Sent",
    "last_activity": "2026-10-25",
    "status": "active",
}
FRESH_DEAL = {
    "id": "D2",
    "client_name": "Fresh Co",
    "stage": "Lead",
    "last_activity": "2026-11-28",
    "status": "active",
}

INVOICES_YAML = """
invoices:
  - id: INV-1
    counterparty: Acme Ltd
    direction: sent
    amount: 1200
    currency: USD
    due_date: "2026-11-20"
    status: sent
  - id: INV-2
    counterparty: Beta LLC
    direction: sent
    amount: 300
    currency: USD
    due_date: "2026-12-15"
    status: sent
  - id: INV-3
    counterparty: Old Co
    direction: sent
    amount: 999
    currency: USD
    due_date: "2026-10-01"
    status: paid
"""


# -- pipeline ---------------------------------------------------------------------


def test_pipeline_stale_deals_by_name(tmp_path):
    root, config = make_workspace(tmp_path)
    seed_pipeline(config, [STALE_DEAL, FRESH_DEAL])
    detail = core_five.collect_pipeline_detail(config, today=TODAY)
    assert detail["configured"] is True
    assert [d["client_name"] for d in detail["stale"]] == ["Acme Ltd"]
    assert detail["stale"][0]["stale_days"] == 36
    lines = core_five.build_section_lines(config, root, now=NOW)
    assert "Acme Ltd" in lines["pipeline"]
    assert "36 days idle" in lines["pipeline"]


def test_pipeline_panel_detail_agrees_with_count(tmp_path):
    _root, config = make_workspace(tmp_path)
    seed_pipeline(config, [STALE_DEAL, FRESH_DEAL])
    import briefing_sources

    stats = briefing_sources.collect_pipeline_stats(config)
    assert stats["stale_deals"] == 1
    assert len(stats["stale_deal_details"]) == stats["stale_deals"]
    assert stats["stale_deal_details"][0]["client_name"] == "Acme Ltd"
    assert stats["configured"] is True


def test_pipeline_empty_renders_none(tmp_path):
    root, config = make_workspace(tmp_path)
    detail = core_five.collect_pipeline_detail(config, today=TODAY)
    assert detail["configured"] is True
    assert detail["stale"] == []
    lines = core_five.build_section_lines(config, root, now=NOW)
    assert lines["pipeline"] == "No stale deals."


def test_pipeline_unconfigured_renders_unavailable(tmp_path):
    root, config = make_workspace(tmp_path, sales_stages=False)
    detail = core_five.collect_pipeline_detail(config, today=TODAY)
    assert detail["configured"] is False
    lines = core_five.build_section_lines(config, root, now=NOW)
    assert "unavailable" in lines["pipeline"]


# -- bookkeeper -------------------------------------------------------------------


def test_bookkeeper_overdue_renders_amounts(tmp_path):
    root, config = make_workspace(tmp_path)
    (root / "invoices.yaml").write_text(INVOICES_YAML)
    detail = core_five.collect_bookkeeper_detail(config, root, today=TODAY)
    assert [i["id"] for i in detail["overdue"]] == ["INV-1"]
    assert detail["overdue"][0]["amount"] == 1200.0
    assert detail["overdue"][0]["days_overdue"] == 10
    # Money due counts every unpaid sent invoice, not only overdue.
    assert detail["money_due"] == {"USD": "1,500.00"}
    lines = core_five.build_section_lines(config, root, now=NOW)
    assert "INV-1" in lines["money"]
    assert "1,200.00" in lines["money"]
    assert "Money due: USD 1,500.00" in lines["money"]


def test_bookkeeper_panel_detail_agrees_with_count(tmp_path):
    root, config = make_workspace(tmp_path)
    (root / "invoices.yaml").write_text(INVOICES_YAML)
    import briefing_sources

    stats = briefing_sources.collect_bookkeeper_stats(config)
    assert stats["overdue_count"] == 1
    assert len(stats["overdue_invoices"]) == stats["overdue_count"]
    assert stats["overdue_invoices"][0]["counterparty"] == "Acme Ltd"


def test_bookkeeper_none_renders_none(tmp_path):
    root, config = make_workspace(tmp_path)
    lines = core_five.build_section_lines(config, root, now=NOW)
    assert lines["money"] == "Nothing overdue, nothing outstanding."


# -- deadlines ----------------------------------------------------------------------


def test_deadlines_detail_splits_overdue_and_due_soon(tmp_path):
    _root, config = make_workspace(tmp_path)
    detail = core_five.collect_deadlines_detail(config, today=TODAY)
    assert detail["available"] is True
    custom_overdue = [d["name"] for d in detail["overdue"]]
    custom_soon = [d["name"] for d in detail["due_soon"]]
    assert "VAT return" in custom_overdue
    assert "Insurance renewal" in custom_soon


class _FakeEngine:
    """The daily loop's engine seam, canned (test_voice_daily_loop's shape)."""

    def __init__(self, payload):
        self._payload = payload
        self.config_loader = SimpleNamespace(load_config=lambda path: {"company": {}})
        self.runtime_log = SimpleNamespace(
            init_run=lambda command, config, quiet=False: "20261130T120000Z-abcdef",
            finish_run=lambda outcome: None,
        )
        self.chief_of_staff = SimpleNamespace(
            build_daily_payload=lambda config, path: payload,
            collect_review_queue_panel=lambda config: {"total": 0},
            _run_had_warnings=lambda: False,
        )


_PAYLOAD = {
    "sections": {
        "briefing": {
            "suggestions_count": 0,
            "live": {"urgent_count": 1, "sources": {"gmail": {"count": 3}}},
        },
        "review_queue": {"total": 0},
    }
}


def _fake_core(overdue: int, due_soon: int):
    return SimpleNamespace(
        collect_deadlines_detail=lambda config: {
            "available": True,
            "overdue": [
                {"name": f"DL{i}", "due_date": "2026-11-01", "days_until": -29}
                for i in range(overdue)
            ],
            "due_soon": [
                {"name": f"DS{i}", "due_date": "2026-12-10", "days_until": 10}
                for i in range(due_soon)
            ],
        }
    )


def test_deadlines_count_toward_loop_urgency(tmp_path):
    payload = {"sections": dict(_PAYLOAD["sections"])}
    result = run_daily_once(
        tmp_path, engine=_FakeEngine(payload), now=NOW, core=_fake_core(2, 1)
    )
    assert result.status == STATUS_RAN
    assert result.urgent == 3  # 1 from the live briefing + 2 overdue deadlines
    assert result.deadlines_overdue == 2
    assert result.deadlines_due_soon == 1
    # The detail rides the payload for the brief renderers.
    assert len(payload["sections"]["deadlines"]["overdue"]) == 2


def test_loop_without_core_keeps_payload_counts(tmp_path):
    result = run_daily_once(tmp_path, engine=_FakeEngine(_PAYLOAD), now=NOW)
    assert result.urgent == 1
    assert result.deadlines_overdue is None
    assert result.knowledge_updated is None


def test_loop_knowledge_step_records_change_and_failure(tmp_path):
    seen = {}

    def knowledge(root, config, intake_result):
        seen["intake_result"] = intake_result
        return {"changed": True}

    result = run_daily_once(
        tmp_path,
        engine=_FakeEngine(_PAYLOAD),
        now=NOW,
        intake=lambda root, config: {"processed": 1, "notes": ["meetings/notes/x.md"]},
        knowledge=knowledge,
    )
    assert result.knowledge_updated is True
    assert seen["intake_result"]["notes"] == ["meetings/notes/x.md"]

    def boom(root, config, intake_result):
        raise ValueError("stand-in failure")

    result = run_daily_once(
        tmp_path, engine=_FakeEngine(_PAYLOAD), now=NOW, knowledge=boom
    )
    assert result.status == STATUS_RAN  # contained, the day still settles
    assert result.knowledge_failure == "ValueError"
    assert result.knowledge_updated is None


# -- knowledge maintenance -----------------------------------------------------------


def test_knowledge_run_writes_changelog_and_stays_silent(tmp_path, hermes_home):
    root, config = make_workspace(tmp_path)
    result = core_five.run_knowledge_maintenance(
        config,
        root,
        now=NOW,
        meeting_notes=["meetings/notes/2026-11-30-weekly-sync.md"],
        drive_items=["Q4 forecast.xlsx"],
    )
    assert result["changed"] is True
    assert result["meeting_notes_folded"] == 1
    changelog = root / "wiki" / "change-log.md"
    assert changelog.exists()
    assert "2026-11-30" in changelog.read_text()
    # The daily wiki page holds the fold; the brief holds only the line.
    daily_page = root / "wiki" / "daily" / "2026-11-30.md"
    assert "weekly sync" in daily_page.read_text()

    lines = core_five.build_section_lines(config, root, now=NOW)
    assert lines["notes"] == "Notes updated."
    text = core_five.render_brief_text(lines)
    assert text.count("Notes updated") == 1
    assert "weekly sync" not in text
    assert "Q4 forecast" not in text

    # A second run over the same material folds nothing twice.
    again = core_five.run_knowledge_maintenance(
        config,
        root,
        now=NOW,
        meeting_notes=["meetings/notes/2026-11-30-weekly-sync.md"],
        drive_items=["Q4 forecast.xlsx"],
    )
    assert again["meeting_notes_folded"] == 0
    assert again["changed"] is False


def test_knowledge_quiet_day_stays_up_to_date(tmp_path, hermes_home):
    root, config = make_workspace(tmp_path)
    result = core_five.run_knowledge_maintenance(config, root, now=NOW)
    assert result["changed"] is False
    lines = core_five.build_section_lines(config, root, now=NOW)
    assert lines["notes"] == "Notes up to date."


# -- the 8 sections, both doors -------------------------------------------------------


def test_brief_renders_eight_sections_in_order(tmp_path, hermes_home):
    root, config = make_workspace(tmp_path)
    seed_pipeline(config, [STALE_DEAL])
    (root / "invoices.yaml").write_text(INVOICES_YAML)
    lines = core_five.build_section_lines(config, root, now=NOW)
    text = core_five.render_brief_text(lines)
    headings = [
        "1. System health",
        "2. Briefing",
        "3. Needs review",
        "4. Pipeline / CRM",
        "5. Bookkeeper",
        "6. Knowledge maintenance",
        "7. State safety",
        "8. Recommended next",
    ]
    positions = [text.index(h) for h in headings]
    assert positions == sorted(positions)


def test_enriched_payload_renders_template_order(tmp_path, hermes_home):
    root, config = make_workspace(tmp_path)
    # The pipeline panel computes inactivity from the real date (it
    # takes no injected "today"), so the fixture date is relative to
    # the real today — 36 days back, the shape other suite fixtures
    # use — keeping the rendered day count stable as the calendar
    # moves instead of hard-coding a calendar date.
    stale = dict(
        STALE_DEAL,
        last_activity=(date.today() - timedelta(days=36)).isoformat(),
    )
    seed_pipeline(config, [stale])
    (root / "invoices.yaml").write_text(INVOICES_YAML)
    core_five.run_knowledge_maintenance(
        config,
        root,
        now=NOW,
        meeting_notes=["meetings/notes/2026-11-30-weekly-sync.md"],
    )
    import chief_of_staff

    payload = {
        "sections": {
            "system_health": {"config_loaded": True, "status": "ok"},
            "briefing": {"live": {"available": False}},
            "review_queue": {"total": 0, "by_state": {}, "by_risk": {}},
            "pipeline": chief_of_staff.collect_pipeline_panel(config),
            "bookkeeper": chief_of_staff.collect_bookkeeper_panel(config),
            "knowledge": {},
            "state": {"status": "ok"},
            "recommended_commands": [],
        }
    }
    core_five.enrich_payload(payload, config, root, now=NOW)
    text = chief_of_staff.render_daily_summary(payload)
    positions = [text.index(f"{n}. ") for n in range(1, 9)]
    assert positions == sorted(positions)
    assert "Acme Ltd — Proposal Sent, 36 days inactive" in text  # section 4 names
    assert "INV-1" in text and "1,200.00" in text  # section 5 amounts
    assert "overdue deadline: VAT return (due 2026-11-20)" in text  # section 2
    assert "Notes updated" in text  # section 6, the one line
    assert "weekly sync" not in text  # knowledge content stays out of the brief
    assert "The one thing: Overdue deadline: VAT return" in text  # section 8


def test_api_scan_payload_carries_the_brief_lines(tmp_path, hermes_home):
    root, config = make_workspace(tmp_path)
    seed_pipeline(config, [STALE_DEAL])
    from mwp_voice.foundation_bridge import VoiceBridge

    with VoiceBridge.open(root) as bridge:
        service = WorkspaceApiService(bridge, pin_configured=False)
        status, payload = service.scan()
    assert status == 200
    assert "scan" in payload  # the WP30 field, unchanged
    brief = payload["brief"]
    assert brief is not None
    for key in (
        "health",
        "today",
        "needs_review",
        "pipeline",
        "money",
        "notes",
        "backup",
        "one_thing",
    ):
        assert key in brief
    assert isinstance(brief["needs_review"], int)
    assert "Acme Ltd" in brief["pipeline"]
    assert brief["one_thing"]["kind"] == "deadline"


# -- the one thing ---------------------------------------------------------------------


def _queue_item(risk, summary, created="2026-11-01T00:00:00Z", item_id="A1"):
    return {"id": item_id, "risk": risk, "summary": summary, "created_at": created}


def test_one_thing_is_deterministic():
    kwargs = dict(
        deadlines_overdue=[{"name": "VAT return", "due_date": "2026-11-20"}],
        queue=[_queue_item("low", "Routine item")],
        stale_deals=[{"id": "D1", "client_name": "Acme Ltd", "stale_days": 36}],
    )
    first = core_five.choose_one_thing(**kwargs)
    second = core_five.choose_one_thing(**kwargs)
    assert first == second
    assert first is not None


def test_one_thing_deadline_outranks_routine_queue_item():
    pick = core_five.choose_one_thing(
        deadlines_overdue=[{"name": "VAT return", "due_date": "2026-11-20"}],
        queue=[
            _queue_item("medium", "Routine draft", item_id="A1"),
            _queue_item("low", "Filing task", item_id="A2"),
        ],
    )
    assert pick["kind"] == "deadline"
    assert "VAT return" in pick["label"]


def test_one_thing_high_risk_queue_outranks_money_and_tasks():
    pick = core_five.choose_one_thing(
        queue=[_queue_item("high", "Send the contract to Acme")],
        invoices_overdue=[
            {
                "id": "INV-1",
                "counterparty": "Acme Ltd",
                "amount": 1200.0,
                "currency": "USD",
                "due_date": "2026-11-20",
                "days_overdue": 10,
            }
        ],
        todos=[{"id": "T1", "title": "Old task", "priority": "high", "due": "2026-11-01", "overdue": True}],
    )
    assert pick["kind"] == "queue"
    assert pick["label"] == "Send the contract to Acme"


def test_one_thing_todos_reach_the_pick():
    pick = core_five.choose_one_thing(
        todos=[
            {"id": "T1", "title": "Chase the Acme quote", "priority": "high", "due": "2026-11-25", "overdue": True}
        ]
    )
    assert pick["kind"] == "todo"
    assert "Chase the Acme quote" in pick["label"]


def test_one_thing_none_when_all_clear():
    assert core_five.choose_one_thing() is None
    lines_pick = core_five.choose_one_thing(queue=[], stale_deals=[])
    assert lines_pick is None


# -- the morning call script -------------------------------------------------------------


def test_morning_instructions_follow_the_template_order():
    prompt = build_instructions(
        assistant_name="Pal",
        business_name="Sample Co",
        owner_name="Demo Owner",
        morning_call=True,
    )
    # WP57a: the tool returns the owner brief already in order; the
    # prompt names that order so the model keeps it.
    order = [
        prompt.index("problems first"),
        prompt.index("today's meetings"),
        prompt.index("replies owed"),
        prompt.index("owed, money,"),
        prompt.index("quiet leads"),
        prompt.index(", deadlines, how many"),
        prompt.index("wait for the owner's yes"),
        prompt.index("one thing. Keep"),
    ]
    assert order == sorted(order)
