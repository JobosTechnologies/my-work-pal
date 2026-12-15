"""WP84d: with several businesses on one worker, only the served business
uses the worker's Google service-account key (domain-wide delegation)."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "shared" / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "shared" / "scripts"))

import plugin_secrets  # noqa: E402
from providers import google_contacts  # noqa: E402
from providers.google_workspace import GoogleWorkspaceClient  # noqa: E402


@pytest.fixture()
def worker(tmp_path, monkeypatch):
    pilot, other = tmp_path / "pilot", tmp_path / "other"
    pilot.mkdir(); other.mkdir()
    key = pilot / "sa.json"
    key.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("MWP_MULTI_BUSINESS", "1")
    monkeypatch.setenv("MWP_WORKSPACE_DIR", str(pilot))
    monkeypatch.setenv("GOOGLE_SERVICE_ACCOUNT_PATH", str(key))
    monkeypatch.delenv(plugin_secrets.SA_JSON_ENV, raising=False)
    monkeypatch.delenv("MWP_GOOGLE_TOKEN_PATH", raising=False)
    return pilot, other, key


def _cfg(root, **google):
    return {"paths": {"project_root": str(root)},
            "google": {"delegate_email": "owner@example.com", **google}}


def test_the_served_business_keeps_the_worker_key(worker):
    pilot, _, key = worker
    assert google_contacts.service_account_settings(_cfg(pilot)) == (str(key), "owner@example.com")


def test_another_business_never_gets_the_worker_key(worker):
    _, other, _ = worker
    sa, delegate = google_contacts.service_account_settings(_cfg(other))
    assert sa == "" and delegate == "owner@example.com"
    assert "no service-account key" in google_contacts._rest_unavailable(_cfg(other))


def test_another_business_never_gets_the_worker_secret(worker, monkeypatch):
    pilot, other, _ = worker
    monkeypatch.setenv(plugin_secrets.SA_JSON_ENV, "{}")
    assert google_contacts.service_account_settings(_cfg(pilot))[0] == plugin_secrets.SA_SECRET_SOURCE
    assert google_contacts.service_account_settings(_cfg(other))[0] == ""


def test_another_business_may_use_a_key_in_its_own_workspace_only(worker):
    _, other, key = worker
    # WP84f: only the fixed file support installs, with a real key identity
    # that isn't the worker's (the worker's key here can't be read, "{}", so
    # the use-time guard fails closed until it can).
    key.write_text('{"client_email": "pilot-sa@pilot-proj.iam.gserviceaccount.com"}', encoding="utf-8")
    own = other / "secrets" / "google-service-account.json"
    own.parent.mkdir()
    own.write_text('{"client_email": "b-sa@b-proj.iam.gserviceaccount.com"}', encoding="utf-8")
    assert google_contacts.service_account_settings(
        _cfg(other, service_account_path=str(own)))[0] == str(own)
    # Any other file in its workspace no longer counts.
    loose = other / "sa.json"
    loose.write_text('{"client_email": "b-sa@b-proj.iam.gserviceaccount.com"}', encoding="utf-8")
    assert google_contacts.service_account_settings(
        _cfg(other, service_account_path=str(loose)))[0] == ""
    # Its config naming the pilot's key file does not make it its own.
    assert google_contacts.service_account_settings(
        _cfg(other, service_account_path=str(key)))[0] == ""


def test_another_business_draft_uses_only_its_own_sign_in(worker, monkeypatch):
    pilot, other, _ = worker
    import providers.google_workspace as gw
    import workspace_guardrails

    called, runs = [], []
    monkeypatch.setattr(gw, "_gmail_draft_via_service_account", lambda **kw: called.append(kw))
    # The owner's yes is given (as in an approved action); the worker's key is still refused.
    monkeypatch.setattr(workspace_guardrails, "confirm_action", lambda *a, **k: True)
    monkeypatch.setenv("MWP_GOOGLE_TOKEN_PATH", str(pilot / "google-token.json"))
    cfg = {"paths": {"project_root": str(other)}, "google": {}}
    client = GoogleWorkspaceClient(cfg)
    monkeypatch.setattr(client, "_run", lambda cmd, timeout=45: runs.append(cmd) or (1, "", "NOT_AUTHENTICATED"))
    result = client.gmail_create_draft("a@example.com", "s", "b")
    # WP84h: with no key of its own it drafts under its OWN sign-in (here
    # none exists, so it fails as not signed in), never the pilot's key or token.
    assert result["success"] is False and "NOT_AUTHENTICATED" in str(result["error"])
    assert not called
    token = runs[0][runs[0].index("--token-path") + 1]
    assert Path(token).resolve().is_relative_to(other.resolve())
    assert not Path(token).resolve().is_relative_to(pilot.resolve())


def test_another_business_set_up_for_a_key_is_refused_without_one(worker, monkeypatch):
    _, other, _ = worker
    import workspace_guardrails

    monkeypatch.setattr(workspace_guardrails, "confirm_action", lambda *a, **k: True)
    client = GoogleWorkspaceClient(_cfg(other))  # delegate_email set, no usable key
    runs = []
    monkeypatch.setattr(client, "_run", lambda cmd, timeout=45: runs.append(cmd) or (0, "{}", ""))
    result = client.gmail_create_draft("a@example.com", "s", "b")
    assert result["success"] is False and "business_sa_key install" in str(result["error"])
    assert not runs


def test_without_multi_business_nothing_changes(worker, monkeypatch):
    _, other, key = worker
    monkeypatch.delenv("MWP_MULTI_BUSINESS")
    assert google_contacts.service_account_settings(_cfg(other))[0] == str(key)


def test_another_business_child_drops_the_worker_key(worker, monkeypatch):
    _, other, _ = worker
    monkeypatch.setenv(plugin_secrets.SA_JSON_ENV, "{}")
    env = GoogleWorkspaceClient(_cfg(other))._child_env()
    assert "GOOGLE_SERVICE_ACCOUNT_PATH" not in env and plugin_secrets.SA_JSON_ENV not in env


def test_multi_business_without_a_named_workspace_gives_no_key(worker, monkeypatch):
    pilot, other, _ = worker
    monkeypatch.delenv("MWP_WORKSPACE_DIR")
    assert google_contacts.service_account_settings(_cfg(pilot))[0] == ""
    assert google_contacts.service_account_settings(_cfg(other))[0] == ""
    monkeypatch.setenv("MWP_WORKSPACE_DIR", str(pilot))
    assert google_contacts.service_account_settings({"google": {}})[0] == ""


def test_a_key_inside_the_served_workspace_is_never_another_business_s(worker, monkeypatch):
    pilot, _, key = worker
    # B's workspace folder holds A's: A's key sits inside B's root.
    outer = pilot.parent
    assert google_contacts.service_account_settings(
        _cfg(outer, service_account_path=str(key)))[0] == ""


def test_other_businesses_never_see_the_key_in_their_environment():
    sys.path.insert(0, str(ROOT / "voice"))
    from mwp_voice.business_services import env_for_other_business

    env = env_for_other_business({"GOOGLE_SERVICE_ACCOUNT_JSON": "{}",
                                  "GOOGLE_SERVICE_ACCOUNT_PATH": "/k", "X": "1"})
    assert env == {"X": "1"}
