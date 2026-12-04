"""WP78a: the Composio bridge for Google data (worker side, ships dark).

Covers the one seam (every Google call goes through Composio's proxy
with the business's connected account, and comes back with Google's own
status, so WorkPal's shapes and error mapping are unchanged), the flag
as the real rollback, the connect road (link -> callback checked against
the stored attempt and Composio -> record), protection of a business's
own token (the pilot's), disconnect at Composio, the readers of the
token slot, and that the key never appears in any error.
"""
from __future__ import annotations

import base64
import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "shared" / "scripts", ROOT / "voice"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import composio_bridge as cb  # noqa: E402
import google_api  # noqa: E402

KEY = "ck_" + "test-key-never-shown"
ACCOUNT = "ca_testaccount01"
BIZ = "biz-ada-1"
ON = {cb.FLAG: "1", cb.KEY_ENV: KEY, cb.AUTH_CONFIG_ENV: "ac_googlesuper01"}


class FakeComposio:
    """Composio's REST API as the bridge uses it; records every request."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.google: list[tuple[str, int, Any]] = []  # (endpoint substring, status, body)
        self.account: dict[str, Any] = {"id": ACCOUNT, "status": "ACTIVE", "user_id": BIZ,
                                        "toolkit": {"slug": "googlesuper"}}
        self.composio_status: int | None = None
        self.composio_body: Any = None
        self.files: dict[str, bytes] = {}
        self.binary: dict[str, Any] | None = None

    def request(self, method, url, *, params=None, json_body=None, data=None, headers=None, timeout=45):
        self.calls.append({"method": method, "url": url, "json": json_body, "headers": headers or {}})
        if url in self.files:
            return 200, self.files[url]
        if self.composio_status is not None:
            return self.composio_status, self.composio_body
        path = url.split("/api/v3.1", 1)[-1]
        if path == "/connected_accounts/link":
            return 201, {"redirect_url": "https://connect.composio.dev/link/lk_1",
                         "connected_account_id": ACCOUNT, "expires_at": "2026-12-05T00:00:00Z"}
        if path == f"/connected_accounts/{ACCOUNT}" and method == "GET":
            return 200, self.account
        if path == f"/connected_accounts/{ACCOUNT}" and method == "DELETE":
            return 200, {"success": True}
        if path == "/tools/execute/proxy":
            endpoint = json_body["endpoint"]
            for needle, status, body in self.google:
                if needle in endpoint:
                    out = {"status": status, "data": body, "headers": {}}
                    if self.binary is not None:
                        out["binary_data"] = self.binary
                    return 200, out
            return 200, {"status": 404, "data": {"error": {"message": "no route"}}}
        return 404, {"error": {"message": "unknown"}}

    def proxied(self) -> list[dict[str, Any]]:
        return [c["json"] for c in self.calls if c["url"].endswith("/tools/execute/proxy")]


@pytest.fixture()
def fake(monkeypatch):
    f = FakeComposio()
    monkeypatch.setattr(cb, "_default_http", f)
    monkeypatch.setattr(cb, "_default_fetch", lambda url, timeout: (200, f.files[url]))
    for k, v in ON.items():
        monkeypatch.setenv(k, v)
    return f


def _record(**extra):
    rec = {"kind": "composio", "toolkit": "googlesuper", "connected_account_id": ACCOUNT,
           "user_id": BIZ}
    rec.update(extra)
    return rec


def _api(fake, **extra):
    return cb.ComposioGoogleApi(_record(**extra), cb.ComposioClient(KEY, http=fake))


# -- the seam -----------------------------------------------------------------


def test_a_google_call_goes_through_the_proxy_with_this_business_account(fake):
    fake.google.append(("/gmail/v1/users/me/messages", 200, {"messages": []}))
    out = _api(fake).request("GET", f"{google_api.GMAIL_API}/messages",
                             params={"q": "is:unread", "maxResults": 5, "labelIds": ["A", "B"]})
    assert out == {"messages": []}
    sent = fake.proxied()[0]
    # Gmail is carried on Google's shared host (the proxy's domain rule).
    assert sent["endpoint"] == "https://www.googleapis.com/gmail/v1/users/me/messages"
    assert sent["method"] == "GET" and sent["connected_account_id"] == ACCOUNT
    assert {"name": "q", "value": "is:unread", "type": "query"} in sent["parameters"]
    assert [p["value"] for p in sent["parameters"] if p["name"] == "labelIds"] == ["A", "B"]
    assert fake.calls[0]["headers"]["x-api-key"] == KEY
    assert fake.calls[0]["url"] == "https://backend.composio.dev/api/v3.1/tools/execute/proxy"


def test_googles_own_answers_keep_their_meaning(fake):
    api = _api(fake)
    fake.google[:] = [("/calendar/", 401, {"error": {"message": "Invalid Credentials"}})]
    with pytest.raises(google_api.NotAuthenticatedError, match="NOT_AUTHENTICATED"):
        api.request("GET", f"{google_api.CALENDAR_API}/events")
    fake.google[:] = [("/drive/", 403, {"error": {"message": "Request had insufficient authentication scopes."}})]
    with pytest.raises(google_api.ScopeNotGrantedError, match="SCOPE_NOT_GRANTED"):
        api.request("GET", f"{google_api.DRIVE_API}/files")
    fake.google[:] = [("/drive/", 404, {"error": {"message": "File not found"}})]
    with pytest.raises(google_api.GoogleApiError, match="File not found"):
        api.request("GET", f"{google_api.DRIVE_API}/files/x")


@pytest.mark.parametrize("status,error,words", [
    (422, google_api.NotAuthenticatedError, "NOT_AUTHENTICATED"),
    (404, google_api.GoogleApiError, "WorkPal support checks it"),
    (401, google_api.GoogleApiError, "ours to fix"),
    (429, google_api.GoogleApiError, "usage limit"),
    (402, google_api.GoogleApiError, "usage limit"),
    (500, google_api.GoogleApiError, "Composio answered 500"),
])
def test_composio_failures_are_plain_and_never_carry_the_key(fake, status, error, words):
    fake.composio_status = status
    fake.composio_body = {"error": {"message": f"bad key {KEY} for account"}}
    with pytest.raises(error) as exc:
        _api(fake).request("GET", f"{google_api.DRIVE_API}/files")
    assert words in str(exc.value)
    assert KEY not in str(exc.value)


def test_a_network_failure_never_echoes_the_request(fake, monkeypatch):
    def boom(*a, **k):
        raise ConnectionError(f"failed with header x-api-key={KEY}")

    monkeypatch.setattr(fake, "request", boom)
    with pytest.raises(cb.ComposioError) as exc:
        cb.ComposioClient(KEY, http=fake).get_account(ACCOUNT)
    assert KEY not in str(exc.value) and "could not be reached" in str(exc.value)


def test_upload_and_download_ride_the_same_seam(fake, tmp_path):
    api = _api(fake)
    fake.google[:] = [("upload/drive/v3/files", 200, {"id": "D9", "name": "Notes",
                                                      "mimeType": "application/vnd.google-apps.document"})]
    args = type("A", (), {"title": "Notes", "body": "Approved text", "parent": None})()
    out = google_api.cmd_docs_create(api, args)
    assert out["id"] == "D9"
    sent = fake.proxied()[-1]
    raw = base64.b64decode(sent["binary_body"]["base64"]).decode("utf-8")
    assert "Approved text" in raw and "application/vnd.google-apps.document" in raw
    assert sent["binary_body"]["content_type"].startswith("multipart/related")

    link = "https://files.composio.example/f1"
    fake.files[link] = b"%PDF-1.7 bytes"
    fake.binary = {"url": link, "content_type": "application/pdf", "size": 14}
    fake.google[:] = [("/drive/v3/files/F1", 200, None)]
    target = tmp_path / "out.pdf"
    args = type("A", (), {"file_id_flag": "F1", "file_id": None, "output": str(target)})()
    got = google_api.cmd_drive_download(api, args)
    assert target.read_bytes() == b"%PDF-1.7 bytes" and got["size"] == 14


def test_scopes_are_checked_only_against_what_composio_reported(fake):
    narrow = _api(fake, scope=["https://www.googleapis.com/auth/gmail.readonly"])
    with pytest.raises(google_api.ScopeNotGrantedError):
        narrow.require_scopes("sheets", "get")
    assert fake.calls == []  # refused locally, nothing sent
    _api(fake).require_scopes("sheets", "get")  # unknown scopes: Google decides


# -- the CLI picks the bridge from the record; the flag is the rollback ---------


def _main(tmp_path, capsys, *argv):
    token = tmp_path / "google-token.json"
    token.write_text(json.dumps(_record()), encoding="utf-8")
    rc = google_api.main(["--token-path", str(token), *argv])
    return rc, capsys.readouterr()


def test_the_cli_reads_mail_through_the_bridge(fake, tmp_path, capsys):
    fake.google[:] = [
        ("/messages/m1", 200, {"id": "m1", "threadId": "t1", "snippet": "Quote attached",
                               "payload": {"headers": [{"name": "Subject", "value": "Quote"},
                                                       {"name": "From", "value": "dana@x.example"}]}}),
        ("/messages", 200, {"messages": [{"id": "m1"}]}),
    ]
    rc, out = _main(tmp_path, capsys, "gmail", "search", "is:unread", "--max", "1")
    assert rc == 0, out.err
    msgs = json.loads(out.out)
    assert msgs[0]["id"] == "m1" and "Quote" in json.dumps(msgs[0])


def test_flag_off_pauses_plainly_and_nothing_reaches_composio(fake, tmp_path, capsys, monkeypatch):
    monkeypatch.delenv(cb.FLAG)
    rc, out = _main(tmp_path, capsys, "gmail", "search", "is:unread")
    assert rc == 1 and "CONNECTION_PAUSED" in out.err
    assert fake.calls == []


def test_an_own_token_never_goes_near_composio(fake, tmp_path):
    token = tmp_path / "google-token.json"
    token.write_text(json.dumps({"access_token": "ya29.x", "refresh_token": "1//r"}), encoding="utf-8")
    assert isinstance(google_api._api_for(token, None), google_api.GoogleApi)


# -- connecting a business -------------------------------------------------------


def _start(tmp_path, now=1000.0):
    return cb.start_connection(tmp_path, BIZ, "https://myworkpal.jobos.us/connect/google-data/callback",
                               now=now)


def test_start_creates_a_link_for_this_business_and_remembers_the_attempt(fake, tmp_path):
    out = _start(tmp_path)
    assert out["redirect_url"] == "https://connect.composio.dev/link/lk_1" and out["state"]
    link = fake.calls[0]["json"]
    # The state rides in the callback, so Composio's return carries it.
    assert link == {"auth_config_id": "ac_googlesuper01", "user_id": BIZ,
                    "callback_url": "https://myworkpal.jobos.us/connect/google-data/callback"
                                    f"?state={out['state']}"}
    attempt = json.loads((tmp_path / cb.ATTEMPT_FILE).read_text())
    assert attempt["connected_account_id"] == ACCOUNT and attempt["nonce"] == out["state"]
    if os.name != "nt":
        assert oct((tmp_path / cb.ATTEMPT_FILE).stat().st_mode & 0o777) == "0o600"


@pytest.mark.parametrize("env_change,words", [
    ({cb.FLAG: ""}, "switched off"),
    ({cb.AUTH_CONFIG_ENV: ""}, cb.AUTH_CONFIG_ENV),
    ({cb.KEY_ENV: ""}, cb.KEY_ENV),
])
def test_start_refuses_without_its_setup(fake, tmp_path, monkeypatch, env_change, words):
    for k, v in env_change.items():
        monkeypatch.setenv(k, v)
    with pytest.raises(cb.ComposioError, match=words):
        _start(tmp_path)
    assert fake.calls == []


def test_start_refuses_a_return_address_that_is_not_https(fake, tmp_path):
    with pytest.raises(cb.ComposioError, match="https"):
        cb.start_connection(tmp_path, BIZ, "http://evil.example/cb")
    assert fake.calls == []


def test_finish_writes_the_record_only_after_composio_confirms(fake, tmp_path):
    state = _start(tmp_path)["state"]
    fake.account["scopes"] = "https://www.googleapis.com/auth/gmail.readonly,https://www.googleapis.com/auth/drive"
    token = tmp_path / "google-token.json"
    out = cb.finish_connection(tmp_path, token, BIZ, ACCOUNT, state, now=1100.0)
    assert out["connected"] is True
    record = json.loads(token.read_text())
    assert record["kind"] == "composio" and record["connected_account_id"] == ACCOUNT
    assert record["scope"] == ["https://www.googleapis.com/auth/gmail.readonly",
                               "https://www.googleapis.com/auth/drive"]
    assert "access_token" not in record and "refresh_token" not in record
    assert not (tmp_path / cb.ATTEMPT_FILE).exists()


def test_finish_never_records_scopes_composio_did_not_report(fake, tmp_path):
    state = _start(tmp_path)["state"]
    token = tmp_path / "google-token.json"
    cb.finish_connection(tmp_path, token, BIZ, ACCOUNT, state, now=1100.0)
    assert "scope" not in json.loads(token.read_text())


@pytest.mark.parametrize("change,words", [
    ({"state": "forged"}, "does not match"),
    ({"account": "ca_someoneelse1"}, "different connection"),
    ({"business": "biz-other-2"}, "another business"),
    ({"now": 1000.0 + cb.ATTEMPT_TTL_SECONDS + 1}, "expired"),
    ({"status": "INITIATED"}, "did not finish"),
    ({"user": "biz-other-2"}, "another business"),
    ({"toolkit": "gmail"}, "not the Google one"),
])
def test_a_callback_that_does_not_check_out_writes_nothing(fake, tmp_path, change, words):
    state = _start(tmp_path)["state"]
    if "status" in change:
        fake.account["status"] = change["status"]
    if "user" in change:
        fake.account["user_id"] = change["user"]
    if "toolkit" in change:
        fake.account["toolkit"] = {"slug": change["toolkit"]}
    token = tmp_path / "google-token.json"
    with pytest.raises(cb.ComposioError, match=words):
        cb.finish_connection(
            tmp_path, token, change.get("business", BIZ), change.get("account", ACCOUNT),
            change.get("state", state), now=change.get("now", 1100.0),
        )
    assert not token.exists()


def test_a_business_own_google_token_is_never_replaced(fake, tmp_path):
    token = tmp_path / "google-token.json"
    own = json.dumps({"access_token": "ya29.pilot", "refresh_token": "1//pilot"})
    state = _start(tmp_path)["state"]
    token.write_text(own, encoding="utf-8")  # imported while Google's screen was open
    with pytest.raises(cb.ComposioError, match="own Google connection"):
        cb.finish_connection(tmp_path, token, BIZ, ACCOUNT, state, now=1100.0)
    assert token.read_text() == own


@pytest.mark.parametrize("where", ["root", "elsewhere"])
def test_start_refuses_a_business_with_its_own_token_before_googles_screen(fake, tmp_path, where):
    own = tmp_path / ("google-token.json" if where == "root" else "elsewhere.json")
    own.write_text(json.dumps({"refresh_token": "1//pilot"}), encoding="utf-8")
    with pytest.raises(cb.ComposioError, match="own Google connection"):
        cb.start_connection(tmp_path, BIZ, "https://myworkpal.jobos.us/cb", own_token_paths=[own])
    assert fake.calls == []  # no link: Composio never sees this business
    assert not (tmp_path / cb.ATTEMPT_FILE).exists()


def test_a_reconnect_removes_the_earlier_account_at_composio(fake, tmp_path):
    token = tmp_path / "google-token.json"
    token.write_text(json.dumps(_record(connected_account_id="ca_earlieraccount1")), encoding="utf-8")
    state = _start(tmp_path)["state"]
    cb.finish_connection(tmp_path, token, BIZ, ACCOUNT, state, now=1100.0)
    assert json.loads(token.read_text())["connected_account_id"] == ACCOUNT
    deleted = [c["url"] for c in fake.calls if c["method"] == "DELETE"]
    assert deleted and deleted[0].endswith("/connected_accounts/ca_earlieraccount1")
    assert not any(u.endswith(f"/connected_accounts/{ACCOUNT}") for u in deleted)


def test_status_counts_an_own_token_wherever_it_lives(tmp_path):
    other = tmp_path / "elsewhere.json"
    other.write_text(json.dumps({"refresh_token": "1//pilot"}), encoding="utf-8")
    out = cb.connection_status(tmp_path / "google-token.json", env={}, own_token_paths=[other])
    assert out["via"] == "own"


def test_disconnect_removes_the_account_at_composio_then_the_record(fake, tmp_path):
    token = tmp_path / "google-token.json"
    token.write_text(json.dumps(_record()), encoding="utf-8")
    assert cb.remove_connection(token) == {"removed": True}
    assert any(c["method"] == "DELETE" and c["url"].endswith(f"/connected_accounts/{ACCOUNT}")
               for c in fake.calls)
    assert not token.exists()
    own = tmp_path / "own.json"
    own.write_text(json.dumps({"refresh_token": "1//r"}), encoding="utf-8")
    assert cb.remove_connection(own)["reason"] == "not_composio" and own.exists()


def test_a_failed_composio_delete_keeps_the_record(fake, tmp_path):
    token = tmp_path / "google-token.json"
    token.write_text(json.dumps(_record()), encoding="utf-8")
    fake.composio_status, fake.composio_body = 500, {}
    with pytest.raises(cb.ComposioError):
        cb.remove_connection(token)
    assert token.exists()  # never "disconnected" while Composio still holds it


# -- the worker routes -------------------------------------------------------------


@pytest.fixture()
def service(tmp_path, monkeypatch, fake):
    from mwp_voice.business_registry import BusinessRecord
    from mwp_voice.foundation_bridge import VoiceBridge
    from mwp_voice.workspace_api import WorkspaceApiService
    from mwp_voice.workspace_provision import WorkspaceProvisioner

    monkeypatch.setenv("CHIEF_OF_STAFF_HERMES_HOME", str(tmp_path / "standin-home"))
    prov = WorkspaceProvisioner(registry_path=tmp_path / "reg.json",
                                workspaces_root=tmp_path / "workspaces",
                                default_root=tmp_path / "pilot")
    biz_root = tmp_path / "workspaces" / BIZ
    biz_root.mkdir(parents=True)
    prov._registry.register(_business(BusinessRecord, biz_root))
    with VoiceBridge.sample(tmp_path / "ws") as bridge:
        yield WorkspaceApiService(bridge, provisioner=prov), biz_root


def _business(BusinessRecord, root):
    import dataclasses

    names = {f.name for f in dataclasses.fields(BusinessRecord)}
    values = {"business_id": BIZ, "workspace_root": str(root), "business_number": "+15550100",
              "owner_phone": "+15550101", "caller_id": "+15550100", "business_name": "Ada's Bakery", "number": "+15550100"}
    return BusinessRecord(**{k: v for k, v in values.items() if k in names})


def test_worker_routes_connect_one_named_business(service):
    svc, root = service
    status, out = svc.composio("link", {"business_id": BIZ,
                                        "callback_url": "https://myworkpal.jobos.us/cb"})
    assert status == 200 and out["redirect_url"].startswith("https://")
    status, out = svc.composio("confirm", {"business_id": BIZ, "connected_account_id": ACCOUNT,
                                           "state": out["state"]})
    assert status == 200 and out["connected"] is True
    assert json.loads((root / "google-token.json").read_text())["kind"] == "composio"
    status, out = svc.composio("disconnect", {"business_id": BIZ})
    assert status == 200 and out["removed"] is True


def test_worker_routes_never_fall_back_to_the_pilot(service, tmp_path):
    svc, _ = service
    assert svc.composio("link", {"callback_url": "https://x.example/cb"})[0] == 400
    assert svc.composio("link", {"business_id": "nope", "callback_url": "https://x.example/cb"})[0] == 404
    assert not (tmp_path / "pilot" / "google-token.json").exists()


def test_flag_off_the_routes_do_not_exist_but_disconnect_always_works(service, monkeypatch):
    svc, root = service
    monkeypatch.delenv(cb.FLAG)
    assert svc.composio("link", {"business_id": BIZ})[0] == 404
    assert svc.composio("confirm", {"business_id": BIZ})[0] == 404
    (root / "google-token.json").write_text(json.dumps(_record()), encoding="utf-8")
    status, out = svc.composio("disconnect", {"business_id": BIZ})
    assert status == 200 and out["removed"] is True


def test_status_says_how_this_business_is_connected_even_with_the_flag_off(service, monkeypatch):
    svc, root = service
    assert svc.composio("status", {"business_id": BIZ}) == (
        200, {"available": True, "via": None, "paused": False})
    (root / "google-token.json").write_text(json.dumps(_record()), encoding="utf-8")
    monkeypatch.delenv(cb.FLAG)
    assert svc.composio("status", {"business_id": BIZ}) == (
        200, {"available": False, "via": "composio", "paused": True})
    (root / "google-token.json").write_text(json.dumps({"refresh_token": "1//r"}), encoding="utf-8")
    assert svc.composio("status", {"business_id": BIZ})[1]["via"] == "own"
    assert svc.composio("status", {"business_id": "nope"})[0] == 404


# -- the other readers of the token slot ---------------------------------------------


def test_email_connected_follows_the_flag(tmp_path):
    from mwp_voice.voice_config import resolve_email_connected

    (tmp_path / "google-token.json").write_text(json.dumps(_record()), encoding="utf-8")
    assert resolve_email_connected(None, tmp_path, env=ON) is True
    assert resolve_email_connected(None, tmp_path, env={**ON, cb.FLAG: ""}) is False
    assert resolve_email_connected(None, tmp_path, env={**ON, cb.KEY_ENV: ""}) is False


def test_oauth_helpers_never_treat_the_record_as_a_token(fake, tmp_path):
    import google_oauth

    token = tmp_path / "google-token.json"
    token.write_text(json.dumps(_record()), encoding="utf-8")
    cfg = {"google": {"auth": {"oauth": {"token_path": str(token)}}}}
    with pytest.raises(google_oauth.GoogleOAuthConfigError, match="Composio"):
        google_oauth.load_user_credentials(cfg, environ={"MWP_GOOGLE_OAUTH_CLIENT_ID": "x",
                                                         "MWP_GOOGLE_OAUTH_CLIENT_SECRET": "y"})
    out = google_oauth.revoke_stored_token(cfg, http_post=lambda *a: pytest.fail("Google revoke called"))
    assert out == {"revoked": True, "token_file_removed": True, "via": "composio"}
    assert not token.exists()


# -- code review fixes --------------------------------------------------------


def test_a_downloaded_json_file_keeps_its_exact_bytes(fake, tmp_path):
    link = "https://files.composio.example/j1"
    original = b'{"b": 1,   "a": [2]}\n'
    fake.files[link] = original
    fake.binary = {"url": link, "content_type": "application/json", "size": len(original)}
    fake.google[:] = [("/drive/v3/files/J1", 200, None)]
    target = tmp_path / "out.json"
    args = type("A", (), {"file_id_flag": "J1", "file_id": None, "output": str(target)})()
    google_api.cmd_drive_download(_api(fake), args)
    assert target.read_bytes() == original


def test_a_composio_network_blip_is_a_plain_cli_error(fake, tmp_path, capsys, monkeypatch):
    def boom(*a, **k):
        raise ConnectionError("reset")

    monkeypatch.setattr(fake, "request", boom)
    rc, out = _main(tmp_path, capsys, "gmail", "search", "is:unread")
    assert rc == 1 and "could not be reached" in out.err and "Traceback" not in out.err


def test_the_key_is_redacted_before_the_message_is_cut(fake):
    fake.composio_status = 500
    fake.composio_body = {"error": {"message": "x" * 290 + KEY}}
    with pytest.raises(google_api.GoogleApiError) as exc:
        _api(fake).request("GET", f"{google_api.DRIVE_API}/files")
    assert KEY[:8] not in str(exc.value)


@pytest.mark.parametrize("field", ["user_id", "toolkit"])
def test_confirm_needs_composio_to_name_the_business_and_toolkit(fake, tmp_path, field):
    state = _start(tmp_path)["state"]
    fake.account.pop(field)
    with pytest.raises(cb.ComposioError):
        cb.finish_connection(tmp_path, tmp_path / "google-token.json", BIZ, ACCOUNT, state, now=1100.0)


def test_a_corrupt_attempt_file_is_a_plain_refusal(fake, tmp_path):
    (tmp_path / cb.ATTEMPT_FILE).write_text('{"created": "soon"}', encoding="utf-8")
    with pytest.raises(cb.ComposioError, match="No Google connection was started"):
        cb.finish_connection(tmp_path, tmp_path / "t.json", BIZ, ACCOUNT, "s", now=1.0)


def test_one_business_cannot_confirm_with_another_business_attempt(fake, tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir(), b.mkdir()
    state = cb.start_connection(a, BIZ, "https://x.example/cb", now=1000.0)["state"]
    with pytest.raises(cb.ComposioError, match="No Google connection was started"):
        cb.finish_connection(b, b / "google-token.json", "biz-other-2", ACCOUNT, state, now=1100.0)
    assert not (b / "google-token.json").exists()


def test_confirm_clears_the_connecting_business_health_not_the_pilot(service, monkeypatch):
    from mwp_voice import core_five

    svc, root = service
    cleared = []
    monkeypatch.setattr(core_five, "clear_connection_health", lambda r: cleared.append(Path(r)))
    status, out = svc.composio("link", {"business_id": BIZ, "callback_url": "https://x.example/cb"})
    status, out = svc.composio("confirm", {"business_id": BIZ, "connected_account_id": ACCOUNT,
                                           "state": out["state"]})
    assert status == 200 and cleared == [root]
    assert "workspace_root" not in out  # never sent to the web


def test_the_token_import_never_writes_a_composio_record(tmp_path):
    from mwp_voice.workspace_provision import WorkspaceProvisioner

    prov = WorkspaceProvisioner(registry_path=tmp_path / "reg.json",
                                workspaces_root=tmp_path / "w", default_root=tmp_path / "pilot")
    status, out = prov.import_google_token({"kind": "composio", "connected_account_id": "ca_other",
                                            "refresh_token": "x", "scope": "y"})
    assert status == 400 and not (tmp_path / "pilot" / "google-token.json").exists()


def test_reconnecting_to_our_own_app_removes_the_account_at_composio(fake, tmp_path):
    from mwp_voice.workspace_provision import WorkspaceProvisioner

    prov = WorkspaceProvisioner(registry_path=tmp_path / "reg.json",
                                workspaces_root=tmp_path / "w", default_root=tmp_path / "pilot")
    (tmp_path / "pilot").mkdir()
    token = tmp_path / "pilot" / "google-token.json"
    token.write_text(json.dumps(_record()), encoding="utf-8")
    status, _ = prov.import_google_token({"refresh_token": "1//own", "scope": "https://www.googleapis.com/auth/gmail.readonly"})
    assert status == 200
    assert json.loads(token.read_text())["refresh_token"] == "1//own"
    assert any(c["method"] == "DELETE" for c in fake.calls)  # the exit leaves nothing live


def test_the_health_disconnect_removes_the_account_at_composio(fake, tmp_path):
    import connection_health

    token = tmp_path / "google-token.json"
    token.write_text(json.dumps(_record()), encoding="utf-8")
    cfg = {"google": {"auth": {"oauth": {"token_path": str(token)}}},
           "paths": {"project_root": str(tmp_path)}}
    out = connection_health.disconnect(cfg)
    assert out["token_file_removed"] is True and not token.exists()
    assert any(c["method"] == "DELETE" for c in fake.calls)


def test_an_own_token_imported_while_composio_answered_is_never_replaced(fake, tmp_path):
    import threading

    state = _start(tmp_path)["state"]
    token = tmp_path / "google-token.json"
    own = json.dumps({"access_token": "ya29.own", "refresh_token": "1//own"})
    lock = threading.Lock()
    real_get = fake.request

    def slow_get(method, url, **kw):
        if method == "GET" and "/connected_accounts/" in url:
            with lock:  # the import, under the worker's lock, lands now
                token.write_text(own, encoding="utf-8")
        return real_get(method, url, **kw)

    fake.request = slow_get
    with pytest.raises(cb.ComposioError, match="own Google connection"):
        cb.finish_connection(tmp_path, token, BIZ, ACCOUNT, state, now=1100.0, commit_lock=lock)
    assert token.read_text() == own
