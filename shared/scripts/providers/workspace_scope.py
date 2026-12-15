"""Which business a Google helper acts for (WP84b/WP84d).

One worker can serve several businesses (MWP_MULTI_BUSINESS=1). The
worker's own settings (MWP_GOOGLE_TOKEN_PATH, MWP_CONNECTIONS_CONFIG, the
service-account key in GOOGLE_SERVICE_ACCOUNT_JSON / _PATH) belong to the
business it serves (MWP_WORKSPACE_DIR). These helpers tell a client
whether its own config is that business, so another business never acts
with the served business's Google access.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Mapping


def workspace_root(config: Any) -> Path | None:
    """paths.project_root of this config, as the app reads it."""
    paths = config.get("paths") if isinstance(config, Mapping) else None
    raw = paths.get("project_root") if isinstance(paths, Mapping) else None
    if not isinstance(raw, str) or not raw.strip():
        return None
    path = Path(raw.strip()).expanduser()
    if not path.is_absolute():
        source = getattr(config, "source_path", None)
        if not isinstance(source, Path):
            return None
        path = source.parent / path
    return path


def is_served_workspace(root: Path | None) -> bool:
    """False only for a workspace that is plainly not the one this worker
    serves. Only with several businesses on the worker
    (MWP_MULTI_BUSINESS=1): a single-business worker, or no root, or no
    served workspace named, keeps the old rule, so the pilot can never
    lose its own access over how its path is written."""
    if (os.environ.get("MWP_MULTI_BUSINESS") or "").strip() != "1":
        return True
    served = (os.environ.get("MWP_WORKSPACE_DIR") or "").strip()
    if root is None or not served:
        return True
    try:
        root_r = Path(root).resolve()
        if root_r == Path(served).expanduser().resolve():
            return True
        # The worker's own sign-in file lives inside this workspace: it is
        # this business's, whatever its config calls the root.
        token = (os.environ.get("MWP_GOOGLE_TOKEN_PATH") or "").strip()
        if token and "{root}" not in token:
            return Path(token).expanduser().resolve().is_relative_to(root_r)
        return False
    except Exception:  # noqa: BLE001 - unsure: treat as not served
        return False


def multi_business_on() -> bool:
    return (os.environ.get("MWP_MULTI_BUSINESS") or "").strip() == "1"


def served_dir() -> Path | None:
    raw = (os.environ.get("MWP_WORKSPACE_DIR") or "").strip()
    return Path(raw).expanduser() if raw else None


def inside(root: Path, path: str) -> bool:
    """Whether ``path`` resolves inside ``root``."""
    try:
        return Path(path).expanduser().resolve().is_relative_to(Path(root).resolve())
    except Exception:  # noqa: BLE001 - unsure: not inside
        return False
