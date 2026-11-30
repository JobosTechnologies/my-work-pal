#!/usr/bin/env python3
"""WP33 — Drive / Contacts / Sheets / Docs on the direct google_api path.

Layers, mirroring how the Gmail/Calendar tests fake the seams:

1. google_api.py commands over a FakeHttp (the pattern from
   test_google_api_cli.py): each read returns shaped data; the scope
   map refuses a token that provably lacks a scope BEFORE any HTTP
   call, and translates a Google insufficient-scopes 403 into the same
   SCOPE_NOT_GRANTED outcome.
2. The provider client with its subprocess seam faked: reads parse the
   CLI output; the two writes are @guarded ActionResults.
3. The review queue end to end: prepare (create_pending_action) does
   NOT execute; approve + webhook_events.execute runs the call through
   the approval gateway, performs the API call and writes audit rows.
4. The daily loop: daily_briefing.collect_drive yields a recent-files
   source when the provider is enabled, and an "unavailable" envelope
   carrying the reason (SCOPE_NOT_GRANTED included) when it is not.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
for sub in ("shared/scripts", "skills/document-preparer/scripts", "skills/daily-briefing/scripts"):
    if str(PLUGIN_ROOT / sub) not in sys.path:
        sys.path.insert(0, str(PLUGIN_ROOT / sub))

import google_api  # noqa: E402
import state_db  # noqa: E402

ORIGINAL_SCOPES = (
    "https://www.googleapis.com/auth/gmail.readonly "
    "https://www.googleapis.com/auth/gmail.compose "
    "https://www.googleapis.com/auth/gmail.send "
    "https://www.googleapis.com/auth/calendar.readonly "
    "https://www.googleapis.com/auth/calendar.events"
)
FULL_SCOPES = ORIGINAL_SCOPES + (
    " https://www.googleapis.com/auth/drive.readonly"
    " https://www.googleapis.com/auth/drive"
    " https://www.googleapis.com/auth/contacts.readonly"
    " https://www.googleapis.com/auth/spreadsheets.readonly"
    " https://www.googleapis.com/auth/spreadsheets"
)


# ─── Fake HTTP seam (same pattern as test_google_api_cli.py) ──────────


class FakeHttp:
    """Routes canned (status, payload) by (method, url fragment)."""

    def __init__(self) -> None:
        self.routes: dict[tuple[str, str], tuple[int, Any]] = {}
        self.calls: list[dict[str, Any]] = []

    def add(self, method: str, fragment: str, payload: Any, status: int = 200) -> None:
        self.routes[(method, fragment)] = (status, payload)

    def request(self, method, url, *, params=None, json_body=None, data=None,
                headers=None, timeout=45):
        self.calls.append({"method": method, "url": url, "params": params,
                           "json_body": json_body, "data": data})
        for (m, fragment), response in self.routes.items():
            if m == method and fragment in url:
                return response
        return 404, {"error": {"message": f"no fake route for {method} {url}"}}


def _write_token(tmp_path: Path, scope: str | None = FULL_SCOPES) -> Path:
    token_path = tmp_path / "google-token.json"
    record: dict[str, Any] = {
        "access_token": "ya29.fake",
        "refresh_token": "1//fake",
        "expires_at": int(time.time()) + 3600,
        "token_type": "Bearer",
    }
    if scope is not None:
        record["scope"] = scope
    token_path.write_text(json.dumps(record))
    return token_path


def _api(tmp_path: Path, http: FakeHttp, scope: str | None = FULL_SCOPES) -> google_api.GoogleApi:
    store = google_api.TokenStore(_write_token(tmp_path, scope))
    return google_api.GoogleApi(store, http=http)


def _args(**kwargs: Any) -> argparse.Namespace:
    return argparse.Namespace(**kwargs)


# ─── 1. google_api reads return shaped data ───────────────────────────


def test_drive_get_returns_metadata(tmp_path):
    http = FakeHttp()
    http.add("GET", "/drive/v3/files/F1", {
        "id": "F1", "name": "Budget 2026.xlsx",
        "mimeType": "application/vnd.google-apps.spreadsheet",
        "webViewLink": "https://drive.example/F1",
        "modifiedTime": "2026-11-30T10:00:00Z", "trashed": False,
        "size": "12345", "parents": ["root"],
        "owners": [{"displayName": "Owner", "emailAddress": "owner@test.com"}],
    })
    out = google_api.cmd_drive_get(_api(tmp_path, http), _args(file_id="F1"))
    assert out["id"] == "F1" and out["name"] == "Budget 2026.xlsx"
    assert out["size"] == 12345 and out["parents"] == ["root"]
    assert out["owners"] == ["owner@test.com"]
    assert out["webViewLink"] == "https://drive.example/F1"


def test_contacts_search_returns_shaped_people(tmp_path):
    http = FakeHttp()
    http.add("GET", "people:searchContacts", {"results": [
        {"person": {"resourceName": "people/c1",
                    "names": [{"displayName": "Ada Lovelace"}],
                    "emailAddresses": [{"value": "ada@test.com"}],
                    "phoneNumbers": [{"value": "+1-555-0110"}]}},
        {"person": {"resourceName": "people/c2",
                    "names": [{"displayName": "Ada Wong"}],
                    "emailAddresses": [{"value": "awong@test.com"}]}},
    ]})
    out = google_api.cmd_contacts_search(_api(tmp_path, http), _args(query="ada", max=25))
    assert [c["name"] for c in out] == ["Ada Lovelace", "Ada Wong"]
    assert out[0]["emails"] == ["ada@test.com"]


def test_sheets_get_returns_values(tmp_path):
    http = FakeHttp()
    http.add("GET", "/spreadsheets/SID/values/", {
        "range": "Sheet1!A1:C3", "majorDimension": "ROWS",
        "values": [["Date", "Item", "Amount"], ["2026-11-01", "Invoice 9", "120.00"]],
    })
    out = google_api.cmd_sheets_get(_api(tmp_path, http), _args(spreadsheet_id="SID", range=None))
    assert out["spreadsheet_id"] == "SID"
    assert out["values"][1] == ["2026-11-01", "Invoice 9", "120.00"]


def test_sheets_append_posts_the_rows(tmp_path):
    http = FakeHttp()
    http.add("POST", ":append", {
        "spreadsheetId": "SID",
        "updates": {"updatedRange": "Sheet1!A4:C4", "updatedRows": 1, "updatedCells": 3},
    })
    out = google_api.cmd_sheets_append(
        _api(tmp_path, http),
        _args(spreadsheet_id="SID", values='["2026-12-01", "Invoice 12", "450.00"]', range=None),
    )
    assert out["updated_range"] == "Sheet1!A4:C4" and out["updated_cells"] == 3
    call = http.calls[-1]
    # A flat JSON array is ONE row; rows-of-rows pass through untouched.
    assert call["json_body"]["values"] == [["2026-12-01", "Invoice 12", "450.00"]]
    assert call["params"]["valueInputOption"] == "USER_ENTERED"


def test_docs_get_extracts_paragraph_and_table_text(tmp_path):
    http = FakeHttp()
    http.add("GET", "/documents/D1", {
        "documentId": "D1", "title": "Call notes",
        "body": {"content": [
            {"paragraph": {"elements": [{"textRun": {"content": "Hello owner\n"}}]}},
            {"paragraph": {"elements": [{"textRun": {"content": "Second line\n"}}]}},
            {"table": {"tableRows": [{"tableCells": [
                {"content": [{"paragraph": {"elements": [{"textRun": {"content": "A1"}}]}}]},
                {"content": [{"paragraph": {"elements": [{"textRun": {"content": "B1"}}]}}]},
            ]}]}},
        ]},
    })
    out = google_api.cmd_docs_get(_api(tmp_path, http), _args(document_id="D1"))
    assert out["title"] == "Call notes"
    assert "Hello owner" in out["text"] and "Second line" in out["text"]
    assert "A1\tB1" in out["text"]


def test_docs_create_uploads_through_the_drive_convert_path(tmp_path):
    captured: dict[str, Any] = {}

    class _Resp:
        status_code = 200

        def json(self):
            return {"id": "D9", "name": "Call notes",
                    "mimeType": "application/vnd.google-apps.document",
                    "webViewLink": "https://docs.example/D9", "trashed": False}

    def fake_post(url, **kwargs):
        captured["url"] = url
        captured["data"] = kwargs.get("data") or b""
        return _Resp()

    api = _api(tmp_path, FakeHttp())
    with patch("requests.post", fake_post):
        out = google_api.cmd_docs_create(api, _args(title="Call notes", body="Approved text", parent=None))
    assert out["id"] == "D9" and out["mimeType"] == "application/vnd.google-apps.document"
    assert "upload/drive/v3/files" in captured["url"]
    body = captured["data"].decode("utf-8", "replace")
    assert "application/vnd.google-apps.document" in body  # convert metadata
    assert "Approved text" in body


# ─── 1b. Scope behaviour ──────────────────────────────────────────────


def test_missing_scope_fails_before_any_api_call(tmp_path):
    http = FakeHttp()
    api = _api(tmp_path, http, scope=ORIGINAL_SCOPES)  # the Nov-28 token's set
    with pytest.raises(google_api.ScopeNotGrantedError) as excinfo:
        google_api.cmd_sheets_get(api, _args(spreadsheet_id="SID", range=None))
    assert "SCOPE_NOT_GRANTED" in str(excinfo.value)
    assert "spreadsheets" in str(excinfo.value)
    assert http.calls == []  # refused locally — no raw 403 round-trip


def test_broader_scope_covers_narrower_reads(tmp_path):
    http = FakeHttp()
    http.add("GET", "/spreadsheets/SID/values/", {"range": "A1", "values": [["x"]]})
    http.add("GET", "/documents/D1", {"documentId": "D1", "title": "t", "body": {"content": []}})
    drive_only = ORIGINAL_SCOPES + " https://www.googleapis.com/auth/drive.readonly"
    api = _api(tmp_path, http, scope=drive_only)
    # drive.readonly is an accepted scope for both reads...
    assert google_api.cmd_sheets_get(api, _args(spreadsheet_id="SID", range=None))["values"] == [["x"]]
    assert google_api.cmd_docs_get(api, _args(document_id="D1"))["id"] == "D1"
    # ...but NOT for the append write, which needs the spreadsheets scope.
    with pytest.raises(google_api.ScopeNotGrantedError):
        google_api.cmd_sheets_append(api, _args(spreadsheet_id="SID", values='["x"]', range=None))


def test_legacy_token_without_recorded_scopes_is_allowed_through(tmp_path):
    http = FakeHttp()
    http.add("GET", "/spreadsheets/SID/values/", {"range": "A1", "values": []})
    api = _api(tmp_path, http, scope=None)  # no "scope" field recorded
    assert google_api.cmd_sheets_get(api, _args(spreadsheet_id="SID", range=None))["values"] == []


def test_google_insufficient_scopes_403_is_translated(tmp_path):
    http = FakeHttp()
    http.add("GET", "/spreadsheets/SID/values/", {
        "error": {"code": 403, "message": "Request had insufficient authentication scopes.",
                  "status": "PERMISSION_DENIED"},
    }, status=403)
    api = _api(tmp_path, http, scope=None)  # legacy token: local check cannot know
    with pytest.raises(google_api.ScopeNotGrantedError) as excinfo:
        google_api.cmd_sheets_get(api, _args(spreadsheet_id="SID", range=None))
    assert "SCOPE_NOT_GRANTED" in str(excinfo.value)
    assert "insufficient" not in str(excinfo.value).lower()  # raw API text does not leak


def test_scope_declarations_cover_the_four_tools():
    import google_oauth
    for scope in (
        "https://www.googleapis.com/auth/drive.readonly",
        "https://www.googleapis.com/auth/drive",
        "https://www.googleapis.com/auth/contacts.readonly",
        "https://www.googleapis.com/auth/spreadsheets.readonly",
        "https://www.googleapis.com/auth/spreadsheets",
    ):
        assert scope in google_oauth.REQUIRED_SCOPES
    for key in (("drive", "search"), ("drive", "get"), ("contacts", "search"),
                ("sheets", "get"), ("sheets", "append"), ("docs", "get"), ("docs", "create")):
        assert google_api.scopes_for(*key), f"no scopes declared for {key}"


# ─── 2. Provider layer (subprocess seam faked) ────────────────────────


def _provider_config(tmp_path: Path) -> dict[str, Any]:
    project = tmp_path / "project"
    project.mkdir(exist_ok=True)
    return {
        "google": {"delegate_email": "owner@test.com", "account_alias": "test"},
        "integrations": {"workspace": {"provider": "google_api", "mode": "direct"}},
        "paths": {"project_root": str(project)},
    }


def _client(tmp_path: Path, run):
    from providers.google_workspace import GoogleWorkspaceClient
    client = GoogleWorkspaceClient(_provider_config(tmp_path))
    client._run = run  # type: ignore[method-assign]
    return client


def _json_run(responses: dict[tuple[str, str], Any], calls: list[list[str]]):
    def run(cmd, timeout=45):
        calls.append(cmd)
        # cmd tail is [..., service, command, ...args]; find the pair.
        for i in range(len(cmd) - 1):
            key = (cmd[i], cmd[i + 1])
            if key in responses:
                payload = responses[key]
                if isinstance(payload, tuple):  # (rc, stderr)
                    return payload[0], "", payload[1]
                return 0, json.dumps(payload), ""
        return 1, "", f"no fake response for {cmd}"
    return run


def test_provider_reads_parse_cli_output(tmp_path):
    calls: list[list[str]] = []
    client = _client(tmp_path, _json_run({
        ("drive", "get"): {"id": "F1", "name": "Budget 2026.xlsx", "mimeType": "application/vnd.google-apps.spreadsheet"},
        ("contacts", "search"): [{"name": "Ada Lovelace", "emails": ["ada@test.com"]}],
        ("sheets", "get"): {"spreadsheet_id": "SID", "range": "Sheet1!A1:B2", "values": [["a", "b"]]},
        ("docs", "get"): {"id": "D1", "title": "Notes", "text": "Hello owner\n"},
    }, calls))
    assert client.files_get("F1")["name"] == "Budget 2026.xlsx"
    assert client.contacts_search("ada")[0]["emails"] == ["ada@test.com"]
    assert client.sheets_read("SID")["values"] == [["a", "b"]]
    assert client.docs_read("D1")["text"] == "Hello owner\n"
    flat = [" ".join(c) for c in calls]
    assert any("drive get F1" in c for c in flat)
    assert any("sheets get SID" in c for c in flat)


def test_provider_read_surfaces_scope_error(tmp_path):
    client = _client(tmp_path, _json_run({
        ("sheets", "get"): (1, "SCOPE_NOT_GRANTED: the stored Google token does not include the scope"),
    }, []))
    with pytest.raises(RuntimeError, match="SCOPE_NOT_GRANTED"):
        client.sheets_read("SID")


def test_provider_writes_are_guarded_action_results(tmp_path, monkeypatch):
    monkeypatch.setenv("CHIEF_OF_STAFF_AUTO_APPROVE", "1")
    calls: list[list[str]] = []
    client = _client(tmp_path, _json_run({
        ("sheets", "append"): {"spreadsheet_id": "SID", "updated_range": "Sheet1!A4:C4", "updated_rows": 1, "updated_cells": 3},
        ("docs", "create"): {"id": "D9", "name": "Call notes", "mimeType": "application/vnd.google-apps.document"},
    }, calls))
    out = client.sheets_append_row("SID", ["2026-12-01", "Invoice 12", "450.00"])
    assert out["success"] is True and out["action"] == "sheets.append"
    assert out["data"]["updated_cells"] == 3
    out = client.docs_create("Call notes", "Approved text")
    assert out["success"] is True and out["action"] == "docs.create"
    assert out["data"]["id"] == "D9"
    flat = [" ".join(c) for c in calls]
    append_cmd = next(c for c in flat if "sheets append" in c)
    assert '["2026-12-01", "Invoice 12", "450.00"]' in append_cmd
    assert any("docs create" in c and "--title Call notes" in c for c in flat)


def test_capabilities_and_risk_for_the_new_actions(tmp_path):
    client = _client(tmp_path, _json_run({}, []))
    for action in ("files.get", "contacts.search", "sheets.read", "sheets.append", "docs.read", "docs.create"):
        assert client.supports(action), action
    from action_risk import get_action_risk
    # Medium, like drive.upload / contacts.create: own-workspace changes
    # that reach nobody outside and are undone by hand — not high like
    # gmail.send, which reaches other people.
    assert get_action_risk("sheets.append") == "medium"
    assert get_action_risk("docs.create") == "medium"


# ─── 3. Queue end to end through the approval gateway ─────────────────


def _inprocess_run(api: google_api.GoogleApi, calls: list[list[str]]):
    """A GoogleWorkspaceClient._run that executes google_api in-process."""
    def run(cmd, timeout=45):
        calls.append(cmd)
        parser = google_api.build_parser()
        try:
            ns = parser.parse_args(cmd[2:])
            result = ns.fn(api, ns)
        except google_api.GoogleApiError as exc:
            return 1, "", str(exc)
        return 0, json.dumps(result), ""
    return run


def _queue_client(tmp_path: Path, http: FakeHttp, scope: str | None = FULL_SCOPES):
    from providers.google_workspace import GoogleWorkspaceClient
    api = _api(tmp_path, http, scope=scope)
    calls: list[list[str]] = []
    client = GoogleWorkspaceClient(_provider_config(tmp_path))
    client._run = _inprocess_run(api, calls)  # type: ignore[method-assign]
    return client, calls


def _execute(cfg: dict[str, Any], client: Any, action_id: str) -> int:
    import webhook_events
    ns = argparse.Namespace(config=None, action_id=action_id, summary=False)
    with patch.object(webhook_events, "load_config", return_value=cfg), \
         patch("workspace_client.get_workspace_client", return_value=client):
        return webhook_events.cmd_execute(ns)


def test_sheets_append_queues_then_executes_through_the_gateway(tmp_path):
    http = FakeHttp()
    http.add("POST", ":append", {
        "spreadsheetId": "SID",
        "updates": {"updatedRange": "Sheet1!A4:C4", "updatedRows": 1, "updatedCells": 3},
    })
    cfg = _provider_config(tmp_path)
    client, cli_calls = _queue_client(tmp_path, http)

    action = state_db.create_pending_action(
        cfg, "sheets.append", "google_api", "SID",
        {"spreadsheet_id": "SID", "values": ["2026-12-01", "Invoice 12", "450.00"]},
        summary="Append the December invoice row",
    )
    assert action is not None
    # Queueing alone must NOT execute anything.
    assert state_db.get_pending_action(cfg, action["id"])["state"] == "requested"
    assert http.calls == [] and cli_calls == []

    state_db.approve_pending_action(cfg, action["id"], approver="owner")
    rc = _execute(cfg, client, action["id"])
    assert rc == 0
    stored = state_db.get_pending_action(cfg, action["id"])
    assert stored["state"] == "executed"
    assert stored["result"]["data"]["updated_cells"] == 3
    assert any(":append" in c["url"] for c in http.calls)
    audit = Path(cfg["paths"]["project_root"]) / ".audit" / "workspace.log"
    assert audit.exists() and "sheets.append" in audit.read_text()


def test_docs_create_queues_then_executes_through_the_gateway(tmp_path):
    cfg = _provider_config(tmp_path)
    client, _calls = _queue_client(tmp_path, FakeHttp())

    class _Resp:
        status_code = 200

        def json(self):
            return {"id": "D9", "name": "Call notes",
                    "mimeType": "application/vnd.google-apps.document",
                    "webViewLink": "https://docs.example/D9", "trashed": False}

    action = state_db.create_pending_action(
        cfg, "docs.create", "google_api", "Call notes",
        {"title": "Call notes", "body": "Approved text"},
        summary="Create the call-notes doc",
    )
    assert action is not None
    state_db.approve_pending_action(cfg, action["id"], approver="owner")
    with patch("requests.post", return_value=_Resp()):
        rc = _execute(cfg, client, action["id"])
    assert rc == 0
    stored = state_db.get_pending_action(cfg, action["id"])
    assert stored["state"] == "executed"
    assert stored["result"]["data"]["id"] == "D9"
    audit = Path(cfg["paths"]["project_root"]) / ".audit" / "workspace.log"
    assert audit.exists() and "docs.create" in audit.read_text()


def test_execution_without_the_scope_stays_approved_with_a_clear_error(tmp_path):
    http = FakeHttp()
    http.add("POST", ":append", {"spreadsheetId": "SID", "updates": {}})
    cfg = _provider_config(tmp_path)
    client, _calls = _queue_client(tmp_path, http, scope=ORIGINAL_SCOPES)

    action = state_db.create_pending_action(
        cfg, "sheets.append", "google_api", "SID",
        {"spreadsheet_id": "SID", "values": ["x"]},
        summary="Append a row",
    )
    assert action is not None
    state_db.approve_pending_action(cfg, action["id"], approver="owner")
    rc = _execute(cfg, client, action["id"])
    assert rc == 1
    stored = state_db.get_pending_action(cfg, action["id"])
    assert stored["state"] == "approved"  # failed executions stay retryable
    assert "SCOPE_NOT_GRANTED" in str(stored.get("last_error") or "")
    assert http.calls == []  # the API was never called


def test_prepare_cli_creates_requested_actions(tmp_path, monkeypatch):
    import sheets_docs_actions
    cfg = _provider_config(tmp_path)
    monkeypatch.setattr(sheets_docs_actions, "load_config", lambda _p: cfg)
    rc = sheets_docs_actions.main([
        "prepare-append", "--spreadsheet-id", "SID",
        "--values", '["2026-12-01", "Invoice 12", "450.00"]',
    ])
    assert rc == 0
    rc = sheets_docs_actions.main([
        "prepare-doc", "--title", "Call notes", "--body", "Approved text",
    ])
    assert rc == 0
    requested = state_db.list_pending_actions(cfg, state="requested")
    by_type = {a["type"]: a for a in requested}
    assert by_type["sheets.append"]["payload"]["values"] == ["2026-12-01", "Invoice 12", "450.00"]
    assert by_type["docs.create"]["payload"]["title"] == "Call notes"


# ─── 4. Daily loop payload source ─────────────────────────────────────


def test_drive_source_lists_recent_files_with_sample_provider(tmp_path):
    import daily_briefing
    cfg = {
        "integrations": {"workspace": {"provider": "sample_google"}},
        "google": {"account_email": "owner@test.com", "delegate_email": "owner@test.com"},
        "paths": {"project_root": str(tmp_path)},
    }
    out = daily_briefing.collect_drive(cfg, tmp_path)
    assert isinstance(out, list) and len(out) == 2
    assert {f["name"] for f in out} == {"Price list — current.pdf", "Supplier terms — Patel Gems.docx"}
    assert "drive" in daily_briefing.SOURCE_NAMES


def test_drive_source_reports_scope_not_granted(tmp_path, monkeypatch):
    import daily_briefing

    class _ScopeLessClient:
        provider_name = "google_api"
        last_files_error = "SCOPE_NOT_GRANTED: the stored Google token does not include the scope this tool needs (drive.readonly)"

        def supports(self, action: str) -> bool:
            return True

        def files_search(self, query: str, max_results: int = 10):
            return []

    monkeypatch.setattr(daily_briefing, "_get_workspace_client", lambda _cfg: _ScopeLessClient())
    out = daily_briefing.collect_drive({"integrations": {"workspace": {"provider": "google_api"}}}, tmp_path)
    assert isinstance(out, dict) and out["status"] == "unavailable"
    assert "SCOPE_NOT_GRANTED" in out["error"]


def test_drive_source_unavailable_when_provider_has_no_files(tmp_path, monkeypatch):
    import daily_briefing

    class _NoFilesClient:
        provider_name = "agent"

        def supports(self, action: str) -> bool:
            return False

    monkeypatch.setattr(daily_briefing, "_get_workspace_client", lambda _cfg: _NoFilesClient())
    out = daily_briefing.collect_drive({"integrations": {"workspace": {"provider": "agent"}}}, tmp_path)
    assert isinstance(out, dict) and out["status"] == "unavailable" and out["items"] == []
