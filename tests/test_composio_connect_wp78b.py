"""WP78b: the web half of the Composio Google connection.

Proven here, against the real HTTP server with the worker seam faked:
the connect road exists only with the web flag on; it always carries
the signed-in owner's own business id (never one from the request);
the start sends the owner only to an https address; the callback turns
the worker's answer into one of three plain outcomes; status never
claims "available" unless both halves agree; disconnect is a pure
forward that works for a signed-in owner. Also: the app ships the
required disclosure, naming Composio before Google's screen.
"""
from __future__ import annotations

import json
import sys
import urllib.parse
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "tests", ROOT / "shared" / "scripts", ROOT / "voice"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from test_web_bridge_wp44 import RunningServer, WorkerFake  # noqa: E402
from web_auth import WorkerApiUnreachable  # noqa: E402

APP = (ROOT / "ui" / "app" / "index.html").read_text(encoding="utf-8")
LINK = "https://connect.composio.dev/link/lk_1"
GMAIL = "https://www.googleapis.com/auth/gmail.readonly"


class ComposioWorker(WorkerFake):
    """WP44's worker fake plus the four /internal/composio steps."""

    def __init__(self):
        super().__init__()
        self.composio: dict[str, tuple[int, dict]] = {
            "status": (200, {"available": True, "via": None, "paused": False}),
            "link": (200, {"redirect_url": LINK, "state": "n1"}),
            "confirm": (200, {"connected": True, "scopes": ["openid", GMAIL]}),
            "disconnect": (200, {"removed": True}),
        }
        self.composio_down = False

    def __call__(self, method, url, token, body, timeout):
        marker = "/internal/composio/"
        if marker in url:
            self.calls.append((method, url, token, body))
            if self.composio_down:
                raise WorkerApiUnreachable("no answer")
            return self.composio[url.split(marker, 1)[1]]
        return super().__call__(method, url, token, body, timeout)

    def steps(self, step: str) -> list[dict]:
        return [c[3] for c in self.calls if c[1].endswith("/internal/composio/" + step)]


def _server(tmp_path, **overrides):
    running = RunningServer(tmp_path, **overrides)
    running.worker = ComposioWorker()
    running.service._worker_http = running.worker
    return running


@pytest.fixture()
def on(tmp_path):
    (tmp_path / "on").mkdir()
    running = _server(tmp_path / "on", composio_google=True)
    yield running
    running.stop()


@pytest.fixture()
def off(tmp_path):
    (tmp_path / "off").mkdir()
    running = _server(tmp_path / "off")
    yield running
    running.stop()


def _get(server, path, cookie=None):
    status, headers, body = server.request("GET", path, cookie=cookie)
    return status, headers, body


# -- status -------------------------------------------------------------------


def test_status_is_available_only_when_both_halves_say_so(on, off):
    for server, expected in ((on, True), (off, False)):
        cookie = server.login()
        status, _, body = _get(server, "/api/google-data", cookie)
        assert status == 200
        assert json.loads(body) == {"available": expected, "via": None, "paused": False}
    on.worker.composio["status"] = (200, {"available": False, "via": None, "paused": False})
    cookie = on.login()
    assert json.loads(_get(on, "/api/google-data", cookie)[2])["available"] is False


def test_status_sends_only_the_owners_own_business_id(on):
    cookie = on.login()
    _get(on, "/api/google-data?business_id=someone-else", cookie)
    assert on.worker.steps("status") == [{"business_id": on.business()["business_id"]}]


def test_status_reports_how_google_is_connected_and_nothing_else(on):
    cookie = on.login()
    on.worker.composio["status"] = (200, {"available": True, "via": "composio", "paused": True,
                                          "connected_account_id": "ca_secret"})
    payload = json.loads(_get(on, "/api/google-data", cookie)[2])
    assert payload == {"available": True, "via": "composio", "paused": True}
    on.worker.composio["status"] = (200, {"available": True, "via": "something", "paused": False})
    assert json.loads(_get(on, "/api/google-data", cookie)[2])["via"] is None


def test_status_never_guesses(on):
    cookie = on.login()
    on.worker.composio["status"] = (404, {"error": "unknown_business"})
    assert json.loads(_get(on, "/api/google-data", cookie)[2])["available"] is False
    on.worker.composio_down = True
    assert _get(on, "/api/google-data", cookie)[0] == 502
    assert _get(on, "/api/google-data")[0] == 401


# -- start --------------------------------------------------------------------


def test_start_does_not_exist_with_the_flag_off(off):
    cookie = off.login()
    assert _get(off, "/connect/google-data/start", cookie)[0] == 404
    assert off.worker.steps("link") == []


def test_start_sends_the_owner_to_composio_with_our_callback(on):
    cookie = on.login()
    status, headers, _ = _get(on, "/connect/google-data/start", cookie)
    assert status == 302 and headers["Location"] == LINK
    assert on.worker.steps("link") == [{
        "business_id": on.business()["business_id"],
        "callback_url": "https://example.test/connect/google-data/callback",
    }]


@pytest.mark.parametrize("answer", [
    (200, {"redirect_url": "http://connect.composio.dev/link/lk_1"}),
    (200, {"redirect_url": "javascript:alert(1)"}),
    (200, {"redirect_url": "https://evil.example/link/lk_1"}),
    (200, {"redirect_url": "https://composio.dev.evil.example/link"}),
    (409, {"error": "composio_refused"}),
])
def test_start_redirects_only_to_composio_over_https(on, answer):
    cookie = on.login()
    on.worker.composio["link"] = answer
    status, headers, _ = _get(on, "/connect/google-data/start", cookie)
    assert status == 302 and headers["Location"].endswith("/app/?google=failed")


def test_start_and_callback_signed_out_go_home(on):
    for path in ("/connect/google-data/start", "/connect/google-data/callback?status=success"):
        status, headers, _ = _get(on, path)
        assert status == 302 and headers["Location"].endswith("/")
    assert on.worker.steps("link") == [] and on.worker.steps("confirm") == []


# -- callback -----------------------------------------------------------------


def _callback(server, cookie, **query):
    path = "/connect/google-data/callback?" + urllib.parse.urlencode(query)
    status, headers, _ = _get(server, path, cookie)
    assert status == 302
    return headers["Location"].rsplit("google=", 1)[1]


def test_callback_confirms_with_the_worker_then_says_connected(on):
    cookie = on.login()
    outcome = _callback(on, cookie, status="success", connected_account_id="ca_1", state="n1",
                        business_id="someone-else")
    assert outcome == "connected"
    assert on.worker.steps("confirm") == [{
        "business_id": on.business()["business_id"],
        "connected_account_id": "ca_1",
        "state": "n1",
    }]


def test_callback_without_gmail_is_partial(on):
    cookie = on.login()
    on.worker.composio["confirm"] = (200, {"connected": True, "scopes": [
        "openid", "https://www.googleapis.com/auth/calendar.readonly"]})
    assert _callback(on, cookie, status="success", connected_account_id="ca_1", state="n1") == "partial"


@pytest.mark.parametrize("status_word, answer", [
    ("failed", (200, {"connected": True, "scopes": [GMAIL]})),
    ("success", (409, {"error": "composio_refused"})),
    ("success", (200, {"connected": False})),
])
def test_callback_failures_are_one_plain_outcome(on, status_word, answer):
    cookie = on.login()
    on.worker.composio["confirm"] = answer
    assert _callback(on, cookie, status=status_word, connected_account_id="ca_1", state="n1") == "failed"
    if status_word != "success":
        assert on.worker.steps("confirm") == []


def test_callback_with_the_flag_off_confirms_nothing(off):
    cookie = off.login()
    assert _callback(off, cookie, status="success", connected_account_id="ca_1", state="n1") == "failed"
    assert off.worker.steps("confirm") == []


def test_callback_when_the_worker_is_down_fails_plainly(on):
    cookie = on.login()
    on.worker.composio_down = True
    assert _callback(on, cookie, status="success", connected_account_id="ca_1", state="n1") == "failed"


# -- disconnect ---------------------------------------------------------------


def test_disconnect_forwards_for_the_owners_own_business(on):
    cookie = on.login()
    status, payload = on.post_json("/api/google-data/disconnect", cookie, {"business_id": "x"})
    assert (status, payload) == (200, {"removed": True})
    assert on.worker.steps("disconnect") == [{"business_id": on.business()["business_id"]}]


def test_disconnect_works_with_the_flag_off(off):
    cookie = off.login()
    assert off.post_json("/api/google-data/disconnect", cookie)[0] == 200


def test_disconnect_refusals_are_plain(on):
    assert on.post_json("/api/google-data/disconnect", None)[0] == 401
    cookie = on.login()
    on.worker.composio["disconnect"] = (409, {"error": "composio_refused", "detail": "x"})
    assert on.post_json("/api/google-data/disconnect", cookie) == (502, {"error": "not_disconnected"})


# -- the app ------------------------------------------------------------------


def test_the_app_ships_the_disclosure_naming_composio_before_google():
    dialog = APP.split('id="gdata-dialog"', 1)[1].split("</div>\n        </div>", 1)[0]
    assert "through Composio" in dialog
    assert "Google&rsquo;s next screen will say &ldquo;Composio&rdquo;" in dialog
    assert "keeps no copy" in dialog and "never uses your data to train AI" in dialog
    assert "Disconnect any time in Settings." in dialog
    assert 'href="/connect/google-data/start"' in dialog
    # The connect road still runs only through this dialog. WP81
    # added reconnect roads to the same start — the Settings link,
    # the detail dialog's link, and the home row's — each gated on
    # the bridge holding the connection and being available (the
    # reconnecting owner passed this disclosure when they first
    # connected). Six mentions in all: the Settings, detail-dialog
    # and disclosure anchors, the home row's JS assignment, and
    # two comments naming the road.
    assert APP.count("/connect/google-data/start") == 6


def test_the_settings_row_notice_and_dialog_ship_hidden():
    for anchor in ('id="gdata-section"', 'id="gdata-notice"', 'id="gdata-dialog"'):
        tag = APP.split(anchor, 1)[1].split(">", 1)[0]
        assert "hidden" in tag, anchor


def test_one_ask_the_finish_setup_email_row_opens_the_disclosure():
    """No second Connect card: the existing "Connect your email" row
    opens the disclosure when the bridge is on, else Connected apps."""
    assert 'id="gdata-card"' not in APP
    assert "if (window.mwpGoogleConnect && window.mwpGoogleConnect()) return;" in APP


def test_the_disclosure_is_read_before_continue():
    # Focus lands on the title, and the description covers the data list.
    assert 'id="gdata-dialog-title" tabindex="-1"' in APP
    desc = APP.split('<div id="gdata-dialog-desc">', 1)[1].split("</ul>", 1)[0]
    assert "keeps no copy" in desc


def test_the_return_outcomes_are_plain():
    assert "Google is connected. Your next brief will include your inbox." in APP
    assert "Google is connected, but WorkPal can\\'t read your email yet." in APP
    assert "Google didn’t finish connecting. Nothing changed." in APP


# -- end to end: the web through the real worker service ----------------------


@pytest.fixture()
def wired(tmp_path, monkeypatch):
    """The web server, with the worker seam running the real
    WorkspaceApiService and provisioner (only Composio is faked)."""
    import composio_bridge as cb
    from mwp_voice.business_registry import BusinessRecord
    from mwp_voice.foundation_bridge import VoiceBridge
    from mwp_voice.workspace_api import WorkspaceApiService
    from mwp_voice.workspace_provision import WorkspaceProvisioner
    from test_composio_bridge_wp78 import ON, FakeComposio, _business

    composio = FakeComposio()
    monkeypatch.setattr(cb, "_default_http", composio)
    for k, v in ON.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("CHIEF_OF_STAFF_HERMES_HOME", str(tmp_path / "standin-home"))
    (tmp_path / "web").mkdir()
    server = _server(tmp_path / "web", composio_google=True)
    prov = WorkspaceProvisioner(registry_path=tmp_path / "reg.json",
                                workspaces_root=tmp_path / "workspaces",
                                default_root=tmp_path / "pilot")
    with VoiceBridge.sample(tmp_path / "ws") as bridge:
        svc = WorkspaceApiService(bridge, provisioner=prov)
        marker = "/internal/composio/"

        def worker(method, url, token, body, timeout):
            if marker in url:
                return svc.composio(url.split(marker, 1)[1], body)
            return ComposioWorker.__call__(server.worker, method, url, token, body, timeout)

        server.service._worker_http = worker
        cookie = server.login()
        business_id = server.business()["business_id"]
        root = tmp_path / "workspaces" / business_id
        root.mkdir(parents=True)
        record = _business(BusinessRecord, root)
        prov._registry.register(BusinessRecord(**{**record.__dict__, "business_id": business_id}))
        yield server, cookie, root, composio
    server.stop()


def test_a_business_with_its_own_token_is_never_sent_to_composio(wired):
    """Typing the start address directly cannot skip the disclosure into a
    stray grant: a business with its own Google token is refused before
    Google's screen, and Composio never hears of it."""
    server, cookie, root, composio = wired
    (root / "google-token.json").write_text(json.dumps({"refresh_token": "1//own"}), encoding="utf-8")
    status, headers, _ = _get(server, "/connect/google-data/start", cookie)
    assert status == 302 and headers["Location"].endswith("/app/?google=failed")
    assert composio.calls == []
    payload = json.loads(_get(server, "/api/google-data", cookie)[2])
    assert payload == {"available": True, "via": "own", "paused": False}


def test_the_whole_connect_road_end_to_end(wired):
    server, cookie, root, composio = wired
    status, headers, _ = _get(server, "/connect/google-data/start", cookie)
    assert status == 302 and headers["Location"].startswith("https://connect.composio.dev/")
    state = composio.calls[0]["json"]["callback_url"].rsplit("state=", 1)[1]
    composio.account["user_id"] = server.business()["business_id"]
    composio.account["scopes"] = ["https://www.googleapis.com/auth/gmail.readonly"]
    from test_composio_bridge_wp78 import ACCOUNT
    outcome = _callback(server, cookie, status="success", connected_account_id=ACCOUNT, state=state)
    assert outcome == "connected"
    assert json.loads((root / "google-token.json").read_text())["kind"] == "composio"
    assert json.loads(_get(server, "/api/google-data", cookie)[2])["via"] == "composio"
    assert server.post_json("/api/google-data/disconnect", cookie) == (200, {"removed": True})
    assert not (root / "google-token.json").exists()


# -- WP84c: Composio grants count for email only when they can read mail -------

import json as _json84c  # noqa: E402
from types import SimpleNamespace as _NS84c  # noqa: E402

from mwp_voice import voice_config as _vc84c  # noqa: E402

_G84c = "https://www.googleapis.com/auth/"


def _finish84c(scopes):
    import web_auth

    client = _NS84c(composio=lambda op, body: (200, {"connected": True, "scopes": scopes}))
    me = _NS84c(config=_NS84c(composio_google=True),
                _google_data_road=lambda owner: (client, "biz-1"))
    query = {"status": ["success"], "connected_account_id": ["ca"], "state": ["s"]}
    return web_auth.AuthService.google_data_finish_for(me, "owner-1", query)


def test_wp84c_a_send_only_grant_is_partial():
    assert _finish84c([_G84c + "gmail.send"]) == "partial"
    assert _finish84c([_G84c + "gmail.readonly"]) == "connected"
    assert _finish84c(["gmail.readonly"]) == "connected"


def test_wp84c_the_app_and_worker_share_one_rule():
    import web_auth

    assert web_auth._GMAIL_READ_SCOPES == _vc84c.GMAIL_READ_SCOPES


def _record84c(root, scope):
    rec = {"kind": "composio", "connected_account_id": "ca-1"}
    if scope is not None:
        rec["scope"] = scope
    (root / "google-token.json").write_text(_json84c.dumps(rec), encoding="utf-8")


_ON84c = {"MWP_COMPOSIO_GOOGLE": "1", "COMPOSIO_API_KEY": "k"}


def test_wp84c_a_held_grant_without_mail_reading_is_not_connected(tmp_path):
    _record84c(tmp_path, [_G84c + "gmail.send", _G84c + "calendar.readonly"])
    assert _vc84c._google_email_connected({}, tmp_path, _ON84c) is False
    assert _vc84c.resolve_calendar_connected({}, tmp_path, _ON84c) is True
    _record84c(tmp_path, [_G84c + "gmail.readonly"])
    assert _vc84c._google_email_connected({}, tmp_path, _ON84c) is True
    _record84c(tmp_path, None)  # nothing reported: can't verify, as before
    assert _vc84c._google_email_connected({}, tmp_path, _ON84c) is True
