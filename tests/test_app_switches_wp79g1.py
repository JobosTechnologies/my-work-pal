"""WP79g-1: the owner's own on/off for each kind of change in a connected app.

WorkPal's ceiling (``MWP_COMPOSIO_WRITES``) says which kinds are built and
checked here; the owner's choice, per business, says which of those WorkPal
offers. Both must say yes. "On" only ever means "may be proposed": every
change still waits for the owner's yes (and PIN). The layer is dark until
``MWP_COMPOSIO_OWNER_SWITCHES=1``, and a one-off migration records today's
kinds as on first, so switching the layer on changes nothing by itself.
"""
from __future__ import annotations

import dataclasses
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "tests", ROOT / "shared" / "scripts", ROOT / "voice"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import app_switches as sw  # noqa: E402
import composio_apps as ca  # noqa: E402
import composio_writes as cw  # noqa: E402
import state_db  # noqa: E402
from test_composio_writes_wp79b import (  # noqa: E402,F401 - shared fixtures
    ALL, _yes, call, fake)
from test_composio_writes_wp79d1c3a import SAID, TOOL, _queue, _run, qb  # noqa: E402,F401

OWNER = "own_0123456789abcdef"
BIZ = "biz-switch-1"


@pytest.fixture()
def layer(monkeypatch):
    monkeypatch.setenv(sw.FLAG, "1")


def _audit(root):
    path = Path(root) / sw.AUDIT
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


# -- dark until the operator turns the layer on ------------------------------------------------


def test_dark_the_owner_file_is_ignored_and_nothing_changes(qb, monkeypatch):
    bridge, state, fake, rows = qb
    monkeypatch.delenv(sw.FLAG, raising=False)
    sw.set_choice(bridge.root, "quickbooks_messages", False, OWNER)
    assert cw.type_on(cw.INVOICE_MESSAGE, root=bridge.root)
    assert cw.INVOICE_MESSAGE in cw.offered(bridge.root)
    assert "switches" not in ca.status(bridge.root)["apps"]["quickbooks"]
    new, _ = _queue(bridge)
    assert "shows your message now" in _run(bridge, state, new)


# -- the default and the owner's choice --------------------------------------------------------


def test_a_kind_the_ceiling_allows_starts_on(qb, layer):
    bridge, *_ = qb
    assert not sw.path(bridge.root).exists()
    assert cw.INVOICE_MESSAGE in cw.offered(bridge.root)
    kinds = {e["kind"]: e for e in cw.switches(bridge.root)["quickbooks"]}
    assert kinds["quickbooks_messages"] == {"kind": "quickbooks_messages", "state": "on"}
    # The billing email has no tool yet: shown with its week, never hidden.
    assert kinds["quickbooks_customers"] == {"kind": "quickbooks_customers",
                                             "state": "not_ready", "ready_week": "2027-01-04"}


def test_switched_off_it_is_not_offered_and_the_call_says_where_to_turn_it_on(qb, layer):
    bridge, state, fake, rows = qb
    sw.set_choice(bridge.root, "quickbooks_messages", False, OWNER)
    assert cw.INVOICE_MESSAGE not in cw.offered(bridge.root)
    with pytest.raises(cw.WriteRefused) as refused:
        bridge.propose_invoice_message("Juniper", SAID, "1050")
    assert str(refused.value) == (
        "You switched that off in Settings, so I won't do it. To turn it back on, open the app "
        "and go to Settings, then Connected apps.")
    # Every other kind is as it was: the owner's switches are independent.
    assert cw.SEND_INVOICE in cw.offered(bridge.root)
    assert ca.status(bridge.root)["apps"]["quickbooks"]["writes"] is True


def test_the_invoice_email_off_leaves_new_invoices_on(call, layer, monkeypatch):
    bridge, *_ = call
    monkeypatch.setenv(cw.FLAG, ALL + ",quickbooks_records")
    sw.set_choice(bridge.root, "quickbooks", False, OWNER)
    offered = cw.offered(bridge.root)
    assert cw.SEND_INVOICE not in offered
    assert cw.NEW_INVOICE in offered and cw.PAYMENT in offered


def test_the_call_and_slack_prompts_leave_out_a_kind_switched_off(qb, layer):
    from mwp_voice.app_reads import writes_line
    from mwp_voice.free_conversation import build_instructions
    from mwp_voice.slack_chat import slack_instructions

    bridge, *_ = qb
    assert "propose_invoice_message" in writes_line(root=bridge.root)
    sw.set_choice(bridge.root, "quickbooks_messages", False, OWNER)
    line = writes_line(root=bridge.root)
    assert "propose_invoice_message" not in line and "propose_invoice_send" in line
    names = dict(assistant_name="Pal", business_name="Ada's", owner_name="Ada")
    assert "propose_invoice_message" not in build_instructions(root=bridge.root, **names)
    assert "propose_invoice_message" not in slack_instructions(root=bridge.root, **names)


def test_an_approved_item_is_refused_before_the_claim_once_switched_off(qb, layer):
    bridge, state, fake, rows = qb
    new, _ = _queue(bridge)
    state.read_back(new)
    _yes(bridge, state, new)
    sw.set_choice(bridge.root, "quickbooks_messages", False, OWNER)
    said = state.execute(new)
    assert "Nothing was changed. You switched this off in Settings after you approved it." in said
    assert fake.executed(TOOL) == []


def test_on_only_means_it_may_be_proposed(qb, layer):
    bridge, state, fake, rows = qb
    before = {k: os.environ.get(k) for k in (
        "CHIEF_OF_STAFF_AUTO_APPROVE", "CHIEF_OF_STAFF_ALLOW_DESTRUCTIVE")}
    sw.set_choice(bridge.root, "quickbooks_messages", True, OWNER)
    new, row = _queue(bridge)
    assert row["state"] == "requested"                  # waits for the owner's yes
    assert bridge.queue_items()[0].risk_level == "high"  # and the PIN
    assert fake.executed(TOOL) == []
    assert {k: os.environ.get(k) for k in before} == before


# -- the file ----------------------------------------------------------------------------------


def test_a_damaged_file_counts_as_everything_off(tmp_path, layer):
    sw.path(tmp_path).parent.mkdir(parents=True)
    sw.path(tmp_path).write_text("{not json", encoding="utf-8")
    assert sw.read(tmp_path) is None
    assert not sw.owner_on(tmp_path, "quickbooks")
    assert set(sw.choices(tmp_path).values()) == {False}
    # Saving one choice never turns the others back on.
    sw.set_choice(tmp_path, "outlook", True, OWNER)
    assert sw.choices(tmp_path) == {k: k == "outlook" for k in sw.KINDS}


def test_each_choice_is_audited_with_the_owners_id(tmp_path):
    sw.set_choice(tmp_path, "hubspot", False, OWNER, clock=0)
    sw.set_choice(tmp_path, "hubspot", True, OWNER, clock=60)
    assert _audit(tmp_path) == [
        {"timestamp": "1970-01-01T00:00:00Z", "kind": "hubspot", "on": False, "before": None,
         "actor": OWNER, "action": "switch"},
        {"timestamp": "1970-01-01T00:01:00Z", "kind": "hubspot", "on": True, "before": False,
         "actor": OWNER, "action": "switch"}]
    data = json.loads(sw.path(tmp_path).read_text(encoding="utf-8"))
    assert data["version"] == sw.VERSION
    assert data["kinds"]["hubspot"] == {"on": True, "by": OWNER, "at": "1970-01-01T00:01:00Z"}


def test_one_bad_entry_makes_the_whole_file_count_as_off(tmp_path, layer):
    sw.set_choice(tmp_path, "quickbooks", False, OWNER)
    data = json.loads(sw.path(tmp_path).read_text(encoding="utf-8"))
    data["kinds"]["quickbooks"]["on"] = "false"
    sw.path(tmp_path).write_text(json.dumps(data), encoding="utf-8")
    assert sw.read(tmp_path) is None
    assert not sw.owner_on(tmp_path, "quickbooks") and not sw.owner_on(tmp_path, "outlook")


@pytest.mark.parametrize("kind, on, owner", [
    ("salesforce", True, OWNER), ("hubspot", "yes", OWNER), ("hubspot", True, ""),
    ("hubspot", True, "a b"), ("hubspot", True, "ada@example.com"),
])
def test_bad_choices_are_refused_and_nothing_is_written(tmp_path, kind, on, owner):
    with pytest.raises(sw.SwitchRefused):
        sw.set_choice(tmp_path, kind, on, owner)
    assert not sw.path(tmp_path).exists()


# -- the worker route --------------------------------------------------------------------------


@pytest.fixture()
def worker(qb, tmp_path):
    from mwp_voice.business_registry import BusinessRecord
    from mwp_voice.workspace_api import WorkspaceApiService
    from mwp_voice.workspace_provision import WorkspaceProvisioner

    bridge, state, fake, rows = qb
    prov = WorkspaceProvisioner(registry_path=tmp_path / "reg.json",
                                workspaces_root=tmp_path / "workspaces",
                                default_root=tmp_path / "pilot")
    names = {f.name for f in dataclasses.fields(BusinessRecord)}
    other = tmp_path / "workspaces" / "biz-other"
    other.mkdir(parents=True)
    for business_id, root in ((BIZ, bridge.root), ("biz-other", other)):
        values = {"business_id": business_id, "workspace_root": str(root),
                  "owner_phone": "+15550101", "business_name": "Ada's Bakery"}
        prov._registry.register(BusinessRecord(**{k: v for k, v in values.items() if k in names}))
    return WorkspaceApiService(bridge, provisioner=prov), bridge, state, other


def _switch(svc, kind, on, business_id=BIZ):
    return svc.connected_app("switch", {"business_id": business_id, "kind": kind, "on": on,
                                        "owner_id": OWNER})


def test_the_route_is_not_there_while_the_layer_is_dark(worker, monkeypatch):
    svc, *_ = worker
    monkeypatch.delenv(sw.FLAG, raising=False)
    assert _switch(svc, "quickbooks_messages", False) == (404, {"error": "not_found"})


def test_switching_off_cancels_only_that_kinds_waiting_items(worker, layer):
    svc, bridge, state, other = worker
    message, _ = _queue(bridge)
    email = bridge.propose_invoice_send("Acme", "1042")["id"]
    assert _switch(svc, "quickbooks_messages", False) == (
        200, {"kind": "quickbooks_messages", "on": False, "cancelled": 1})
    cancelled = state_db.get_pending_action(bridge._config, message)
    assert cancelled["state"] == "cancelled"
    assert state_db.get_pending_action(bridge._config, email)["state"] == "requested"
    assert _audit(bridge.root)[-1]["actor"] == OWNER
    # The other business is untouched.
    assert not sw.path(other).exists()
    assert svc.connected_app("status", {"business_id": BIZ})[1]["apps"]["quickbooks"][
        "switches"][2] == {"kind": "quickbooks_messages", "state": "off", "waiting": 0}


def test_switching_on_works_with_the_apps_switch_off_too(worker, layer, monkeypatch):
    svc, bridge, *_ = worker
    assert _switch(svc, "quickbooks_messages", False)[0] == 200
    monkeypatch.setenv(ca.FLAG, "0")   # turning off must always be possible
    assert _switch(svc, "outlook", False)[0] == 200


def test_the_route_refuses_what_it_should(worker, layer, monkeypatch):
    svc, bridge, *_ = worker
    assert _switch(svc, "quickbooks_customers", True) == (409, {"error": "not_ready"})
    assert _switch(svc, "salesforce", True) == (400, {"error": "unknown_kind"})
    assert _switch(svc, "hubspot", "on") == (400, {"error": "on_must_be_true_or_false"})
    assert _switch(svc, "hubspot", True, "nope")[0] == 404
    monkeypatch.setenv(cw.FLAG, ALL)   # messages no longer checked here
    assert _switch(svc, "quickbooks_messages", True) == (409, {"error": "not_ready"})
    # Built and checked, but stopped by WorkPal: paused, not "not ready".
    assert _switch(svc, "hubspot_records", True) == (409, {"error": "paused"})
    assert not sw.path(bridge.root).exists()
    # Off is still saved for a kind WorkPal has stopped.
    assert _switch(svc, "quickbooks_messages", False)[0] == 200


# -- the one-off migration ---------------------------------------------------------------------


def test_the_migration_records_todays_kinds_and_changes_nothing_else(qb, tmp_path):
    bridge, *_ = qb
    bare = tmp_path / "bare"
    bare.mkdir()
    sw.set_choice(bridge.root, "outlook", False, OWNER)
    roots = [("biz-1", bridge.root), ("biz-2", bare), ("biz-1-again", bridge.root)]
    dry = sw.run_migration(roots, dry_run=True)
    assert dry == [{"business_id": "biz-1", "kinds": ["quickbooks", "quickbooks_messages",
                                                      "hubspot"], "dry_run": True},
                   {"business_id": "biz-2", "skipped": "no connected app"}]
    assert set(sw.read(bridge.root)) == {"outlook"}
    done = sw.run_migration(roots)
    assert done[0]["kinds"] == ["quickbooks", "quickbooks_messages", "hubspot"]
    stored = sw.read(bridge.root)
    assert stored["outlook"]["on"] is False                       # the owner's choice kept
    assert stored["hubspot"] == {"on": True, "by": "migrated", "at": stored["hubspot"]["at"],
                                 "migrated": True}
    assert not sw.path(bare).exists()
    assert sw.run_migration(roots)[0]["kinds"] == []               # once only


def test_the_migration_command_reads_the_registry(qb, tmp_path, capsys):
    bridge, *_ = qb
    registry = tmp_path / "reg.json"
    registry.write_text(json.dumps({"businesses": [
        {"business_id": BIZ, "workspace_root": str(bridge.root)}]}), encoding="utf-8")
    assert sw.main(["migrate", "--registry", str(registry), "--dry-run"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["migrated"][0]["business_id"] == BIZ and out["migrated"][0]["dry_run"] is True
    assert not sw.path(bridge.root).exists()


# -- the web half ------------------------------------------------------------------------------


@pytest.fixture()
def web(tmp_path):
    from test_web_bridge_wp44 import RunningServer, WorkerFake

    class SwitchWorker(WorkerFake):
        def __init__(self):
            super().__init__()
            self.answers = {
                "status": (200, {"apps": {"quickbooks": {
                    "available": True, "connected": True, "paused": False, "writes": True,
                    "switches": [
                        {"kind": "quickbooks", "state": "on", "secret": "x"},
                        {"kind": "quickbooks_customers", "state": "not_ready",
                         "ready_week": "2027-01-04"},
                        {"kind": "nope", "state": "on"},
                        {"kind": "quickbooks_records", "state": "paused", "chosen": True}]}}}),
                "switch": (200, {"kind": "quickbooks", "on": False, "cancelled": 2}),
            }

        def __call__(self, method, url, token, body, timeout):
            marker = "/internal/composio-apps/"
            if marker in url:
                self.calls.append((method, url, token, body))
                return self.answers[url.split(marker, 1)[1]]
            return super().__call__(method, url, token, body, timeout)

        def steps(self, step):
            return [c[3] for c in self.calls if c[1].endswith("/internal/composio-apps/" + step)]

    (tmp_path / "srv").mkdir()
    running = RunningServer(tmp_path / "srv", composio_apps=True)
    running.worker = SwitchWorker()
    running.service._worker_http = running.worker
    yield running
    running.stop()


def test_web_status_passes_only_known_kinds_and_fields(web):
    body = web.request("GET", "/api/apps/connections", cookie=web.login())[2]
    assert json.loads(body)["apps"]["quickbooks"]["switches"] == [
        {"kind": "quickbooks", "state": "on"},
        {"kind": "quickbooks_customers", "state": "not_ready", "ready_week": "2027-01-04"},
        {"kind": "quickbooks_records", "state": "paused", "chosen": True}]


def test_web_switch_uses_the_signed_in_owners_business(web):
    cookie = web.login()
    status, payload = web.post_json("/api/apps/switch", cookie, {
        "kind": "quickbooks", "on": False, "business_id": "someone-else", "owner_id": "x"})
    assert (status, payload) == (200, {"kind": "quickbooks", "on": False, "cancelled": 2})
    [sent] = web.worker.steps("switch")
    assert sent["business_id"] == web.business()["business_id"]
    assert sent["owner_id"] == web.service.store.get_owner("google", "google-sub-1")["id"] != "x"
    assert sent["kind"] == "quickbooks" and sent["on"] is False
    assert web.post_json("/api/apps/switch", cookie, {"kind": "nope", "on": True})[0] == 400
    assert web.post_json("/api/apps/switch", cookie, {"kind": "quickbooks", "on": 1})[0] == 400
    assert web.post_json("/api/apps/switch", None, {"kind": "quickbooks", "on": True})[0] == 401
    assert len(web.worker.steps("switch")) == 1
