#!/usr/bin/env python3
"""google_api.py — the Google Workspace CLI the foundation shells out to.

``providers/google_workspace.py`` (and the older ``google_client.py``
wrapper) execute this script as a subprocess; until WP7 wiring day it did
not exist in the repo — the provider went looking for it in the optional
Hermes google-workspace skill and the live health probe failed with
FileNotFoundError. This implementation acts with the OWNER's stored
OAuth token (the ``oauth_user`` route from WP6): it reads the per-owner
token file, calls the real Gmail / Calendar / Drive / People REST APIs,
and prints the JSON shapes the foundation's providers already consume
(mirroring ``providers/sample_google_workspace.py``).

Token handling:

* Token path resolution: ``--token-path`` flag, then the
  ``MWP_GOOGLE_TOKEN_PATH`` env var, then ``google.auth.oauth.token_path``
  from ``--config`` / ``$MWP_CONNECTIONS_CONFIG``, then the default
  ``~/.myworkpal/jobos/google-token.json``.
* A fresh access token is used as-is. An expired (or expiring) one is
  refreshed only when the OAuth client id/secret env vars are present
  (``MWP_GOOGLE_OAUTH_CLIENT_ID`` / ``MWP_GOOGLE_OAUTH_CLIENT_SECRET``,
  or the names the config declares); the refreshed record is persisted
  atomically with ``0o600`` via :mod:`google_oauth`. When refresh is
  impossible the command exits non-zero with a clear NOT_AUTHENTICATED
  error — token values are never printed.

Surface (global flags ``--account`` / ``--as`` / ``--config`` /
``--token-path`` are accepted before the service name and ignored for
addressing — the stored token already acts as the owner, user id ``me``):

    gmail search QUERY [--max N]          gmail get ID
    gmail labels [--create NAME]          gmail send --to --subject --body [--cc]
    gmail draft --to --subject --body [--cc]
    gmail modify ID [--add-labels CSV] [--remove-labels CSV]
    gmail attachments ID                  gmail attachment ID ATTACHMENT_ID
    gmail attachment-download ID [--filename F | --attachment-id A]
        --output-dir DIR [--output-name N]
    calendar list [--start RFC3339] [--end RFC3339]
    calendar create --summary --start --end [--location] [--description]
        [--attendees CSV] [--send-updates all|externalOnly|none] [--meet]
        [--timezone IANA]
    calendar update (ID | --event-id ID) [--json JSON] [--field VALUE ...]
    calendar delete ID
    drive search QUERY [--max N]          drive get ID
    drive upload PATH [--parent ID]
    drive download (ID | --file-id ID) [--output PATH]
    drive delete ID                       drive create-folder NAME [--parent ID]
    drive share ID --email E --role R
    contacts list [--max N]               contacts search QUERY [--max N]
    contacts create [--given-name] [--family-name] [--email] [--phone]
        [--organization] [--note]
    contacts update --person-id ID [field flags]
    contacts delete --person-id ID
    sheets get SPREADSHEET_ID [--range A1]
    sheets append SPREADSHEET_ID --values JSON [--range A1]
    docs get DOC_ID                       docs create --title T --body TEXT
        [--parent ID]

Output shapes mirror the sample provider: messages carry
id/from/sender/to/subject/date/thread_id/snippet/body/tags/unread/
has_attachments; events carry id/summary/title/start/end as strings,
attendees as email strings; files carry id/name/mimeType; contacts
carry name/emails/phones.

Scopes (WP33)
-------------
Every Drive/Contacts/Sheets/Docs command declares the OAuth scopes it
needs in ``TOOL_SCOPES`` below; ``google_oauth.REQUIRED_SCOPES`` asks
for the same set at consent time, and the workspace connections
template lists it too. The scopes a token actually carries are fixed at
consent: when the stored token record names its granted scopes and none
of a command's acceptable scopes is among them, the command fails
BEFORE any API call with a ``SCOPE_NOT_GRANTED`` error naming the
missing scope and the fix (the owner re-runs the one-time sign-in) — a
raw Google 403 never leaks through, and a Google 403 that reports
insufficient scopes is translated into the same error. Token records
written before scope recording existed (no ``scope`` field) cannot be
checked locally and are allowed through; Google's answer is still
translated as above. Gmail/Calendar predate the map: their scopes are
the original five and are covered by every token issued so far.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from email.mime.text import MIMEText
from pathlib import Path
from typing import Any, Callable, Mapping

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

GMAIL_API = "https://gmail.googleapis.com/gmail/v1/users/me"
CALENDAR_API = "https://www.googleapis.com/calendar/v3/calendars/primary"
DRIVE_API = "https://www.googleapis.com/drive/v3"
DRIVE_UPLOAD_API = "https://www.googleapis.com/upload/drive/v3"
PEOPLE_API = "https://people.googleapis.com/v1"
SHEETS_API = "https://sheets.googleapis.com/v4/spreadsheets"
DOCS_API = "https://docs.googleapis.com/v1/documents"

# ─── OAuth scopes per tool (WP33) ─────────────────────────────────────
# The scope map for the four WP33 tools. ``google_oauth.REQUIRED_SCOPES``
# carries the union a fresh consent asks for. A command runs when ANY of
# its acceptable scopes is in the token's granted set (broader scopes
# cover narrower reads, e.g. full ``drive`` covers ``drive.readonly``).
# The first scope in each tuple is the one a SCOPE_NOT_GRANTED message
# names, so it must be one sign-in still asks for (WP84k: ``drive``).
SCOPE_DRIVE_READONLY = "https://www.googleapis.com/auth/drive.readonly"
SCOPE_DRIVE = "https://www.googleapis.com/auth/drive"
SCOPE_CONTACTS_READONLY = "https://www.googleapis.com/auth/contacts.readonly"
SCOPE_CONTACTS = "https://www.googleapis.com/auth/contacts"
SCOPE_SPREADSHEETS_READONLY = "https://www.googleapis.com/auth/spreadsheets.readonly"
SCOPE_SPREADSHEETS = "https://www.googleapis.com/auth/spreadsheets"
SCOPE_DOCUMENTS_READONLY = "https://www.googleapis.com/auth/documents.readonly"
SCOPE_DOCUMENTS = "https://www.googleapis.com/auth/documents"
# WP84h: a draft needs compose (or a broader Gmail write scope).
SCOPE_GMAIL_COMPOSE = "https://www.googleapis.com/auth/gmail.compose"
SCOPE_GMAIL_MODIFY = "https://www.googleapis.com/auth/gmail.modify"
SCOPE_GMAIL_FULL = "https://mail.google.com/"

# (service, command) -> acceptable scopes, most specific first.
TOOL_SCOPES: dict[tuple[str, str], tuple[str, ...]] = {
    ("drive", "search"): (SCOPE_DRIVE, SCOPE_DRIVE_READONLY),
    ("drive", "get"): (SCOPE_DRIVE, SCOPE_DRIVE_READONLY),
    ("drive", "download"): (SCOPE_DRIVE, SCOPE_DRIVE_READONLY),
    ("drive", "upload"): (SCOPE_DRIVE,),
    ("drive", "delete"): (SCOPE_DRIVE,),
    ("drive", "untrash"): (SCOPE_DRIVE,),
    ("gmail", "draft"): (SCOPE_GMAIL_COMPOSE, SCOPE_GMAIL_MODIFY, SCOPE_GMAIL_FULL),
    ("drive", "create-folder"): (SCOPE_DRIVE,),
    ("drive", "share"): (SCOPE_DRIVE,),
    ("contacts", "list"): (SCOPE_CONTACTS_READONLY, SCOPE_CONTACTS),
    ("contacts", "search"): (SCOPE_CONTACTS_READONLY, SCOPE_CONTACTS),
    ("contacts", "create"): (SCOPE_CONTACTS,),
    ("contacts", "update"): (SCOPE_CONTACTS,),
    ("contacts", "delete"): (SCOPE_CONTACTS,),
    ("sheets", "get"): (SCOPE_SPREADSHEETS_READONLY, SCOPE_SPREADSHEETS, SCOPE_DRIVE_READONLY, SCOPE_DRIVE),
    ("sheets", "append"): (SCOPE_SPREADSHEETS,),
    ("docs", "get"): (SCOPE_DOCUMENTS_READONLY, SCOPE_DOCUMENTS, SCOPE_DRIVE_READONLY, SCOPE_DRIVE),
    # docs create goes through the Drive upload-convert path (one write
    # path for file creation), so it needs the full Drive scope.
    ("docs", "create"): (SCOPE_DRIVE,),
}


def scopes_for(service: str, command: str) -> tuple[str, ...]:
    return TOOL_SCOPES.get((service, command), ())

DEFAULT_TOKEN_PATH = "~/.myworkpal/jobos/google-token.json"
DEFAULT_CLIENT_ID_ENV = "MWP_GOOGLE_OAUTH_CLIENT_ID"
# WP63: the web service signs owners in with its registered Google
# client, whose id it reads from MWP_GOOGLE_CLIENT_ID or this built-in
# default (web_auth.GOOGLE_CLIENT_ID; a public identifier, not a
# secret). Tokens it mints can only be refreshed with that same client,
# so the worker falls back to the same id when MWP_GOOGLE_OAUTH_CLIENT_ID
# is unset. The secret still has to be in the environment.
WEB_CLIENT_ID_ENV = "MWP_GOOGLE_CLIENT_ID"
REGISTERED_CLIENT_ID = "405208189499-3q9gbpc4idggq2eq8bmupncvkk3hk6md.apps.googleusercontent.com"
DEFAULT_CLIENT_SECRET_ENV = "MWP_GOOGLE_OAUTH_CLIENT_SECRET"

# Google's refusals that mean the owner must sign in again (WP63).
_AUTH_REFUSALS = ("invalid_grant", "invalid_client", "unauthorized_client")

# Refresh a little early rather than racing an expiry mid-call.
_EXPIRY_SKEW_SECONDS = 60


class GoogleApiError(RuntimeError):
    """API or usage failure. Message never carries a credential value."""


class NotAuthenticatedError(GoogleApiError):
    """No usable token. The literal NOT_AUTHENTICATED marker is kept in
    the message because google_client.py keys auth failures off it."""


class ScopeNotGrantedError(GoogleApiError):
    """The stored token does not carry a scope the tool needs (WP33).

    The SCOPE_NOT_GRANTED marker leads the message so the brief and the
    review queue can show the outcome plainly instead of a raw API 403.
    """


# ─── HTTP layer (injectable for tests) ────────────────────────────────


class HttpClient:
    """Thin requests wrapper returning (status, parsed_json_or_text)."""

    def request(
        self,
        method: str,
        url: str,
        *,
        params: Mapping[str, Any] | None = None,
        json_body: Mapping[str, Any] | None = None,
        data: bytes | None = None,
        headers: Mapping[str, str] | None = None,
        timeout: int = 45,
    ) -> tuple[int, Any]:
        import requests

        resp = requests.request(
            method,
            url,
            params=dict(params) if params else None,
            json=dict(json_body) if json_body is not None else None,
            data=data,
            headers=dict(headers) if headers else None,
            timeout=timeout,
        )
        if resp.content:
            try:
                return resp.status_code, resp.json()
            except ValueError:
                return resp.status_code, resp.content
        return resp.status_code, {}


# ─── Token handling ───────────────────────────────────────────────────


def _oauth_names(config: Mapping[str, Any] | None) -> tuple[str, str]:
    """Env-var names for the OAuth client, from config when declared."""
    id_env, secret_env = DEFAULT_CLIENT_ID_ENV, DEFAULT_CLIENT_SECRET_ENV
    if isinstance(config, Mapping):
        google = config.get("google", {})
        auth = google.get("auth", {}) if isinstance(google, Mapping) else {}
        oauth = auth.get("oauth", {}) if isinstance(auth, Mapping) else {}
        if isinstance(oauth, Mapping):
            id_env = str(oauth.get("client_id_env") or id_env)
            secret_env = str(oauth.get("client_secret_env") or secret_env)
    return id_env, secret_env


def _config_token_path(config: Mapping[str, Any] | None) -> str:
    if not isinstance(config, Mapping):
        return ""
    google = config.get("google", {})
    auth = google.get("auth", {}) if isinstance(google, Mapping) else {}
    oauth = auth.get("oauth", {}) if isinstance(auth, Mapping) else {}
    return str(oauth.get("token_path") or "") if isinstance(oauth, Mapping) else ""


def load_config_file(path: str | None) -> dict[str, Any] | None:
    if not path:
        return None
    try:
        import yaml

        with open(Path(path).expanduser()) as fh:
            data = yaml.safe_load(fh) or {}
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def resolve_token_path(
    *,
    flag_value: str | None = None,
    config: Mapping[str, Any] | None = None,
    environ: Mapping[str, str] | None = None,
) -> Path:
    env = os.environ if environ is None else environ
    raw = (
        flag_value
        or env.get("MWP_GOOGLE_TOKEN_PATH")
        or _config_token_path(config)
        or DEFAULT_TOKEN_PATH
    )
    return Path(str(raw)).expanduser()


class TokenStore:
    """Loads the owner's token record and keeps the access token fresh."""

    def __init__(
        self,
        token_path: Path,
        *,
        config: Mapping[str, Any] | None = None,
        environ: Mapping[str, str] | None = None,
        http_post: Callable[[str, dict[str, str]], tuple[int, Mapping[str, Any]]] | None = None,
    ) -> None:
        self.token_path = Path(token_path)
        self.config = config
        self.environ = os.environ if environ is None else environ
        self._http_post = http_post

    def load_record(self) -> dict[str, Any]:
        from google_oauth import load_token

        try:
            record = load_token(self.token_path)
        except Exception as exc:
            raise NotAuthenticatedError(
                f"NOT_AUTHENTICATED: stored Google token at {self.token_path} "
                f"is unreadable: {exc}"
            ) from exc
        if not record or not str(record.get("access_token") or "").strip():
            raise NotAuthenticatedError(
                "NOT_AUTHENTICATED: no stored Google token — the owner has "
                f"not completed the one-time sign-in (expected a token at "
                f"{self.token_path})."
            )
        return record

    def granted_scopes(self) -> set[str] | None:
        """The scopes the stored token record says were granted.

        None when the record does not name its scopes (tokens written
        before scope recording existed) — callers treat that as
        "cannot verify locally", never as "no scopes".
        """
        try:
            record = self.load_record()
        except GoogleApiError:
            return None
        raw = record.get("scope")
        if isinstance(raw, str) and raw.strip():
            return set(raw.split())
        if isinstance(raw, (list, tuple)) and raw:
            return {str(s) for s in raw}
        return None

    def require_scopes(self, acceptable: tuple[str, ...], *, tool: str = "") -> None:
        """Fail with SCOPE_NOT_GRANTED when the token provably lacks a scope.

        Passes silently when the token carries any acceptable scope, and
        when the record does not name its scopes (legacy tokens).
        """
        if not acceptable:
            return
        granted = self.granted_scopes()
        if granted is None or any(scope in granted for scope in acceptable):
            return
        label = f" for {tool}" if tool else ""
        raise ScopeNotGrantedError(
            f"SCOPE_NOT_GRANTED: the stored Google token does not include "
            f"the scope this tool needs{label} ({acceptable[0]}). The "
            "owner re-runs the one-time Google sign-in so consent asks "
            "for it; no API call was made."
        )

    def _refresh(self, record: Mapping[str, Any]) -> dict[str, Any] | None:
        """Refresh via google_oauth when the client env vars are present.

        Returns the fresh record, or None when refresh is not possible
        (no refresh token, or the client id/secret are not in the env).
        """
        if not str(record.get("refresh_token") or "").strip():
            return None
        id_env, secret_env = _oauth_names(self.config)
        client_id = str(self.environ.get(id_env, "") or "").strip()
        if not client_id and id_env == DEFAULT_CLIENT_ID_ENV:
            client_id = (
                str(self.environ.get(WEB_CLIENT_ID_ENV, "") or "").strip()
                or REGISTERED_CLIENT_ID
            )
        client_secret = str(self.environ.get(secret_env, "") or "").strip()
        if not client_id or not client_secret:
            return None
        from google_oauth import (
            GoogleOAuthConfigError,
            OAuthSettings,
            refresh_token_record,
            save_token,
        )

        settings = OAuthSettings(
            client_id=client_id,
            client_secret=client_secret,
            token_path=self.token_path,
        )
        try:
            fresh = refresh_token_record(settings, record, http_post=self._http_post)
        except GoogleOAuthConfigError as exc:
            # WP63: Google refused the refresh (revoked token, or a
            # client that did not mint it). That is a reconnect, said
            # plainly, never a traceback. A token-endpoint outage (5xx,
            # 429) is not: it is a plain failure the next try may clear.
            # The message names Google's error code only, never a
            # credential.
            if any(code in str(exc) for code in _AUTH_REFUSALS):
                raise NotAuthenticatedError(
                    "NOT_AUTHENTICATED: Google refused to refresh the stored "
                    f"token ({exc}). The owner completes the one-time Google "
                    "sign-in again."
                ) from exc
            # Not the oauth message: its "check the client id/secret" hint
            # would reach the owner, about settings that are fine.
            raise GoogleApiError(
                "Google could not renew access just now; nothing was changed. "
                "Try again in a few minutes."
            ) from exc
        save_token(self.token_path, fresh)
        return fresh

    def access_token(self, *, force_refresh: bool = False) -> str:
        record = self.load_record()
        token = str(record["access_token"])
        expires_at = record.get("expires_at")
        expired = (
            isinstance(expires_at, (int, float))
            and expires_at - int(time.time()) <= _EXPIRY_SKEW_SECONDS
        )
        if not expired and not force_refresh:
            return token
        fresh = self._refresh(record)
        if fresh is not None:
            return str(fresh["access_token"])
        if expired:
            id_env, secret_env = _oauth_names(self.config)
            raise NotAuthenticatedError(
                "NOT_AUTHENTICATED: the stored Google access token has "
                f"expired and it cannot be refreshed here — set {id_env} "
                f"and {secret_env} so the token can be refreshed, or the "
                "owner completes the one-time Google sign-in again."
            )
        return token


# ─── API plumbing ─────────────────────────────────────────────────────


class GoogleApi:
    """Authenticated REST caller with one 401 → refresh → retry pass."""

    def __init__(self, store: TokenStore, http: HttpClient | None = None) -> None:
        self.store = store
        self.http = http or HttpClient()

    def request(
        self,
        method: str,
        url: str,
        *,
        params: Mapping[str, Any] | None = None,
        json_body: Mapping[str, Any] | None = None,
        data: bytes | None = None,
        timeout: int = 45,
    ) -> Any:
        token = self.store.access_token()
        status, payload = self._call(method, url, token, params, json_body, data, timeout)
        if status == 401:
            token = self.store.access_token(force_refresh=True)
            status, payload = self._call(method, url, token, params, json_body, data, timeout)
            if status == 401:
                raise NotAuthenticatedError(
                    "NOT_AUTHENTICATED: Google rejected the stored token "
                    "(401) even after a refresh — the owner may have "
                    "revoked access; the one-time sign-in must be repeated."
                )
        if status >= 400:
            _raise_api_error(status, payload, method, url)
        return payload

    def raw(
        self,
        method: str,
        url: str,
        *,
        params: Mapping[str, Any] | None = None,
        data: bytes | None = None,
        content_type: str | None = None,
        timeout: int = 120,
        media: bool = False,
    ) -> tuple[int, Any]:
        """A non-JSON call (multipart upload, file download): (status, body).

        The one place the upload and download paths reach Google, so the
        Composio bridge (composio_bridge.ComposioGoogleApi.raw) can carry
        them too. ``media`` returns the raw bytes of a successful answer.
        """
        import requests

        headers = {"Authorization": f"Bearer {self.store.access_token()}"}
        if content_type:
            headers["Content-Type"] = content_type
        if method.upper() == "POST":
            resp = requests.post(url, params=dict(params) if params else None,
                                 headers=headers, data=data, timeout=timeout)
        else:
            resp = requests.get(url, params=dict(params) if params else None,
                                headers=headers, timeout=timeout)
        if media and resp.status_code < 400:
            return resp.status_code, resp.content
        return resp.status_code, _safe_json(resp)

    def require_scopes(self, service: str, command: str) -> None:
        """Check the token against TOOL_SCOPES for one command (WP33)."""
        self.store.require_scopes(scopes_for(service, command), tool=f"{service} {command}")

    def _call(self, method, url, token, params, json_body, data, timeout):
        headers = {"Authorization": f"Bearer {token}"}
        if json_body is not None:
            headers["Content-Type"] = "application/json"
        return self.http.request(
            method,
            url,
            params=params,
            json_body=json_body,
            data=data,
            headers=headers,
            timeout=timeout,
        )


def _error_message(status: int, payload: Any, method: str, url: str) -> str:
    detail = ""
    if isinstance(payload, Mapping):
        err = payload.get("error")
        if isinstance(err, Mapping):
            detail = str(err.get("message") or err.get("status") or "")
        elif err:
            detail = str(err)
    elif isinstance(payload, (bytes, str)):
        detail = str(payload)[:300]
    return f"Google API {method} {url} failed ({status})" + (f": {detail}" if detail else "")


def _raise_api_error(status: int, payload: Any, method: str, url: str) -> None:
    """Raise for an API failure, translating scope 403s (WP33).

    A Google 403 reporting insufficient authentication scopes becomes a
    SCOPE_NOT_GRANTED error so the raw API response never leaks into the
    brief or the review queue.
    """
    detail = _error_message(status, payload, method, url)
    if status == 403 and "insufficient" in detail.lower() and "scope" in detail.lower():
        raise ScopeNotGrantedError(
            "SCOPE_NOT_GRANTED: Google reports the stored token lacks a "
            "scope this tool needs. The owner re-runs the one-time Google "
            "sign-in so consent asks for it."
        )
    raise GoogleApiError(detail)


# ─── Shape helpers (mirror the sample provider's contract) ───────────


def _header(headers: list[Mapping[str, Any]], name: str) -> str:
    for h in headers or []:
        if str(h.get("name", "")).lower() == name.lower():
            return str(h.get("value") or "")
    return ""


def _decode_body_part(part: Mapping[str, Any]) -> str:
    body = part.get("body") or {}
    data = body.get("data") if isinstance(body, Mapping) else None
    if not data:
        return ""
    try:
        return base64.urlsafe_b64decode(str(data) + "===").decode("utf-8", "replace")
    except Exception:
        return ""


def _extract_body(payload: Mapping[str, Any]) -> str:
    """Best text/plain body from a Gmail payload tree."""
    if not isinstance(payload, Mapping):
        return ""
    mime = str(payload.get("mimeType") or "")
    if mime.startswith("text/plain"):
        text = _decode_body_part(payload)
        if text:
            return text
    for part in payload.get("parts") or []:
        if isinstance(part, Mapping):
            text = _extract_body(part)
            if text:
                return text
    if mime.startswith("text/"):
        return _decode_body_part(payload)
    return ""


def _has_attachments(payload: Mapping[str, Any]) -> bool:
    if not isinstance(payload, Mapping):
        return False
    body = payload.get("body") or {}
    if isinstance(body, Mapping) and body.get("attachmentId"):
        return True
    return any(
        _has_attachments(p) for p in (payload.get("parts") or []) if isinstance(p, Mapping)
    )


def shape_message(msg: Mapping[str, Any]) -> dict[str, Any]:
    payload = msg.get("payload") or {}
    headers = payload.get("headers") or [] if isinstance(payload, Mapping) else []
    labels = [str(x) for x in (msg.get("labelIds") or [])]
    date_raw = _header(headers, "Date")
    date_iso = date_raw
    try:
        internal = int(msg.get("internalDate") or 0)
        if internal:
            date_iso = datetime.fromtimestamp(internal / 1000, tz=timezone.utc).isoformat()
    except (TypeError, ValueError):
        pass
    sender = _header(headers, "From")
    return {
        "id": str(msg.get("id") or ""),
        "sender": sender,
        "from": sender,
        "to": _header(headers, "To"),
        "subject": _header(headers, "Subject"),
        "date": date_iso,
        "thread_id": str(msg.get("threadId") or ""),
        "threadId": str(msg.get("threadId") or ""),
        "snippet": str(msg.get("snippet") or ""),
        "body": _extract_body(payload if isinstance(payload, Mapping) else {}),
        "tags": labels,
        "labelIds": labels,
        "labels": labels,
        "unread": "UNREAD" in labels,
        "has_attachments": _has_attachments(payload if isinstance(payload, Mapping) else {}),
    }


def shape_event(event: Mapping[str, Any]) -> dict[str, Any]:
    def _when(block: Any) -> str:
        if isinstance(block, Mapping):
            return str(block.get("dateTime") or block.get("date") or "")
        return ""

    attendees = []
    for a in event.get("attendees") or []:
        if isinstance(a, Mapping) and a.get("email"):
            attendees.append(str(a["email"]))
    organizer = event.get("organizer") or {}
    summary = str(event.get("summary") or "")
    shaped = {
        "id": str(event.get("id") or ""),
        "summary": summary,
        "title": summary,
        "start": _when(event.get("start")),
        "end": _when(event.get("end")),
        "attendees": attendees,
        "organizer": str(organizer.get("email") or "") if isinstance(organizer, Mapping) else "",
        "location": str(event.get("location") or ""),
        "status": str(event.get("status") or ""),
        "description": str(event.get("description") or ""),
        "htmlLink": str(event.get("htmlLink") or ""),
    }
    # WP34: the meeting layer (meeting_links.detect_meeting) reads the
    # structured conference block and the flat Meet link. Pass both
    # through untouched — dropping them here is what used to make a
    # Meet event indistinguishable from an in-person appointment.
    if event.get("hangoutLink"):
        shaped["hangoutLink"] = str(event.get("hangoutLink"))
    conf = event.get("conferenceData")
    if isinstance(conf, Mapping) and conf.get("entryPoints"):
        shaped["conferenceData"] = {
            "entryPoints": [
                {
                    "entryPointType": str(p.get("entryPointType") or ""),
                    "uri": str(p.get("uri") or ""),
                }
                for p in conf.get("entryPoints") or []
                if isinstance(p, Mapping) and p.get("uri")
            ]
        }
    return shaped


def shape_file(file_rec: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": str(file_rec.get("id") or ""),
        "name": str(file_rec.get("name") or ""),
        "mimeType": str(file_rec.get("mimeType") or ""),
        "webViewLink": str(file_rec.get("webViewLink") or ""),
        "modifiedTime": str(file_rec.get("modifiedTime") or ""),
        # WP34: the transcript intake matches Meet transcript Docs by
        # "created after the meeting ended" — that needs createdTime,
        # which modifiedTime cannot stand in for on an edited doc.
        "createdTime": str(file_rec.get("createdTime") or ""),
        "trashed": bool(file_rec.get("trashed")),
    }


def shape_contact(person: Mapping[str, Any]) -> dict[str, Any]:
    names = person.get("names") or []
    name = ""
    if names and isinstance(names[0], Mapping):
        name = str(names[0].get("displayName") or "")
    emails = [
        str(e.get("value"))
        for e in (person.get("emailAddresses") or [])
        if isinstance(e, Mapping) and e.get("value")
    ]
    phones = [
        str(p.get("value"))
        for p in (person.get("phoneNumbers") or [])
        if isinstance(p, Mapping) and p.get("value")
    ]
    resource = str(person.get("resourceName") or "")
    return {
        "name": name,
        "emails": emails,
        "phones": phones,
        "resourceName": resource,
        "person_id": resource,
    }


def _mime_raw(to: str, subject: str, body: str, cc: str | None) -> str:
    mime = MIMEText(body or "", _charset="utf-8")
    mime["To"] = to
    mime["Subject"] = subject
    if cc:
        mime["Cc"] = cc
    return base64.urlsafe_b64encode(mime.as_bytes()).decode("ascii")


def _event_body(fields: Mapping[str, Any]) -> dict[str, Any]:
    """Map foundation field names onto a Calendar events resource."""
    body: dict[str, Any] = {}
    for key, value in fields.items():
        if value is None or value == "":
            continue
        norm = str(key).replace("-", "_")
        if norm in ("summary", "title"):
            body["summary"] = str(value)
        elif norm in ("start", "end"):
            text = str(value)
            body[norm] = {"dateTime": text} if "T" in text else {"date": text}
        elif norm == "attendees":
            if isinstance(value, (list, tuple)):
                body["attendees"] = [{"email": str(a)} for a in value if str(a).strip()]
            else:
                body["attendees"] = [
                    {"email": a.strip()} for a in str(value).split(",") if a.strip()
                ]
        elif norm in ("location", "description", "status"):
            body[norm] = str(value)
        else:
            body[str(key)] = value
    return body


# ─── Gmail commands ───────────────────────────────────────────────────


def cmd_gmail_search(api: GoogleApi, args: argparse.Namespace) -> list[dict[str, Any]]:
    listing = api.request(
        "GET", f"{GMAIL_API}/messages",
        params={"q": args.query, "maxResults": args.max},
    )
    out = []
    for ref in (listing or {}).get("messages") or []:
        msg = api.request("GET", f"{GMAIL_API}/messages/{ref['id']}", params={"format": "full"})
        out.append(shape_message(msg))
    return out


def cmd_gmail_get(api: GoogleApi, args: argparse.Namespace) -> dict[str, Any]:
    msg = api.request("GET", f"{GMAIL_API}/messages/{args.id}", params={"format": "full"})
    return shape_message(msg)


def cmd_gmail_labels(api: GoogleApi, args: argparse.Namespace) -> Any:
    if args.create:
        created = api.request(
            "POST", f"{GMAIL_API}/labels",
            json_body={"name": args.create, "labelListVisibility": "labelShow",
                       "messageListVisibility": "show"},
        )
        return {"id": created.get("id"), "name": created.get("name")}
    listing = api.request("GET", f"{GMAIL_API}/labels")
    return [
        {"id": str(l.get("id") or ""), "name": str(l.get("name") or ""),
         "type": str(l.get("type") or "")}
        for l in (listing or {}).get("labels") or []
    ]


def cmd_gmail_send(api: GoogleApi, args: argparse.Namespace) -> dict[str, Any]:
    sent = api.request(
        "POST", f"{GMAIL_API}/messages/send",
        json_body={"raw": _mime_raw(args.to, args.subject, args.body, args.cc)},
    )
    return {"id": sent.get("id"), "threadId": sent.get("threadId")}


def cmd_gmail_draft(api: GoogleApi, args: argparse.Namespace) -> dict[str, Any]:
    api.require_scopes("gmail", "draft")
    created = api.request(
        "POST", f"{GMAIL_API}/drafts",
        json_body={"message": {"raw": _mime_raw(args.to, args.subject, args.body, args.cc)}},
    )
    message = created.get("message") or {}
    return {
        "id": message.get("id"),
        "draft_id": created.get("id"),
        "message_id": message.get("id"),
    }


def cmd_gmail_modify(api: GoogleApi, args: argparse.Namespace) -> dict[str, Any]:
    def _split(raw: str | None) -> list[str]:
        return [x.strip() for x in str(raw or "").split(",") if x.strip()]

    updated = api.request(
        "POST", f"{GMAIL_API}/messages/{args.id}/modify",
        json_body={
            "addLabelIds": _split(args.add_labels),
            "removeLabelIds": _split(args.remove_labels),
        },
    )
    return {"id": updated.get("id"), "labelIds": updated.get("labelIds") or []}


def _walk_attachments(payload: Mapping[str, Any]) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    if not isinstance(payload, Mapping):
        return found
    body = payload.get("body") or {}
    filename = str(payload.get("filename") or "")
    if filename and isinstance(body, Mapping) and body.get("attachmentId"):
        found.append({
            "attachmentId": str(body["attachmentId"]),
            "filename": filename,
            "mimeType": str(payload.get("mimeType") or ""),
            "size": int(body.get("size") or 0),
        })
    for part in payload.get("parts") or []:
        if isinstance(part, Mapping):
            found.extend(_walk_attachments(part))
    return found


def cmd_gmail_attachments(api: GoogleApi, args: argparse.Namespace) -> list[dict[str, Any]]:
    msg = api.request("GET", f"{GMAIL_API}/messages/{args.id}", params={"format": "full"})
    payload = msg.get("payload") or {}
    return _walk_attachments(payload if isinstance(payload, Mapping) else {})


def cmd_gmail_attachment(api: GoogleApi, args: argparse.Namespace) -> dict[str, Any]:
    data = api.request(
        "GET", f"{GMAIL_API}/messages/{args.id}/attachments/{args.attachment_id}"
    )
    return {
        "attachmentId": args.attachment_id,
        "size": int((data or {}).get("size") or 0),
        "data": str((data or {}).get("data") or ""),
    }


def cmd_gmail_attachment_download(api: GoogleApi, args: argparse.Namespace) -> dict[str, Any]:
    attachment_id = args.attachment_id
    filename = args.filename
    if not attachment_id:
        for att in cmd_gmail_attachments(api, argparse.Namespace(id=args.id)):
            if filename and att["filename"] == filename:
                attachment_id = att["attachmentId"]
                break
        if not attachment_id:
            raise GoogleApiError(f"no attachment matching {filename!r} on message {args.id}")
    data = api.request(
        "GET", f"{GMAIL_API}/messages/{args.id}/attachments/{attachment_id}"
    )
    raw = base64.urlsafe_b64decode(str((data or {}).get("data") or "") + "===")
    out_dir = Path(args.output_dir).expanduser()
    out_dir.mkdir(parents=True, exist_ok=True)
    name = args.output_name or filename or f"attachment-{attachment_id}"
    path = out_dir / name
    path.write_bytes(raw)
    return {"path": str(path), "filename": path.name, "size": len(raw)}


# ─── Calendar commands ────────────────────────────────────────────────


def cmd_calendar_list(api: GoogleApi, args: argparse.Namespace) -> list[dict[str, Any]]:
    now = datetime.now(timezone.utc)
    start = args.start or now.isoformat()
    end = args.end or (now + timedelta(days=7)).isoformat()
    listing = api.request(
        "GET", f"{CALENDAR_API}/events",
        params={
            "timeMin": start, "timeMax": end,
            "singleEvents": "true", "orderBy": "startTime",
            "maxResults": 250,
        },
    )
    return [shape_event(e) for e in (listing or {}).get("items") or []]


def cmd_calendar_create(api: GoogleApi, args: argparse.Namespace) -> dict[str, Any]:
    """Insert one event on the signed-in owner's primary calendar.

    WP60: ``--send-updates`` is passed straight to Google, so ``all``
    makes Google email its own invitation to every attendee (the
    default ``none`` keeps the old silent insert). ``--meet`` asks
    Google to attach a Meet link (conferenceDataVersion=1). Both work
    under the owner's own OAuth token: no service account needed.
    """
    fields = {
        "summary": args.summary, "start": args.start, "end": args.end,
        "location": args.location, "description": args.description,
        "attendees": args.attendees,
    }
    body = _event_body(fields)
    zone = getattr(args, "timezone", None)
    if zone:
        for key in ("start", "end"):
            if isinstance(body.get(key), dict) and "dateTime" in body[key]:
                body[key]["timeZone"] = zone
    params: dict[str, Any] = {}
    send_updates = getattr(args, "send_updates", None)
    if send_updates:
        params["sendUpdates"] = send_updates
    if getattr(args, "meet", False):
        import uuid

        body["conferenceData"] = {
            "createRequest": {
                "requestId": uuid.uuid4().hex,
                "conferenceSolutionKey": {"type": "hangoutsMeet"},
            }
        }
        params["conferenceDataVersion"] = 1
    created = api.request(
        "POST", f"{CALENDAR_API}/events", params=params or None, json_body=body
    )
    return shape_event(created)


def cmd_calendar_update(api: GoogleApi, args: argparse.Namespace) -> dict[str, Any]:
    event_id = args.event_id_flag or args.event_id
    if not event_id:
        raise GoogleApiError("calendar update needs an event id (positional or --event-id)")
    fields: dict[str, Any] = {}
    if args.json_payload:
        try:
            parsed = json.loads(args.json_payload)
        except ValueError as exc:
            raise GoogleApiError(f"calendar update --json is not valid JSON: {exc}") from exc
        if isinstance(parsed, Mapping):
            fields.update(parsed)
    for key in ("summary", "title", "start", "end", "status", "location",
                "description", "attendees"):
        value = getattr(args, key, None)
        if value:
            fields[key] = value
    for pair in args.extra or []:
        if "=" in pair:
            k, v = pair.split("=", 1)
            fields[k] = v
    if not fields:
        raise GoogleApiError("calendar update got no fields to change")
    updated = api.request(
        "PATCH", f"{CALENDAR_API}/events/{event_id}", json_body=_event_body(fields)
    )
    return shape_event(updated)


def cmd_calendar_delete(api: GoogleApi, args: argparse.Namespace) -> dict[str, Any]:
    api.request("DELETE", f"{CALENDAR_API}/events/{args.id}")
    return {"status": "deleted", "id": args.id}


# ─── Drive commands ───────────────────────────────────────────────────


def cmd_drive_search(api: GoogleApi, args: argparse.Namespace) -> list[dict[str, Any]]:
    api.require_scopes("drive", "search")
    listing = api.request(
        "GET", f"{DRIVE_API}/files",
        params={
            "q": args.query, "pageSize": args.max,
            "fields": "files(id,name,mimeType,webViewLink,modifiedTime,createdTime,trashed)",
        },
    )
    return [shape_file(f) for f in (listing or {}).get("files") or []]


def cmd_drive_get(api: GoogleApi, args: argparse.Namespace) -> dict[str, Any]:
    """One file's metadata (WP33 read)."""
    api.require_scopes("drive", "get")
    rec = api.request(
        "GET", f"{DRIVE_API}/files/{args.file_id}",
        params={
            "fields": "id,name,mimeType,webViewLink,modifiedTime,createdTime,trashed,"
                      "size,parents,description,owners(displayName,emailAddress)",
        },
    ) or {}
    out = shape_file(rec)
    if rec.get("size") is not None:
        try:
            out["size"] = int(rec["size"])
        except (TypeError, ValueError):
            out["size"] = rec["size"]
    if rec.get("parents"):
        out["parents"] = list(rec["parents"])
    if rec.get("description"):
        out["description"] = str(rec["description"])
    owners = [
        str(o.get("emailAddress") or o.get("displayName") or "")
        for o in rec.get("owners") or [] if isinstance(o, Mapping)
    ]
    out["owners"] = [o for o in owners if o]
    return out


def cmd_drive_upload(api: GoogleApi, args: argparse.Namespace) -> dict[str, Any]:
    api.require_scopes("drive", "upload")
    path = Path(args.file_path).expanduser()
    if not path.is_file():
        raise GoogleApiError(f"upload file not found: {path}")
    metadata: dict[str, Any] = {"name": path.name}
    if args.parent:
        metadata["parents"] = [args.parent]
    boundary = "mwp-upload-boundary"
    body = (
        f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n"
        + json.dumps(metadata)
        + f"\r\n--{boundary}\r\nContent-Type: application/octet-stream\r\n\r\n"
    ).encode("utf-8") + path.read_bytes() + f"\r\n--{boundary}--".encode("utf-8")
    status, payload = api.raw(
        "POST", f"{DRIVE_UPLOAD_API}/files",
        params={"uploadType": "multipart"},
        data=body, content_type=f"multipart/related; boundary={boundary}",
    )
    if status >= 400:
        _raise_api_error(status, payload, "POST", "drive upload")
    return shape_file(payload or {})


def _safe_json(resp: Any) -> Any:
    try:
        return resp.json()
    except Exception:
        return {}


def cmd_drive_download(api: GoogleApi, args: argparse.Namespace) -> dict[str, Any]:
    api.require_scopes("drive", "download")
    file_id = args.file_id_flag or args.file_id
    if not file_id:
        raise GoogleApiError("drive download needs a file id (positional or --file-id)")
    output = args.output
    if not output:
        meta = api.request("GET", f"{DRIVE_API}/files/{file_id}", params={"fields": "name"})
        output = str((meta or {}).get("name") or file_id)
    status, content = api.raw(
        "GET", f"{DRIVE_API}/files/{file_id}", params={"alt": "media"}, media=True,
    )
    if status >= 400:
        _raise_api_error(status, content, "GET", "drive download")
    path = Path(output).expanduser()
    path.write_bytes(content)
    return {"id": file_id, "path": str(path), "size": len(content)}


def cmd_drive_delete(api: GoogleApi, args: argparse.Namespace) -> dict[str, Any]:
    api.require_scopes("drive", "delete")
    # Trash (reversible), matching the foundation's files_trash contract —
    # NOT files.delete, which is permanent.
    updated = api.request(
        "PATCH", f"{DRIVE_API}/files/{args.file_id}",
        params={"fields": "id,name,trashed"},
        json_body={"trashed": True},
    )
    return {"id": updated.get("id") or args.file_id, "trashed": True, "reversible": True}


def cmd_drive_untrash(api: GoogleApi, args: argparse.Namespace) -> dict[str, Any]:
    """WP84h: restore a trashed file under the owner's own sign-in."""
    api.require_scopes("drive", "untrash")
    updated = api.request(
        "PATCH", f"{DRIVE_API}/files/{args.file_id}",
        # WP84j: shared-drive files too, as the service-account route does.
        params={"supportsAllDrives": "true", "fields": "id,name,trashed"},
        json_body={"trashed": False},
    )
    return {"id": updated.get("id") or args.file_id, "trashed": False, "reversible": True}


def cmd_drive_create_folder(api: GoogleApi, args: argparse.Namespace) -> dict[str, Any]:
    api.require_scopes("drive", "create-folder")
    body: dict[str, Any] = {
        "name": args.name,
        "mimeType": "application/vnd.google-apps.folder",
    }
    if args.parent:
        body["parents"] = [args.parent]
    created = api.request("POST", f"{DRIVE_API}/files", json_body=body)
    return shape_file(created)


def cmd_drive_share(api: GoogleApi, args: argparse.Namespace) -> dict[str, Any]:
    api.require_scopes("drive", "share")
    created = api.request(
        "POST", f"{DRIVE_API}/files/{args.file_id}/permissions",
        json_body={"type": "user", "role": args.role, "emailAddress": args.email},
    )
    return {
        "id": created.get("id"),
        "file_id": args.file_id,
        "email": args.email,
        "role": args.role,
    }


# ─── Contacts commands (People API) ───────────────────────────────────

_PERSON_FIELDS = "names,emailAddresses,phoneNumbers,organizations,biographies"


def cmd_contacts_list(api: GoogleApi, args: argparse.Namespace) -> list[dict[str, Any]]:
    api.require_scopes("contacts", "list")
    listing = api.request(
        "GET", f"{PEOPLE_API}/people/me/connections",
        params={"personFields": _PERSON_FIELDS, "pageSize": args.max},
    )
    return [shape_contact(p) for p in (listing or {}).get("connections") or []]


def cmd_contacts_search(api: GoogleApi, args: argparse.Namespace) -> list[dict[str, Any]]:
    """Search the owner's contacts by name/email/phone text (WP33 read)."""
    api.require_scopes("contacts", "search")
    found = api.request(
        "GET", f"{PEOPLE_API}/people:searchContacts",
        params={"query": args.query, "readMask": _PERSON_FIELDS, "pageSize": args.max},
    )
    people = []
    for hit in (found or {}).get("results") or []:
        person = hit.get("person") if isinstance(hit, Mapping) else None
        if isinstance(person, Mapping):
            people.append(shape_contact(person))
    return people


def _contact_body(fields: Mapping[str, Any]) -> dict[str, Any]:
    body: dict[str, Any] = {}
    given = str(fields.get("given_name") or "")
    family = str(fields.get("family_name") or "")
    if given or family:
        body["names"] = [{"givenName": given, "familyName": family}]
    if fields.get("email"):
        body["emailAddresses"] = [{"value": str(fields["email"])}]
    if fields.get("phone"):
        body["phoneNumbers"] = [{"value": str(fields["phone"])}]
    if fields.get("organization"):
        body["organizations"] = [{"name": str(fields["organization"])}]
    if fields.get("note"):
        body["biographies"] = [{"value": str(fields["note"]), "contentType": "TEXT_PLAIN"}]
    return body


def cmd_contacts_create(api: GoogleApi, args: argparse.Namespace) -> dict[str, Any]:
    api.require_scopes("contacts", "create")
    fields = {
        "given_name": args.given_name, "family_name": args.family_name,
        "email": args.email, "phone": args.phone,
        "organization": args.organization, "note": args.note,
    }
    created = api.request(
        "POST", f"{PEOPLE_API}/people:createContact",
        params={"personFields": _PERSON_FIELDS},
        json_body=_contact_body(fields),
    )
    return shape_contact(created)


def cmd_contacts_update(api: GoogleApi, args: argparse.Namespace) -> dict[str, Any]:
    api.require_scopes("contacts", "update")
    fields = {
        "given_name": args.given_name, "family_name": args.family_name,
        "email": args.email, "phone": args.phone,
        "organization": args.organization, "note": args.note,
    }
    supplied = {k: v for k, v in fields.items() if v}
    if not supplied:
        raise GoogleApiError("contacts update requires at least one field")
    mask_map = {
        "given_name": "names", "family_name": "names", "email": "emailAddresses",
        "phone": "phoneNumbers", "organization": "organizations", "note": "biographies",
    }
    mask = ",".join(sorted({mask_map[k] for k in supplied}))
    updated = api.request(
        "PATCH", f"{PEOPLE_API}/{args.person_id}:updateContact",
        params={"updatePersonFields": mask, "personFields": _PERSON_FIELDS},
        json_body=_contact_body(supplied),
    )
    return shape_contact(updated)


def cmd_contacts_delete(api: GoogleApi, args: argparse.Namespace) -> dict[str, Any]:
    api.require_scopes("contacts", "delete")
    api.request("DELETE", f"{PEOPLE_API}/{args.person_id}:deleteContact")
    return {"status": "deleted", "person_id": args.person_id}


# ─── Sheets commands (WP33) ───────────────────────────────────────────


def _sheets_range(args: argparse.Namespace) -> str:
    """The values range: explicit --range, else the first sheet's grid.

    A range with no sheet name addresses the first visible sheet, which
    is what the brief and the queue payloads mean by "the sheet".
    """
    return str(getattr(args, "range", None) or "A1:Z1000")


def cmd_sheets_get(api: GoogleApi, args: argparse.Namespace) -> dict[str, Any]:
    api.require_scopes("sheets", "get")
    rng = _sheets_range(args)
    rec = api.request(
        "GET", f"{SHEETS_API}/{args.spreadsheet_id}/values/{rng}",
        params={"valueRenderOption": "FORMATTED_VALUE"},
    ) or {}
    return {
        "spreadsheet_id": args.spreadsheet_id,
        "range": rec.get("range") or rng,
        "values": rec.get("values") or [],
    }


def _parse_rows(raw: str) -> list[list[Any]]:
    """--values JSON: a list of rows, or one flat row of cell values."""
    try:
        data = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise GoogleApiError(f"sheets append --values must be JSON: {exc}") from exc
    if not isinstance(data, list) or not data:
        raise GoogleApiError("sheets append --values must be a non-empty JSON array")
    if all(isinstance(row, list) for row in data):
        return data
    if any(isinstance(row, list) for row in data):
        raise GoogleApiError("sheets append --values mixes rows and bare values")
    return [data]


def cmd_sheets_append(api: GoogleApi, args: argparse.Namespace) -> dict[str, Any]:
    api.require_scopes("sheets", "append")
    rows = _parse_rows(args.values)
    rng = _sheets_range(args)
    rec = api.request(
        "POST", f"{SHEETS_API}/{args.spreadsheet_id}/values/{rng}:append",
        params={"valueInputOption": "USER_ENTERED", "insertDataOption": "INSERT_ROWS"},
        json_body={"range": rng, "majorDimension": "ROWS", "values": rows},
    ) or {}
    updates = rec.get("updates") or {}
    return {
        "spreadsheet_id": rec.get("spreadsheetId") or args.spreadsheet_id,
        "updated_range": updates.get("updatedRange") or "",
        "updated_rows": updates.get("updatedRows") or 0,
        "updated_cells": updates.get("updatedCells") or 0,
    }


# ─── Docs commands (WP33) ─────────────────────────────────────────────

_DOCS_GOOGLE_DOC_MIME = "application/vnd.google-apps.document"


def _doc_element_text(element: Mapping[str, Any]) -> str:
    """Plain text from one Docs structural element (paragraph/table)."""
    if not isinstance(element, Mapping):
        return ""
    paragraph = element.get("paragraph")
    if isinstance(paragraph, Mapping):
        parts = []
        for run in paragraph.get("elements") or []:
            text_run = run.get("textRun") if isinstance(run, Mapping) else None
            if isinstance(text_run, Mapping):
                parts.append(str(text_run.get("content") or ""))
        return "".join(parts)
    table = element.get("table")
    if isinstance(table, Mapping):
        rows = []
        for row in table.get("tableRows") or []:
            cells = []
            for cell in (row or {}).get("tableCells") or []:
                cell_text = "".join(
                    _doc_element_text(el) for el in (cell or {}).get("content") or []
                )
                cells.append(cell_text.strip())
            rows.append("\t".join(cells))
        return "\n".join(rows) + ("\n" if rows else "")
    return ""


def cmd_docs_get(api: GoogleApi, args: argparse.Namespace) -> dict[str, Any]:
    api.require_scopes("docs", "get")
    rec = api.request("GET", f"{DOCS_API}/{args.document_id}") or {}
    body = rec.get("body") or {}
    text = "".join(
        _doc_element_text(el) for el in body.get("content") or [] if isinstance(el, Mapping)
    )
    return {
        "id": rec.get("documentId") or args.document_id,
        "title": str(rec.get("title") or ""),
        "text": text,
    }


def cmd_docs_create(api: GoogleApi, args: argparse.Namespace) -> dict[str, Any]:
    """Create a Google Doc from approved text (WP33 queued write).

    One write path for file creation: a Drive multipart upload whose
    metadata converts the plain-text body into a native Google Doc —
    the same upload machinery as ``drive upload``, with in-memory
    content instead of a file on disk.
    """
    api.require_scopes("docs", "create")
    metadata: dict[str, Any] = {"name": args.title, "mimeType": _DOCS_GOOGLE_DOC_MIME}
    if args.parent:
        metadata["parents"] = [args.parent]
    boundary = "mwp-doc-create-boundary"
    body = (
        f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n"
        + json.dumps(metadata)
        + f"\r\n--{boundary}\r\nContent-Type: text/plain; charset=UTF-8\r\n\r\n"
    ).encode("utf-8") + str(args.body or "").encode("utf-8") + f"\r\n--{boundary}--".encode("utf-8")
    status, payload = api.raw(
        "POST", f"{DRIVE_UPLOAD_API}/files",
        params={"uploadType": "multipart", "fields": "id,name,mimeType,webViewLink,modifiedTime,trashed"},
        data=body, content_type=f"multipart/related; boundary={boundary}",
    )
    if status >= 400:
        _raise_api_error(status, payload, "POST", "docs create")
    return shape_file(payload or {})


# ─── CLI ──────────────────────────────────────────────────────────────


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="google_api.py",
        description="Google Workspace CLI acting with the owner's stored OAuth token",
    )
    parser.add_argument("--account", help="account alias (accepted, ignored)")
    parser.add_argument("--as", dest="as_email", help="acting identity (accepted, ignored)")
    parser.add_argument("--config", help="connections.yaml for token path / env names")
    parser.add_argument("--token-path", help="explicit token file path")
    services = parser.add_subparsers(dest="service", required=True)

    gmail = services.add_parser("gmail", help="Gmail commands")
    g = gmail.add_subparsers(dest="command", required=True)
    p = g.add_parser("search"); p.add_argument("query"); p.add_argument("--max", type=int, default=10)
    p.set_defaults(fn=cmd_gmail_search)
    p = g.add_parser("get"); p.add_argument("id"); p.set_defaults(fn=cmd_gmail_get)
    p = g.add_parser("labels"); p.add_argument("--create")
    p.set_defaults(fn=cmd_gmail_labels)
    for name, fn in (("send", cmd_gmail_send), ("draft", cmd_gmail_draft)):
        p = g.add_parser(name)
        p.add_argument("--to", required=True)
        p.add_argument("--subject", required=True)
        p.add_argument("--body", required=True)
        p.add_argument("--cc")
        p.set_defaults(fn=fn)
    p = g.add_parser("modify")
    p.add_argument("id")
    p.add_argument("--add-labels")
    p.add_argument("--remove-labels")
    p.set_defaults(fn=cmd_gmail_modify)
    p = g.add_parser("attachments"); p.add_argument("id")
    p.set_defaults(fn=cmd_gmail_attachments)
    p = g.add_parser("attachment"); p.add_argument("id"); p.add_argument("attachment_id")
    p.set_defaults(fn=cmd_gmail_attachment)
    p = g.add_parser("attachment-download")
    p.add_argument("id")
    p.add_argument("--filename")
    p.add_argument("--attachment-id")
    p.add_argument("--output-dir", required=True)
    p.add_argument("--output-name")
    p.set_defaults(fn=cmd_gmail_attachment_download)

    calendar = services.add_parser("calendar", help="Calendar commands")
    c = calendar.add_subparsers(dest="command", required=True)
    p = c.add_parser("list")
    p.add_argument("--start"); p.add_argument("--end")
    p.set_defaults(fn=cmd_calendar_list)
    p = c.add_parser("create")
    p.add_argument("--summary", required=True)
    p.add_argument("--start", required=True)
    p.add_argument("--end", required=True)
    p.add_argument("--location"); p.add_argument("--description"); p.add_argument("--attendees")
    p.add_argument("--send-updates", dest="send_updates",
                   choices=("all", "externalOnly", "none"))
    p.add_argument("--meet", action="store_true")
    p.add_argument("--timezone")
    p.set_defaults(fn=cmd_calendar_create)
    p = c.add_parser("update")
    p.add_argument("event_id", nargs="?")
    p.add_argument("--event-id", dest="event_id_flag")
    p.add_argument("--json", dest="json_payload")
    for flag in ("summary", "title", "start", "end", "status", "location",
                 "description", "attendees"):
        p.add_argument(f"--{flag}")
    p.add_argument("extra", nargs="*", help="extra key=value field pairs")
    p.set_defaults(fn=cmd_calendar_update)
    p = c.add_parser("delete"); p.add_argument("id")
    p.set_defaults(fn=cmd_calendar_delete)

    drive = services.add_parser("drive", help="Drive commands")
    d = drive.add_subparsers(dest="command", required=True)
    p = d.add_parser("search"); p.add_argument("query"); p.add_argument("--max", type=int, default=10)
    p.set_defaults(fn=cmd_drive_search)
    p = d.add_parser("get"); p.add_argument("file_id")
    p.set_defaults(fn=cmd_drive_get)
    p = d.add_parser("upload"); p.add_argument("file_path"); p.add_argument("--parent")
    p.set_defaults(fn=cmd_drive_upload)
    p = d.add_parser("download")
    p.add_argument("file_id", nargs="?")
    p.add_argument("--file-id", dest="file_id_flag")
    p.add_argument("--output")
    p.set_defaults(fn=cmd_drive_download)
    p = d.add_parser("delete"); p.add_argument("file_id")
    p.set_defaults(fn=cmd_drive_delete)
    p = d.add_parser("untrash"); p.add_argument("file_id")
    p.set_defaults(fn=cmd_drive_untrash)
    p = d.add_parser("create-folder"); p.add_argument("name"); p.add_argument("--parent")
    p.set_defaults(fn=cmd_drive_create_folder)
    p = d.add_parser("share")
    p.add_argument("file_id"); p.add_argument("--email", required=True)
    p.add_argument("--role", required=True)
    p.set_defaults(fn=cmd_drive_share)

    contacts = services.add_parser("contacts", help="Contacts commands")
    k = contacts.add_subparsers(dest="command", required=True)
    p = k.add_parser("list"); p.add_argument("--max", type=int, default=50)
    p.set_defaults(fn=cmd_contacts_list)
    p = k.add_parser("search"); p.add_argument("query"); p.add_argument("--max", type=int, default=25)
    p.set_defaults(fn=cmd_contacts_search)
    for name, fn in (("create", cmd_contacts_create), ("update", cmd_contacts_update)):
        p = k.add_parser(name)
        if name == "update":
            p.add_argument("--person-id", required=True)
        for flag in ("given-name", "family-name", "email", "phone", "organization", "note"):
            p.add_argument(f"--{flag}")
        p.set_defaults(fn=fn)
    p = k.add_parser("delete"); p.add_argument("--person-id", required=True)
    p.set_defaults(fn=cmd_contacts_delete)

    sheets = services.add_parser("sheets", help="Sheets commands (WP33)")
    s = sheets.add_subparsers(dest="command", required=True)
    p = s.add_parser("get")
    p.add_argument("spreadsheet_id"); p.add_argument("--range")
    p.set_defaults(fn=cmd_sheets_get)
    p = s.add_parser("append")
    p.add_argument("spreadsheet_id")
    p.add_argument("--values", required=True, help="JSON array of rows, or one flat row")
    p.add_argument("--range")
    p.set_defaults(fn=cmd_sheets_append)

    docs = services.add_parser("docs", help="Docs commands (WP33)")
    o = docs.add_subparsers(dest="command", required=True)
    p = o.add_parser("get"); p.add_argument("document_id")
    p.set_defaults(fn=cmd_docs_get)
    p = o.add_parser("create")
    p.add_argument("--title", required=True)
    p.add_argument("--body", required=True)
    p.add_argument("--parent")
    p.set_defaults(fn=cmd_docs_create)

    return parser


def _api_for(token_path: Path, config: Mapping[str, Any] | None) -> Any:
    """The caller for this business: its own token, or the Composio bridge.

    WP78: a record of kind "composio" in the token slot means Composio
    holds this business's Google connection; every call then goes
    through composio_bridge.ComposioGoogleApi (same surface). Decided
    before any TokenStore exists, because a Composio record carries no
    token for one to load.
    """
    import json

    try:
        record = json.loads(Path(token_path).expanduser().read_text(encoding="utf-8"))
    except Exception:
        record = None
    if isinstance(record, Mapping) and record.get("kind") == "composio":
        import composio_bridge

        return composio_bridge.api_for_record(record)
    return GoogleApi(TokenStore(token_path, config=config))


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    config_path = args.config or os.environ.get("MWP_CONNECTIONS_CONFIG")
    config = load_config_file(config_path)
    token_path = resolve_token_path(
        flag_value=args.token_path, config=config
    )
    try:
        api = _api_for(token_path, config)
        result = args.fn(api, args)
    except NotAuthenticatedError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except GoogleApiError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
