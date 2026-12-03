"""WP49: everyday jobs — the owner's switches over the standing work.

The daily loop's standing behaviours (the daily run, the WP34
meeting intake, the WP38 knowledge upkeep, the WP39 urgent step)
gain owner switches in company.yaml's ``daily_jobs`` section,
written from the app's Settings through the WP31 settings road.

Proven here:

* resolution: an absent section, an absent key, or a non-boolean
  value all resolve to ON — a workspace that never heard of WP49
  behaves exactly as it did before it; the workspace-file resolver
  the loop reads per tick falls back to all-on for a damaged file;
* validation: unknown keys and non-boolean values are named, in
  the WP31 all-or-nothing style;
* the loop: with ``daily_run`` off the tick settles as
  ``disabled`` (not a failure) and the WP47 starter jobs still
  run; each step switch skips exactly its step in a run, and a
  hand-composed run (no switches passed) runs every step;
* the worker API: the settings GET reports the switches, a POST
  writes the ``daily_jobs`` section with every other line
  preserved and mirrors it into the live config, and a bad member
  anywhere refuses the whole update with the file byte-identical;
* the web tier: /api/everyday-jobs refuses anonymously, forwards
  reads and writes over the worker's settings routes, validates
  locally before ever calling the worker, and answers the honest
  409 / 502 for an unmapped owner / an unreachable worker;
* the app document: the hidden Everyday jobs section with the
  four rows' names and lines, between Usage and the Call PIN.
"""
from __future__ import annotations

import http.client
import json
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (
    ROOT / "shared" / "scripts",
    ROOT / "skills" / "daily-briefing" / "scripts",
    ROOT / "voice",
):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mwp_voice.daily_loop import (  # noqa: E402
    STATUS_DISABLED,
    STATUS_NOT_DUE,
    STATUS_RAN,
    DailyLoopDriver,
    DailyRunResult,
    run_daily_once,
)
from mwp_voice.foundation_bridge import VoiceBridge  # noqa: E402
from mwp_voice.voice_config import (  # noqa: E402
    DailyJobs,
    daily_jobs_errors,
    resolve_daily_jobs,
    resolve_daily_jobs_for_workspace,
)
from mwp_voice.workspace_api import (  # noqa: E402
    WorkspaceApiService,
    apply_settings_to_company_yaml,
    make_handler,
)

NOW = datetime(2026, 11, 30, 15, 0, tzinfo=timezone.utc)
ALL_ON = {
    "daily_run": True,
    "meeting_notes": True,
    "notes_upkeep": True,
    "urgent_calls": True,
}


# -- resolution -----------------------------------------------------------------


def test_resolution_defaults_everything_on():
    assert resolve_daily_jobs(None) == DailyJobs()
    assert resolve_daily_jobs({}) == DailyJobs()
    assert resolve_daily_jobs("not a section") == DailyJobs()
    assert resolve_daily_jobs(None).as_dict() == ALL_ON


def test_resolution_honours_boolean_overrides_only():
    jobs = resolve_daily_jobs(
        {"daily_run": False, "urgent_calls": False, "meeting_notes": True}
    )
    assert jobs.daily_run is False
    assert jobs.urgent_calls is False
    assert jobs.meeting_notes is True
    assert jobs.notes_upkeep is True  # absent key: on
    # A non-boolean value is not a switch position: it resolves on,
    # exactly as the section never naming the key would.
    assert resolve_daily_jobs({"daily_run": "off"}).daily_run is True
    assert resolve_daily_jobs({"daily_run": 0}).daily_run is True
    assert resolve_daily_jobs({"daily_run": None}).daily_run is True


def test_workspace_resolution_reads_the_persisted_section(tmp_path):
    (tmp_path / "company.yaml").write_text(
        "company:\n"
        '  name: "Alpha Bakery"\n'
        "daily_jobs:\n"
        "  meeting_notes: false\n"
        "  urgent_calls: false\n",
        encoding="utf-8",
    )
    jobs = resolve_daily_jobs_for_workspace(tmp_path)
    assert jobs.meeting_notes is False
    assert jobs.urgent_calls is False
    assert jobs.daily_run is True
    assert jobs.notes_upkeep is True


def test_workspace_resolution_falls_back_to_on(tmp_path):
    # No file, a damaged file, and a section of the wrong shape all
    # resolve to the defaults: a read failure must never silently
    # switch the owner's daily run off.
    assert resolve_daily_jobs_for_workspace(tmp_path) == DailyJobs()
    (tmp_path / "company.yaml").write_text("daily_jobs: [not, a, mapping\n")
    assert resolve_daily_jobs_for_workspace(tmp_path) == DailyJobs()
    (tmp_path / "company.yaml").write_text("daily_jobs: 42\n")
    assert resolve_daily_jobs_for_workspace(tmp_path) == DailyJobs()


# -- validation -------------------------------------------------------------------


def test_daily_jobs_errors_names_only_the_unusable_entries():
    assert daily_jobs_errors(None) == {}
    assert daily_jobs_errors({}) == {}
    assert daily_jobs_errors({"daily_run": False, "urgent_calls": True}) == {}
    # An explicit None is "keep the current value", as in WP31.
    assert daily_jobs_errors({"daily_run": None}) == {}
    errors = daily_jobs_errors(
        {"daily_run": "off", "notes_upkeep": 1, "nap_time": True}
    )
    assert set(errors) == {"daily_run", "notes_upkeep", "nap_time"}
    assert all("daily_jobs." in problem for problem in errors.values())
    # A section that is not a mapping at all is one error of its own.
    assert set(daily_jobs_errors("yes")) == {"daily_jobs"}
    assert set(daily_jobs_errors([("daily_run", False)])) == {"daily_jobs"}


# -- the daily loop: the daily_run switch ------------------------------------------


class RecordingRunner:
    def __init__(self):
        self.calls: list[tuple[Path, datetime]] = []

    def __call__(self, root: Path, now: datetime) -> DailyRunResult:
        self.calls.append((root, now))
        return DailyRunResult(status=STATUS_RAN, date="2026-11-30", run_id="r1")


def _driver(tmp_path, runner, **kw) -> DailyLoopDriver:
    kw.setdefault("job_step", lambda root, now: 0)
    return DailyLoopDriver(
        tmp_path, tick_seconds=60.0, runner=runner, now_fn=lambda: NOW, **kw
    )


def test_tick_with_daily_run_off_settles_disabled_and_still_runs_jobs(tmp_path):
    runner = RecordingRunner()
    jobs_seen: list[Path] = []

    def job_step(root, now):
        jobs_seen.append(root)
        return 1

    driver = _driver(
        tmp_path,
        runner,
        job_step=job_step,
        jobs_resolver=lambda root: DailyJobs(daily_run=False),
    )
    assert driver.tick() == STATUS_DISABLED
    assert runner.calls == []  # the run never started
    # The WP47 starter jobs are the owner's own asks, not standing
    # work: the switch never gates them.
    assert jobs_seen == [tmp_path]
    # Disabled is not a failure and settles nothing: the day is
    # still due, so switching back on runs it on a later tick.
    assert driver.due() is True


def test_tick_with_daily_run_off_in_the_file_settles_disabled(tmp_path):
    (tmp_path / "company.yaml").write_text(
        "daily_jobs:\n  daily_run: false\n", encoding="utf-8"
    )
    runner = RecordingRunner()
    driver = _driver(tmp_path, runner)  # the production resolver reads the file
    assert driver.tick() == STATUS_DISABLED
    assert runner.calls == []
    # The write the app makes lands in the same file; flipping it
    # back is honoured on the next tick, no restart.
    (tmp_path / "company.yaml").write_text(
        "daily_jobs:\n  daily_run: true\n", encoding="utf-8"
    )
    assert driver.tick() == STATUS_RAN
    assert len(runner.calls) == 1


def test_tick_with_a_broken_resolver_falls_back_to_on(tmp_path):
    def boom(root):
        raise RuntimeError("stand-in failure")

    runner = RecordingRunner()
    driver = _driver(tmp_path, runner, jobs_resolver=boom)
    assert driver.tick() == STATUS_RAN
    assert len(runner.calls) == 1


def test_tick_with_switches_on_keeps_due_ness(tmp_path):
    run_dir = tmp_path / ".runs" / "20261130T080000Z-abc123"
    run_dir.mkdir(parents=True)
    (run_dir / "summary.json").write_text(
        json.dumps(
            {"command": "chief_of_staff daily", "outcome": "success",
             "run_id": "20261130T080000Z-abc123"}
        )
    )
    runner = RecordingRunner()
    driver = _driver(
        tmp_path, runner, jobs_resolver=lambda root: DailyJobs()
    )
    assert driver.tick() == STATUS_NOT_DUE
    assert runner.calls == []


# -- the daily loop: the step switches ----------------------------------------------

PAYLOAD = {
    "sections": {
        "briefing": {
            "suggestions_count": 3,
            "live": {
                "urgent_count": 1,
                "sources": {"gmail": {"status": "ok", "count": 25}},
            },
        },
        "review_queue": {"total": 5},
    }
}
TODAY_RUN_ID = "20261130T080000Z-abc123"


class FakeEngine:
    """The WP26 fake engine's shape: records the composition."""

    def __init__(self, config):
        self._config = config
        self.config_loader = SimpleNamespace(
            load_config=lambda path: self._config
        )
        self.runtime_log = SimpleNamespace(
            init_run=lambda command, config, quiet=False: TODAY_RUN_ID,
            finish_run=lambda outcome: None,
        )
        self.chief_of_staff = SimpleNamespace(
            build_daily_payload=lambda config, path: PAYLOAD,
            collect_review_queue_panel=lambda config: {"total": 4},
            _run_had_warnings=lambda: False,
        )


def _fake_core():
    return SimpleNamespace(
        collect_deadlines_detail=lambda config: {
            "available": True,
            "overdue": [
                {"name": "VAT return", "due_date": "2026-11-01", "days_until": -29}
            ],
            "due_soon": [],
        },
        collect_queue_candidates=lambda config: [],
    )


class Recorder:
    def __init__(self, result=None):
        self.calls: list[tuple] = []
        self.result = result

    def __call__(self, *args):
        self.calls.append(args)
        return self.result


def _run(tmp_path, *, daily_jobs=None, intake=None, knowledge=None, urgent=None):
    return run_daily_once(
        tmp_path,
        engine=FakeEngine({"company": {}}),
        now=NOW,
        core=_fake_core(),
        intake=intake,
        knowledge=knowledge,
        urgent=urgent,
        daily_jobs=daily_jobs,
    )


def test_run_without_switches_runs_every_step(tmp_path):
    intake = Recorder({"processed": 2, "notes": []})
    knowledge = Recorder({"changed": True})
    urgent = Recorder(True)
    result = _run(tmp_path, intake=intake, knowledge=knowledge, urgent=urgent)
    assert result.status == STATUS_RAN
    assert len(intake.calls) == 1
    assert len(knowledge.calls) == 1
    assert len(urgent.calls) == 1  # the overdue deadline crossed the threshold
    assert result.notes_new == 2
    assert result.knowledge_updated is True
    assert result.urgent == 1  # the trigger accepted the one candidate


def test_meeting_notes_off_skips_only_the_intake(tmp_path):
    intake = Recorder({"processed": 2, "notes": []})
    knowledge = Recorder({"changed": False})
    urgent = Recorder(True)
    result = _run(
        tmp_path,
        daily_jobs=DailyJobs(meeting_notes=False),
        intake=intake,
        knowledge=knowledge,
        urgent=urgent,
    )
    assert result.status == STATUS_RAN
    assert intake.calls == []
    assert result.notes_new is None
    assert result.intake_failure is None
    # The rest of the run is untouched: the knowledge step still ran
    # (with no intake result to fold) and the urgent step still fired.
    assert len(knowledge.calls) == 1
    assert knowledge.calls[0][2] is None
    assert len(urgent.calls) == 1


def test_notes_upkeep_off_skips_only_the_knowledge_step(tmp_path):
    intake = Recorder({"processed": 1, "notes": ["meetings/notes/x.md"]})
    knowledge = Recorder({"changed": True})
    result = _run(
        tmp_path,
        daily_jobs=DailyJobs(notes_upkeep=False),
        intake=intake,
        knowledge=knowledge,
    )
    assert result.status == STATUS_RAN
    assert len(intake.calls) == 1
    assert knowledge.calls == []
    assert result.knowledge_updated is None
    assert result.knowledge_failure is None


def test_urgent_calls_off_skips_the_urgent_step(tmp_path):
    urgent = Recorder(True)
    result = _run(
        tmp_path, daily_jobs=DailyJobs(urgent_calls=False), urgent=urgent
    )
    assert result.status == STATUS_RAN
    assert urgent.calls == []
    # Nothing was scored or passed anywhere, so the run reports the
    # WP38 tally it can stand behind: the briefing's own count plus
    # the overdue deadline.
    assert result.urgent == 2
    assert result.deadlines_overdue == 1


# -- the YAML writer ------------------------------------------------------------------


def test_yaml_writer_writes_the_daily_jobs_section():
    text = (
        "# The owner's own file\n"
        "company:\n"
        '  name: "Sample Co"\n'
    )
    out = apply_settings_to_company_yaml(
        text, daily_jobs={"meeting_notes": False}
    )
    assert '\n  name: "Sample Co"' in out
    assert "\ndaily_jobs:\n  meeting_notes: false\n" in out
    # And an existing section is rewritten in place, extended in
    # place, with the owner's other lines untouched.
    out = apply_settings_to_company_yaml(
        out, daily_jobs={"meeting_notes": True, "urgent_calls": False}
    )
    lines = out.split("\n")
    assert "  meeting_notes: true" in lines
    assert "  urgent_calls: false" in lines
    assert lines.index("  urgent_calls: false") > lines.index("daily_jobs:")
    assert '  name: "Sample Co"' in lines


# -- the worker API, over HTTP ---------------------------------------------------------

TOKEN = "test-token"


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


def serve(service):
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(service, TOKEN))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, server.server_address[1]


@pytest.fixture()
def bridge(tmp_path, monkeypatch):
    monkeypatch.setenv("CHIEF_OF_STAFF_HERMES_HOME", str(tmp_path / "standin-home"))
    with VoiceBridge.sample(tmp_path / "ws") as br:
        yield br


@pytest.fixture()
def api(bridge):
    service = WorkspaceApiService(bridge, pin_configured=False, env={})
    server, port = serve(service)
    yield port
    server.shutdown()
    server.server_close()


def test_settings_get_reports_everyday_jobs_all_on(api):
    status, payload = call(api, "GET", "/internal/settings")
    assert status == 200
    assert payload["settings"]["daily_jobs"] == ALL_ON


def test_settings_post_writes_daily_jobs_and_mirrors(api, bridge):
    path = bridge.root / "company.yaml"
    status, payload = call(
        api,
        "POST",
        "/internal/settings",
        body={"daily_jobs": {"meeting_notes": False, "urgent_calls": False}},
    )
    assert status == 200
    assert payload["changed"] == ["daily_jobs"]
    text = path.read_text(encoding="utf-8")
    assert "\ndaily_jobs:\n" in text
    assert "  meeting_notes: false" in text
    assert "  urgent_calls: false" in text
    # The owner's other lines are preserved.
    assert "Sample Co (DEMO)" in text
    # The live config carries the same values, and the GET — and the
    # loop's own per-tick file resolution — report the new truth.
    assert bridge.config["daily_jobs"] == {
        "meeting_notes": False,
        "urgent_calls": False,
    }
    status, payload = call(api, "GET", "/internal/settings")
    assert payload["settings"]["daily_jobs"] == {
        **ALL_ON,
        "meeting_notes": False,
        "urgent_calls": False,
    }
    assert resolve_daily_jobs_for_workspace(bridge.root).meeting_notes is False


def test_settings_post_daily_jobs_partial_update_merges(api, bridge):
    call(api, "POST", "/internal/settings",
         body={"daily_jobs": {"daily_run": False}})
    status, payload = call(
        api, "POST", "/internal/settings",
        body={"daily_jobs": {"daily_run": True}},
    )
    assert status == 200
    assert payload["settings"]["daily_jobs"] == ALL_ON
    assert bridge.config["daily_jobs"] == {"daily_run": True}


def test_settings_post_with_a_bad_daily_jobs_member_writes_nothing(api, bridge):
    path = bridge.root / "company.yaml"
    before = path.read_bytes()
    for body in (
        {"daily_jobs": {"nap_time": True}},          # unknown key
        {"daily_jobs": {"daily_run": "off"}},        # non-boolean value
        {"daily_jobs": {"daily_run": 0}},            # a number is not a switch
        {"daily_jobs": "yes"},                       # not a set of switches
        # One bad member anywhere poisons the whole update, WP31-style:
        {"daily_jobs": {"meeting_notes": False}, "morning_time": "25:99"},
        {"morning_time": "06:30", "daily_jobs": {"urgent_calls": "never"}},
    ):
        status, payload = call(api, "POST", "/internal/settings", body=body)
        assert status == 400, body
        assert payload["error"] == "invalid_settings"
        assert payload["fields"], body
    assert path.read_bytes() == before
    assert "daily_jobs" not in bridge.config


def test_settings_post_names_the_bad_daily_jobs_field(api):
    status, payload = call(
        api, "POST", "/internal/settings",
        body={"daily_jobs": {"daily_run": "off", "nap_time": True}},
    )
    assert status == 400
    assert set(payload["fields"]) == {"daily_run", "nap_time"}
    assert "daily_jobs.daily_run" in payload["fields"]["daily_run"]
    assert "daily_jobs.nap_time" in payload["fields"]["nap_time"]


# -- the web tier -----------------------------------------------------------------------

import serve_web  # noqa: E402
import web_auth  # noqa: E402
from _worker_pin import pin_pilot  # noqa: E402
from web_auth import AuthService, WebAuthConfig, WorkerApiUnreachable  # noqa: E402

GOOGLE_PROFILE = {"sub": "google-sub-1", "email": "ada@example.com", "name": "Ada Lovelace"}

WORKER_DAILY_JOBS = {
    "daily_run": True,
    "meeting_notes": False,
    "notes_upkeep": True,
    "urgent_calls": True,
}


def fake_post_form(url: str, form: dict) -> dict:
    return {"access_token": "tok-abc", "token_type": "Bearer"}


def fake_get_json(url: str, access_token: str) -> dict:
    if "openidconnect.googleapis.com" in url:
        return dict(GOOGLE_PROFILE)
    raise AssertionError(f"unexpected profile URL: {url}")


class WorkerFake:
    """The worker-API seam: a settings store with canned answers."""

    def __init__(self):
        self.calls: list[tuple] = []
        self.unreachable = False
        self.omit_daily_jobs = False
        self.daily_jobs = dict(WORKER_DAILY_JOBS)

    def __call__(self, method, url, token, body, timeout):
        self.calls.append((method, url, token, body))
        if self.unreachable:
            raise WorkerApiUnreachable("no answer")
        if url.endswith("/internal/settings") and method == "GET":
            return 200, {"settings": self._settings()}
        if url.endswith("/internal/settings") and method == "POST":
            self.daily_jobs.update((body or {}).get("daily_jobs") or {})
            return 200, {"settings": self._settings(), "changed": ["daily_jobs"]}
        raise AssertionError(f"unexpected worker URL: {url}")

    def _settings(self):
        settings = {"morning_time": "08:00", "assistant_name": "Pal"}
        if not self.omit_daily_jobs:
            settings["daily_jobs"] = dict(self.daily_jobs)
        return settings

    def calls_to(self, suffix: str) -> list[tuple]:
        return [c for c in self.calls if c[1].endswith(suffix)]


def make_config(tmp_path: Path, **overrides) -> WebAuthConfig:
    values = dict(
        public_base_url="https://example.test",
        google_client_id=web_auth.GOOGLE_CLIENT_ID,
        google_client_secret="google-secret",
        ms_client_id=web_auth.MS_CLIENT_ID,
        ms_client_secret="ms-secret",
        ms_tenant=web_auth.MS_TENANT,
        session_secret="test-session-secret",
        accounts_db=tmp_path / "accounts.db",
        workspaces_dir=tmp_path / "workspaces",
        company_template=ROOT / "examples" / "company.yaml",
        worker_api_base="http://my-work-pal.railway.internal:8765",
        worker_api_token="worker-token",
        pilot_business_name="",
    )
    values.update(overrides)
    return WebAuthConfig(**values)


class RunningServer:
    def __init__(self, tmp_path: Path, **config_overrides):
        self.config = make_config(tmp_path, **config_overrides)
        self.worker = WorkerFake()
        self.service = AuthService(
            self.config,
            http_post=fake_post_form,
            http_get=fake_get_json,
            worker_http=self.worker,
        )
        self.httpd = serve_web.make_server(0, self.service)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def request(self, method: str, path: str, cookie: str | None = None,
                body: bytes | None = None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {}
        if cookie:
            headers["Cookie"] = cookie
        if body is not None:
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        text = resp.read().decode("utf-8")
        result = (resp.status, dict(resp.getheaders()), text)
        conn.close()
        return result

    def login(self, provider: str) -> str:
        status, headers, _ = self.request("GET", f"/auth/{provider}/start")
        assert status == 302
        state = urllib.parse.parse_qs(
            urllib.parse.urlsplit(headers["Location"]).query
        )["state"][0]
        status, headers, _ = self.request(
            "GET", f"/auth/{provider}/callback?code=code-1&state={state}"
        )
        assert status == 302
        cookie = headers["Set-Cookie"].split(";", 1)[0]
        pin_pilot(self.service)  # WP50: the first business plays the pilot
        return cookie

    def get_json(self, path: str, cookie: str | None = None) -> tuple[int, dict]:
        status, _, body = self.request("GET", path, cookie)
        return status, json.loads(body)

    def put_json(self, path: str, payload, cookie: str | None = None) -> tuple[int, dict]:
        status, _, body = self.request(
            "PUT", path, cookie, body=json.dumps(payload).encode("utf-8")
        )
        return status, json.loads(body)


@pytest.fixture()
def server(tmp_path):
    running = RunningServer(tmp_path)
    yield running
    running.stop()


def test_anonymous_everyday_jobs_routes_refuse(server):
    status, _ = server.get_json("/api/everyday-jobs")
    assert status == 401
    status, _ = server.put_json(
        "/api/everyday-jobs", {"daily_jobs": {"daily_run": False}}
    )
    assert status == 401
    assert server.worker.calls == []


def test_everyday_jobs_get_reads_the_workers_switches(server):
    cookie = server.login("google")
    status, payload = server.get_json("/api/everyday-jobs", cookie)
    assert status == 200
    assert payload["wired"] is True
    assert payload["reachable"] is True
    assert payload["daily_jobs"] == WORKER_DAILY_JOBS
    calls = server.worker.calls_to("/internal/settings")
    assert len(calls) == 1
    assert calls[0][0] == "GET"


def test_everyday_jobs_put_writes_through_the_settings_route(server):
    cookie = server.login("google")
    status, payload = server.put_json(
        "/api/everyday-jobs", {"daily_jobs": {"urgent_calls": False}}, cookie
    )
    assert status == 200
    # The answer is the worker's own resolved set, not the request's.
    assert payload["daily_jobs"] == {**WORKER_DAILY_JOBS, "urgent_calls": False}
    posts = [c for c in server.worker.calls_to("/internal/settings") if c[0] == "POST"]
    assert len(posts) == 1
    assert posts[0][3] == {"daily_jobs": {"urgent_calls": False}}


def test_everyday_jobs_put_validates_locally(server):
    cookie = server.login("google")
    for body in (
        {"daily_jobs": {"nap_time": True}},
        {"daily_jobs": {"daily_run": "off"}},
        {"daily_jobs": {}},
        {"daily_jobs": "yes"},
        {},
    ):
        status, payload = server.put_json("/api/everyday-jobs", body, cookie)
        assert status == 400, body
        assert payload["error"] == "invalid_daily_jobs"
        assert payload["fields"], body
    assert server.worker.calls == []  # the worker was never called


def test_everyday_jobs_unreachable_worker_is_502(server):
    cookie = server.login("google")
    server.worker.unreachable = True
    status, payload = server.get_json("/api/everyday-jobs", cookie)
    assert status == 502
    assert payload["reachable"] is False
    assert "daily_jobs" not in payload
    status, payload = server.put_json(
        "/api/everyday-jobs", {"daily_jobs": {"daily_run": False}}, cookie
    )
    assert status == 502
    assert "daily_jobs" not in payload


def test_everyday_jobs_worker_without_the_switches_is_502(server):
    # A worker that predates WP49 answers settings without a
    # daily_jobs object: the route reports an API error rather than
    # presenting invented defaults as the worker's truth.
    cookie = server.login("google")
    server.worker.omit_daily_jobs = True
    status, payload = server.get_json("/api/everyday-jobs", cookie)
    assert status == 502
    assert "daily_jobs" not in payload


@pytest.fixture()
def unmapped_server(tmp_path):
    running = RunningServer(tmp_path, pilot_business_id="biz-someone-else")
    yield running
    running.stop()


def test_everyday_jobs_unmapped_owner_gets_the_honest_error(unmapped_server):
    cookie = unmapped_server.login("google")
    status, payload = unmapped_server.get_json("/api/everyday-jobs", cookie)
    assert status == 409
    assert payload == {"wired": False, "error": "not_wired"}
    status, payload = unmapped_server.put_json(
        "/api/everyday-jobs", {"daily_jobs": {"daily_run": False}}, cookie
    )
    assert status == 409
    assert payload == {"wired": False, "error": "not_wired"}
    assert unmapped_server.worker.calls == []


# -- the app document -------------------------------------------------------------------


def test_app_document_carries_the_everyday_jobs_section(server):
    _status, _headers, text = server.request("GET", "/app/")
    assert 'id="everyday-jobs-section"' in text
    assert 'id="everyday-jobs-body"' in text
    # The section ships hidden; only a confirmed session reveals it.
    assert 'aria-label="Everyday jobs" id="everyday-jobs-section" hidden' in text
    # It sits beside Usage, ahead of the Call PIN section.
    assert text.index('id="usage-section"') < text.index('id="everyday-jobs-section"')
    assert text.index('id="everyday-jobs-section"') < text.index('id="pin-section"')
    # The four rows, in the owner's words, with the route the
    # switches are wired to.
    for name, line in (
        ("Daily scan and brief", "Scans your email and calendar and builds your morning brief."),
        ("Meeting notes", "Turns meeting transcripts into notes and follow ups."),
        ("Notes upkeep", "Keeps your business notes up to date in the background."),
        ("Urgent calls", "Calls you right away when something urgent cannot wait for the morning brief."),
    ):
        assert name in text
        assert line in text
    assert "/api/everyday-jobs" in text
