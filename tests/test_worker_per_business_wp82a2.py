"""WP82a-2: the worker serves each business from its own workspace.

Over real HTTP, with two dummy businesses: the served one (A, the stand-in
pilot) and B, each its own sample workspace and state.db. A
business-scoped request without its business is refused when switched
on, and never answered from the served workspace.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "shared" / "scripts", ROOT / "skills" / "daily-briefing" / "scripts",
           ROOT / "voice"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import state_db  # noqa: E402
from mwp_voice import business_services as bs  # noqa: E402
from mwp_voice.business_registry import BusinessRecord, FileBusinessRegistry  # noqa: E402
from mwp_voice.foundation_bridge import VoiceBridge  # noqa: E402
from mwp_voice.workspace_api import WorkspaceApiService, make_handler  # noqa: E402

TOKEN = "test-token"
A_ID = "biz_" + "a" * 32
B_ID = "biz_" + "b" * 32


def call(port, method, path, body=None, business=None):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method)
    req.add_header("Authorization", f"Bearer {TOKEN}")
    if business is not None:
        req.add_header(bs.HEADER, business)
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, data=data, timeout=10) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


def seed(bridge, summary):
    return state_db.create_pending_action(
        bridge.config, "gmail.label", "demo", "inbox", {"label": "Receipts"},
        summary=summary)


@pytest.fixture()
def two(tmp_path, monkeypatch):
    """Two sample workspaces, A (served) and B, and a registry naming both."""
    monkeypatch.setenv("CHIEF_OF_STAFF_HERMES_HOME", str(tmp_path / "standin-home"))
    with VoiceBridge.sample(tmp_path / "ws-a") as a, VoiceBridge.sample(tmp_path / "ws-b") as b:
        registry = FileBusinessRegistry(tmp_path / "registry.json")
        for bid, br in ((A_ID, a), (B_ID, b)):
            registry.register(BusinessRecord(
                business_id=bid, business_name=bid, workspace_root=str(br.root),
                owner_phone="", number=""))
        yield a, b, registry, tmp_path


def serve(served, *, env, registry=None, made=None):
    made = made if made is not None else []

    def factory(record, other_env):
        made.append((record.business_id, dict(other_env)))
        bridge = FACTORY_BRIDGES[record.business_id]
        return WorkspaceApiService(bridge, pin_configured=False, env=other_env)

    businesses = bs.BusinessServices(served, env=env, registry=registry, factory=factory)
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(served, TOKEN, businesses))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, server.server_address[1], businesses


FACTORY_BRIDGES: dict = {}
ON = {"MWP_MULTI_BUSINESS": "1", "MWP_PILOT_BUSINESS_ID": A_ID,
      "MWP_OWNER_PIN_HASH": "pilot-hash", "MWP_BUSINESS_NAME": "Pilot Co"}


@pytest.fixture()
def on(two):
    a, b, registry, _ = two
    FACTORY_BRIDGES.clear()
    FACTORY_BRIDGES[B_ID] = b
    made = []
    served = WorkspaceApiService(a, pin_configured=False, env=ON)
    server, port, businesses = serve(served, env=ON, registry=registry, made=made)
    yield port, a, b, made, businesses
    server.shutdown()
    server.server_close()


def _ids(port, business):
    status, body = call(port, "GET", "/internal/queue", business=business)
    return status, {i["id"] for i in body.get("items", [])}


# -- switched off: exactly as before ---------------------------------------------------


def test_off_serves_the_one_business_and_refuses_any_other(two):
    a, b, registry, _ = two
    item = seed(a, "A's item")
    served = WorkspaceApiService(a, pin_configured=False, env={})
    server, port, businesses = serve(served, env={}, registry=registry)
    try:
        assert businesses.enabled is False
        status, ids = _ids(port, None)
        assert status == 200 and item["id"] in ids
        assert call(port, "GET", "/internal/queue", business=B_ID) == (
            404, {"error": "unknown_business"})
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("missing", ["MWP_PILOT_BUSINESS_ID", "registry"])
def test_on_without_its_settings_stays_off(two, missing, caplog):
    a, b, registry, _ = two
    env = dict(ON)
    if missing == "MWP_PILOT_BUSINESS_ID":
        env.pop(missing)
    served = WorkspaceApiService(a, pin_configured=False, env=env)
    businesses = bs.BusinessServices(
        served, env=env, registry=None if missing == "registry" else registry,
        factory=lambda r, e: None)
    assert businesses.enabled is False
    assert "serving one business only" in caplog.text
    assert businesses.for_request(None)[0] is served
    assert businesses.for_request(B_ID)[0] is None


# -- switched on --------------------------------------------------------------------


def test_on_a_request_must_name_its_business(on):
    port, a, b, _made, _ = on
    seed(a, "A's item")
    for method, path in (("GET", "/internal/queue"), ("GET", "/internal/settings"),
                         ("GET", "/internal/routines"), ("POST", "/internal/queue/x/approve"),
                         ("POST", "/internal/routines/approve-run"), ("POST", "/internal/pin")):
        status, body = call(port, method, path, body={} if method == "POST" else None)
        assert (status, body) == (400, {"error": "business_required"}), path


def test_each_business_sees_only_its_own_queue(on):
    port, a, b, _made, _ = on
    item_a, item_b = seed(a, "A's item"), seed(b, "B's item")
    status, ids = _ids(port, A_ID)
    assert status == 200 and item_a["id"] in ids and item_b["id"] not in ids
    status, ids = _ids(port, B_ID)
    assert status == 200 and item_b["id"] in ids and item_a["id"] not in ids


def test_an_unknown_business_is_refused_never_the_pilot(on):
    port, a, *_ = on
    seed(a, "A's item")
    assert call(port, "GET", "/internal/queue", business="biz_" + "c" * 32) == (
        404, {"error": "unknown_business"})


def test_as_item_cannot_be_approved_through_b(on):
    port, a, b, _made, _ = on
    item = seed(a, "A's item")
    status, body = call(port, "POST", f"/internal/queue/{item['id']}/approve",
                        body={"readback_confirmed": True}, business=B_ID)
    assert status == 404
    assert state_db.get_pending_action(a.config, item["id"])["state"] == "requested"
    # Back in A, deliberately: it settles in A only.
    status, body = call(port, "POST", f"/internal/queue/{item['id']}/approve",
                        body={"readback_confirmed": True}, business=A_ID)
    assert status == 200
    assert state_db.get_pending_action(a.config, item["id"])["state"] != "requested"


def test_b_never_sees_the_pilots_own_settings(on):
    port, a, b, made, _ = on
    _ids(port, B_ID)
    (bid, env), = made
    assert bid == B_ID
    for var in ("MWP_OWNER_PIN_HASH", "MWP_BUSINESS_NAME", "MWP_WORKSPACE_DIR"):
        assert var not in env
    assert env["MWP_MULTI_BUSINESS"] == "1"
    _ids(port, B_ID)
    assert len(made) == 1                                    # built once, then reused


def test_a_registry_entry_over_the_served_workspace_is_refused(two):
    a, b, registry, _ = two
    registry.register(BusinessRecord(business_id="biz_" + "d" * 32, business_name="twin",
                                     workspace_root=str(a.root), owner_phone="", number=""))
    served = WorkspaceApiService(a, pin_configured=False, env=ON)
    businesses = bs.BusinessServices(served, env=ON, registry=registry,
                                     factory=lambda r, e: pytest.fail("no second service"))
    assert businesses.for_request("biz_" + "d" * 32)[1:] == (404, {"error": "unknown_business"})


def test_a_workspace_that_fails_to_open_is_refused_not_the_pilot(two):
    a, b, registry, _ = two
    served = WorkspaceApiService(a, pin_configured=False, env=ON)

    def broken(record, env):
        raise RuntimeError("disk")

    businesses = bs.BusinessServices(served, env=ON, registry=registry, factory=broken)
    assert businesses.for_request(B_ID) == (None, 503, {"error": "business_unavailable"})


def test_body_named_routes_refuse_a_mismatched_business(on):
    port, *_ = on
    status, body = call(port, "POST", "/internal/provision",
                        body={"business_id": B_ID}, business=A_ID)
    assert (status, body) == (400, {"error": "business_mismatch"})


def test_served_only_routes_refuse_another_business(on):
    port, *_ = on
    status, body = call(port, "POST", "/internal/slack/event", body={}, business=B_ID)
    assert (status, body) == (404, {"error": "unknown_business"})


def test_the_production_factory_uses_the_business_pin_not_the_pilots(tmp_path, monkeypatch):
    seen = {}

    class FakeBridge:
        root = tmp_path
        config = {"owner": {"pin_hash": "b-own-hash"}}

    import mwp_voice.livekit_worker as lw

    monkeypatch.setattr(lw, "_bridge_for_business", lambda record: FakeBridge())
    build = bs.production_factory(provisioner=None)
    record = BusinessRecord(business_id=B_ID, business_name="B", workspace_root=str(tmp_path),
                            owner_phone="", number="")
    service = build(record, bs.env_for_other_business(ON))
    seen["hash"] = service._pin_hash
    assert seen["hash"] == "b-own-hash"


def test_bs_voice_session_is_stamped_with_bs_workspace(tmp_path):
    from mwp_voice.app_voice import workspace_id

    class FakeBridge:
        root = tmp_path / "ws-b"
        config = {}

    FakeBridge.root.mkdir()
    stamped = []
    service = WorkspaceApiService(FakeBridge(), env=bs.env_for_other_business(
        dict(ON, MWP_WORKSPACE_DIR=str(tmp_path / "pilot"))))
    service._mint = lambda env, **kw: (stamped.append(kw["workspace"])
                                       or {"url": "u", "token": "t", "room": "r", "expires_in": 60})
    service._close_room = lambda env, room: None
    status, _ = service.voice_session({})
    assert status == 200 and stamped == [workspace_id(FakeBridge.root)]


def test_a_token_import_without_a_business_clears_the_pilots_health(tmp_path):
    """The pilot's token relay names no business (WP53 stays as it was)."""
    health = tmp_path / "connection_health.json"
    health.write_text(json.dumps({"problems": {"email": "reconnect"}}))

    class FakeBridge:
        root = tmp_path
        config = {}

    class Provisioner:
        def import_google_token(self, body):
            return 200, {"ok": True}

        def workspace_root_for(self, business_id):
            return None if not business_id else tmp_path / "other"

    service = WorkspaceApiService(FakeBridge(), provisioner=Provisioner(), env={})
    assert service.import_google_token({})[0] == 200
    assert json.loads(health.read_text())["problems"] == {}


def test_a_token_import_for_another_business_leaves_the_pilots_health(tmp_path):
    health = tmp_path / "connection_health.json"
    health.write_text(json.dumps({"problems": {"email": "reconnect"}}))
    other = tmp_path / "other"
    other.mkdir()
    (other / "connection_health.json").write_text(json.dumps({"problems": {"email": "reconnect"}}))

    class FakeBridge:
        root = tmp_path
        config = {}

    class Provisioner:
        def import_google_token(self, body):
            return 200, {"ok": True}

        def workspace_root_for(self, business_id):
            return other

    service = WorkspaceApiService(FakeBridge(), provisioner=Provisioner(), env={})
    assert service.import_google_token({"business_id": B_ID})[0] == 200
    assert json.loads(health.read_text())["problems"] == {"email": "reconnect"}
    assert json.loads((other / "connection_health.json").read_text())["problems"] == {}


def test_a_header_only_token_import_for_another_business_is_refused(on):
    port, *_ = on
    status, body = call(port, "POST", "/internal/google-token", body={"token": {}},
                        business=B_ID)
    assert (status, body) == (400, {"error": "business_mismatch"})


def test_a_served_id_that_is_not_this_workspace_keeps_it_off(two, caplog):
    a, b, registry, _ = two
    env = dict(ON, MWP_PILOT_BUSINESS_ID=B_ID)          # names B, served is A
    served = WorkspaceApiService(a, pin_configured=False, env=env)
    businesses = bs.BusinessServices(served, env=env, registry=registry,
                                     factory=lambda r, e: pytest.fail("never"))
    assert businesses.enabled is False
    assert "does not name this worker's own workspace" in caplog.text
    assert businesses.for_request(None)[0] is served    # no header: as before
    assert businesses.for_request(B_ID)[0] is None      # never answered from A
    assert businesses.for_request(A_ID)[0] is None


def test_the_pilots_google_token_path_is_hidden_from_another_business():
    env = bs.env_for_other_business(dict(ON, MWP_GOOGLE_TOKEN_PATH="/p/token.json",
                                         MWP_TTS_VOICE="v", MWP_CALL_LOG_PATH="/p/log"))
    assert not {"MWP_GOOGLE_TOKEN_PATH", "MWP_TTS_VOICE", "MWP_CALL_LOG_PATH"} & set(env)
