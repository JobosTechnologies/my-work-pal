#!/usr/bin/env python3
"""First-boot workspace seed (WP25): fetch the real workspace, once.

The deployed worker runs on the owner's real workspace
(``MWP_WORKSPACE_DIR``, WP22) mounted on persistent storage — on
Railway, a volume. A fresh volume is empty, and the host offers no way
to upload files into it, so the worker fetches its own workspace the
first time it boots:

* ``MWP_SEED_URL`` — a one-time URL serving a ``.tar.gz`` bundle of the
  workspace files (``company.yaml``, ``connections.yaml``,
  ``google-token.json``, ``state.db`` and the ``.audit/`` directory).
* ``MWP_SEED_TOKEN`` — when set, sent as ``Authorization: Bearer ...``
  on the download. The token is a secret: it is never logged, and
  neither is the URL (a one-time URL can carry its own credentials).
* ``MWP_SEED_SHA256`` — when set, the hex SHA-256 the bundle bytes must
  match before anything is written. A mismatch refuses the seed.

The seed is deliberately conservative, in the WP22 spirit:

* It runs only when the workspace has no ``company.yaml`` yet — the
  marker that a workspace already lives there. A seeded (or
  hand-placed) workspace is never overwritten, so restarts are no-ops.
* The bundle is validated whole before anything is written: every
  member must be a regular file or a directory with a relative,
  traversal-free path, and extraction happens in a staging directory
  inside the workspace root, so a bad bundle leaves no half-written
  workspace behind.
* ``google-token.json`` — the owner's OAuth token — is written with
  0600 permissions; every other file gets the default.
* Nothing about the bundle is ever logged: no contents, no file
  contents, no URL, no token. Log lines state only what happened.
* A failure never raises into the worker's startup path. The caller
  gets a status string (see :func:`maybe_seed_workspace`); the worker
  then tries to open the workspace exactly as it would have anyway,
  and WP22's fail-loudly load reports a workspace that is not there.

Sample mode (no ``MWP_WORKSPACE_DIR``) never reaches this module.
"""
from __future__ import annotations

import hashlib
import io
import logging
import os
import shutil
import tarfile
import tempfile
import urllib.request
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Mapping

logger = logging.getLogger("mwp_voice.workspace_seed")

SEED_URL_ENV = "MWP_SEED_URL"
SEED_TOKEN_ENV = "MWP_SEED_TOKEN"
SEED_SHA256_ENV = "MWP_SEED_SHA256"

# The file whose presence marks a real workspace (WP22's layout), and
# the one file in the bundle that is a credential on disk.
WORKSPACE_MARKER = "company.yaml"
TOKEN_FILE_NAME = "google-token.json"
TOKEN_FILE_MODE = 0o600

STATUS_PRESENT = "present"
STATUS_UNCONFIGURED = "unconfigured"
STATUS_SEEDED = "seeded"
STATUS_FAILED = "failed"

_DOWNLOAD_TIMEOUT_SECONDS = 60

# An opener takes a urllib Request and returns a readable response.
# Tests pass a stub; production uses urllib.request.urlopen.
Opener = Callable[[urllib.request.Request], Any]


def _download(url: str, token: str, opener: Opener | None) -> bytes:
    """Fetch the bundle bytes. The URL and token are never logged."""
    request = urllib.request.Request(url)
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    if opener is None:
        with urllib.request.urlopen(
            request, timeout=_DOWNLOAD_TIMEOUT_SECONDS
        ) as response:
            return response.read()
    with opener(request) as response:
        return response.read()


def _check_member(member: tarfile.TarInfo) -> None:
    """Refuse anything but a plainly-placed file or directory.

    Absolute paths and ``..`` traversal would write outside the
    workspace root; links and devices are not workspace files at all.
    Raises ValueError on the first unsafe member, before any member of
    the bundle is extracted.
    """
    if not (member.isfile() or member.isdir()):
        raise ValueError(f"seed member is not a file or directory: {member.name!r}")
    path = PurePosixPath(member.name)
    if path.is_absolute() or ".." in path.parts:
        raise ValueError(f"seed member path escapes the workspace: {member.name!r}")


def _extract(bundle: bytes, root: Path) -> None:
    """Extract a validated bundle into root, via a staging directory.

    The whole member list is checked before the first byte is written,
    and files land in a staging directory inside root and are moved
    into place only once every member extracted cleanly — a refused or
    broken bundle leaves the workspace exactly as empty as it was.
    """
    staging = Path(tempfile.mkdtemp(prefix=".seed-staging-", dir=root))
    try:
        with tarfile.open(fileobj=io.BytesIO(bundle), mode="r:gz") as tar:
            members = tar.getmembers()
            for member in members:
                _check_member(member)
            for member in members:
                target = staging / member.name
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                source = tar.extractfile(member)
                if source is None:
                    raise ValueError(f"seed member has no content: {member.name!r}")
                target.write_bytes(source.read())
                if PurePosixPath(member.name).name == TOKEN_FILE_NAME:
                    os.chmod(target, TOKEN_FILE_MODE)
        for entry in sorted(staging.iterdir()):
            shutil.move(str(entry), str(root / entry.name))
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    (root / ".audit").mkdir(parents=True, exist_ok=True)


def maybe_seed_workspace(
    root: str | Path,
    env: Mapping[str, str] | None = None,
    *,
    opener: Opener | None = None,
) -> str:
    """Seed the workspace at ``root`` from the one-time URL, if needed.

    Returns one of:

    * ``"present"`` — ``company.yaml`` already exists at the root; no
      download was attempted and nothing was touched.
    * ``"unconfigured"`` — no workspace there yet, but ``MWP_SEED_URL``
      is unset, so there is nothing to fetch.
    * ``"seeded"`` — the bundle was downloaded, verified against
      ``MWP_SEED_SHA256`` when set, and extracted into the root.
    * ``"failed"`` — anything went wrong (network, hash mismatch,
      unsafe or unreadable bundle). The reason class is logged; the
      failure never raises, so worker startup continues to its normal
      workspace load, which reports a missing workspace in its own
      words (WP22).
    """
    env = os.environ if env is None else env
    root = Path(root)
    try:
        if (root / WORKSPACE_MARKER).exists():
            return STATUS_PRESENT
        url = (env.get(SEED_URL_ENV) or "").strip()
        if not url:
            return STATUS_UNCONFIGURED
        bundle = _download(url, (env.get(SEED_TOKEN_ENV) or "").strip(), opener)
        expected = (env.get(SEED_SHA256_ENV) or "").strip().lower()
        if expected:
            actual = hashlib.sha256(bundle).hexdigest()
            if actual != expected:
                logger.error(
                    "workspace seed: bundle hash mismatch; nothing written"
                )
                return STATUS_FAILED
        root.mkdir(parents=True, exist_ok=True)
        _extract(bundle, root)
        logger.info("workspace seed: workspace seeded at %s", root)
        return STATUS_SEEDED
    except Exception as exc:
        # Only the exception's class is logged: a network error's
        # message can carry the one-time URL, and no bundle or file
        # content may ever reach a log line.
        logger.error("workspace seed: failed (%s)", type(exc).__name__)
        return STATUS_FAILED
