"""WP47: starter jobs on the worker — the store, the loop step, the API.

Proven here: the jobs store records a pending job and dedups a
second start of the same kind while one is active; the processor
runs pending jobs through injected runners and settles each as
done or honestly failed (a runner's plain reason, a generic line
for a runner that raises, an interruption line for a job left
running stale); the email_connected resolver answers from the
token record's granted scopes and from a configured M365 refresh
token, and from nothing else; the workspace API creates and lists
jobs behind the Bearer token and refuses an unknown kind; the
settings payload carries email_connected; and the daily loop's
tick processes starter jobs even when the day's run is not due.
"""
from __future__ import annotations

import json
import sys
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "shared" / "scripts", ROOT / "skills" / "daily-briefing" / "scripts", ROOT / "voice"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from mwp_voice import jobs as jobs_mod  # noqa: E402
from mwp_voice.daily_loop import DailyLoopDriver, DailyRunResult  # noqa: E402
from mwp_voice.foundation_bridge import VoiceBridge  # noqa: E402
from mwp_voice.jobs import JobsStore, JobOutcome, process_pending_jobs  # noqa: E402
from mwp_voice.voice_config import resolve_email_connected  # noqa: E402
from mwp_voice.workspace_api import WorkspaceApiService, make_handler  # noqa: E402

TOKEN = "wp47" "-test" "-token"
NOW = datetime(2026, 12, 1, 15, 0, tzinfo=timezone.utc)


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


# -- the store -----------------------------------------------------------------


def test_store_create_dedup_and_list(tmp_path):
    store = JobsStore(tmp_path)
    job, created = store.create("inbox_triage", now=NOW)
    assert created is True
    assert job["status"] == "pending"
    assert job["kind"] == "inbox_triage"
    again, created_again = store.create("inbox_triage", now=NOW)
    assert created_again is False
    assert again["id"] == job["id"]
    other, created_other = store.create("day_brief", now=NOW)
    assert created_other is True
    listed = store.list()
    assert [j["kind"] for j in listed] == ["day_brief", "inbox_triage"]
    # A settled job no longer blocks its kind.
    store.mark_running(job["id"], now=NOW)
    store.mark_done(
        job["id"], JobOutcome(True, "Scanned 3 message(s)."), now=NOW
    )
    third, created_third = store.create("inbox_triage", now=NOW)
    assert created_third is True
    assert third["id"] != job["id"]
    settled = [j for j in store.list() if j["id"] == job["id"]][0]
    assert settled["status"] == "done"
    assert settled["summary"] == "Scanned 3 message(s)."
    assert settled["finished_at"] is not None


def test_store_tolerates_a_missing_and_damaged_file(tmp_path):
    store = JobsStore(tmp_path)
    assert store.list() == []
    assert store.pending() == []
    (tmp_path / "jobs.json").write_text("not json", encoding="utf-8")
    assert store.list() == []


# -- processing -------------------------------------------------------------------


def _ok_runner(summary):
    def run(config, root, now, env):
        return JobOutcome(True, summary)

    return run


def test_process_runs_pending_and_settles_outcomes(tmp_path):
    store = JobsStore(tmp_path)
    store.create("inbox_triage", now=NOW)
    store.create("day_brief", now=NOW)
    store.create("invoice_chase", now=NOW)

    def boom(config, root, now, env):
        raise RuntimeError("provider said no")

    runners = {
        "inbox_triage": _ok_runner("Scanned 5 message(s) in your inbox."),
        "day_brief": lambda c, r, n, e: JobOutcome(
            False, "Email is not connected yet."
        ),
        "invoice_chase": boom,
    }
    ran = process_pending_jobs(
        tmp_path, runners=runners, env={}, now=NOW, config={}
    )
    assert ran == 3
    by_kind = {j["kind"]: j for j in store.list()}
    assert by_kind["inbox_triage"]["status"] == "done"
    assert by_kind["inbox_triage"]["summary"].startswith("Scanned 5")
    assert by_kind["day_brief"]["status"] == "failed"
    assert by_kind["day_brief"]["summary"] == "Email is not connected yet."
    assert by_kind["invoice_chase"]["status"] == "failed"
    assert "could not finish" in by_kind["invoice_chase"]["summary"]
    # Nothing pending remains; a second pass is a no-op.
    assert process_pending_jobs(
        tmp_path, runners=runners, env={}, now=NOW, config={}
    ) == 0


def test_process_without_a_store_file_never_loads_config(tmp_path):
    assert process_pending_jobs(tmp_path, env={}, now=NOW) == 0
    assert not (tmp_path / "jobs.json").exists()


def test_process_settles_a_stale_running_job(tmp_path):
    store = JobsStore(tmp_path)
    job, _ = store.create("inbox_triage", now=NOW - timedelta(hours=2))
    store.mark_running(job["id"], now=NOW - timedelta(hours=2))
    ran = process_pending_jobs(
        tmp_path,
        runners={"inbox_triage": _ok_runner("done")},
        env={},
        now=NOW,
        config={},
    )
    assert ran == 0  # the stale job is settled, not re-run
    settled = [j for j in store.list() if j["id"] == job["id"]][0]
    assert settled["status"] == "failed"
    assert "interrupted" in settled["summary"]
    # And its kind is free to start again.
    _, created = store.create("inbox_triage", now=NOW)
    assert created is True


# -- email_connected ----------------------------------------------------------------


def _write_token(root: Path, record: dict) -> None:
    (root / "google-token.json").write_text(
        json.dumps(record), encoding="utf-8"
    )


def test_email_connected_google_token_with_a_gmail_scope(tmp_path):
    _write_token(
        tmp_path,
        {
            "refresh_token": "r",
            "scope": "https://www.googleapis.com/auth/gmail.readonly "
            "https://www.googleapis.com/auth/calendar.readonly",
        },
    )
    assert resolve_email_connected({}, tmp_path, {}) is True


def test_email_connected_google_token_without_a_gmail_scope(tmp_path):
    _write_token(
        tmp_path,
        {
            "refresh_token": "r",
            "scope": "https://www.googleapis.com/auth/calendar.readonly",
        },
    )
    assert resolve_email_connected({}, tmp_path, {}) is False


def test_email_connected_google_token_without_a_token_value(tmp_path):
    _write_token(
        tmp_path,
        {"scope": "https://www.googleapis.com/auth/gmail.readonly"},
    )
    assert resolve_email_connected({}, tmp_path, {}) is False


def test_email_connected_no_token_file(tmp_path):
    assert resolve_email_connected({}, tmp_path, {}) is False


def test_email_connected_m365_refresh_token(tmp_path):
    config = {"m365": {"auth": "refresh_token"}}
    assert (
        resolve_email_connected(config, tmp_path, {"M365_REFRESH_TOKEN": "x"})
        is True
    )
    assert resolve_email_connected(config, tmp_path, {}) is False
    named = {"m365": {"auth": "refresh_token", "refresh_token_env": "MY_M365"}}
    assert resolve_email_connected(named, tmp_path, {"MY_M365": "x"}) is True
    other_mode = {"m365": {"auth": "client_credentials"}}
    assert (
        resolve_email_connected(
            other_mode, tmp_path, {"M365_REFRESH_TOKEN": "x"}
        )
        is False
    )


def test_email_connected_token_path_from_connections_yaml(tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    _write_token(
        elsewhere,
        {
            "refresh_token": "r",
            "scope": "https://www.googleapis.com/auth/gmail.readonly",  # WP84c: a read grant
        },
    )
    (tmp_path / "connections.yaml").write_text(
        "google:\n  auth:\n    oauth:\n"
        f"      token_path: '{(elsewhere / 'google-token.json').as_posix()}'\n",
        encoding="utf-8",
    )
    assert resolve_email_connected({}, tmp_path, {}) is True


# -- the workspace API -------------------------------------------------------------


@pytest.fixture()
def bridge(tmp_path, monkeypatch):
    monkeypatch.setenv("CHIEF_OF_STAFF_HERMES_HOME", str(tmp_path / "standin-home"))
    with VoiceBridge.sample(tmp_path / "ws") as br:
        yield br


@pytest.fixture()
def api(bridge):
    service = WorkspaceApiService(bridge, pin_configured=False, env={})
    server = ThreadingHTTPServer((("127.0.0.1"), 0), make_handler(service, TOKEN))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server.server_address[1]
    server.shutdown()
    server.server_close()


def test_api_jobs_require_auth(api):
    status, _ = call(api, "GET", "/internal/jobs", token=None)
    assert status == 401
    status, _ = call(api, "POST", "/internal/jobs", token=None, body={"kind": "day_brief"})
    assert status == 401


def test_api_create_list_and_dedup_jobs(api, bridge):
    status, payload = call(api, "POST", "/internal/jobs", body={"kind": "inbox_triage"})
    assert status == 200
    assert payload["created"] is True
    assert payload["job"]["status"] == "pending"
    job_id = payload["job"]["id"]
    status, payload = call(api, "POST", "/internal/jobs", body={"kind": "inbox_triage"})
    assert status == 200
    assert payload["created"] is False
    assert payload["job"]["id"] == job_id
    status, payload = call(api, "GET", "/internal/jobs")
    assert status == 200
    assert [j["id"] for j in payload["jobs"]] == [job_id]
    # The store file is the workspace's own record.
    assert (bridge.root / "jobs.json").exists()


def test_api_unknown_job_kind_is_400_and_records_nothing(api, bridge):
    status, payload = call(api, "POST", "/internal/jobs", body={"kind": "send_everything"})
    assert status == 400
    assert payload["error"] == "unknown_job_kind"
    status, payload = call(api, "GET", "/internal/jobs")
    assert payload["jobs"] == []
    assert not (bridge.root / "jobs.json").exists()


def test_api_settings_carry_email_connected(api, bridge):
    status, payload = call(api, "GET", "/internal/settings")
    assert status == 200
    assert payload["settings"]["email_connected"] is False
    _write_token(
        bridge.root,
        {
            "refresh_token": "r",
            "scope": "https://www.googleapis.com/auth/gmail.readonly",
        },
    )
    status, payload = call(api, "GET", "/internal/settings")
    assert status == 200
    assert payload["settings"]["email_connected"] is True


# -- the daily loop step ------------------------------------------------------------


def test_tick_processes_jobs_when_the_day_is_not_due(tmp_path):
    # A settled daily run for NOW's date: the day is not due.
    runs = tmp_path / ".runs" / "20261201T080000Z-aaaaaa"
    runs.mkdir(parents=True)
    (runs / "summary.json").write_text(
        json.dumps(
            {
                "command": "chief_of_staff daily",
                "run_id": "20261201T080000Z-aaaaaa",
                "outcome": "success",
                "started_at": "2026-12-01T08:00:00+00:00",
            }
        ),
        encoding="utf-8",
    )
    stepped: list = []

    def fake_step(root, now):
        stepped.append((root, now))
        return 2

    def fake_runner(root, now):
        raise AssertionError("the daily run must not start on a settled day")

    driver = DailyLoopDriver(
        tmp_path,
        tick_seconds=60.0,
        runner=fake_runner,
        job_step=fake_step,
        now_fn=lambda: NOW,
    )
    from mwp_voice.daily_loop import STATUS_NOT_DUE

    assert driver.tick() == STATUS_NOT_DUE
    assert stepped == [(tmp_path, NOW)]


def test_tick_survives_a_failing_job_step(tmp_path):
    def bad_step(root, now):
        raise RuntimeError("boom")

    def fake_runner(root, now):
        return DailyRunResult(status="ran", date="2026-12-01", run_id="r1")

    driver = DailyLoopDriver(
        tmp_path,
        tick_seconds=60.0,
        runner=fake_runner,
        job_step=bad_step,
        now_fn=lambda: NOW,
    )
    from mwp_voice.daily_loop import STATUS_RAN

    assert driver.tick() == STATUS_RAN


def test_production_runners_cover_exactly_the_four_kinds():
    assert set(jobs_mod.PRODUCTION_RUNNERS) == set(jobs_mod.JOB_KINDS)


def test_production_runners_fail_honestly_without_connections(tmp_path):
    """The real runners over a bare workspace: no fake successes."""
    runners = jobs_mod.PRODUCTION_RUNNERS
    outcome = runners["inbox_triage"]({}, tmp_path, NOW, {})
    assert outcome.ok is False
    assert outcome.summary == "Email is not connected yet."
    outcome = runners["tomorrow_prep"]({}, tmp_path, NOW, {})
    assert outcome.ok is False
    assert outcome.summary == "Calendar is not connected yet."
    outcome = runners["invoice_chase"]({}, tmp_path, NOW, {})
    assert outcome.ok is True
    assert "No overdue invoices" in outcome.summary
