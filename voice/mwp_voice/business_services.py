"""WP82a-2: the worker serves each business from its own workspace.

Before WP82 the worker's API answered every request from the one
workspace it serves (the pilot, ``MWP_WORKSPACE_DIR``), and tenant
isolation rested entirely on the web letting only the pilot through.
This module picks the right ``WorkspaceApiService`` for each request.

Rules (WP82 plan, security review 2026-12-13):

* ``MWP_MULTI_BUSINESS=1`` turns it on, and only together with
  ``MWP_PILOT_BUSINESS_ID`` (the id of the business this worker serves)
  and ``MWP_BUSINESS_REGISTRY``. Set without them, it stays off and says
  so once in the log.
* Off: a request without ``X-MWP-Business-Id`` is the served business,
  exactly as before. A header naming any other business is refused (404
  ``unknown_business``); there is nothing else to serve.
* On: every business-scoped request must name its business (400
  ``business_required`` otherwise). The served business's id is the
  served service; any other id is looked up in the registry and gets its
  own service over its own workspace. Unknown is 404. Never a fallback to
  the served workspace.
* A non-served business's service sees an environment with the served
  business's own settings removed (its PIN hash override, workspace dir
  and names), so the pilot's PIN never judges another business and the
  pilot's names never reach it. Its PIN is its own workspace's.
"""
from __future__ import annotations

import logging
import os
import threading
from pathlib import Path
from typing import Any, Callable, Mapping

logger = logging.getLogger(__name__)

FLAG = "MWP_MULTI_BUSINESS"
SERVED_ID_VAR = "MWP_PILOT_BUSINESS_ID"
HEADER = "X-MWP-Business-Id"

# The served business's own settings: never visible to another business.
SERVED_ONLY_VARS = (
    "MWP_OWNER_PIN_HASH",
    "MWP_WORKSPACE_DIR",
    "MWP_BUSINESS_NAME",
    "MWP_OWNER_NAME",
    "MWP_ASSISTANT_NAME",
    "MWP_OWNER_PHONE",
    "MWP_VOICE",
    "MWP_TTS_VOICE",
    "MWP_TTS_MODEL",  # WP85: it can carry the pilot's voice ("model:voice")
    "MWP_GOOGLE_TOKEN_PATH",
    "MWP_CALL_LOG_PATH",
    # WP84d: the service-account key carries the served business's
    # domain-wide delegation.
    "GOOGLE_SERVICE_ACCOUNT_JSON",
    "GOOGLE_SERVICE_ACCOUNT_PATH",
)


def flag_on(env: Mapping[str, str] | None = None) -> bool:
    env = os.environ if env is None else env
    return str(env.get(FLAG, "")).strip() == "1"


def env_for_other_business(env: Mapping[str, str]) -> dict[str, str]:
    """The environment a non-served business's service sees."""
    return {k: v for k, v in env.items() if k not in SERVED_ONLY_VARS}


def _same_dir(a: Any, b: Any) -> bool:
    try:
        return Path(a).resolve() == Path(b).resolve()
    except Exception:  # noqa: BLE001 - unsure means not the same
        return False


ServiceFactory = Callable[[Any, Mapping[str, str]], Any]   # (registry record, env) -> service


class BusinessServices:
    """One service per business, chosen per request. Thread-safe."""

    def __init__(
        self,
        served: Any,
        *,
        env: Mapping[str, str] | None = None,
        registry: Any = None,
        factory: ServiceFactory | None = None,
    ) -> None:
        self.served = served
        self._env = dict(os.environ if env is None else env)
        self.served_id = str(self._env.get(SERVED_ID_VAR, "") or "").strip()
        self._registry = registry
        self._factory = factory
        self._cache: dict[str, Any] = {}
        self._lock = threading.Lock()
        wanted = flag_on(self._env)
        self.enabled = bool(wanted and self.served_id and self._registry is not None
                            and self._factory is not None)
        if wanted and not self.enabled:
            logger.warning(
                "workspace api: %s is set but %s or the business registry is missing; "
                "serving one business only", FLAG, SERVED_ID_VAR)
        # The served id is trusted only when the registry says it is this
        # worker's own workspace; otherwise a header naming it would answer
        # another business from this workspace. Untrusted: on stays off, and
        # off accepts no header at all.
        self.served_verified = bool(self.served_id and self._registry is not None
                                    and self._served_id_is_ours())
        if self.served_id and self._registry is not None and not self.served_verified:
            logger.warning(
                "workspace api: %s does not name this worker's own workspace in the "
                "business registry; serving one business only", SERVED_ID_VAR)
        if self.enabled and not self.served_verified:
            self.enabled = False

    def _served_id_is_ours(self) -> bool:
        try:
            record = self._registry.by_id(self.served_id)
        except Exception:  # noqa: BLE001 - unsure means no
            return False
        return bool(record is not None and getattr(record, "workspace_root", "")
                    and _same_dir(record.workspace_root, self.served.root))

    def for_request(self, named: str | None) -> tuple[Any, int, dict[str, Any]]:
        """(service, 0, {}) or (None, status, error) for a business-scoped request."""
        named = (named or "").strip()
        if not self.enabled:
            if not named or (self.served_verified and named == self.served_id):
                return self.served, 0, {}
            return None, 404, {"error": "unknown_business"}
        if not named:
            return None, 400, {"error": "business_required"}
        if named == self.served_id:
            return self.served, 0, {}
        with self._lock:
            cached = self._cache.get(named)
            if cached is not None:
                return cached, 0, {}
            try:
                record = self._registry.by_id(named)
            except Exception:  # noqa: BLE001 - an unreadable registry serves nobody
                logger.warning("workspace api: registry lookup failed", exc_info=True)
                return None, 503, {"error": "registry_unavailable"}
            if record is None or not getattr(record, "workspace_root", ""):
                return None, 404, {"error": "unknown_business"}
            if _same_dir(record.workspace_root, self.served.root):
                # Another id over the served workspace: never a second
                # service (two locks, two bridges) on the same files.
                return None, 404, {"error": "unknown_business"}
            try:
                service = self._factory(record, env_for_other_business(self._env))
            except Exception:  # noqa: BLE001 - fail closed, never the pilot
                logger.exception("workspace api: business workspace failed to open")
                return None, 503, {"error": "business_unavailable"}
            self._cache[named] = service
            return service, 0, {}


def production_factory(provisioner: Any) -> ServiceFactory:
    """Builds a business's service over the worker's per-business bridge."""

    def build(record: Any, env: Mapping[str, str]) -> Any:
        from .livekit_worker import _bridge_for_business
        from .voice_config import resolve_workspace_pin_hash
        from .workspace_api import WorkspaceApiService

        bridge = _bridge_for_business(record)
        pin_hash = resolve_workspace_pin_hash(bridge.config)
        return WorkspaceApiService(
            bridge,
            pin_configured=pin_hash is not None,
            pin_hash=pin_hash,
            provisioner=provisioner,
            env=env,
        )

    return build
