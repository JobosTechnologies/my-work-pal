"""WP84h: with no service-account key, a Gmail draft and a Drive restore
run under the business's own Google sign-in (most small businesses have no
Workspace admin to make a key). Nothing here reaches Google."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "shared" / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "shared" / "scripts"))

import google_api  # noqa: E402
import plugin_secrets  # noqa: E402
import providers.google_workspace as gw  # noqa: E402
import workspace_guardrails  # noqa: E402
from providers.google_workspace import GoogleWorkspaceClient  # noqa: E402


@pytest.fixture()
def business(tmp_path, monkeypatch):
    root = tmp_path / "bella"
    root.mkdir()
    monkeypatch.delenv("GOOGLE_SERVICE_ACCOUNT_PATH", raising=False)
    monkeypatch.delenv(plugin_secrets.SA_JSON_ENV, raising=False)
    monkeypatch.setattr(workspace_guardrails, "confirm_action", lambda *a, **k: True)
    cfg = {"paths": {"project_root": str(root)}, "google": {}}
    client = GoogleWorkspaceClient(cfg)
    runs = []
    reply = {"out": json.dumps({"id": "m1", "draft_id": "r1", "message_id": "m1"}), "rc": 0, "err": ""}
    monkeypatch.setattr(client, "_run", lambda cmd, timeout=45: runs.append(cmd) or (reply["rc"], reply["out"], reply["err"]))
    sa_calls = []
    monkeypatch.setattr(gw, "_gmail_draft_via_service_account", lambda **kw: sa_calls.append(kw))
    monkeypatch.setattr(gw, "_drive_untrash_via_service_account", lambda **kw: sa_calls.append(kw))
    return SimpleNamespace(root=root, client=client, runs=runs, reply=reply, sa=sa_calls)


def test_a_draft_without_a_key_goes_through_the_owners_sign_in(business):
    out = business.client.gmail_create_draft("ana@example.com", "-Quote", "Hi", cc="cc@example.com")
    assert out["success"] is True
    assert out["data"]["id"] == "m1" and out["data"]["draft_id"] == "r1"
    assert out["data"]["via"] == "sign_in"
    cmd = business.runs[0]
    i = cmd.index("gmail")
    assert cmd[i:i + 2] == ["gmail", "draft"]
    assert "--to=ana@example.com" in cmd and "--subject=-Quote" in cmd and "--cc=cc@example.com" in cmd
    assert not business.sa


def test_a_restore_without_a_key_goes_through_the_owners_sign_in(business):
    business.reply["out"] = json.dumps({"id": "f1", "trashed": False, "reversible": True})
    out = business.client.files_untrash("f1")
    assert out["success"] is True
    cmd = business.runs[0]
    i = cmd.index("drive")
    assert cmd[i:i + 4] == ["drive", "untrash", "--", "f1"]
    assert not business.sa


def test_a_failed_sign_in_draft_reports_the_helpers_reason(business):
    business.reply.update(rc=2, out="", err="SCOPE_NOT_GRANTED: the stored Google token does not include the scope")
    out = business.client.gmail_create_draft("ana@example.com", "s", "b")
    assert out["success"] is False and "SCOPE_NOT_GRANTED" in str(out["error"])


def test_an_old_helper_without_the_command_says_so(business):
    business.reply.update(rc=2, out="", err="argument command: invalid choice: 'draft'")
    out = business.client.gmail_create_draft("ana@example.com", "s", "b")
    assert "no gmail draft command" in str(out["error"])


def test_with_a_key_the_service_account_path_is_kept(business, monkeypatch, tmp_path):
    key = tmp_path / "sa.json"
    key.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("GOOGLE_SERVICE_ACCOUNT_PATH", str(key))
    business.client.gmail_create_draft("ana@example.com", "s", "b")
    assert business.sa and not business.runs


def test_the_draft_still_needs_the_owners_yes(business, monkeypatch):
    monkeypatch.setattr(workspace_guardrails, "confirm_action", lambda *a, **k: False)
    out = business.client.gmail_create_draft("ana@example.com", "s", "b")
    assert out["success"] is False
    assert not business.runs


def test_the_helper_checks_the_draft_and_untrash_scopes():
    assert google_api.scopes_for("gmail", "draft")[0].endswith("gmail.compose")
    assert google_api.scopes_for("drive", "untrash") == (google_api.SCOPE_DRIVE,)


class _Api:
    def __init__(self, granted):
        self.granted, self.calls = granted, []

    def require_scopes(self, service, command):
        need = google_api.scopes_for(service, command)
        if not any(s in self.granted for s in need):
            raise google_api.ScopeNotGrantedError("SCOPE_NOT_GRANTED")

    def request(self, method, url, **kw):
        self.calls.append((method, url, kw))
        if url.endswith("/drafts"):
            return {"id": "r1", "message": {"id": "m1"}}
        return {"id": "f1", "trashed": False}


def test_helper_draft_and_untrash_run_with_the_scope_and_refuse_without():
    api = _Api({google_api.SCOPE_GMAIL_COMPOSE, google_api.SCOPE_DRIVE})
    args = SimpleNamespace(to="a@example.com", subject="s", body="b", cc=None, file_id="f1")
    assert google_api.cmd_gmail_draft(api, args)["draft_id"] == "r1"
    out = google_api.cmd_drive_untrash(api, args)
    assert out["trashed"] is False
    method, url, kw = api.calls[-1]
    assert method == "PATCH" and url.endswith("/files/f1") and kw["json_body"] == {"trashed": False}
    # WP84j: shared-drive files restore too, as on the service-account route.
    assert kw["params"]["supportsAllDrives"] == "true"
    bare = _Api(set())
    with pytest.raises(google_api.ScopeNotGrantedError):
        google_api.cmd_gmail_draft(bare, args)
    with pytest.raises(google_api.ScopeNotGrantedError):
        google_api.cmd_drive_untrash(bare, args)
    assert not bare.calls


def test_the_helper_parses_the_new_commands():
    parser = google_api.build_parser() if hasattr(google_api, "build_parser") else None
    if parser is None:
        pytest.skip("no parser builder exposed")
    ns = parser.parse_args(["drive", "untrash", "f1"])
    assert ns.fn is google_api.cmd_drive_untrash



def test_the_helper_reads_a_dash_id_after_the_separator():
    ns = google_api.build_parser().parse_args(["drive", "untrash", "--", "-abc"])
    assert ns.file_id == "-abc"


def test_a_business_that_drafts_as_a_delegate_never_falls_back(business, monkeypatch):
    # The pilot's case: a delegate is configured but the key went missing.
    # The sign-in may be a different mailbox from the one approved: refuse.
    business.client.config["google"]["delegate_email"] = "owner@pilot.example"
    business.client.delegate_email = "owner@pilot.example"
    with pytest.warns(UserWarning, match="not falling back"):
        out = business.client.gmail_create_draft("ana@example.com", "s", "b")
    assert out["success"] is False and "delegate_email" in str(out["error"])
    assert not business.runs
    with pytest.warns(UserWarning):
        assert business.client.files_untrash("f1")["success"] is False
    assert not business.runs


def test_several_businesses_and_an_unknown_one_never_use_a_sign_in(business, monkeypatch):
    monkeypatch.setenv("MWP_MULTI_BUSINESS", "1")
    monkeypatch.delenv("MWP_WORKSPACE_DIR", raising=False)
    out = business.client.gmail_create_draft("ana@example.com", "s", "b")
    assert out["success"] is False and "can't tell" in str(out["error"])
    assert not business.runs


def test_an_unreadable_helper_reply_says_it_may_have_run(business):
    business.reply["out"] = "not json"
    out = business.client.gmail_create_draft("ana@example.com", "s", "b")
    assert out["success"] is False and "may have run" in str(out["error"])
