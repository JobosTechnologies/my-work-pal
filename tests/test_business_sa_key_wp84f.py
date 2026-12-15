"""WP84f: support installs a business's own Google service-account key.

Keys here are generated in the test; every domain is fictional. Nothing
reaches Google: the draft path is stopped at the network edge.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT / "shared" / "scripts", ROOT / "voice"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import plugin_secrets  # noqa: E402
import state_sync  # noqa: E402
from mwp_voice import business_sa_key as bsk  # noqa: E402
from mwp_voice.business_registry import FileBusinessRegistry  # noqa: E402
from providers import google_contacts  # noqa: E402
from providers import workspace_scope as ws  # noqa: E402

_PEM = None


def _pem() -> str:
    global _PEM
    if _PEM is None:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import rsa

        k = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        _PEM = k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                               serialization.NoEncryption()).decode()
    return _PEM


def _key(client: str, key_id: str = "kid-b-1") -> bytes:
    return json.dumps({
        "type": "service_account", "project_id": "proj", "private_key_id": key_id,
        "private_key": _pem(), "client_email": client, "client_id": "1",
        "token_uri": "https://oauth2.googleapis.com/token",
    }).encode()


PILOT_SA = "pilot-sa@pilot-proj.iam.gserviceaccount.com"
B_SA = "b-sa@b-proj.iam.gserviceaccount.com"
C_SA = "c-sa@c-proj.iam.gserviceaccount.com"


def _company(root: Path, email: str, extra: str = "") -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "company.yaml").write_text(
        "company:\n  name: Test\n\nbusiness:\n"
        f"  email_address: {email}\n\npaths:\n  project_root: {json.dumps(str(root))}\n{extra}",
        encoding="utf-8")


@pytest.fixture()
def worker(tmp_path, monkeypatch):
    pilot, b, c = tmp_path / "pilot", tmp_path / "b", tmp_path / "c"
    _company(pilot, "owner@pilot.example", "\ngoogle:\n  delegate_email: owner@pilot.example\n")
    _company(b, "owner@bella.example")
    _company(c, "owner@cora.example")
    pilot_key = pilot / "sa.json"
    pilot_key.write_bytes(_key(PILOT_SA, "kid-pilot"))
    reg = tmp_path / "registry.json"
    registry = FileBusinessRegistry(str(reg))
    for bid, root in (("pilot", pilot), ("b", b), ("c", c)):
        registry.register(_record(bid, root))
    monkeypatch.setenv("MWP_MULTI_BUSINESS", "1")
    monkeypatch.setenv("MWP_WORKSPACE_DIR", str(pilot))
    monkeypatch.setenv("MWP_PILOT_BUSINESS_ID", "pilot")
    monkeypatch.setenv("MWP_BUSINESS_REGISTRY", str(reg))
    monkeypatch.setenv("GOOGLE_SERVICE_ACCOUNT_PATH", str(pilot_key))
    monkeypatch.delenv(plugin_secrets.SA_JSON_ENV, raising=False)
    monkeypatch.delenv("MWP_GOOGLE_TOKEN_PATH", raising=False)
    return {"pilot": pilot, "b": b, "c": c, "pilot_key": pilot_key}


def _record(bid: str, root: Path):
    from mwp_voice.business_registry import BusinessRecord

    return BusinessRecord(business_id=bid, business_name=bid.title(),
                          workspace_root=str(root), owner_phone="+15550100199")


def _cfg(root: Path) -> dict:
    import yaml

    return yaml.safe_load((root / "company.yaml").read_text(encoding="utf-8"))


def test_install_writes_the_key_and_the_config(worker):
    out = bsk.install("b", _key(B_SA), "owner@bella.example")
    assert out == {"ok": True, "business_id": "b", "installed": True,
                   "client_domain": "b-proj.iam.gserviceaccount.com", "delegate_domain": "bella.example",
                   "usable": True}
    key = worker["b"] / "secrets" / "google-service-account.json"
    assert json.loads(key.read_text())["client_email"] == B_SA
    if os.name != "nt":
        assert oct(key.stat().st_mode & 0o777) == "0o600"
        assert oct(key.parent.stat().st_mode & 0o777) == "0o700"
    google = _cfg(worker["b"])["google"]
    assert google["service_account_path"] == str(key)
    assert google["delegate_email"] == "owner@bella.example"
    assert bsk.status("b")["installed"] is True


def test_the_business_then_uses_its_own_key_and_the_pilot_keeps_its_own(worker):
    bsk.install("b", _key(B_SA), "owner@bella.example")
    sa, delegate = google_contacts.service_account_settings(_cfg(worker["b"]))
    assert sa == str(worker["b"] / "secrets" / "google-service-account.json")
    assert delegate == "owner@bella.example"
    pilot_cfg = {"paths": {"project_root": str(worker["pilot"])}, "google": {"delegate_email": "owner@pilot.example"}}
    assert google_contacts.service_account_settings(pilot_cfg)[0] == str(worker["pilot_key"])


def test_the_real_draft_path_acts_as_this_business_only(worker, monkeypatch):
    import providers.google_workspace as gw
    import workspace_guardrails
    from providers.google_workspace import GoogleWorkspaceClient

    bsk.install("b", _key(B_SA), "owner@bella.example")
    called = []
    monkeypatch.setattr(gw, "_gmail_draft_via_service_account",
                        lambda **kw: called.append(kw) or {"success": True, "draft_id": "d1"})
    monkeypatch.setattr(workspace_guardrails, "confirm_action", lambda *a, **k: True)
    GoogleWorkspaceClient(_cfg(worker["b"])).gmail_create_draft("a@example.com", "s", "b")
    assert called and called[0]["service_account_path"].endswith("google-service-account.json")
    assert called[0]["service_account_path"].startswith(str(worker["b"]))
    assert called[0]["delegate_email"] == "owner@bella.example"


@pytest.mark.parametrize("raw, why", [
    (b"not json", "not valid JSON"),
    (json.dumps({"type": "authorized_user"}).encode(), "not a Google service-account key"),
    (json.dumps({"type": "service_account", "client_email": "x@y.example"}).encode(), "missing"),
    (b"x" * (17 * 1024), "too large"),
])
def test_bad_key_files_are_refused(worker, raw, why):
    with pytest.raises(bsk.Refused, match=why):
        bsk.install("b", raw, "owner@bella.example")
    assert not (worker["b"] / "secrets" / "google-service-account.json").exists()


def test_a_key_whose_private_key_cannot_load_is_refused_without_echoing_it(worker):
    raw = json.loads(_key(B_SA))
    raw["private_key"] = "-----BEGIN PRIVATE KEY-----\nSECRETSTUFF\n-----END PRIVATE KEY-----\n"
    with pytest.raises(bsk.Refused) as exc:
        bsk.install("b", json.dumps(raw).encode(), "owner@bella.example")
    assert "SECRETSTUFF" not in str(exc.value)


def test_unknown_and_served_businesses_are_refused(worker):
    with pytest.raises(bsk.Refused, match="no business"):
        bsk.install("nope", _key(B_SA), "owner@bella.example")
    with pytest.raises(bsk.Refused, match="business the worker serves"):
        bsk.install("pilot", _key(B_SA), "owner@pilot.example")


def test_the_workers_own_key_is_refused(worker):
    with pytest.raises(bsk.Refused, match="worker's own key"):
        bsk.install("b", _key(PILOT_SA), "owner@bella.example")


def test_the_workers_secret_key_is_refused_too(worker, monkeypatch):
    monkeypatch.delenv("GOOGLE_SERVICE_ACCOUNT_PATH")
    monkeypatch.setenv(plugin_secrets.SA_JSON_ENV, _key(PILOT_SA).decode())
    with pytest.raises(bsk.Refused, match="worker's own key"):
        bsk.install("b", _key(PILOT_SA), "owner@bella.example")


def test_an_unreadable_worker_key_fails_closed(worker):
    worker["pilot_key"].write_text("{}", encoding="utf-8")
    with pytest.raises(bsk.Refused, match="can't be read here"):
        bsk.install("b", _key(B_SA), "owner@bella.example")


def test_the_same_key_for_two_businesses_is_refused(worker):
    bsk.install("b", _key(B_SA), "owner@bella.example")
    with pytest.raises(bsk.Refused, match="already installed for another business"):
        bsk.install("c", _key(B_SA, "kid-c"), "owner@cora.example")


@pytest.mark.parametrize("delegate, why", [
    ("not-an-email", "plain email"),
    ("someone@gmail.com", "Gmail.com"),
    ("boss@pilot.example", "served business's domain"),
    ("owner@elsewhere.example", "own email domain"),
])
def test_bad_delegates_are_refused(worker, delegate, why):
    with pytest.raises(bsk.Refused, match=why):
        bsk.install("b", _key(B_SA), delegate)


def test_a_delegate_domain_used_by_another_business_is_refused(worker):
    bsk.install("b", _key(B_SA), "owner@bella.example")
    with pytest.raises(bsk.Refused, match="already used by another business"):
        bsk.install("c", _key(C_SA), "owner@bella.example", allow_other_domain=True)


def test_install_never_silently_replaces(worker):
    bsk.install("b", _key(B_SA), "owner@bella.example")
    other = "b-sa2@b-proj.iam.gserviceaccount.com"
    with pytest.raises(bsk.Refused, match="--replace"):
        bsk.install("b", _key(other, "kid-b-2"), "owner@bella.example")
    bsk.install("b", _key(other, "kid-b-2"), "owner@bella.example", replace=True)
    assert bsk.status("b")["installed"] is True


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_a_linked_secrets_folder_is_refused(worker, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (worker["b"] / "secrets").symlink_to(elsewhere)
    with pytest.raises(bsk.Refused, match="link"):
        bsk.install("b", _key(B_SA), "owner@bella.example")
    assert not any(elsewhere.iterdir())


def test_remove_clears_config_then_file(worker):
    bsk.install("b", _key(B_SA), "owner@bella.example")
    out = bsk.remove("b")
    assert out["removed"] is True and "doesn't revoke" in out["note"]
    assert not (worker["b"] / "secrets" / "google-service-account.json").exists()
    google = _cfg(worker["b"])["google"]
    assert not google["service_account_path"] and not google["delegate_email"]
    assert bsk.status("b")["installed"] is False
    assert google_contacts.service_account_settings(_cfg(worker["b"]))[0] == ""


def test_remove_deletes_only_the_fixed_file(worker, tmp_path):
    bsk.install("b", _key(B_SA), "owner@bella.example")
    victim = tmp_path / "victim.txt"
    victim.write_text("keep", encoding="utf-8")
    text = (worker["b"] / "company.yaml").read_text(encoding="utf-8")
    (worker["b"] / "company.yaml").write_text(
        text.replace(str(worker["b"] / "secrets" / "google-service-account.json"), str(victim)),
        encoding="utf-8")
    bsk.remove("b")
    assert victim.read_text(encoding="utf-8") == "keep"


def test_use_time_guard_refuses_a_key_that_became_the_workers(worker):
    bsk.install("b", _key(B_SA), "owner@bella.example")
    # The worker's key is later rotated to the very key business B holds.
    worker["pilot_key"].write_bytes(_key(B_SA, "kid-rotated"))
    assert google_contacts.service_account_settings(_cfg(worker["b"]))[0] == ""


def test_use_time_guard_refuses_a_hand_edited_delegate_in_the_served_domain(worker):
    bsk.install("b", _key(B_SA), "owner@bella.example")
    path = worker["b"] / "company.yaml"
    path.write_text(path.read_text(encoding="utf-8").replace(
        "owner@bella.example\"\n", "boss@pilot.example\"\n").replace(
        "delegate_email: owner@bella.example", "delegate_email: boss@pilot.example"), encoding="utf-8")
    assert _cfg(worker["b"])["google"]["delegate_email"] == "boss@pilot.example"
    assert google_contacts.service_account_settings(_cfg(worker["b"]))[0] == ""
    assert bsk.status("b")["usable"] is False


def test_refusal_text_points_support_at_the_install(worker, monkeypatch):
    cfg = _cfg(worker["b"])
    assert google_contacts._rest_unavailable(cfg) == ws.NO_OWN_KEY
    pilot_cfg = {"paths": {"project_root": str(worker["pilot"])}, "google": {}}
    monkeypatch.delenv("GOOGLE_SERVICE_ACCOUNT_PATH")
    assert "GOOGLE_SERVICE_ACCOUNT_JSON" in google_contacts._rest_unavailable(pilot_cfg)


def test_nothing_printed_holds_key_material(worker, capsys, monkeypatch):
    import io

    raw = _key(B_SA)
    monkeypatch.setattr(sys, "stdin", type("S", (), {"buffer": io.BytesIO(raw)})())
    assert bsk.main(["install", "--business-id", "b", "--key-file", "-", "--delegate", "owner@bella.example"]) == 0
    assert bsk.main(["status", "--business-id", "b"]) == 0
    assert bsk.main(["install", "--business-id", "b", "--key-file", "-", "--delegate", "x@gmail.com"]) == 2
    out = capsys.readouterr().out
    for secret in ("PRIVATE KEY", "kid-b-1", B_SA):
        assert secret not in out
    audit = (worker["b"] / "service-account-audit.jsonl").read_text(encoding="utf-8")
    assert "kid-b-1" not in audit and "PRIVATE" not in audit and B_SA not in audit


def test_state_sync_never_commits_a_key():
    assert "secrets/" in state_sync.GITIGNORE_ENTRIES


def test_state_sync_refuses_a_tracked_key(tmp_path):
    repo = tmp_path / "data"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "secrets").mkdir()
    (repo / "secrets" / "google-service-account.json").write_text("{}", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "-f", "secrets/google-service-account.json"], check=True)
    with pytest.raises(state_sync.SyncError, match="secrets"):
        state_sync._refuse_tracked_secrets(repo)



def test_install_and_remove_keep_a_provisioned_config_loadable(worker):
    # The provisioned google section ends with an indented scopes list; the
    # key lines must land as direct keys of google, and the file must load.
    import yaml

    from mwp_voice.workspace_provision import render_company_yaml

    root = worker["b"]
    text = render_company_yaml({"business_name": "Bella", "email_address": "owner@bella.example",
                                "email_provider": "google"}, root, today="2026-12-15")
    assert "scopes:" in text
    (root / "company.yaml").write_text(text, encoding="utf-8")
    bsk.install("b", _key(B_SA), "owner@bella.example", allow_other_domain=True)
    cfg = yaml.safe_load((root / "company.yaml").read_text(encoding="utf-8"))
    assert cfg["google"]["delegate_email"] == "owner@bella.example"
    assert cfg["google"]["service_account_path"].endswith("google-service-account.json")
    assert cfg["google"]["auth"]["oauth"]["scopes"]
    bsk.remove("b")
    cfg = yaml.safe_load((root / "company.yaml").read_text(encoding="utf-8"))
    assert not cfg["google"]["service_account_path"] and cfg["google"]["auth"]["oauth"]["scopes"]


def test_a_running_worker_sees_an_install_without_a_restart(worker, monkeypatch):
    import providers.google_workspace as gw
    import workspace_guardrails
    from providers.google_workspace import GoogleWorkspaceClient

    client = GoogleWorkspaceClient(_cfg(worker["b"]))  # config held in memory, before install
    called = []
    monkeypatch.setattr(gw, "_gmail_draft_via_service_account",
                        lambda **kw: called.append(kw) or {"success": True, "draft_id": "d1"})
    monkeypatch.setattr(workspace_guardrails, "confirm_action", lambda *a, **k: True)
    assert client.gmail_create_draft("a@example.com", "s", "b")["success"] is False
    bsk.install("b", _key(B_SA), "owner@bella.example")
    client.gmail_create_draft("a@example.com", "s", "b")
    assert called and called[0]["delegate_email"] == "owner@bella.example"
    bsk.remove("b")
    assert client.gmail_create_draft("a@example.com", "s", "b")["success"] is False
    assert len(called) == 1


def test_every_worker_key_source_is_compared(worker, monkeypatch, tmp_path):
    # The secret holds one key, the path another: a copy of either is refused.
    monkeypatch.setenv(plugin_secrets.SA_JSON_ENV, _key("secret-sa@pilot-proj.iam.gserviceaccount.com").decode())
    with pytest.raises(bsk.Refused, match="worker's own key"):
        bsk.install("b", _key(PILOT_SA), "owner@bella.example")
    with pytest.raises(bsk.Refused, match="worker's own key"):
        bsk.install("b", _key("secret-sa@pilot-proj.iam.gserviceaccount.com"), "owner@bella.example")
    # One named source that can't be read fails closed.
    worker["pilot_key"].write_text("{}", encoding="utf-8")
    with pytest.raises(bsk.Refused, match="can't be read here"):
        bsk.install("b", _key(B_SA), "owner@bella.example")


def test_an_unreadable_existing_key_is_not_silently_replaced(worker):
    secrets = worker["b"] / "secrets"
    secrets.mkdir()
    (secrets / "google-service-account.json").write_text("garbage", encoding="utf-8")
    with pytest.raises(bsk.Refused, match="--replace"):
        bsk.install("b", _key(B_SA), "owner@bella.example")


def test_no_visible_worker_key_installs_with_a_warning(worker, monkeypatch):
    monkeypatch.delenv("GOOGLE_SERVICE_ACCOUNT_PATH")
    out = bsk.install("b", _key(B_SA), "owner@bella.example")
    assert "isn't visible here" in out["warning"]



def test_a_commented_google_header_keeps_the_sign_in(worker):
    import yaml

    root = worker["b"]
    (root / "company.yaml").write_text(
        "business:\n  email_address: owner@bella.example\n\n"
        "google:  # owner sign-in\n  account_email: owner@bella.example\n"
        "  auth:\n    mode: oauth_user\n", encoding="utf-8")
    bsk.install("b", _key(B_SA), "owner@bella.example")
    cfg = yaml.safe_load((root / "company.yaml").read_text(encoding="utf-8"))
    assert cfg["google"]["account_email"] == "owner@bella.example"
    assert cfg["google"]["auth"] == {"mode": "oauth_user"}
    assert cfg["google"]["delegate_email"] == "owner@bella.example"
    assert (root / "company.yaml").read_text(encoding="utf-8").count("google:") == 1
