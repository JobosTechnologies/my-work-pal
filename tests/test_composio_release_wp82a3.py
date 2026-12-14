"""WP82a-3: the owner's release test, real web service to real worker.

The real web service (serve_web, a real accounts store and real sessions)
calls the real worker workspace API (WP82a-2's resolver) over two dummy
sample workspaces, A (the stand-in pilot) and B, each with its own
QuickBooks connection on a fake Composio. Exactly the owner's test: draft
a QuickBooks action in A, switch to B, then open the old approval;
approving from B fails. When the owner deliberately returns to A and
approves there, it uses A's connection and affects only A.
"""
from __future__ import annotations

import sys
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "tests", ROOT / "shared" / "scripts",
           ROOT / "skills" / "daily-briefing" / "scripts", ROOT / "voice"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import composio_apps as ca  # noqa: E402
import composio_bridge as cb  # noqa: E402
import composio_writes as cw  # noqa: E402
import state_db  # noqa: E402
from mwp_voice import business_services as bs  # noqa: E402
from mwp_voice.business_registry import BusinessRecord, FileBusinessRegistry  # noqa: E402
from mwp_voice.foundation_bridge import VoiceBridge  # noqa: E402
from mwp_voice.free_conversation import FreeCallState  # noqa: E402
from mwp_voice.pin_gate import PinGate, hash_pin  # noqa: E402
from mwp_voice.workspace_api import WorkspaceApiService, make_handler  # noqa: E402
from test_app_switcher_wp82a3 import A_ID, B_ID, BASE, PIN, TOKEN, Web  # noqa: E402
from test_composio_writes_wp79b import (  # noqa: E402
    ALL, INVOICES, KEY, FakeComposio, _ok, _one_invoice)


class Accounts(FakeComposio):
    """The fake Composio, with a chosen account id per connection."""

    next_account = "ca_quickbooks01"

    def request(self, method, url, **kw):
        path = url.split("/api/v3.1", 1)[-1]
        if path == "/connected_accounts/link":
            self.calls.append({"method": method, "url": url, "json": kw.get("json_body")})
            return 201, {"redirect_url": "https://connect.composio.dev/link/lk_3",
                         "connected_account_id": self.next_account}
        return super().request(method, url, **kw)


def _connect(root: Path, fake: Accounts, account: str) -> None:
    fake.toolkit = "quickbooks"
    fake.next_account = account
    out = ca.start_connection(root, "quickbooks", "biz-1",
                              "https://myworkpal.jobos.us/connect/app/callback")
    ca.finish_connection(root, "quickbooks", "biz-1", account, out["state"])


@pytest.fixture()
def stack(tmp_path, monkeypatch):
    """Real worker API over A and B, each with its own QuickBooks connection."""
    fake = Accounts()
    monkeypatch.setattr(cb, "_default_http", fake)
    for k in ("MWP_HUB_READS", "MWP_ACTIVEPIECES_MCP_URL", "MWP_ACTIVEPIECES_MCP_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    for k, v in {ca.FLAG: "1", cb.KEY_ENV: KEY, cw.FLAG: ALL,
                 "MWP_COMPOSIO_AUTH_QUICKBOOKS": "ac_quickbooks01"}.items():
        monkeypatch.setenv(k, v)
    fake.answers.update({
        "QUICKBOOKS_QUERY_INVOICES": _ok(INVOICES),
        "QUICKBOOKS_READ_INVOICE": _ok(_one_invoice()),
        "QUICKBOOKS_QUERY_CUSTOMERS": _ok({"QueryResponse": {}}),
        "QUICKBOOKS_SEND_INVOICE": _ok({"Invoice": {"Id": "55", "EmailStatus": "EmailSent"}}),
    })
    monkeypatch.setenv("CHIEF_OF_STAFF_HERMES_HOME", str(tmp_path / "standin-home"))
    with VoiceBridge.sample(tmp_path / "ws-a") as a, VoiceBridge.sample(tmp_path / "ws-b") as b:
        _connect(a.root, fake, "ca_qbsalon01")
        _connect(b.root, fake, "ca_qbplumb01")
        for bridge in (a, b):
            monkeypatch.setattr(bridge, "make_pin_gate",
                                lambda h, br=bridge: PinGate(h, audit=br.note_pin_audit))
        registry = FileBusinessRegistry(tmp_path / "registry.json")
        for bid, br in ((A_ID, a), (B_ID, b)):
            registry.register(BusinessRecord(business_id=bid, business_name=bid,
                                             workspace_root=str(br.root),
                                             owner_phone="", number=""))
        env = {"MWP_MULTI_BUSINESS": "1", "MWP_PILOT_BUSINESS_ID": A_ID}
        served = WorkspaceApiService(a, pin_configured=True, pin_hash=hash_pin(PIN), env=env)

        def factory(record, other_env):
            return WorkspaceApiService(b, pin_configured=True, pin_hash=hash_pin("246802"),
                                       env=other_env)

        businesses = bs.BusinessServices(served, env=env, registry=registry, factory=factory)
        worker = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(served, TOKEN, businesses))
        threading.Thread(target=worker.serve_forever, daemon=True).start()
        web = Web(tmp_path, worker_api_base=f"http://127.0.0.1:{worker.server_address[1]}")
        try:
            cookie = web.login()
            owner = web.owner_id(cookie)
            web.make_first(owner, A_ID, str(a.root))
            web.add_second(owner, B_ID, str(b.root))
            yield web, cookie, owner, a, b, fake
        finally:
            web.stop()
            worker.shutdown()
            worker.server_close()


def _queue_ids(web, cookie, business):
    status, body = web.json("GET", "/api/queue", cookie, business=business)
    assert status == 200, body
    return {i["id"] for i in body.get("items", [])}


def _sent(fake):
    return fake.executed("QUICKBOOKS_SEND_INVOICE")


def _pin_files(root):
    return {p.name: p.read_bytes() for p in Path(root).rglob("*pin*") if p.is_file()}


def test_release_draft_in_a_switch_to_b_approve_fails_back_in_a_uses_as_connection(stack):
    web, cookie, owner, a, b, fake = stack
    # 1. Draft a QuickBooks action in A.
    state = FreeCallState(a, owner_name="Ada")
    state.propose_invoice_send("Acme")
    action_id = state.pending_readback_id
    assert action_id in _queue_ids(web, cookie, A_ID)
    a_pin_files = _pin_files(a.root)
    b_pin_files = _pin_files(b.root)
    b_before = sorted((r["id"], r["state"]) for r in state_db.list_pending_actions(b.config))

    # 2. Switch to B.
    status, body = web.json("POST", "/api/businesses/active", cookie, {"business_id": B_ID},
                            business=A_ID, origin=BASE)
    assert (status, body["active"]) == (200, B_ID)
    assert action_id not in _queue_ids(web, cookie, B_ID)

    # 3. Open the old approval from B and approve it: refused, nothing sent.
    approve = {"readback_confirmed": True, "pin": PIN}
    status, body = web.json("POST", f"/api/queue/{action_id}/approve", cookie, approve,
                            business=B_ID, origin=BASE)
    assert status == 404, (status, body)  # looked up in B's workspace: no such item
    assert state_db.get_pending_action(a.config, action_id)["state"] == "requested"
    assert _sent(fake) == []

    # 4. The same from a stale page still showing A while B is active: 409, nothing read.
    status, body = web.json("POST", f"/api/queue/{action_id}/approve", cookie, approve,
                            business=A_ID, origin=BASE)
    assert status == 409 and body["error"] == "business_changed"
    assert body["active_business_id"] == B_ID
    assert body["active_business_name"] == "Tony's Plumbing"
    assert state_db.get_pending_action(a.config, action_id)["state"] == "requested"
    assert _sent(fake) == []
    assert _pin_files(a.root) == a_pin_files

    # 5. The owner deliberately returns to A and approves there: A's connection, A only.
    status, _ = web.json("POST", "/api/businesses/active", cookie, {"business_id": A_ID},
                         business=B_ID, origin=BASE)
    assert status == 200
    status, body = web.json("POST", f"/api/queue/{action_id}/approve", cookie, approve,
                            business=A_ID, origin=BASE)
    assert status == 200 and body.get("state") == "executed", body
    sent = _sent(fake)
    assert len(sent) == 1
    assert sent[0].get("connected_account_id") == "ca_qbsalon01"
    assert sorted((r["id"], r["state"])
                  for r in state_db.list_pending_actions(b.config)) == b_before
    assert _pin_files(b.root) == b_pin_files
    assert state_db.get_pending_action(a.config, action_id)["state"] == "executed"


def test_with_two_businesses_a_write_naming_no_business_is_refused(stack):
    web, cookie, owner, a, b, fake = stack
    state = FreeCallState(a, owner_name="Ada")
    state.propose_invoice_send("Acme")
    status, body = web.json("POST", f"/api/queue/{state.pending_readback_id}/approve", cookie,
                            {"readback_confirmed": True, "pin": PIN}, origin=BASE)
    assert status == 409 and body["error"] == "business_changed"
    assert _sent(fake) == []
