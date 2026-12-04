#!/usr/bin/env python3
"""WP78: the Composio bridge for Google data (a launch bridge, not a home).

Login stays on WorkPal's own Google app. The owner's Gmail, Calendar and
Drive data connection is held by Composio's Google-verified app until
our own verification (and CASA) lands; then owners reconnect to our app
and Composio leaves the data path (docs/PARITY-PLAN-2026-12.md,
"Connections: login and Google data are split").

What Composio does here, and nothing more:

* **Holds the connection.** One ``googlesuper`` connected account per
  business (one consent covers Gmail, Calendar, Drive, Sheets, Docs).
  Composio's ``user_id`` is the business id.
* **Carries the calls.** ``ComposioGoogleApi`` has the same ``request``,
  ``raw`` and ``require_scopes`` surface as google_api.GoogleApi, and
  sends each call through Composio's proxy with the business's
  connected account. The proxy returns Google's own status and body, so
  every read, write, shape, error mapping, guard, approval and audit in
  WorkPal stays exactly as it is. No Composio "tool" is ever run.

The business's record lives in its own ``google-token.json`` slot:
``{"kind": "composio", "connected_account_id", "user_id", "scope", ...}``.
It holds no Google token. Overwriting it with a real token record (our
own app, after verification) is the whole exit.

The API key is read from ``COMPOSIO_API_KEY`` on the worker only. It is
never logged, never returned, and never part of an error message.
Off unless ``MWP_COMPOSIO_GOOGLE=1``.
"""
from __future__ import annotations

import base64
import logging
import os
import re
import secrets
import sys
import time
from pathlib import Path
from typing import Any, Callable, Mapping

logger = logging.getLogger(__name__)

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

from google_api import GoogleApiError  # noqa: E402

FLAG = "MWP_COMPOSIO_GOOGLE"
KEY_ENV = "COMPOSIO_API_KEY"
AUTH_CONFIG_ENV = "MWP_COMPOSIO_GOOGLE_AUTH_CONFIG"
BASE_URL = "https://backend.composio.dev/api/v3.1"
RECORD_KIND = "composio"
TOOLKIT = "googlesuper"
ATTEMPT_FILE = "composio-connect-attempt.json"
ATTEMPT_TTL_SECONDS = 15 * 60

# Gmail's API is also served at www.googleapis.com/gmail/v1 (Google's
# own discovery root). Composio's proxy requires the connected
# account's own domain, so Gmail calls use the shared host.
_HOST_MAP = (
    ("https://gmail.googleapis.com/gmail/v1/", "https://www.googleapis.com/gmail/v1/"),
)

_ID = re.compile(r"^[A-Za-z0-9_-]{3,128}$")

# Tests swap in fakes here; production uses google_api's JSON transport
# and a raw-bytes fetch (a downloaded file is never JSON-parsed).
_default_http: Any = None
_default_fetch: Callable[[str, int], tuple[int, bytes]] | None = None


def _requests_fetch(url: str, timeout: int) -> tuple[int, bytes]:
    import requests

    resp = requests.get(url, timeout=timeout)
    return resp.status_code, resp.content


class ComposioError(GoogleApiError):
    """A Composio failure. The message is safe to log: never the key.

    A GoogleApiError, so google_api.main reports it as a plain error
    (exit 1) instead of a traceback."""


def enabled(env: Mapping[str, str] | None = None) -> bool:
    return str((env if env is not None else os.environ).get(FLAG, "")).strip() == "1"


def is_record(record: Any) -> bool:
    return isinstance(record, Mapping) and record.get("kind") == RECORD_KIND


def _scrub(text: Any, key: str = "") -> str:
    clean = str(text or "")
    if key:
        clean = clean.replace(key, "[key]")
    return clean[:300]


def _describe(status: int, payload: Any, key: str = "") -> str:
    detail = ""
    if isinstance(payload, Mapping):
        err = payload.get("error")
        if isinstance(err, Mapping):
            detail = str(err.get("message") or err.get("slug") or "")
        elif err:
            detail = str(err)
        elif payload.get("message"):
            detail = str(payload.get("message"))
    return f"Composio answered {status}" + (f": {_scrub(detail, key)}" if detail else "")


# ─── The REST client (worker only) ────────────────────────────────────


class ComposioClient:
    """Composio's v3.1 REST API, the four calls the bridge needs."""

    def __init__(self, api_key: str, http: Any = None, base_url: str = BASE_URL) -> None:
        if not str(api_key or "").strip():
            raise ComposioError(f"{KEY_ENV} is not set on this service.")
        self._key = str(api_key).strip()
        if http is None:
            http = _default_http
        if http is None:
            from google_api import HttpClient

            http = HttpClient()
        self._http = http
        self._base = base_url.rstrip("/")

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None, http: Any = None) -> "ComposioClient":
        env = os.environ if env is None else env
        return cls(str(env.get(KEY_ENV, "") or ""), http=http)

    def _call(self, method: str, path: str, *, json_body: Mapping[str, Any] | None = None,
              timeout: int = 45) -> tuple[int, Any]:
        try:
            return self._http.request(
                method, f"{self._base}{path}", json_body=json_body,
                headers={"x-api-key": self._key, "Content-Type": "application/json"},
                timeout=timeout,
            )
        except Exception as exc:  # noqa: BLE001 - never echo request details
            raise ComposioError(
                f"Composio could not be reached ({type(exc).__name__})."
            ) from None

    def create_link(self, auth_config_id: str, user_id: str, callback_url: str) -> dict[str, Any]:
        status, payload = self._call("POST", "/connected_accounts/link", json_body={
            "auth_config_id": auth_config_id,
            "user_id": user_id,
            "callback_url": callback_url,
        })
        if status not in (200, 201) or not isinstance(payload, Mapping):
            raise ComposioError(_describe(status, payload, self._key))
        redirect = str(payload.get("redirect_url") or "")
        account = str(payload.get("connected_account_id") or "")
        if not redirect.startswith("https://") or not _ID.match(account):
            raise ComposioError("Composio's link answer had no usable redirect or account id.")
        return {"redirect_url": redirect, "connected_account_id": account,
                "expires_at": str(payload.get("expires_at") or "")}

    def get_account(self, connected_account_id: str) -> dict[str, Any]:
        if not _ID.match(str(connected_account_id or "")):
            raise ComposioError("That is not a connected account id.")
        status, payload = self._call("GET", f"/connected_accounts/{connected_account_id}")
        if status != 200 or not isinstance(payload, Mapping):
            raise ComposioError(_describe(status, payload, self._key))
        return dict(payload)

    def delete_account(self, connected_account_id: str) -> bool:
        """Remove the connection at Composio. True when it is gone."""
        if not _ID.match(str(connected_account_id or "")):
            raise ComposioError("That is not a connected account id.")
        status, payload = self._call("DELETE", f"/connected_accounts/{connected_account_id}")
        if status in (200, 202, 204, 404):
            return True
        raise ComposioError(_describe(status, payload, self._key))

    def proxy(self, connected_account_id: str, method: str, endpoint: str, *,
              params: Mapping[str, Any] | None = None,
              body: Mapping[str, Any] | None = None,
              binary_body: Mapping[str, Any] | None = None,
              timeout: int = 45) -> dict[str, Any]:
        """One Google call through Composio. Returns Google's status and body.

        Composio-level failures raise google_api's errors, so callers
        see the same NOT_AUTHENTICATED / plain-error contract as the
        direct path.
        """
        from google_api import NotAuthenticatedError

        request: dict[str, Any] = {
            "endpoint": endpoint,
            "method": method.upper(),
            "connected_account_id": connected_account_id,
        }
        parameters = _query_parameters(params)
        if parameters:
            request["parameters"] = parameters
        if body is not None:
            request["body"] = dict(body)
        if binary_body is not None:
            request["binary_body"] = dict(binary_body)
        status, payload = self._call("POST", "/tools/execute/proxy", json_body=request,
                                     timeout=timeout)
        if status == 404:
            # A missing route or account: ours to check first. Never
            # tell an owner to reconnect for what may be our outage.
            raise GoogleApiError(
                "Composio could not find that connection or route; WorkPal "
                "support checks it. " + _describe(status, payload, self._key)
            )
        if status == 422:
            # The connected account is not active: only a reconnect
            # fixes it, exactly like a dead token.
            raise NotAuthenticatedError(
                "NOT_AUTHENTICATED: the Google connection Composio holds for "
                "this business is not active; the owner reconnects Google. "
                + _describe(status, payload, self._key)
            )
        if status in (401, 403):
            raise GoogleApiError(
                "WorkPal's Composio key was refused; this is ours to fix, not "
                "the owner's. " + _describe(status, payload, self._key)
            )
        if status in (402, 429):
            raise GoogleApiError(
                "Composio's usage limit was reached; try again later. "
                + _describe(status, payload, self._key)
            )
        if status != 200 or not isinstance(payload, Mapping):
            raise GoogleApiError(_describe(status, payload, self._key))
        upstream = payload.get("status")
        try:
            upstream_status = int(upstream)
        except (TypeError, ValueError):
            raise GoogleApiError("Composio's proxy answer had no Google status.") from None
        return {"status": upstream_status, "data": payload.get("data"),
                "binary_data": payload.get("binary_data")}

    def execute_tool(self, tool_slug: str, connected_account_id: str, user_id: str,
                     arguments: Mapping[str, Any], version: str,
                     timeout: int = 30) -> Any:
        """WP79a: run one Composio tool; returns its ``data``.

        Only ``composio_reads`` calls this, with a slug and a pinned
        version from its reviewed list. Failures raise ComposioError
        with a kind-like prefix and never the key."""
        if not re.match(r"^[A-Z0-9_]{3,128}$", str(tool_slug or "")):
            raise ComposioError("That is not a tool.")
        if not _ID.match(str(connected_account_id or "")):
            raise ComposioError("That is not a connected account id.")
        status, payload = self._call("POST", f"/tools/execute/{tool_slug}", json_body={
            "connected_account_id": connected_account_id,
            "user_id": user_id,
            "version": version,
            "arguments": dict(arguments),
        }, timeout=timeout)
        if status in (401, 403):
            raise ComposioError("key_refused: " + _describe(status, payload, self._key))
        if status in (402, 429):
            raise ComposioError("usage_limit: " + _describe(status, payload, self._key))
        if status == 410:
            # Only a gone account is the owner's to fix (reconnect); a 422
            # is usually ours (an argument, a retired tool version).
            raise ComposioError("not_active: " + _describe(status, payload, self._key))
        if status != 200 or not isinstance(payload, Mapping):
            raise ComposioError(_describe(status, payload, self._key))
        if payload.get("successful") is not True:
            raise ComposioError("tool_failed: " + _scrub(payload.get("error"), self._key))
        return payload.get("data")

    def fetch(self, url: str, timeout: int = 120) -> bytes:
        """A file Composio's proxy stored for us (a download's bytes)."""
        if not str(url or "").startswith("https://"):
            raise ComposioError("Composio's file link was not https.")
        fetch = _default_fetch or _requests_fetch
        try:
            status, content = fetch(url, timeout)
        except Exception as exc:  # noqa: BLE001
            raise ComposioError(f"Composio's file link failed ({type(exc).__name__}).") from None
        if status >= 400:
            raise ComposioError(f"Composio's file link answered {status}.")
        return bytes(content or b"")


def _query_parameters(params: Mapping[str, Any] | None) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for name, value in (params or {}).items():
        if value is None:
            continue
        values = value if isinstance(value, (list, tuple)) else [value]
        for v in values:
            if isinstance(v, bool):
                v = "true" if v else "false"
            out.append({"name": str(name), "value": str(v), "type": "query"})
    return out


def proxy_endpoint(url: str) -> str:
    for old, new in _HOST_MAP:
        if url.startswith(old):
            return new + url[len(old):]
    return url


# ─── The seam google_api.py uses ──────────────────────────────────────


class ComposioGoogleApi:
    """google_api.GoogleApi's surface, carried by Composio's proxy."""

    def __init__(self, record: Mapping[str, Any], client: ComposioClient) -> None:
        if not is_record(record) or not _ID.match(str(record.get("connected_account_id") or "")):
            from google_api import NotAuthenticatedError

            raise NotAuthenticatedError(
                "NOT_AUTHENTICATED: this business's Composio record names no "
                "connected account; the owner reconnects Google."
            )
        self.record = dict(record)
        self.client = client
        self.account = str(record["connected_account_id"])

    def request(self, method: str, url: str, *, params: Mapping[str, Any] | None = None,
                json_body: Mapping[str, Any] | None = None, data: bytes | None = None,
                timeout: int = 45) -> Any:
        from google_api import NotAuthenticatedError, _raise_api_error

        if data is not None:
            status, payload = self.raw(method, url, params=params, data=data,
                                       content_type="application/octet-stream", timeout=timeout)
        else:
            res = self.client.proxy(self.account, method, proxy_endpoint(url), params=params,
                                    body=json_body, timeout=timeout)
            status, payload = res["status"], res["data"]
        if status == 401:
            raise NotAuthenticatedError(
                "NOT_AUTHENTICATED: Google refused the connection Composio "
                "holds for this business; the owner reconnects Google."
            )
        if status >= 400:
            _raise_api_error(status, payload, method, url)
        return payload if payload is not None else {}

    def raw(self, method: str, url: str, *, params: Mapping[str, Any] | None = None,
            data: bytes | None = None, content_type: str | None = None,
            timeout: int = 120, media: bool = False) -> tuple[int, Any]:
        binary = None
        if data is not None:
            binary = {"base64": base64.b64encode(data).decode("ascii"),
                      "content_type": content_type or "application/octet-stream"}
        res = self.client.proxy(self.account, method, proxy_endpoint(url), params=params,
                                binary_body=binary, timeout=timeout)
        status = res["status"]
        if media and status < 400:
            link = res.get("binary_data") or {}
            if isinstance(link, Mapping) and link.get("url"):
                return status, self.client.fetch(str(link["url"]), timeout=timeout)
            data_out = res.get("data")
            if isinstance(data_out, (bytes, bytearray)):
                return status, bytes(data_out)
            if isinstance(data_out, str):
                return status, data_out.encode("utf-8")
            raise GoogleApiError("Composio's answer to a download carried no file.")
        return status, res.get("data") if res.get("data") is not None else {}

    def require_scopes(self, service: str, command: str) -> None:
        from google_api import ScopeNotGrantedError, scopes_for

        acceptable = scopes_for(service, command)
        granted = self.record.get("scope")
        if not acceptable or not isinstance(granted, (list, tuple)) or not granted:
            return
        if any(scope in granted for scope in acceptable):
            return
        raise ScopeNotGrantedError(
            f"SCOPE_NOT_GRANTED: the Google connection does not include the "
            f"scope {service} {command} needs ({acceptable[0]}). The owner "
            "reconnects Google so consent asks for it; no API call was made."
        )


def api_for_record(record: Mapping[str, Any], env: Mapping[str, str] | None = None,
                   http: Any = None) -> ComposioGoogleApi:
    """The Composio seam for a business's record (google_api.main calls this)."""
    env = os.environ if env is None else env
    if not enabled(env):
        # The flag is the rollback: off means every Composio-held
        # connection pauses, plainly, and nothing reaches Composio.
        raise GoogleApiError(
            "CONNECTION_PAUSED: this business's Google connection runs "
            "through the Composio bridge, which is switched off. Nothing "
            "was read or changed."
        )
    try:
        client = ComposioClient.from_env(env, http=http)
    except ComposioError as exc:
        raise GoogleApiError(str(exc)) from None
    return ComposioGoogleApi(record, client)


# ─── Connecting a business (worker side) ──────────────────────────────


def granted_scopes(account: Mapping[str, Any]) -> list[str] | None:
    """The scopes Composio reports the account was granted, or None.

    Never our wish list: a record that claimed scopes Google did not
    grant would let require_scopes pass on false grounds. None means
    "cannot verify locally" (like a legacy token): Google's own 403
    still becomes SCOPE_NOT_GRANTED.
    """
    places: list[Any] = [account.get("scopes"), account.get("scope")]
    for key in ("data", "params", "connection_data", "val"):
        inner = account.get(key)
        if isinstance(inner, Mapping):
            places += [inner.get("scope"), inner.get("scopes")]
            val = inner.get("val")
            if isinstance(val, Mapping):
                places += [val.get("scope"), val.get("scopes")]
    state = account.get("state")
    if isinstance(state, Mapping) and isinstance(state.get("val"), Mapping):
        places += [state["val"].get("scope"), state["val"].get("scopes")]
    for raw in places:
        if isinstance(raw, str) and raw.strip():
            found = [s for s in re.split(r"[\s,]+", raw) if s]
        elif isinstance(raw, (list, tuple)) and raw:
            found = [str(s) for s in raw if str(s).strip()]
        else:
            continue
        if found:
            return found
    return None


def _existing_own_token(token_path: Path) -> bool:
    """Is there a real Google token record (our own app) at this path?"""
    import json

    try:
        record = json.loads(Path(token_path).read_text(encoding="utf-8"))
    except Exception:
        return False
    return isinstance(record, Mapping) and not is_record(record) and bool(
        str(record.get("refresh_token") or record.get("access_token") or "").strip()
    )


def _any_own_token(paths: Any) -> bool:
    return any(_existing_own_token(Path(p)) for p in paths if p)


def start_connection(root: Path, business_id: str, callback_url: str,
                     env: Mapping[str, str] | None = None, http: Any = None,
                     now: float | None = None,
                     own_token_paths: Any = ()) -> dict[str, Any]:
    """Create a Connect Link and remember the attempt. Returns redirect + state.

    The state (a nonce) is made first and rides in the callback URL:
    Composio keeps our query parameters and adds ``status`` and
    ``connected_account_id``, so the return carries the state the
    confirm step must match.

    A business with its own Google token (the pilot) is refused here,
    before Google's screen: consenting to Composio and then being
    refused at confirm would leave a live grant nothing removes.
    ``own_token_paths`` names every place its own token may live.
    """
    env = os.environ if env is None else env
    if not enabled(env):
        raise ComposioError("The Composio bridge is switched off.")
    if _any_own_token([Path(root) / "google-token.json", *own_token_paths]):
        raise ComposioError("This business already has its own Google connection.")
    auth_config = str(env.get(AUTH_CONFIG_ENV, "") or "").strip()
    if not _ID.match(auth_config):
        raise ComposioError(f"{AUTH_CONFIG_ENV} is not set on this service.")
    if not _ID.match(str(business_id or "")):
        raise ComposioError("That is not a business id.")
    if not str(callback_url or "").startswith("https://"):
        raise ComposioError("The return address must be https.")
    from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

    nonce = secrets.token_urlsafe(24)
    parts = urlsplit(callback_url)
    query = [(k, v) for k, v in parse_qsl(parts.query) if k != "state"] + [("state", nonce)]
    callback_with_state = urlunsplit(parts._replace(query=urlencode(query)))
    client = ComposioClient.from_env(env, http=http)
    link = client.create_link(auth_config, business_id, callback_with_state)
    attempt = {
        "connected_account_id": link["connected_account_id"],
        "user_id": business_id,
        "nonce": nonce,
        "created": float(now if now is not None else time.time()),
    }
    _write_private(Path(root) / ATTEMPT_FILE, attempt)
    return {"redirect_url": link["redirect_url"], "state": attempt["nonce"]}


def _account_user(account: Mapping[str, Any]) -> str:
    for key in ("user_id", "entity_id"):
        if account.get(key):
            return str(account[key])
    return ""


def _account_toolkit(account: Mapping[str, Any]) -> str:
    toolkit = account.get("toolkit")
    if isinstance(toolkit, Mapping):
        return str(toolkit.get("slug") or "")
    return str(account.get("toolkit_slug") or toolkit or "")


def finish_connection(root: Path, token_path: Path, business_id: str,
                      connected_account_id: str, state: str,
                      env: Mapping[str, str] | None = None, http: Any = None,
                      now: float | None = None, commit_lock: Any = None,
                      own_token_paths: Any = ()) -> dict[str, Any]:
    """Check the callback against the stored attempt and Composio, then save.

    The callback's own parameters prove nothing (Composio's docs say
    so): the id must match the attempt this worker started, the state
    must match its nonce, and Composio must report the account ACTIVE,
    for this business, on the Google toolkit. Only then is the record
    written. Returns ``{"connected": True, "scopes": [...]}``.

    ``commit_lock`` (the worker's mutation lock) is held only for the
    final re-check and write, never across Composio's network calls, so
    an own token imported while Composio answered is never replaced.

    A reconnect (say, to tick Gmail after leaving it out) replaces an
    earlier Composio record; the earlier account is then removed at
    Composio, so no grant is left behind that Disconnect cannot reach.
    """
    import json

    env = os.environ if env is None else env
    if not enabled(env):
        raise ComposioError("The Composio bridge is switched off.")
    own_paths = [token_path, *own_token_paths]
    if _any_own_token(own_paths):
        # Never replace a business's own Google connection (the pilot's).
        raise ComposioError("This business already has its own Google connection.")
    attempt_path = Path(root) / ATTEMPT_FILE
    try:
        attempt = json.loads(attempt_path.read_text(encoding="utf-8"))
        created = float(attempt.get("created") or 0)
    except Exception:
        raise ComposioError("No Google connection was started here.") from None
    clock = float(now if now is not None else time.time())
    if clock - created > ATTEMPT_TTL_SECONDS:
        attempt_path.unlink(missing_ok=True)
        raise ComposioError("That Google connection attempt expired. Start again.")
    if not secrets.compare_digest(str(state or ""), str(attempt.get("nonce") or "")):
        raise ComposioError("That return does not match the connection started here.")
    if str(connected_account_id or "") != str(attempt.get("connected_account_id") or ""):
        raise ComposioError("That return names a different connection.")
    if str(attempt.get("user_id") or "") != str(business_id or ""):
        raise ComposioError("That connection belongs to another business.")
    account = ComposioClient.from_env(env, http=http).get_account(connected_account_id)
    status = str(account.get("status") or "").upper()
    if status != "ACTIVE":
        raise ComposioError(f"Google did not finish connecting (status {status or 'unknown'}).")
    # Both must be present and right: a missing field is not a match.
    if _account_user(account) != business_id:
        raise ComposioError("That connection belongs to another business.")
    if _account_toolkit(account) != TOOLKIT:
        raise ComposioError("That connection is not the Google one.")
    record: dict[str, Any] = {
        "kind": RECORD_KIND,
        "toolkit": TOOLKIT,
        "connected_account_id": connected_account_id,
        "user_id": business_id,
        "connected_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(clock)),
    }
    scopes = granted_scopes(account)
    if scopes is not None:
        record["scope"] = scopes
    import contextlib

    with commit_lock if commit_lock is not None else contextlib.nullcontext():
        # Re-checked at the moment of writing: the first check was
        # before a network wait of up to 45 s.
        if _any_own_token(own_paths):
            raise ComposioError("This business already has its own Google connection.")
        previous = _read_record(Path(token_path))
        _write_private(Path(token_path), record)
    attempt_path.unlink(missing_ok=True)
    old_id = str((previous or {}).get("connected_account_id") or "")
    if old_id and old_id != connected_account_id:
        try:
            ComposioClient.from_env(env, http=http).delete_account(old_id)
        except Exception:  # noqa: BLE001 - the new record is saved either way
            # The new connection is saved; the old account stays at
            # Composio until support removes it. Never echoed further.
            logger.warning("composio: the earlier account was not removed")
    return {"connected": True, "scopes": scopes}


def _read_record(token_path: Path) -> dict[str, Any] | None:
    """The Composio record at this path, or None."""
    import json

    try:
        record = json.loads(Path(token_path).read_text(encoding="utf-8"))
    except Exception:
        return None
    return dict(record) if is_record(record) else None


def available(env: Mapping[str, str] | None = None) -> bool:
    """Can an owner connect Google through the bridge on this service?"""
    env = os.environ if env is None else env
    return (
        enabled(env)
        and bool(str(env.get(KEY_ENV, "") or "").strip())
        and bool(_ID.match(str(env.get(AUTH_CONFIG_ENV, "") or "").strip()))
    )


def connection_status(token_path: Path, env: Mapping[str, str] | None = None,
                      own_token_paths: Any = ()) -> dict[str, Any]:
    """WP78b: what the app shows. Never ids, never scopes' values.

    ``via`` is "composio" (the bridge holds it), "own" (our own app's
    token), or None (not connected). ``available`` says whether a
    connect can start here now.
    """
    import json

    via: str | None = None
    try:
        record = json.loads(Path(token_path).read_text(encoding="utf-8"))
    except Exception:
        record = None
    if is_record(record):
        via = "composio"
    elif isinstance(record, Mapping) and str(
        record.get("refresh_token") or record.get("access_token") or ""
    ).strip():
        via = "own"
    if via is None and _any_own_token(own_token_paths):
        via = "own"
    return {"available": available(env), "via": via, "paused": via == "composio" and not enabled(env)}


def remove_connection(token_path: Path, env: Mapping[str, str] | None = None,
                      http: Any = None) -> dict[str, Any]:
    """Disconnect: remove the account at Composio, then the record.

    Deleting only our file would leave Composio holding a live Google
    grant, so the account goes first. A record that is not Composio's
    is never touched here. Works with the flag off: disconnecting must
    always be possible.
    """
    import json

    path = Path(token_path)
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {"removed": False, "reason": "no_connection"}
    if not is_record(record):
        return {"removed": False, "reason": "not_composio"}
    account = str(record.get("connected_account_id") or "")
    if _ID.match(account):
        ComposioClient.from_env(env, http=http).delete_account(account)
    path.unlink(missing_ok=True)
    return {"removed": True}


def _write_private(path: Path, data: Mapping[str, Any]) -> None:
    """Atomic, 0600: the same handling as a token record."""
    import json
    import tempfile

    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(dict(data), fh, indent=2)
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
