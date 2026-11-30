#!/usr/bin/env python3
"""Zoom cloud recordings — the config-gated seam (WP34).

Zoom is the one meeting platform whose recordings do NOT land in a
place the worker already reads: Meet transcripts arrive in Drive,
Teams recordings in OneDrive/SharePoint, but Zoom cloud recordings
live behind Zoom's own API, behind a Server-to-Server OAuth app the
owner has not created. WP34 therefore wires the SEAM, not an
integration:

* The provider config declares what a Zoom connection would supply —
  a ``connections.zoom`` section (see
  ``shared/config/connections.google.yaml.example``): the Zoom
  account id, and the OAuth app's client id / secret named by
  environment variable, never by value.
* This client reads that section and reports its state honestly.
  ``configured()`` is True only when the section names an account id
  AND both credential env vars are set in the process environment.
* ``list_transcripts()`` yields nothing — when unconfigured because
  there is nothing to read, and (for now) when configured because no
  Zoom API client exists behind the seam yet. ``status()`` says which
  of those two it is, in plain words, so the intake and any future
  health check never mistake the seam for a connection.

Nothing here fabricates a recording, a transcript, or a success.
"""
from __future__ import annotations

import os
from datetime import datetime
from typing import Any, Mapping

PROVIDER_NAME = "zoom"


def zoom_config(config: Any) -> dict[str, Any]:
    """The ``connections.zoom`` section of a config mapping ({} if absent)."""
    if not isinstance(config, Mapping):
        return {}
    connections = config.get("connections")
    if not isinstance(connections, Mapping):
        return {}
    zoom = connections.get("zoom")
    return dict(zoom) if isinstance(zoom, Mapping) else {}


class ZoomRecordingsClient:
    """Reports the Zoom seam's state; yields no transcripts yet."""

    provider_name = PROVIDER_NAME

    def __init__(self, config: Any, env: Mapping[str, str] | None = None) -> None:
        self._section = zoom_config(config)
        self._env = os.environ if env is None else env

    # -- state -----------------------------------------------------------

    def _missing(self) -> list[str]:
        """What stands between this config and a configured seam."""
        missing: list[str] = []
        if not str(self._section.get("account_id") or "").strip():
            missing.append("connections.zoom.account_id is not set")
        for key in ("client_id_env", "client_secret_env"):
            env_name = str(self._section.get(key) or "").strip()
            if not env_name:
                missing.append(f"connections.zoom.{key} does not name an env var")
            elif not str(self._env.get(env_name) or "").strip():
                missing.append(f"env var {env_name} (connections.zoom.{key}) is not set")
        return missing

    def configured(self) -> bool:
        """True when the config declares a complete Zoom connection."""
        return not self._missing()

    def status(self) -> dict[str, Any]:
        """Honest state: never 'connected' — the API client is not built."""
        missing = self._missing()
        if missing:
            return {
                "connected": False,
                "configured": False,
                "reason": "Zoom is not connected: " + "; ".join(missing) + ".",
            }
        return {
            "connected": False,
            "configured": True,
            "reason": (
                "Zoom connection is declared in config, but no Zoom API "
                "client is built behind this seam yet (WP34) — recordings "
                "are not being read."
            ),
        }

    # -- the intake's third source ----------------------------------------

    def list_transcripts(
        self,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> list[dict[str, Any]]:
        """Transcript candidates from Zoom cloud recordings: none yet.

        The intake calls this exactly like its other sources; an empty
        list is the truthful answer both while unconfigured and while
        the API client behind the seam is unbuilt.
        """
        return []
