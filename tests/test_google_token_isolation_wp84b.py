"""WP84b: each business on a worker reads Google with its own sign-in only,
and two refreshes at once never corrupt the sign-in file."""
from __future__ import annotations

import json
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "shared" / "scripts",):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import google_oauth  # noqa: E402
from providers.google_workspace import GoogleWorkspaceClient  # noqa: E402


@pytest.fixture()
def worker(tmp_path, monkeypatch):
    pilot, other = tmp_path / "pilot", tmp_path / "other"
    for root in (pilot, other):
        root.mkdir()
    (pilot / "google-token.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("MWP_MULTI_BUSINESS", "1")
    monkeypatch.setenv("MWP_WORKSPACE_DIR", str(pilot))
    monkeypatch.setenv("MWP_GOOGLE_TOKEN_PATH", str(pilot / "google-token.json"))
    monkeypatch.delenv("MWP_CONNECTIONS_CONFIG", raising=False)
    return pilot, other


def _client(root):
    return GoogleWorkspaceClient({"paths": {"project_root": str(root)}})


def _flag(client):
    cmd = client._build_cmd("gmail", "search", "is:unread")
    return cmd[cmd.index("--token-path") + 1] if "--token-path" in cmd else None


def test_another_business_never_falls_back_to_the_served_sign_in(worker):
    pilot, other = worker
    # The other business has no sign-in of its own: its read must fail as
    # "not signed in", never quietly use the pilot's.
    assert _flag(_client(other)) == str(other / "google-token.json")
    env = _client(other)._child_env()
    assert env is not None and "MWP_GOOGLE_TOKEN_PATH" not in env


def test_another_business_uses_its_own_named_sign_in(worker):
    _, other = worker
    (other / "connections.yaml").write_text(
        "google:\n  auth:\n    oauth:\n      token_path: '{root}/g.json'\n", encoding="utf-8")
    assert _flag(_client(other)) == str(other / "g.json")


def test_the_served_business_keeps_today_s_rule(worker):
    pilot, _ = worker
    client = _client(pilot)
    assert _flag(client) is None  # its MWP_GOOGLE_TOKEN_PATH still wins
    assert client._child_env() is None


def test_another_business_ignores_the_worker_connections_config(worker, monkeypatch):
    pilot, other = worker
    monkeypatch.delenv("MWP_GOOGLE_TOKEN_PATH")
    monkeypatch.setenv("MWP_CONNECTIONS_CONFIG", str(pilot / "connections.yaml"))
    assert _flag(_client(other)) == str(other / "google-token.json")


def test_a_single_business_worker_is_unchanged(tmp_path, monkeypatch):
    monkeypatch.delenv("MWP_WORKSPACE_DIR", raising=False)
    monkeypatch.setenv("MWP_GOOGLE_TOKEN_PATH", str(tmp_path / "t.json"))
    client = _client(tmp_path)
    assert _flag(client) is None and client._child_env() is None


def test_without_multi_business_nothing_changes(worker, monkeypatch):
    _, other = worker
    monkeypatch.delenv("MWP_MULTI_BUSINESS")
    client = _client(other)
    assert _flag(client) is None and client._child_env() is None


def test_the_pilot_keeps_its_sign_in_however_its_path_is_written(worker, monkeypatch, tmp_path):
    pilot, _ = worker
    monkeypatch.setenv("MWP_WORKSPACE_DIR", str(pilot) + "/")
    assert _client(pilot)._child_env() is None
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MWP_WORKSPACE_DIR", "pilot")
    assert _client(pilot)._child_env() is None
    # Its config names some other path (e.g. from the machine it was built
    # on), but the worker's sign-in file sits inside its workspace: still its own.
    monkeypatch.setenv("MWP_WORKSPACE_DIR", str(tmp_path / "elsewhere"))
    assert _client(pilot)._child_env() is None and _flag(_client(pilot)) is None


def test_the_real_child_process_refuses_another_business(worker):
    _, other = worker
    rc, out, err = _client(other)._run(_client(other)._build_cmd("gmail", "search", "is:unread"))
    assert rc == 2, (rc, err)
    assert str(other) in err or str(other) in out


def test_the_child_process_gets_the_filtered_env(worker, monkeypatch):
    _, other = worker
    seen = {}

    def fake_run(cmd, **kw):
        seen.update(kw)

        class P:
            returncode, stdout, stderr = 0, "[]", ""
        return P()

    import providers.google_workspace as gw
    monkeypatch.setattr(gw.subprocess, "run", fake_run)
    _client(other).mail_search("is:unread")
    assert "MWP_GOOGLE_TOKEN_PATH" not in seen["env"]


@pytest.mark.skipif(sys.platform == "win32",
                    reason="Windows refuses a rename onto a file mid-rename; the worker runs on Linux")
def test_two_refreshes_at_once_leave_a_whole_file(tmp_path):
    path = tmp_path / "google-token.json"
    errors = []

    def write(n):
        try:
            for i in range(40):
                google_oauth.save_token(path, {"access_token": f"w{n}-{i}", "pad": "x" * 2000})
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=write, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    record = json.loads(path.read_text(encoding="utf-8"))
    assert record["access_token"].startswith("w")
    assert not list(tmp_path.glob("*.tmp"))  # no stray temporary files


def test_a_failed_write_leaves_no_temporary_file(tmp_path, monkeypatch):
    path = tmp_path / "google-token.json"
    path.write_text('{"access_token": "old"}', encoding="utf-8")

    def boom(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(google_oauth.os, "replace", boom)
    with pytest.raises(OSError):
        google_oauth.save_token(path, {"access_token": "new"})
    assert json.loads(path.read_text(encoding="utf-8"))["access_token"] == "old"
    assert not list(tmp_path.glob("*.tmp"))


def test_each_writer_gets_its_own_temporary_name(tmp_path, monkeypatch):
    names = []
    real = google_oauth.os.replace

    def spy(src, dst):
        names.append(Path(src).name)
        return real(src, dst)

    monkeypatch.setattr(google_oauth.os, "replace", spy)
    for _ in range(2):
        google_oauth.save_token(tmp_path / "google-token.json", {"access_token": "x"})
    assert len(set(names)) == 2 and all(n.endswith(".tmp") for n in names)
