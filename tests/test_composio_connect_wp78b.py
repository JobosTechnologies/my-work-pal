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
for _p in (ROOT, ROOT / "tests"):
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
    (409, {"error": "composio_refused"}),
])
def test_start_never_redirects_anywhere_but_https(on, answer):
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
    # The only road to the start route is through this dialog.
    assert APP.count("/connect/google-data/start") == 1


def test_the_connect_card_and_settings_ship_hidden():
    for anchor in ('id="gdata-card"', 'id="gdata-section"', 'id="gdata-notice"', 'id="gdata-dialog"'):
        tag = APP.split(anchor, 1)[1].split(">", 1)[0]
        assert "hidden" in tag, anchor


def test_the_return_outcomes_are_plain():
    assert "Google is connected. Your next brief will include your inbox." in APP
    assert "Google is connected, but not your mail." in APP
    assert "Google didn’t finish connecting. Nothing changed." in APP
