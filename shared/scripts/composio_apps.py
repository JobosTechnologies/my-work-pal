#!/usr/bin/env python3
"""WP79a: the owner connects their own apps (Outlook, QuickBooks, HubSpot).

Composio is the long-term home for the apps an owner connects beyond
Google (owner decision 2026-12-04, docs/PARITY-PLAN-2026-12.md, Phase C).
Each app is one Composio connected account per business, made from the
app's own auth config (ours where we have a registered app, so the
owner's screen says "My Work Pal").

The connect road is WP78b's, per app: a Connect Link with a nonce in the
return address, then on return the attempt, the nonce, and Composio's own
record (ACTIVE, this business, this app's toolkit) are all checked before
the record is saved. Disconnect removes the account at Composio first.

What WorkPal may do with a connection is in ``composio_reads``: a
reviewed list of read tools per app. Nothing else is ever run.

The record lives in the business's workspace,
``connected-apps/<app>.json`` (0600). It holds no token: only the
connected account id. ``COMPOSIO_API_KEY`` is read on the worker only and
never logged. Off unless ``MWP_COMPOSIO_APPS=1``.
"""
from __future__ import annotations

import json
import logging
import os
import secrets
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

from composio_bridge import (  # noqa: E402
    KEY_ENV,
    ComposioClient,
    ComposioError,
    _account_toolkit,
    _account_user,
    _ID,
    _write_private,
)

logger = logging.getLogger(__name__)

FLAG = "MWP_COMPOSIO_APPS"
RECORD_KIND = "composio_app"
RECORD_DIR = "connected-apps"
ATTEMPT_TTL_SECONDS = 15 * 60


@dataclass(frozen=True)
class App:
    key: str            # our name for it, as in the app's cards
    toolkit: str        # Composio's toolkit slug
    label: str          # what the owner calls it
    auth_env: str       # env holding this app's Composio auth config id

    @property
    def own_app_env(self) -> str:
        """Set to 1 by the operator only after checking that this app's
        auth config is built on our own registered app, so the app's
        screen names WorkPal. Never inferred: the code can't check it."""
        return f"MWP_COMPOSIO_OWN_APP_{self.key.upper()}"


# An app is listed here only together with its reads (composio_reads):
# connecting an app WorkPal can't yet read from would promise nothing.
APPS: dict[str, App] = {
    "quickbooks": App("quickbooks", "quickbooks", "QuickBooks", "MWP_COMPOSIO_AUTH_QUICKBOOKS"),
    "hubspot": App("hubspot", "hubspot", "HubSpot", "MWP_COMPOSIO_AUTH_HUBSPOT"),
    "outlook": App("outlook", "outlook", "Outlook", "MWP_COMPOSIO_AUTH_OUTLOOK"),
    # WP79d-2a: bookings, read only (cancel and links are WP79d-2b).
    "calendly": App("calendly", "calendly", "Calendly", "MWP_COMPOSIO_AUTH_CALENDLY"),
}


def enabled(env: Mapping[str, str] | None = None) -> bool:
    return str((env if env is not None else os.environ).get(FLAG, "")).strip() == "1"


def app_for(key: Any) -> App:
    app = APPS.get(str(key or "").strip().lower())
    if app is None:
        raise ComposioError("That app can't be connected here.")
    return app


def _auth_config(app: App, env: Mapping[str, str]) -> str:
    return str(env.get(app.auth_env, "") or "").strip()


_BAD_ID_LOGGED: set[str] = set()


def app_on(app: App, env: Mapping[str, str] | None = None) -> bool:
    """WP79a-3: is this app on here? The apps flag and this app's own auth
    config id. Unsetting one app's variable switches that app off for every
    business on this service, reads and changes alike; owners stay
    connected and nothing needs reconnecting when it is set again. Not
    ``available`` (that also needs the API key, which the web doesn't hold)."""
    env = os.environ if env is None else env
    if not enabled(env):
        return False
    value = _auth_config(app, env)
    if value and not _ID.match(value) and app.auth_env not in _BAD_ID_LOGGED:
        _BAD_ID_LOGGED.add(app.auth_env)
        logger.warning("connected apps: %s is set but not a valid id, so %s is off",
                       app.auth_env, app.label)
    return bool(_ID.match(value))


def live_record(root: Path, app: App, env: Mapping[str, str] | None = None) -> dict[str, Any] | None:
    """This business's connection, only while the app is on (WP79a-3).
    Every Composio call for a business goes through this, never
    ``read_record`` (which status and disconnect use, on or off)."""
    return read_record(root, app) if app_on(app, env) else None


def off_but_connected(root: Path, env: Mapping[str, str] | None = None) -> list[str]:
    """Apps this business has connected that are off on this service (names only)."""
    return [a.key for a in APPS.values()
            if read_record(root, a) is not None and not app_on(a, env)]


def available(app: App, env: Mapping[str, str] | None = None) -> bool:
    """Can an owner connect this app on this service right now?"""
    env = os.environ if env is None else env
    return (enabled(env) and bool(str(env.get(KEY_ENV, "") or "").strip())
            and bool(_ID.match(_auth_config(app, env))))


def record_path(root: Path, app: App) -> Path:
    return Path(root) / RECORD_DIR / f"{app.key}.json"


def _attempt_path(root: Path, app: App) -> Path:
    return Path(root) / RECORD_DIR / f".{app.key}-attempt.json"


def read_record(root: Path, app: App) -> dict[str, Any] | None:
    try:
        record = json.loads(record_path(root, app).read_text(encoding="utf-8"))
    except Exception:
        return None
    if (not isinstance(record, Mapping) or record.get("kind") != RECORD_KIND
            or record.get("app") != app.key
            or not _ID.match(str(record.get("connected_account_id") or ""))):
        return None
    return dict(record)


def start_connection(root: Path, app_key: str, business_id: str, callback_url: str,
                     env: Mapping[str, str] | None = None, http: Any = None,
                     now: float | None = None) -> dict[str, Any]:
    """A Connect Link for one app, with the attempt remembered."""
    env = os.environ if env is None else env
    app = app_for(app_key)
    if not enabled(env):
        raise ComposioError("Connecting apps is switched off.")
    auth_config = _auth_config(app, env)
    if not _ID.match(auth_config):
        raise ComposioError(f"{app.auth_env} is not set on this service.")
    if not _ID.match(str(business_id or "")):
        raise ComposioError("That is not a business id.")
    if not str(callback_url or "").startswith("https://"):
        raise ComposioError("The return address must be https.")
    from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

    nonce = secrets.token_urlsafe(24)
    parts = urlsplit(callback_url)
    query = [(k, v) for k, v in parse_qsl(parts.query) if k not in ("state", "app")]
    query += [("app", app.key), ("state", nonce)]
    callback = urlunsplit(parts._replace(query=urlencode(query)))
    link = ComposioClient.from_env(env, http=http).create_link(auth_config, business_id, callback)
    _write_private(_attempt_path(root, app), {
        "app": app.key,
        "connected_account_id": link["connected_account_id"],
        "user_id": business_id,
        "nonce": nonce,
        "created": float(now if now is not None else time.time()),
    })
    return {"redirect_url": link["redirect_url"], "state": nonce}


def finish_connection(root: Path, app_key: str, business_id: str,
                      connected_account_id: str, state: str,
                      env: Mapping[str, str] | None = None, http: Any = None,
                      now: float | None = None) -> dict[str, Any]:
    """Check the return against the attempt and Composio, then save.

    The return's own parameters prove nothing: the id must match the
    attempt this worker started, the state its nonce, and Composio must
    report the account ACTIVE, for this business, on this app's toolkit.
    """
    env = os.environ if env is None else env
    app = app_for(app_key)
    if not enabled(env):
        raise ComposioError("Connecting apps is switched off.")
    attempt_path = _attempt_path(root, app)
    try:
        attempt = json.loads(attempt_path.read_text(encoding="utf-8"))
        created = float(attempt.get("created") or 0)
    except Exception:
        raise ComposioError(f"No {app.label} connection was started here.") from None
    clock = float(now if now is not None else time.time())
    if clock - created > ATTEMPT_TTL_SECONDS:
        attempt_path.unlink(missing_ok=True)
        raise ComposioError(f"That {app.label} connection attempt expired. Start again.")
    if not secrets.compare_digest(str(state or ""), str(attempt.get("nonce") or "")):
        raise ComposioError("That return does not match the connection started here.")
    if str(attempt.get("app") or "") != app.key:
        raise ComposioError("That return is for a different app.")
    if str(connected_account_id or "") != str(attempt.get("connected_account_id") or ""):
        raise ComposioError("That return names a different connection.")
    if str(attempt.get("user_id") or "") != str(business_id or ""):
        raise ComposioError("That connection belongs to another business.")
    client = ComposioClient.from_env(env, http=http)
    account = client.get_account(connected_account_id)
    status = str(account.get("status") or "").upper()
    if status != "ACTIVE":
        raise ComposioError(f"{app.label} did not finish connecting (status {status or 'unknown'}).")
    if _account_user(account) != business_id:
        raise ComposioError("That connection belongs to another business.")
    if _account_toolkit(account).lower() != app.toolkit:
        raise ComposioError(f"That connection is not the {app.label} one.")
    previous = read_record(root, app)
    _write_private(record_path(root, app), {
        "kind": RECORD_KIND,
        "app": app.key,
        "toolkit": app.toolkit,
        "connected_account_id": connected_account_id,
        "user_id": business_id,
        "connected_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(clock)),
    })
    attempt_path.unlink(missing_ok=True)
    old_id = str((previous or {}).get("connected_account_id") or "")
    if old_id and old_id != connected_account_id:
        # A reconnect: the earlier grant is removed, so Disconnect can
        # always reach everything WorkPal holds for this app.
        try:
            client.delete_account(old_id)
        except Exception:  # noqa: BLE001 - the new record is saved either way
            logger.warning("composio apps: the earlier %s account was not removed", app.key)
    return {"connected": True, "app": app.key}


def status(root: Path, env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """What the app shows, per app. Never ids."""
    env = os.environ if env is None else env
    on = enabled(env)
    import app_switches
    import composio_writes  # WP79b; imported here, it imports this module

    writes_on = composio_writes.apps_on(env)
    owner_layer = app_switches.enabled(env)
    kinds = composio_writes.switches(root, env) if owner_layer else {}
    apps = {}
    for app in APPS.values():
        connected = read_record(root, app) is not None
        apps[app.key] = {
            "available": available(app, env),
            "connected": connected,
            # WP79a-3: off for everyone here (the flag, or this app's own variable).
            "paused": connected and not (on and app_on(app, env)),
            # Whose name the app's own screen shows (see App.own_app_env).
            "own_app": str(env.get(app.own_app_env, "")).strip() == "1",
            # WP79b: whether changes in this app are switched on (with
            # WP79g, the owner's own choice counts too).
            "writes": (app.key in writes_on and app_on(app, env)
                       and app_switches.owner_on(root, app.key, env)),
            # WP79b-2 / WP79d-1a: new records (HubSpot notes, tasks,
            # contacts, deals; QuickBooks invoices and payments).
            "records": composio_writes.records_on(app.key, env, root),
        }
        if owner_layer:
            # WP79g: each kind of change, for the owner's Settings.
            apps[app.key]["switches"] = kinds.get(app.key, [])
    return {"apps": apps}


def remove_connection(root: Path, app_key: str, env: Mapping[str, str] | None = None,
                      http: Any = None) -> dict[str, Any]:
    """Disconnect: the account at Composio first, then the record.

    Works with the flag off: disconnecting must always be possible."""
    app = app_for(app_key)
    record = read_record(root, app)
    if record is None:
        record_path(root, app).unlink(missing_ok=True)
        return {"removed": False, "reason": "no_connection"}
    ComposioClient.from_env(env, http=http).delete_account(str(record["connected_account_id"]))
    record_path(root, app).unlink(missing_ok=True)
    return {"removed": True, "app": app.key}


def connected_account(root: Path, app: App) -> str | None:
    record = read_record(root, app)
    return str(record["connected_account_id"]) if record else None
