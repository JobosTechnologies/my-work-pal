#!/usr/bin/env python3
"""Tests for shared/scripts/google_api.py (WP7 wiring).

The CLI surface is a contract with two callers — providers/google_workspace.py
(--account/--as globals, flag-style ids) and google_client.py (positional ids,
--json payloads) — so argument parsing for both dialects is pinned here.
Token handling is tested with the HTTP layer mocked: no network, no real
credentials.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import time
from pathlib import Path

import pytest

import google_api
from google_api import (
    GoogleApi,
    NotAuthenticatedError,
    TokenStore,
    build_parser,
    shape_event,
    shape_message,
)

CLIENT_ENV = {
    "MWP_GOOGLE_OAUTH_CLIENT_ID": "test-client-id",
    "MWP_GOOGLE_OAUTH_CLIENT_SECRET": "test-client-secret",
}


def _write_token(path: Path, *, expires_at: int, access: str = "old-token") -> Path:
    path.write_text(json.dumps({
        "access_token": access,
        "refresh_token": "test-refresh-token",
        "token_type": "Bearer",
        "expires_at": expires_at,
        "obtained_at": int(time.time()),
    }))
    return path


# ─── argument parsing: the two caller dialects ────────────────────────


def _parse(argv: list[str]) -> argparse.Namespace:
    return build_parser().parse_args(argv)


def test_provider_dialect_parses():
    args = _parse(["--account", "pilot", "--as", "jobostech@gmail.com",
                   "gmail", "search", "in:inbox", "--max", "5"])
    assert args.fn is google_api.cmd_gmail_search
    assert args.query == "in:inbox" and args.max == 5

    args = _parse(["calendar", "list"])
    assert args.fn is google_api.cmd_calendar_list
    assert args.start is None and args.end is None

    args = _parse(["calendar", "update", "--event-id", "evt1", "--status", "cancelled"])
    assert args.fn is google_api.cmd_calendar_update
    assert args.event_id_flag == "evt1" and args.status == "cancelled"

    args = _parse(["gmail", "modify", "msg1", "--add-labels", "TRASH",
                   "--remove-labels", "INBOX"])
    assert args.fn is google_api.cmd_gmail_modify

    args = _parse(["drive", "download", "--file-id", "f1", "--output", "/tmp/x"])
    assert args.fn is google_api.cmd_drive_download
    assert args.file_id_flag == "f1"

    args = _parse(["gmail", "labels", "--create", "Clients"])
    assert args.fn is google_api.cmd_gmail_labels and args.create == "Clients"

    args = _parse(["contacts", "create", "--given-name", "Ada", "--email", "ada@x.example"])
    assert args.fn is google_api.cmd_contacts_create


def test_google_client_dialect_parses():
    args = _parse(["gmail", "get", "msg9"])
    assert args.fn is google_api.cmd_gmail_get and args.id == "msg9"

    args = _parse(["calendar", "create", "--summary", "Call", "--start",
                   "2026-11-29T10:00:00Z", "--end", "2026-11-29T11:00:00Z",
                   "--attendees", "a@x.example,b@x.example"])
    assert args.fn is google_api.cmd_calendar_create

    args = _parse(["calendar", "update", "evt7", "--json", '{"summary": "Moved"}'])
    assert args.fn is google_api.cmd_calendar_update
    assert args.event_id == "evt7" and args.json_payload == '{"summary": "Moved"}'

    args = _parse(["drive", "download", "f2"])
    assert args.fn is google_api.cmd_drive_download and args.file_id == "f2"

    args = _parse(["calendar", "delete", "evt3"])
    assert args.fn is google_api.cmd_calendar_delete


def test_contacts_help_surface_matches_foundation_probe():
    from providers.google_contacts import probe_cli_contacts

    script = Path(google_api.__file__)
    surface = probe_cli_contacts(script)
    assert surface is not None
    assert {"list", "create", "update", "delete"} <= set(surface)


# ─── token handling (HTTP mocked) ─────────────────────────────────────


def test_fresh_token_used_without_refresh(tmp_path):
    token_path = _write_token(tmp_path / "tok.json", expires_at=int(time.time()) + 3600)
    store = TokenStore(token_path, environ={})
    assert store.access_token() == "old-token"


def test_expired_token_refreshes_and_persists_0600(tmp_path):
    token_path = _write_token(tmp_path / "tok.json", expires_at=int(time.time()) - 10)
    calls = []

    def fake_post(url, data):
        calls.append((url, data))
        return 200, {"access_token": "new-token", "expires_in": 3600,
                     "token_type": "Bearer"}

    store = TokenStore(token_path, environ=dict(CLIENT_ENV), http_post=fake_post)
    assert store.access_token() == "new-token"
    assert calls and calls[0][1]["grant_type"] == "refresh_token"
    record = json.loads(token_path.read_text())
    assert record["access_token"] == "new-token"
    assert record["refresh_token"] == "test-refresh-token"  # preserved
    assert (os.stat(token_path).st_mode & 0o777) == 0o600


def test_expired_token_without_client_env_is_a_clear_error(tmp_path):
    token_path = _write_token(tmp_path / "tok.json", expires_at=int(time.time()) - 10)
    store = TokenStore(token_path, environ={})
    with pytest.raises(NotAuthenticatedError) as excinfo:
        store.access_token()
    message = str(excinfo.value)
    assert "NOT_AUTHENTICATED" in message
    assert "MWP_GOOGLE_OAUTH_CLIENT_ID" in message
    assert "test-refresh-token" not in message  # never leaks a credential


def test_missing_token_file_is_a_clear_error(tmp_path):
    store = TokenStore(tmp_path / "absent.json", environ={})
    with pytest.raises(NotAuthenticatedError) as excinfo:
        store.access_token()
    assert "NOT_AUTHENTICATED" in str(excinfo.value)


# ─── shaping ──────────────────────────────────────────────────────────


def test_shape_message_matches_sample_contract():
    body_b64 = base64.urlsafe_b64encode(b"Hello there").decode("ascii")
    msg = {
        "id": "m1",
        "threadId": "t1",
        "labelIds": ["INBOX", "UNREAD"],
        "snippet": "Hello…",
        "internalDate": "1795890000000",
        "payload": {
            "mimeType": "multipart/mixed",
            "headers": [
                {"name": "From", "value": "Ada <ada@x.example>"},
                {"name": "To", "value": "jobostech@gmail.com"},
                {"name": "Subject", "value": "Quote"},
                {"name": "Date", "value": "Sat, 28 Nov 2026 09:00:00 -0500"},
            ],
            "parts": [
                {"mimeType": "text/plain", "body": {"data": body_b64}},
                {"mimeType": "application/pdf", "filename": "q.pdf",
                 "body": {"attachmentId": "a1", "size": 42}},
            ],
        },
    }
    shaped = shape_message(msg)
    assert shaped["id"] == "m1" and shaped["thread_id"] == "t1"
    assert shaped["from"] == "Ada <ada@x.example>"
    assert shaped["subject"] == "Quote"
    assert shaped["body"] == "Hello there"
    assert shaped["tags"] == ["INBOX", "UNREAD"]
    assert shaped["unread"] is True
    assert shaped["has_attachments"] is True


def test_shape_event_flattens_api_resource():
    event = {
        "id": "e1",
        "summary": "Viewing",
        "start": {"dateTime": "2026-11-29T10:00:00-05:00"},
        "end": {"dateTime": "2026-11-29T10:30:00-05:00"},
        "attendees": [{"email": "sarah@x.example"}],
        "organizer": {"email": "jobostech@gmail.com"},
        "status": "confirmed",
        "location": "Showroom",
    }
    shaped = shape_event(event)
    assert shaped["summary"] == shaped["title"] == "Viewing"
    assert shaped["start"] == "2026-11-29T10:00:00-05:00"
    assert shaped["attendees"] == ["sarah@x.example"]
    assert shaped["organizer"] == "jobostech@gmail.com"


# ─── command dispatch with a fake HTTP layer ──────────────────────────


class FakeHttp:
    """Records calls; serves canned responses by (method, url fragment)."""

    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def request(self, method, url, *, params=None, json_body=None, data=None,
                headers=None, timeout=45):
        self.calls.append((method, url, params, json_body))
        matches = [
            (len(fragment), response)
            for (m, fragment), response in self.routes.items()
            if m == method and fragment in url
        ]
        if matches:
            return max(matches, key=lambda item: item[0])[1]
        raise AssertionError(f"unexpected call {method} {url}")


def _api(tmp_path, http) -> GoogleApi:
    token_path = _write_token(tmp_path / "tok.json", expires_at=int(time.time()) + 3600)
    return GoogleApi(TokenStore(token_path, environ={}), http=http)


def test_gmail_search_lists_then_fetches(tmp_path):
    http = FakeHttp({
        ("GET", "/messages"): (200, {"messages": [{"id": "m1"}]}),
        ("GET", "/messages/m1"): (200, {
            "id": "m1", "threadId": "t1", "labelIds": ["INBOX"], "snippet": "s",
            "payload": {"headers": [{"name": "Subject", "value": "Hi"}], "parts": []},
        }),
    })
    args = argparse.Namespace(query="in:inbox", max=5)
    out = google_api.cmd_gmail_search(_api(tmp_path, http), args)
    assert len(out) == 1 and out[0]["subject"] == "Hi"
    assert http.calls[0][2] == {"q": "in:inbox", "maxResults": 5}


def test_calendar_list_shapes_events(tmp_path):
    http = FakeHttp({
        ("GET", "/events"): (200, {"items": [{
            "id": "e1", "summary": "Sync",
            "start": {"dateTime": "2026-11-29T10:00:00Z"},
            "end": {"dateTime": "2026-11-29T11:00:00Z"},
        }]}),
    })
    args = argparse.Namespace(start="2026-11-29T00:00:00Z", end="2026-12-06T00:00:00Z")
    out = google_api.cmd_calendar_list(_api(tmp_path, http), args)
    assert out[0]["summary"] == "Sync" and out[0]["start"].startswith("2026-11-29")


def test_gmail_modify_posts_label_changes(tmp_path):
    http = FakeHttp({
        ("POST", "/modify"): (200, {"id": "m1", "labelIds": ["TRASH"]}),
    })
    args = argparse.Namespace(id="m1", add_labels="TRASH", remove_labels="INBOX,UNREAD")
    out = google_api.cmd_gmail_modify(_api(tmp_path, http), args)
    assert out["labelIds"] == ["TRASH"]
    assert http.calls[0][3] == {"addLabelIds": ["TRASH"],
                                "removeLabelIds": ["INBOX", "UNREAD"]}


def test_api_error_raises_with_status(tmp_path):
    http = FakeHttp({
        ("GET", "/events"): (403, {"error": {"message": "insufficient permissions"}}),
    })
    args = argparse.Namespace(start=None, end=None)
    with pytest.raises(google_api.GoogleApiError) as excinfo:
        google_api.cmd_calendar_list(_api(tmp_path, http), args)
    assert "403" in str(excinfo.value)
