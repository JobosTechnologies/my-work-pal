"""WP25: the first-boot workspace seed — fetch the real workspace once.

The deployed worker's volume starts empty and the host offers no file
upload, so the worker downloads its workspace bundle from a one-time
URL on first boot. Every test runs offline: bundles are built in
memory, downloads are stubbed or served from a local file:// URL.
"""
from __future__ import annotations

import hashlib
import io
import stat
import sys
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "shared" / "scripts", ROOT / "voice"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from mwp_voice.workspace_seed import (  # noqa: E402
    STATUS_FAILED,
    STATUS_PRESENT,
    STATUS_SEEDED,
    STATUS_UNCONFIGURED,
    maybe_seed_workspace,
)

WORKSPACE_FILES = {
    "company.yaml": b"company:\n  name: Seed Co\n",
    "connections.yaml": b"integrations: {}\n",
    "google-token.json": b'{"token": "stand-in"}\n',
    "state.db": b"stand-in state db bytes",
    ".audit/2026-11-30.log": b"stand-in audit line\n",
}


def make_bundle(files: dict[str, bytes]) -> bytes:
    """A .tar.gz bundle in memory, with an explicit .audit/ dir entry."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        audit_dir = tarfile.TarInfo(".audit")
        audit_dir.type = tarfile.DIRTYPE
        tar.addfile(audit_dir)
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


class StubOpener:
    """Records the requests it is handed; serves bytes or raises."""

    def __init__(self, data: bytes | None = None, error: Exception | None = None):
        self.data = data
        self.error = error
        self.requests: list = []

    def __call__(self, request):
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        return io.BytesIO(self.data or b"")


def seed_env(bundle: bytes, **overrides) -> dict[str, str]:
    env = {
        "MWP_SEED_URL": "https://seed.invalid/one-time",
        "MWP_SEED_SHA256": hashlib.sha256(bundle).hexdigest(),
    }
    env.update(overrides)
    return env


def test_seed_writes_all_files_and_token_is_0600(tmp_path):
    bundle = make_bundle(WORKSPACE_FILES)
    opener = StubOpener(bundle)
    root = tmp_path / "jobos"

    status = maybe_seed_workspace(root, seed_env(bundle), opener=opener)

    assert status == STATUS_SEEDED
    for name, expected in WORKSPACE_FILES.items():
        assert (root / name).read_bytes() == expected
    assert (root / ".audit").is_dir()
    mode = stat.S_IMODE((root / "google-token.json").stat().st_mode)
    assert mode == 0o600
    # Other files keep default permissions (readable, unlike the token).
    company_mode = stat.S_IMODE((root / "company.yaml").stat().st_mode)
    assert company_mode & stat.S_IRGRP


def test_seed_sends_bearer_token_only_when_set(tmp_path):
    bundle = make_bundle(WORKSPACE_FILES)

    with_token = StubOpener(bundle)
    maybe_seed_workspace(
        tmp_path / "a", seed_env(bundle, MWP_SEED_TOKEN="sekret"), opener=with_token
    )
    assert with_token.requests[0].get_header("Authorization") == "Bearer sekret"

    without_token = StubOpener(bundle)
    maybe_seed_workspace(tmp_path / "b", seed_env(bundle), opener=without_token)
    assert without_token.requests[0].get_header("Authorization") is None


def test_seed_downloads_from_a_local_file_url(tmp_path):
    bundle = make_bundle(WORKSPACE_FILES)
    bundle_path = tmp_path / "bundle.tar.gz"
    bundle_path.write_bytes(bundle)
    root = tmp_path / "jobos"

    status = maybe_seed_workspace(
        root, {"MWP_SEED_URL": bundle_path.as_uri()}
    )

    assert status == STATUS_SEEDED
    assert (root / "company.yaml").read_bytes() == WORKSPACE_FILES["company.yaml"]


def test_existing_workspace_means_no_download(tmp_path):
    root = tmp_path / "jobos"
    root.mkdir()
    (root / "company.yaml").write_text("company:\n  name: Already Here\n")
    opener = StubOpener(error=AssertionError("must not be called"))

    status = maybe_seed_workspace(
        root, {"MWP_SEED_URL": "https://seed.invalid/one-time"}, opener=opener
    )

    assert status == STATUS_PRESENT
    assert opener.requests == []
    assert "Already Here" in (root / "company.yaml").read_text()


def test_unconfigured_without_seed_url(tmp_path):
    opener = StubOpener(error=AssertionError("must not be called"))

    status = maybe_seed_workspace(tmp_path / "jobos", {}, opener=opener)

    assert status == STATUS_UNCONFIGURED
    assert opener.requests == []


def test_hash_mismatch_refuses_and_writes_nothing(tmp_path):
    bundle = make_bundle(WORKSPACE_FILES)
    root = tmp_path / "jobos"
    env = seed_env(bundle, MWP_SEED_SHA256="0" * 64)

    status = maybe_seed_workspace(root, env, opener=StubOpener(bundle))

    assert status == STATUS_FAILED
    assert not (root / "company.yaml").exists()
    assert not root.exists() or list(root.iterdir()) == []


def test_traversal_member_is_refused_and_writes_nothing(tmp_path):
    files = dict(WORKSPACE_FILES)
    files["../evil.txt"] = b"escape attempt"
    bundle = make_bundle(files)
    root = tmp_path / "jobos"

    status = maybe_seed_workspace(root, seed_env(bundle), opener=StubOpener(bundle))

    assert status == STATUS_FAILED
    assert not (tmp_path / "evil.txt").exists()
    assert not (root / "company.yaml").exists()


def test_failed_download_returns_failure_without_raising(tmp_path):
    root = tmp_path / "jobos"
    opener = StubOpener(error=OSError("network is a fiction in tests"))

    status = maybe_seed_workspace(
        root, {"MWP_SEED_URL": "https://seed.invalid/one-time"}, opener=opener
    )

    assert status == STATUS_FAILED
    assert not (root / "company.yaml").exists()


def test_garbage_bundle_returns_failure_without_raising(tmp_path):
    root = tmp_path / "jobos"
    not_a_tarball = b"this is not a tar.gz at all"

    status = maybe_seed_workspace(
        root, seed_env(not_a_tarball), opener=StubOpener(not_a_tarball)
    )

    assert status == STATUS_FAILED
    assert not (root / "company.yaml").exists()
