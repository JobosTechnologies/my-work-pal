"""WP48: usage on the worker — the summary and /internal/usage.

Proven here: the summary counts only what the workspace's own
records show — daily runs from .runs (the daily command only,
damaged summaries skipped), call outcomes from call-log.jsonl
(decisions are not calls; entries sharing a call_ref are one
call, settled as voicemail when the answering-machine verdict is
in the group), settled starter jobs by kind from jobs.json,
approvals executed and turned down from state.db's
pending_actions (spend envelopes excluded), and the spend
ledger's recorded paid data calls with their recorded cost per
currency — across the current month, the last 30 days, and each
of the last 7 days. An empty workspace reports zeros and
any_records False. No call minutes appear anywhere: no record
carries a duration. The workspace API serves the summary behind
the Bearer token.
"""
from __future__ import annotations

import json
import sqlite3
import sys
import threading
import urllib.error
import urllib.request
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "shared" / "scripts", ROOT / "skills" / "daily-briefing" / "scripts", ROOT / "voice"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import state_db  # noqa: E402
from mwp_voice import usage as usage_mod  # noqa: E402
from mwp_voice.foundation_bridge import VoiceBridge  # noqa: E402
from mwp_voice.jobs import JobsStore, JobOutcome  # noqa: E402
from mwp_voice.workspace_api import WorkspaceApiService, make_handler  # noqa: E402

TOKEN = "wp48-test-token"
NOW = datetime(2026, 12, 1, 15, 0, tzinfo=timezone.utc)


def write_real_workspace(root: Path) -> Path:
    """The pilot layout in miniature: company.yaml + connections.yaml."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "company.yaml").write_text(
        f"""
company:
  name: "Probe Co"
  jurisdiction: US
  currency: USD
  incorporation_date: "2026-07-01"
  financial_year_end: "31 Dec"
  business_type: technology
paths:
  project_root: "{root}"
  wiki_path: "./wiki"
  templates: "./templates"
google:
  account_email: "owner@example.com"
  delegate_email: "owner@example.com"
  auth:
    mode: oauth_user
    oauth:
      client_id_env: "MWP_GOOGLE_OAUTH_CLIENT_ID"
      client_secret_env: "MWP_GOOGLE_OAUTH_CLIENT_SECRET"
      redirect_uri: "https://labs.jobos.us/oauth/google/callback"
      token_path: "{{root}}/google-token.json"
      scopes:
        - "https://www.googleapis.com/auth/gmail.readonly"
""",
        encoding="utf-8",
    )
    (root / "connections.yaml").write_text(
        "integrations:\n  workspace:\n    provider: google_api\n    mode: direct\n",
        encoding="utf-8",
    )
    return root


def _write_run(root: Path, folder: str, summary) -> None:
    run_dir = root / ".runs" / folder
    run_dir.mkdir(parents=True, exist_ok=True)
    text = summary if isinstance(summary, str) else json.dumps(summary)
    (run_dir / "summary.json").write_text(text, encoding="utf-8")


def _set_action(root: Path, action_id: str, **fields) -> None:
    conn = sqlite3.connect(root / "state.db")
    assignments = ", ".join(f"{key} = ?" for key in fields)
    conn.execute(
        f"UPDATE pending_actions SET {assignments} WHERE id = ?",
        (*fields.values(), action_id),
    )
    conn.commit()
    conn.close()


@pytest.fixture()
def workspace(tmp_path):
    root = write_real_workspace(tmp_path / "ws")
    with VoiceBridge.open(root) as bridge:
        yield root, bridge


@pytest.fixture()
def recorded(workspace):
    """A workspace with a known spread of records (see module docstring)."""
    root, bridge = workspace
    config = bridge.config

    # Daily runs: one today, one 11 days ago, one in October; a
    # weekly run and a damaged summary that must not count.
    _write_run(root, "20261201T080000-daily", {
        "run_id": "20261201T080000-daily", "command": "chief_of_staff daily",
        "started_at": "2026-12-01T08:00:00+00:00",
        "finished_at": "2026-12-01T08:05:00+00:00", "outcome": "ok",
    })
    _write_run(root, "20261120T080000-daily", {
        "run_id": "20261120T080000-daily", "command": "chief_of_staff daily",
        "started_at": "2026-11-20T08:00:00+00:00",
        "finished_at": "2026-11-20T08:05:00+00:00", "outcome": "ok",
    })
    _write_run(root, "20261005T080000-daily", {
        "run_id": "20261005T080000-daily", "command": "chief_of_staff daily",
        "started_at": "2026-10-05T08:00:00+00:00",
        "finished_at": "2026-10-05T08:05:00+00:00", "outcome": "ok",
    })
    _write_run(root, "20261201T090000-weekly", {
        "run_id": "20261201T090000-weekly", "command": "chief_of_staff weekly",
        "started_at": "2026-12-01T09:00:00+00:00",
        "finished_at": "2026-12-01T09:05:00+00:00", "outcome": "ok",
    })
    _write_run(root, "damaged", "not json {")

    # The call log: an answered morning call today; one item call
    # yesterday whose SIP "answered" and voicemail verdict share a
    # ref (one call, not answered); one no-answer item call on
    # Nov 25; a place decision and a decision entry that are not
    # calls; one damaged line.
    entries = [
        {"ts": "2026-12-01T08:05:00+00:00", "kind": "morning_brief",
         "action": "answered", "reason": "owner answered"},
        {"ts": "2026-11-30T10:00:00+00:00", "kind": "item_call",
         "action": "answered", "reason": "picked up", "item_id": "a1",
         "call_ref": "room-1"},
        {"ts": "2026-11-30T10:01:00+00:00", "kind": "item_call",
         "action": "voicemail", "reason": "item call outcome: voicemail",
         "item_id": "a1", "call_ref": "room-1"},
        {"ts": "2026-11-25T09:00:00+00:00", "kind": "item_call",
         "action": "no_answer", "reason": "item call outcome: no_answer",
         "item_id": "a2"},
        {"ts": "2026-12-01T09:00:00+00:00", "kind": "item_call",
         "action": "place", "reason": "item waiting", "item_id": "a3"},
        {"ts": "2026-12-01T09:00:00+00:00", "kind": "call_decision",
         "action": "call", "reason": "scored"},
    ]
    lines = [json.dumps(e) for e in entries]
    lines.append("not json {")
    (root / "call-log.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")

    # Starter jobs: one done today, one failed on Nov 28, one
    # still pending (never ran, never counts).
    store = JobsStore(root)
    job1, _ = store.create(
        "inbox_triage", now=datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)
    )
    store.mark_running(
        job1["id"], now=datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)
    )
    store.mark_done(
        job1["id"], JobOutcome(True, "Scanned 3 message(s)."),
        now=datetime(2026, 12, 1, 9, 1, tzinfo=timezone.utc),
    )
    job2, _ = store.create(
        "day_brief", now=datetime(2026, 11, 27, 12, 0, tzinfo=timezone.utc)
    )
    store.mark_running(
        job2["id"], now=datetime(2026, 11, 28, 10, 0, tzinfo=timezone.utc)
    )
    store.mark_done(
        job2["id"], JobOutcome(False, "The job could not finish."),
        now=datetime(2026, 11, 28, 10, 1, tzinfo=timezone.utc),
    )
    store.create(
        "tomorrow_prep", now=datetime(2026, 12, 1, 11, 0, tzinfo=timezone.utc)
    )

    # Queue actions, settled by direct record (the table is the
    # record; the timestamps are the fixture's own).
    executed = state_db.create_pending_action(
        config, "mail.send", "google_api", "client@example.com",
        {"to": "client@example.com", "subject": "Hi", "body": "Hello"},
        summary="Send the update",
    )
    _set_action(root, executed["id"], state="executed",
                executed_at="2026-12-01T10:00:00+00:00")
    cancelled = state_db.create_pending_action(
        config, "mail.send", "google_api", "other@example.com",
        {"to": "other@example.com", "subject": "Hi", "body": "Hello"},
        summary="Send the other update",
    )
    _set_action(root, cancelled["id"], state="cancelled",
                cancelled_at="2026-11-29T10:00:00+00:00",
                cancel_reason="rejected by owner in the app")
    dismissed = state_db.create_pending_action(
        config, "mail.send", "google_api", "third@example.com",
        {"to": "third@example.com", "subject": "Hi", "body": "Hello"},
        summary="Send the third update",
    )
    _set_action(root, dismissed["id"], state="dismissed",
                dismissed_at="2026-10-10T10:00:00+00:00")
    envelope = state_db.create_pending_action(
        config, "data.spend_envelope", "monid", "envelope",
        {"provider": "monid", "topic": "leads", "cap": 50, "currency": "USD"},
        summary="Spend envelope",
    )
    _set_action(root, envelope["id"], state="executed",
                executed_at="2026-12-01T07:00:00+00:00")
    state_db.create_pending_action(
        config, "mail.send", "google_api", "waiting@example.com",
        {"to": "waiting@example.com", "subject": "Hi", "body": "Hello"},
        summary="Still waiting",
    )

    # The spend ledger: two recorded paid data calls against the
    # envelope (today and Nov 15) and one open reservation.
    with state_db._open_db(config) as db:
        db.set_kv("spend_ledger", {"reservations": {
            "res_1": {
                "envelope_id": envelope["id"], "provider": "monid",
                "topic": "leads", "endpoint": "search", "estimate": 3,
                "actual": 2.5, "status": "recorded",
                "created_at": "2026-12-01T09:00:00+00:00",
                "recorded_at": "2026-12-01T09:05:00+00:00",
                "month": "2026-12",
            },
            "res_2": {
                "envelope_id": envelope["id"], "provider": "monid",
                "topic": "leads", "endpoint": "search", "estimate": 2,
                "actual": 1.25, "status": "recorded",
                "created_at": "2026-11-15T09:00:00+00:00",
                "recorded_at": "2026-11-15T09:05:00+00:00",
                "month": "2026-11",
            },
            "res_3": {
                "envelope_id": envelope["id"], "provider": "monid",
                "topic": "leads", "endpoint": "search", "estimate": 2,
                "actual": None, "status": "open",
                "created_at": "2026-12-01T09:30:00+00:00",
                "month": "2026-12",
            },
        }})
    return root, bridge


# -- the summary -----------------------------------------------------------------


def test_month_counts(recorded):
    root, bridge = recorded
    summary = usage_mod.build_usage(bridge.config, root, now=NOW)
    month = summary["month"]
    assert month["period"] == "2026-12"
    assert month["scans_run"] == 1
    assert month["calls_placed"] == 1
    assert month["calls_answered"] == 1
    assert month["jobs_run"] == 1
    assert month["jobs_by_kind"] == {"inbox_triage": 1}
    assert month["approvals_executed"] == 1  # the envelope is excluded
    assert month["approvals_rejected"] == 0
    assert month["paid_data_calls"] == 1
    assert month["recorded_cost"] == {"USD": 2.5}
    assert summary["any_records"] is True


def test_last_30_days_counts(recorded):
    root, bridge = recorded
    summary = usage_mod.build_usage(bridge.config, root, now=NOW)
    window = summary["last_30_days"]
    assert window["scans_run"] == 2
    assert window["calls_placed"] == 3
    assert window["calls_answered"] == 1  # the shared-ref call was voicemail
    assert window["jobs_run"] == 2
    assert window["jobs_by_kind"] == {"inbox_triage": 1, "day_brief": 1}
    assert window["approvals_executed"] == 1
    assert window["approvals_rejected"] == 1  # October's dismissal is outside
    assert window["paid_data_calls"] == 2
    assert window["recorded_cost"] == {"USD": 3.75}


def test_last_7_days_breakdown(recorded):
    root, bridge = recorded
    summary = usage_mod.build_usage(bridge.config, root, now=NOW)
    days = {d["date"]: d for d in summary["last_7_days"]}
    assert [d["date"] for d in summary["last_7_days"]] == [
        "2026-11-25", "2026-11-26", "2026-11-27", "2026-11-28",
        "2026-11-29", "2026-11-30", "2026-12-01",
    ]
    assert days["2026-11-25"]["calls_placed"] == 1
    assert days["2026-11-25"]["calls_answered"] == 0
    assert days["2026-11-28"]["jobs_run"] == 1
    assert days["2026-11-29"]["approvals_rejected"] == 1
    assert days["2026-11-30"]["calls_placed"] == 1
    assert days["2026-11-30"]["calls_answered"] == 0
    today = days["2026-12-01"]
    assert today["scans_run"] == 1
    assert today["calls_placed"] == 1
    assert today["calls_answered"] == 1
    assert today["jobs_run"] == 1
    assert today["approvals_executed"] == 1
    assert today["paid_data_calls"] == 1
    assert today["recorded_cost"] == {"USD": 2.5}
    quiet = days["2026-11-26"]
    assert quiet["scans_run"] == 0
    assert quiet["calls_placed"] == 0
    assert "recorded_cost" not in quiet
    assert "jobs_by_kind" not in quiet


def test_no_call_minutes_anywhere(recorded):
    root, bridge = recorded
    summary = usage_mod.build_usage(bridge.config, root, now=NOW)
    assert "minutes" not in json.dumps(summary)
    assert "duration" not in json.dumps(summary)


def test_empty_workspace_is_all_zeros(workspace):
    root, bridge = workspace
    summary = usage_mod.build_usage(bridge.config, root, now=NOW)
    assert summary["any_records"] is False
    month = summary["month"]
    assert month["scans_run"] == 0
    assert month["calls_placed"] == 0
    assert month["jobs_run"] == 0
    assert month["approvals_executed"] == 0
    assert month["paid_data_calls"] == 0
    assert "recorded_cost" not in month
    assert "jobs_by_kind" not in month
    assert len(summary["last_7_days"]) == 7
    assert all(d["calls_placed"] == 0 for d in summary["last_7_days"])


def test_damaged_stores_contribute_zeros(workspace):
    root, bridge = workspace
    (root / "jobs.json").write_text("not json", encoding="utf-8")
    (root / "call-log.jsonl").write_text("not json\n", encoding="utf-8")
    summary = usage_mod.build_usage(bridge.config, root, now=NOW)
    assert summary["any_records"] is False
    assert summary["month"]["jobs_run"] == 0
    assert summary["month"]["calls_placed"] == 0


# -- the workspace API -------------------------------------------------------------


def call(port, method, path, token=TOKEN, body=None):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method)
    if token is not None:
        req.add_header("Authorization", f"Bearer {token}")
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, data=data, timeout=5) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


@pytest.fixture()
def api(recorded):
    _root, bridge = recorded
    service = WorkspaceApiService(bridge, pin_configured=False, env={})
    server = ThreadingHTTPServer((("127.0.0.1"), 0), make_handler(service, TOKEN))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server.server_address[1]
    server.shutdown()
    server.server_close()


def test_api_usage_requires_auth(api):
    status, _ = call(api, "GET", "/internal/usage", token=None)
    assert status == 401


def test_api_usage_serves_the_summary(api):
    # The aggregation itself is proven above against a fixed now;
    # the API serves whatever the builder returns for the real
    # clock, so this asserts the transport and the shape only.
    status, payload = call(api, "GET", "/internal/usage")
    assert status == 200
    usage = payload["usage"]
    assert usage["any_records"] is True
    assert set(usage) >= {"month", "last_30_days", "last_7_days", "any_records"}
    assert len(usage["last_7_days"]) == 7
    assert usage["month"]["scans_run"] >= 0
