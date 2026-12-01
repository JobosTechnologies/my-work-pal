"""WP44: provisioning, PIN unification, and the Google token import.

The onboarding audit found the wizard wrote into a web record the
worker never saw, and that the wizard's PIN was honoured by neither
approval door. These tests prove the bridge:

* POST /internal/provision registers the business and writes a
  workspace the voice config actually reads (assistant, mobile,
  PIN hash), and re-provisioning never wipes live state;
* the PIN resolution order — MWP_OWNER_PIN_HASH env first, then the
  workspace's owner.pin_hash — on BOTH doors (app + phone);
* POST /internal/google-token validates the record, writes it
  atomically at 0600, and answers with scope names only.
"""
from __future__ import annotations

import json
import stat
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

import config_loader  # noqa: E402
import state_db  # noqa: E402
from mwp_voice.business_registry import FileBusinessRegistry  # noqa: E402
from mwp_voice.foundation_bridge import VoiceBridge  # noqa: E402
from mwp_voice.pin_gate import PinGate, hash_pin  # noqa: E402
from mwp_voice.voice_config import resolve_effective_pin_hash  # noqa: E402
from mwp_voice.workspace_api import WorkspaceApiService, make_handler  # noqa: E402
from mwp_voice.workspace_provision import WorkspaceProvisioner  # noqa: E402

TOKEN = "wp44-" + "test-token"
PIN = "123456"
PIN_HASH = hash_pin(PIN)

WIZARD_BODY = {
    "business_id": "biz-ada-1",
    "business_name": "Ada's Bakery",
    "business_does": "Sourdough and wedding cakes.",
    "business_based": "Somerset, NJ",
    "kind_of_work": "small-business",
    "jobs": ["Morning brief", "Invoice chaser"],
    "email_provider": "google",
    "email_address": "ada@adasbakery.example",
    "assistant_name": "Ada",
    "voice": "Female · American",
    "owner_name": "Ada Lovelace",
    "owner_email": "ada@adasbakery.example",
    "owner_mobile": "+1 555 123 4567",
    "call_permission": True,
    "number_choice": "+1 609 555 0148",
    "plan_interest": "workpal",
    "timezone": "America/New_York",
    "pin_hash": PIN_HASH,
}

TOKEN_RECORD = {
    "access_token": "ya29.fake-access",
    "refresh_token": "1//fake-refresh",
    "token_type": "Bearer",
    "scope": "https://www.googleapis.com/auth/gmail.readonly openid",
}


def call(port, method, path, body=None, auth=True):
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}", method=method
    )
    if auth:
        req.add_header("Authorization", "Bearer " + TOKEN)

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
def provisioner(tmp_path):
    return WorkspaceProvisioner(
        registry_path=tmp_path / "business-registry.json",
        workspaces_root=tmp_path / "workspaces",
        default_root=tmp_path / "pilot",
    )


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


# -- provisioning -------------------------------------------------------------------


def test_provision_creates_a_resolvable_business(provisioner):
    status, payload = provisioner.provision(dict(WIZARD_BODY))
    assert status == 200
    assert payload["workspace"] == "created"
    assert payload["registry"] == "created"

    record = provisioner._registry.by_id("biz-ada-1")
    assert record is not None
    assert record.business_name == "Ada's Bakery"
    assert record.owner_phone == "+1 555 123 4567"
    # The wizard's numbers are labelled samples — never a routing number.
    assert not record.number
    assert not record.caller_id
    # And plan_interest never becomes the record's plan (WP32 owns it).
    assert record.plan == "free"

    root = Path(record.workspace_root)
    config = config_loader.load_config(root / "company.yaml", quiet=True)
    assert config is not None
    # The wizard's answers are where the voice layer reads them.
    assert config["company"]["name"] == "Ada's Bakery"
    assert config["assistant"]["name"] == "Ada"
    assert config["assistant"]["voice"] == "Female · American"
    assert config["user"]["phone"] == "+1 555 123 4567"
    assert config["owner"]["pin_hash"] == PIN_HASH
    assert config["business"]["call_permission"] is True

    connections = (root / "connections.yaml").read_text(encoding="utf-8")
    assert str(root / "google-token.json") in connections
    # The WP33-widened scope set rides along.
    assert "https://www.googleapis.com/auth/spreadsheets" in connections
    assert "https://www.googleapis.com/auth/drive" in connections
    assert payload["files"]["connections_yaml"] == "created"


def test_provision_requires_a_business_id_and_name(provisioner):
    status, payload = provisioner.provision({"business_name": "No id"})
    assert status == 400
    assert payload["error"] == "invalid_provision"
    status, payload = provisioner.provision({"business_id": "biz-x"})
    assert status == 400


def test_reprovision_updates_config_and_preserves_live_state(provisioner):
    provisioner.provision(dict(WIZARD_BODY))
    record = provisioner._registry.by_id("biz-ada-1")
    root = Path(record.workspace_root)
    token_file = root / "google-token.json"
    token_file.write_text('{"refresh_token": "keep-me"}', encoding="utf-8")
    (root / "state.db").write_bytes(b"live-state")
    queue_dir = root / "queue"
    queue_dir.mkdir()
    (queue_dir / "pending.json").write_text("[]", encoding="utf-8")
    connections_before = (root / "connections.yaml").read_text(encoding="utf-8")

    changed = dict(WIZARD_BODY, assistant_name="Baker", voice="Male · British")
    status, payload = provisioner.provision(changed)
    assert status == 200
    assert payload["workspace"] == "updated"
    assert payload["registry"] == "updated"
    assert payload["files"]["connections_yaml"] == "exists"

    # Live state untouched.
    assert token_file.read_text(encoding="utf-8") == '{"refresh_token": "keep-me"}'
    assert (root / "state.db").read_bytes() == b"live-state"
    assert (queue_dir / "pending.json").read_text(encoding="utf-8") == "[]"
    assert (root / "connections.yaml").read_text(encoding="utf-8") == connections_before
    # Config fields moved.
    config = config_loader.load_config(root / "company.yaml", quiet=True)
    assert config["assistant"]["name"] == "Baker"
    assert config["assistant"]["voice"] == "Male · British"
    assert config["owner"]["pin_hash"] == PIN_HASH


def test_provision_rejects_a_plaintext_pin(provisioner):
    body = dict(WIZARD_BODY, business_id="biz-pin-1", pin_hash="123456")
    status, payload = provisioner.provision(body)
    assert status == 200
    assert "pin_hash_ignored" in payload["warnings"]
    record = provisioner._registry.by_id("biz-pin-1")
    text = (Path(record.workspace_root) / "company.yaml").read_text(encoding="utf-8")
    assert "  pin_hash:" not in text  # the hash key never lands


def test_provision_over_http_needs_the_bearer_token(bridge, provisioner):
    service = WorkspaceApiService(bridge, provisioner=provisioner)
    server, port = serve(service)
    try:
        status, payload = call(port, "POST", "/internal/provision", body=WIZARD_BODY, auth=False)
        assert status == 401
        status, payload = call(port, "POST", "/internal/provision", body=WIZARD_BODY)
        assert status == 200
        assert payload["business_id"] == "biz-ada-1"
    finally:
        server.shutdown()
        server.server_close()


def test_provision_without_a_provisioner_is_an_honest_503(bridge):
    service = WorkspaceApiService(bridge)
    status, payload = service.provision(dict(WIZARD_BODY))
    assert status == 503
    assert payload["error"] == "provisioning_not_configured"


# -- PIN unification ------------------------------------------------------------------


def test_pin_resolution_order_env_then_workspace():
    config = {"owner": {"pin_hash": PIN_HASH}}
    env_hash = hash_pin("654321")
    # Env (the pilot override) wins.
    assert resolve_effective_pin_hash(
        {"MWP_OWNER_PIN_HASH": env_hash}, config
    ) == env_hash
    # The workspace hash is honoured when the env is silent.
    assert resolve_effective_pin_hash({}, config) == PIN_HASH
    assert resolve_effective_pin_hash({}, {}) is None
    assert resolve_effective_pin_hash({}, None) is None


def test_phone_door_verifies_the_workspace_pin():
    # The gate livekit_worker builds from the effective hash.
    gate = PinGate(resolve_effective_pin_hash({}, {"owner": {"pin_hash": PIN_HASH}}))
    assert gate.configured is True
    assert gate.check_digits("act-1", PIN).verified is True
    assert gate.check_digits("act-2", "000000").verified is False


def test_app_door_verifies_the_record_pin(bridge):
    service = WorkspaceApiService(bridge, pin_hash=PIN_HASH)
    follow_up = bridge.seed_follow_up()
    # No PIN in the request: still demanded.
    status, payload = service.approve(follow_up["id"], {"readback_confirmed": True})
    assert status == 409
    assert payload["error"] == "pin_required"
    # A wrong PIN refuses plainly and the item stays queued.
    status, payload = service.approve(
        follow_up["id"], {"readback_confirmed": True, "pin": "000000"}
    )
    assert status == 409
    assert payload["error"] == "pin_incorrect"
    row = state_db.get_pending_action(bridge.config, follow_up["id"])
    assert row["state"] == "requested"
    # The right PIN settles it through the same gateway.
    status, payload = service.approve(
        follow_up["id"], {"readback_confirmed": True, "pin": PIN}
    )
    assert status == 200
    assert payload["state"] == "executed"


# -- token import ---------------------------------------------------------------------


def test_token_import_writes_the_default_workspace_at_0600(provisioner, tmp_path):
    status, payload = provisioner.import_google_token(dict(TOKEN_RECORD))
    assert status == 200
    assert payload["written"] is True
    assert payload["scopes"] == [
        "https://www.googleapis.com/auth/gmail.readonly",
        "openid",
    ]
    # Scope names only — never a token value in the response.
    assert "fake-refresh" not in json.dumps(payload)
    assert "fake-access" not in json.dumps(payload)
    target = tmp_path / "pilot" / "google-token.json"
    assert json.loads(target.read_text(encoding="utf-8"))["refresh_token"] == "1//fake-refresh"
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_token_import_validates_the_record(provisioner):
    status, payload = provisioner.import_google_token({"scope": "openid"})
    assert status == 400
    assert "refresh_token" in payload["fields"]
    status, payload = provisioner.import_google_token({"refresh_token": "x"})
    assert status == 400
    assert "scope" in payload["fields"]


def test_token_import_into_a_provisioned_business(provisioner):
    provisioner.provision(dict(WIZARD_BODY))
    record = provisioner._registry.by_id("biz-ada-1")
    body = dict(TOKEN_RECORD, business_id="biz-ada-1")
    status, payload = provisioner.import_google_token(body)
    assert status == 200
    assert payload["business_id"] == "biz-ada-1"
    target = Path(record.workspace_root) / "google-token.json"
    assert target.exists()
    # The stored record does not carry the routing field.
    assert "business_id" not in json.loads(target.read_text(encoding="utf-8"))


def test_token_import_unknown_business_is_404(provisioner):
    body = dict(TOKEN_RECORD, business_id="biz-nope")
    status, payload = provisioner.import_google_token(body)
    assert status == 404
    assert payload["error"] == "unknown_business"


def test_token_import_over_http(bridge, tmp_path):
    # The API's own provisioner targets the bridge workspace by
    # default — the pilot shape build_workspace_api_server wires.
    local = WorkspaceProvisioner(
        registry_path=tmp_path / "business-registry.json",
        workspaces_root=tmp_path / "workspaces",
        default_root=bridge.root,
    )
    service = WorkspaceApiService(bridge, provisioner=local)
    server, port = serve(service)
    try:
        status, payload = call(
            port, "POST", "/internal/google-token", body=TOKEN_RECORD, auth=False
        )
        assert status == 401
        status, payload = call(port, "POST", "/internal/google-token", body=TOKEN_RECORD)
        assert status == 200
        assert payload["written"] is True
        assert (bridge.root / "google-token.json").exists()
    finally:
        server.shutdown()
        server.server_close()
