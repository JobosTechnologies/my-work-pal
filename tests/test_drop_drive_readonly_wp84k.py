"""WP84k: stop asking Google for ``drive.readonly``.

``drive`` already covers every read ``drive.readonly`` allowed, and both
are restricted scopes. Asking for both puts a redundant restricted scope
on the consent screen and in Google's app verification. Older workspace
configs still list it; they must stop asking for it without a health
warning, and tokens granted with it must keep working (covered by
test_google_tools_wp33's drive.readonly read test).
"""
from __future__ import annotations

import sys
import urllib.parse
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
for sub in ("shared/scripts", "voice"):
    if str(ROOT / sub) not in sys.path:
        sys.path.insert(0, str(ROOT / sub))

import connection_health  # noqa: E402
import google_api  # noqa: E402
import google_oauth  # noqa: E402

READONLY = "https://www.googleapis.com/auth/drive.readonly"
DRIVE = "https://www.googleapis.com/auth/drive"
ENV = {"MWP_GOOGLE_OAUTH_CLIENT_ID": "client-id-marker",
       "MWP_GOOGLE_OAUTH_CLIENT_SECRET": "client-secret-marker"}


def _config(tmp_path, scopes):
    return {
        "google": {"account_email": "owner@example.com", "auth": {"mode": "oauth_user", "oauth": {
            "client_id_env": "MWP_GOOGLE_OAUTH_CLIENT_ID",
            "client_secret_env": "MWP_GOOGLE_OAUTH_CLIENT_SECRET",
            "redirect_uri": google_oauth.DEFAULT_REDIRECT_URI,
            "token_path": str(tmp_path / "google-token.json"),
            "scopes": list(scopes),
        }}},
        "connections": {"allow_live_probe": False},
    }


def _consent_scopes(settings):
    url = google_oauth.build_authorization_url(settings, state="s")
    return urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["scope"][0].split()


def test_default_request_has_drive_but_not_drive_readonly():
    assert DRIVE in google_oauth.REQUIRED_SCOPES
    assert READONLY not in google_oauth.REQUIRED_SCOPES


def test_new_workspace_config_does_not_ask_for_drive_readonly():
    from mwp_voice import workspace_provision
    assert READONLY not in workspace_provision._GOOGLE_SCOPES
    assert DRIVE in workspace_provision._GOOGLE_SCOPES
    assert set(workspace_provision._GOOGLE_SCOPES) == set(google_oauth.REQUIRED_SCOPES)


def test_older_config_listing_both_stops_asking_for_drive_readonly(tmp_path):
    older = [*google_oauth.REQUIRED_SCOPES[:5], READONLY, *google_oauth.REQUIRED_SCOPES[5:]]
    settings = google_oauth.load_oauth_settings(_config(tmp_path, older), ENV)
    assert READONLY not in settings.scopes
    asked = _consent_scopes(settings)
    assert READONLY not in asked and DRIVE in asked
    assert set(asked) == set(google_oauth.REQUIRED_SCOPES)


def test_older_config_listing_both_passes_the_health_check(tmp_path):
    older = [*google_oauth.REQUIRED_SCOPES, READONLY]
    report = connection_health.config_shape_report(_config(tmp_path, older))
    check = next(c for c in report["checks"] if c["name"] == "scopes_exact")
    assert check["ok"] is True, check["detail"]


def test_drive_readonly_alone_is_kept_because_nothing_covers_it(tmp_path):
    # Only dropped when ``drive`` is also asked for; never silently
    # widened or narrowed otherwise.
    settings = google_oauth.load_oauth_settings(_config(tmp_path, [READONLY]), ENV)
    assert settings.scopes == (READONLY,)


def test_every_drive_read_still_accepts_a_drive_only_token():
    for key in (("drive", "search"), ("drive", "get"), ("drive", "download"),
                ("sheets", "get"), ("docs", "get")):
        assert DRIVE in google_api.scopes_for(*key), key


def test_templates_do_not_ask_for_drive_readonly():
    for name in ("connections.pilot.yaml.example", "connections.google.yaml.example"):
        data = yaml.safe_load((ROOT / "shared" / "config" / name).read_text(encoding="utf-8"))
        scopes = data["google"]["auth"]["oauth"]["scopes"]
        assert READONLY not in scopes and DRIVE in scopes, name


def _api_with(tmp_path, scope, http):
    import json, time
    token = tmp_path / "google-token.json"
    token.write_text(json.dumps({"access_token": "ya29.fake", "refresh_token": "1//fake",
                                 "expires_at": int(time.time()) + 3600, "token_type": "Bearer",
                                 "scope": scope}))
    return google_api.GoogleApi(google_api.TokenStore(token), http=http)


class _Http:
    def __init__(self):
        self.calls = []

    def request(self, method, url, *, params=None, json_body=None, data=None, headers=None, timeout=45):
        self.calls.append(url)
        return 200, {"files": []}


def test_a_token_from_todays_sign_in_can_search_drive(tmp_path):
    import argparse
    http = _Http()
    api = _api_with(tmp_path, " ".join(google_oauth.REQUIRED_SCOPES), http)
    out = google_api.cmd_drive_search(api, argparse.Namespace(query="name contains 'x'", max=5))
    assert out == [] and http.calls, "the drive search reached Google"


def test_missing_drive_names_the_scope_sign_in_asks_for(tmp_path):
    import argparse
    import pytest
    gmail_only = "https://www.googleapis.com/auth/gmail.readonly"
    api = _api_with(tmp_path, gmail_only, _Http())
    with pytest.raises(google_api.ScopeNotGrantedError) as exc:
        google_api.cmd_drive_search(api, argparse.Namespace(query="x", max=5))
    assert f"({DRIVE})" in str(exc.value)
    assert READONLY not in str(exc.value)
