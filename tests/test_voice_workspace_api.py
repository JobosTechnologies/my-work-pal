"""WP30: the workspace API — the app's road to the real Review Queue.

The API is exercised over real HTTP against the foundation's own
sample workspace (the demo's data and code path) with the stand-in
mailbox: nothing leaves the machine and no credentials exist. The
approval cases prove the app channel settles rows through the same
gateway a call uses, and that the phone's read-back and PIN gates
become 409s here rather than being quietly dropped.
"""
from __future__ import annotations

import json
import sys
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "shared" / "scripts", ROOT / "skills" / "daily-briefing" / "scripts", ROOT / "voice"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import state_db  # noqa: E402
from mwp_voice.foundation_bridge import VoiceBridge  # noqa: E402
from mwp_voice.workspace_api import (  # noqa: E402
    WorkspaceApiService,
    build_workspace_api_server,
    latest_daily_run,
    make_handler,
    start_workspace_api_in_background,
)

TOKEN = "test-token"


def call(port, method, path, token=TOKEN, body=None, headers=None):
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}", method=method
    )
    if token is not None:
        req.add_header("Authorization", f"Bearer {token}")
    for name, value in (headers or {}).items():
        req.add_header(name, value)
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
def bridge(tmp_path, monkeypatch):
    monkeypatch.setenv("CHIEF_OF_STAFF_HERMES_HOME", str(tmp_path / "standin-home"))
    with VoiceBridge.sample(tmp_path / "ws") as br:
        yield br


def serve(service):
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(service, TOKEN))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, server.server_address[1]


@pytest.fixture()
def api(bridge):
    server, port = serve(WorkspaceApiService(bridge, pin_configured=False))
    yield port
    server.shutdown()
    server.server_close()


@pytest.fixture()
def pin_api(bridge):
    server, port = serve(WorkspaceApiService(bridge, pin_configured=True))
    yield port
    server.shutdown()
    server.server_close()


def seed_label_action(bridge):
    """A low-risk waiting item (gmail.label), straight into state.db."""
    return state_db.create_pending_action(
        bridge.config,
        "gmail.label",
        "demo",
        "inbox",
        {"label": "Receipts"},
        summary="Label the receipts",
    )


# -- auth -------------------------------------------------------------------------


def test_auth_required_on_every_route(api, bridge):
    bridge.seed_follow_up()
    for method, path in (
        ("GET", "/internal/queue"),
        ("GET", "/internal/scan"),
        ("POST", "/internal/queue/x/approve"),
        ("POST", "/internal/queue/x/reject"),
    ):
        status, payload = call(api, method, path, token=None, body={})
        assert status == 401, (method, path)
        assert payload["error"] == "unauthorized"
        status, _ = call(api, method, path, token="wrong-token", body={})
        assert status == 401, (method, path)


def test_unknown_route_is_404(api):
    status, payload = call(api, "GET", "/internal/nope")
    assert status == 404
    assert payload["error"] == "not_found"


# -- the queue ---------------------------------------------------------------------


def test_queue_lists_waiting_items_with_readback_fields(api, bridge):
    follow_up = bridge.seed_follow_up()
    label = seed_label_action(bridge)
    status, payload = call(api, "GET", "/internal/queue")
    assert status == 200
    assert payload["counts"]["waiting"] == 2
    assert payload["counts"]["total"] >= 2
    by_id = {item["id"]: item for item in payload["items"]}
    assert set(by_id) == {follow_up["id"], label["id"]}
    item = by_id[follow_up["id"]]
    assert item["state"] == "requested"
    assert item["risk_level"] == "high"  # gmail.send reaches outside
    assert item["to"] == follow_up["payload"]["to"]
    assert item["subject"] == follow_up["payload"]["subject"]
    assert item["body"] == follow_up["payload"]["body"]
    assert item["summary"] and item["what"] and item["why"]
    assert by_id[label["id"]]["risk_level"] == "low"


# -- the scan -----------------------------------------------------------------------


def write_run(root: Path, run_id: str, summary: dict) -> None:
    run_dir = root / ".runs" / run_id
    run_dir.mkdir(parents=True)
    (run_dir / "events.jsonl").write_text("")
    (run_dir / "summary.json").write_text(json.dumps(summary))


def test_scan_returns_the_latest_daily_run(api, bridge):
    write_run(
        bridge.root,
        "20261129T080000Z-aaaaaa",
        {
            "command": "chief_of_staff daily",
            "outcome": "success",
            "run_id": "20261129T080000Z-aaaaaa",
            "started_at": "2026-11-29T08:00:00+00:00",
            "finished_at": "2026-11-29T08:01:00+00:00",
        },
    )
    write_run(
        bridge.root,
        "20261130T080000Z-bbbbbb",
        {
            "command": "chief_of_staff daily",
            "outcome": "degraded",
            "run_id": "20261130T080000Z-bbbbbb",
            "started_at": "2026-11-30T08:00:00+00:00",
            "finished_at": "2026-11-30T08:02:00+00:00",
        },
    )
    # A newer non-daily run must not be mistaken for the scan.
    write_run(
        bridge.root,
        "20261130T090000Z-cccccc",
        {
            "command": "chief_of_staff doctor",
            "outcome": "success",
            "run_id": "20261130T090000Z-cccccc",
            "started_at": "2026-11-30T09:00:00+00:00",
            "finished_at": "2026-11-30T09:01:00+00:00",
        },
    )
    status, payload = call(api, "GET", "/internal/scan")
    assert status == 200
    scan = payload["scan"]
    assert scan["run_id"] == "20261130T080000Z-bbbbbb"
    assert scan["date"] == "2026-11-30"
    assert scan["outcome"] == "degraded"
    assert scan["started_at"] == "2026-11-30T08:00:00+00:00"


def test_scan_is_null_when_no_daily_run_is_recorded(tmp_path):
    assert latest_daily_run(tmp_path) is None
    write_run(
        tmp_path,
        "20261130T090000Z-cccccc",
        {"command": "chief_of_staff doctor", "outcome": "success",
         "run_id": "20261130T090000Z-cccccc"},
    )
    assert latest_daily_run(tmp_path) is None


# -- approve: the gateway settles the row -------------------------------------------


def test_approve_low_risk_settles_through_the_gateway(api, bridge):
    label = seed_label_action(bridge)
    status, payload = call(
        api,
        "POST",
        f"/internal/queue/{label['id']}/approve",
        body={"readback_confirmed": True},
    )
    assert status == 200
    # The gateway signed the approval: the row left `requested` with a
    # signature on the record and an `approved` entry in the audit
    # trail. (The bridge's execution call is email-shaped, so running
    # a label action through it fails afterwards — the same behaviour
    # the phone path has; the approval itself is what settles here.)
    assert payload["state"] != "requested"
    assert bridge.action_state(label["id"]) == payload["state"]
    action = state_db.get_pending_action(bridge.config, label["id"])
    assert action.get("approval_signature")
    statuses = [e.get("status") for e in bridge.audit_trail(label["id"])]
    assert "approved" in statuses


def test_approve_critical_without_pin_configured_is_refused(api, bridge):
    follow_up = bridge.seed_follow_up()
    status, payload = call(
        api,
        "POST",
        f"/internal/queue/{follow_up['id']}/approve",
        body={"readback_confirmed": True},
    )
    # WP51: no PIN set is a refusal in the app too — a signed-in
    # session alone no longer approves a send (WP40's fallback door
    # is closed). The item waits until the owner sets a PIN.
    assert status == 409
    assert payload["error"] == "pin_not_set"
    assert bridge.action_state(follow_up["id"]) == "requested"
    assert bridge.sent == []
    statuses = [e.get("status") for e in bridge.audit_trail(follow_up["id"])]
    assert statuses == ["requested", "pin_not_configured_refused"]


def test_approve_without_readback_is_409_and_moves_nothing(api, bridge):
    follow_up = bridge.seed_follow_up()
    for body in ({}, {"readback_confirmed": False}):
        status, payload = call(
            api, "POST", f"/internal/queue/{follow_up['id']}/approve", body=body
        )
        assert status == 409
        assert payload["error"] == "readback_required"
        assert bridge.action_state(follow_up["id"]) == "requested"
    assert bridge.sent == []


def test_approve_critical_with_pin_configured_is_409(pin_api, bridge):
    follow_up = bridge.seed_follow_up()
    # The read-back gate still comes first, in the phone's order.
    status, payload = call(
        pin_api, "POST", f"/internal/queue/{follow_up['id']}/approve", body={}
    )
    assert status == 409
    assert payload["error"] == "readback_required"
    # With the read-back shown, the PIN gate is what stands: this
    # channel collects no PIN, so the item waits for a call.
    status, payload = call(
        pin_api,
        "POST",
        f"/internal/queue/{follow_up['id']}/approve",
        body={"readback_confirmed": True},
    )
    assert status == 409
    assert payload["error"] == "pin_required"
    assert bridge.action_state(follow_up["id"]) == "requested"
    assert bridge.sent == []


def test_approve_unknown_id_is_404(api):
    status, payload = call(
        api,
        "POST",
        "/internal/queue/no-such-id/approve",
        body={"readback_confirmed": True},
    )
    assert status == 404
    assert payload["error"] == "not_found"


def test_approve_settled_item_is_409(api, bridge):
    # A low-risk item settles without a PIN (WP51 refuses a critical
    # one when no PIN is set), so the second approve finds it settled.
    follow_up = seed_label_action(bridge)
    status, first = call(
        api,
        "POST",
        f"/internal/queue/{follow_up['id']}/approve",
        body={"readback_confirmed": True},
    )
    assert status == 200
    assert first["state"] != "requested"
    status, payload = call(
        api,
        "POST",
        f"/internal/queue/{follow_up['id']}/approve",
        body={"readback_confirmed": True},
    )
    assert status == 409
    assert payload["error"] == "not_requested"
    assert payload["state"] == first["state"]


# -- reject --------------------------------------------------------------------------


def test_reject_settles_the_row_as_cancelled(api, bridge):
    follow_up = bridge.seed_follow_up()
    status, payload = call(
        api, "POST", f"/internal/queue/{follow_up['id']}/reject", body={}
    )
    assert status == 200
    assert payload["state"] == "cancelled"
    assert bridge.action_state(follow_up["id"]) == "cancelled"
    # A settled row cannot be rejected again, nor approved.
    status, payload = call(
        api, "POST", f"/internal/queue/{follow_up['id']}/reject", body={}
    )
    assert status == 409
    assert payload["error"] == "not_actionable"


def test_reject_unknown_id_is_404(api):
    status, payload = call(api, "POST", "/internal/queue/nope/reject", body={})
    assert status == 404
    assert payload["error"] == "not_found"


# -- the starter's gates ---------------------------------------------------------------


def test_api_stays_off_without_a_token_or_a_workspace(bridge):
    assert build_workspace_api_server({}) is None
    assert (
        build_workspace_api_server({"MWP_WORKSPACE_API_TOKEN": "t"}) is None
    )
    env = {"MWP_WORKSPACE_DIR": str(bridge.root)}
    assert build_workspace_api_server(env) is None  # workspace, no token
    assert start_workspace_api_in_background({}) is None


def test_api_build_failure_is_contained(bridge):
    def broken_factory():
        raise RuntimeError("workspace will not load")

    env = {
        "MWP_WORKSPACE_API_TOKEN": "t",
        "MWP_WORKSPACE_DIR": str(bridge.root),
    }
    assert (
        build_workspace_api_server(env, bridge_factory=broken_factory) is None
    )


def test_background_start_serves_the_queue(bridge, monkeypatch):
    import socket

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    free_port = sock.getsockname()[1]
    sock.close()
    env = {
        "MWP_WORKSPACE_API_TOKEN": TOKEN,
        "MWP_WORKSPACE_DIR": str(bridge.root),
        "MWP_WORKSPACE_API_PORT": str(free_port),
    }
    thread = start_workspace_api_in_background(
        env, bridge_factory=lambda: bridge
    )
    assert thread is not None
    bridge.seed_follow_up()
    status, payload = call(free_port, "GET", "/internal/queue")
    assert status == 200
    assert payload["counts"]["waiting"] == 1


def test_scan_carries_connection_health_statuses_only(api, bridge):
    # WP53: no daily run has read yet -> null; after one -> statuses.
    status, payload = call(api, "GET", "/internal/scan")
    assert status == 200 and payload["connections"] is None
    (bridge.root / "connection_health.json").write_text(
        json.dumps({"checked_at": "2026-12-03T08:00:00+00:00",
                    "problems": {"email": "reconnect"}})
    )
    status, payload = call(api, "GET", "/internal/scan")
    assert payload["connections"] == {
        "checked_at": "2026-12-03T08:00:00+00:00",
        "problems": {"email": "reconnect"},
        "support_alerted": [],
    }
    assert "System health: needs attention. I couldn't read your email" in (
        payload["brief"]["health"]
    )


class _FakeProvisioner:
    def __init__(self, status):
        self.status = status

    def import_google_token(self, body):
        return self.status, {"ok": self.status == 200}


@pytest.mark.parametrize("status,cleared", [(200, True), (400, False)])
def test_token_import_clears_connection_health(bridge, status, cleared):
    # WP53: support's token re-import is the reconnect; the app row
    # clears at once. A refused import leaves the record standing.
    health = bridge.root / "connection_health.json"
    health.write_text(json.dumps({"problems": {"email": "reconnect"}}))
    service = WorkspaceApiService(
        bridge, pin_configured=False, provisioner=_FakeProvisioner(status)
    )
    got, _ = service.import_google_token({})
    assert got == status
    problems = json.loads(health.read_text())["problems"]
    assert (problems == {}) is cleared
