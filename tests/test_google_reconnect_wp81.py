"""WP81: a dead Google connection shows its true state, with the
way back for the road the workspace is on.

The owner's evidence (2026-12-12): the pilot's Google token is
dead (the worker's refresh fails), the brief and the home card say
the connection stopped working, yet the Calendar card still says
"Connected", Settings offers nothing, and the only recovery
affordance is "Email support". Two facts shape the fix:

* The signal already exists: the WP53 connection-health record
  rides along with /api/scan ({problems: {email|calendar:
  "reconnect"|"retry"}, support_alerted}). The app now reads it
  and marks the matching Google card "Reconnect needed" — home
  card, Connected apps, the detail dialog, and the Settings
  Google section all tell the same truth.
* /connect/google-data/start is the Composio bridge's road only
  (WP78b): gated by the bridge switch, it answers 404 without it,
  and the pilot's connection is its own token, renewed by
  support's re-import. So the start link is offered only where
  the bridge holds the connection and can start; on the own-token
  road the action is the ask — the Email support link the product
  already had, now also recorded in the workspace as a reconnect
  card (POST /api/support/reconnect -> POST
  /internal/support/reconnect -> connect_cards), where the
  operator works from, and only while the health record backs it.

The server halves are proven here over real HTTP; the page is
pinned as in WP80's tests. Nothing here touches the connect flow,
the callback, token storage, or the health record's shape.
"""
from __future__ import annotations

import json
import sys
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "tests", ROOT / "shared" / "scripts",
           ROOT / "skills" / "daily-briefing" / "scripts", ROOT / "voice"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

APP = (ROOT / "ui" / "app" / "index.html").read_text(encoding="utf-8")

# ─── the page ─────────────────────────────────────────────────────────


def test_the_dialog_carries_a_gated_reconnect_and_a_support_ask():
    # Both actions exist, both start hidden, and the Reconnect is a
    # plain anchor to the bridge's start — nothing JS-invented.
    assert 'href="/connect/google-data/start" data-dialog-reconnect hidden' in APP
    assert 'data-dialog-support hidden' in APP
    # The start address appears only where a road is gated: the
    # WP78b disclosure's Continue, these two gated anchors, and the
    # home row's bridge branch (assigned in JS). Nowhere else.
    assert APP.count('href="/connect/google-data/start"') == 3
    assert APP.count("link.href = '/connect/google-data/start'") == 1


def test_the_dialog_shows_each_action_only_on_its_road():
    # The bridge gate is the same one the Connect button uses.
    assert "var bridge = !!(problem && window.mwpGoogleConnectAvailable" in APP
    assert "dlgReconnect.hidden = !bridge;" in APP
    assert "dlgSupport.hidden = !(problem && !bridge);" in APP
    # The dialog's pill tells the truth while the mark stands.
    # WP84g: the label names the reason (a dead connection or a grant
    # that can't read).
    assert "(problem === 'email' ? 'Can\\u2019t read inbox' : 'Can\\u2019t read calendar')" in APP
    assert "          : 'Reconnect needed';" in APP
    assert "app-status--warn" in APP
    # The own-road ask records, then opens the email, like the
    # home row's Email support always has.
    assert "window.mwpSupportReconnect(what)" in APP


def test_the_wp81_script_marks_only_what_the_record_says():
    assert "conns = (payload && payload.connections) || {};" in APP
    assert "var problems = conns.problems || {};" in APP
    # Only a standing break marks; a passing failure never does.
    # WP84g: each kind keeps the record's word ('reconnect' or
    # 'no_access'); nothing else marks a tile.
    assert "if (p === 'reconnect' || p === 'no_access') return p;" in APP
    assert "var state = { email: word('email'), calendar: word('calendar') };" in APP
    # Email marks Gmail, calendar marks Google Calendar — not Drive,
    # which the record never names.
    assert "var tiles = { email: 'gmail', calendar: 'gcal' };" in APP
    assert "tile.setAttribute('data-app-reconnect', kind);" in APP
    assert "Reconnect needed" in APP
    # The state is published for the Settings section, and the
    # recorder posts the ask to the one new endpoint.
    assert "window.mwpGoogleProblemState = state;" in APP
    assert "window.mwpSupportReconnect = function(what){" in APP
    assert "fetch('/api/support/reconnect', {" in APP


def test_settings_shows_the_state_and_the_road_gated_action():
    assert 'id="gdata-reconnect" hidden' in APP
    assert 'id="gdata-support" hidden' in APP
    # The link is the bridge's only: via Composio AND available
    # (the start answers 404 when the bridge is off).
    assert "state.via === 'composio' && state.available" in APP
    assert "if (reconnectLink) reconnectLink.hidden = !bridge;" in APP
    assert "if (supportBtn) supportBtn.hidden = !(bad && !bridge);" in APP
    assert "window.mwpApplyGoogleProblem = applyGoogleProblem;" in APP
    # The section's own-road ask records each broken connection.
    assert "kinds.forEach(function(k){ window.mwpSupportReconnect(k); });" in APP


def test_the_home_row_keeps_both_roads():
    # Bridge: the row's action is the reconnect itself.
    assert "var bridge = !!(window.mwpGoogleConnectAvailable && window.mwpGoogleConnectAvailable());" in APP
    # Own road: the WP53/WP58 row is unchanged — same titles, same
    # copy, same mailto — with the recording added on click.
    assert "told ? 'We’re reconnecting your ' + what : 'Reconnect your ' + what" in APP
    assert "link.href = 'mailto:support@jobos.us" in APP
    assert "reconnect.forEach(function(k){ window.mwpSupportReconnect(k); });" in APP


def test_the_healthy_markup_is_untouched():
    # The marks are applied by script from the record, never baked
    # in: a healthy workspace's page says Connected, as today.
    assert 'data-app-key="gmail" data-name="gmail email mail google inbox"' in APP
    assert 'data-app-connected="Connected"' in APP
    for key in ("gmail", "gcal"):
        tile = APP.split(f'data-app-key="{key}"', 1)[1].split("</article>", 1)[0]
        assert "Reconnect needed" not in tile
        assert "data-app-reconnect" not in tile


# ─── the worker endpoint ──────────────────────────────────────────────

from mwp_voice import connect_cards, core_five  # noqa: E402
from mwp_voice.foundation_bridge import VoiceBridge  # noqa: E402
from mwp_voice.workspace_api import WorkspaceApiService, make_handler  # noqa: E402

TOKEN = "test-token"


def _call(port, method, path, token=TOKEN, body=None):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method)
    if token is not None:
        req.add_header("Authorization", f"Bearer {token}")
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, data=data, timeout=5) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


@pytest.fixture()
def worker(tmp_path, monkeypatch):
    monkeypatch.setenv("CHIEF_OF_STAFF_HERMES_HOME", str(tmp_path / "standin-home"))
    with VoiceBridge.sample(tmp_path / "ws") as bridge:
        server = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            make_handler(WorkspaceApiService(bridge, pin_configured=False), TOKEN),
        )
        threading.Thread(target=server.serve_forever, daemon=True).start()
        yield bridge, server.server_address[1]
        server.shutdown()
        server.server_close()


def _health(bridge, problems, alerted=()):
    (bridge.root / core_five.CONNECTION_HEALTH_FILE).write_text(
        json.dumps({
            "checked_at": "2026-12-12T13:00:00+00:00",
            "problems": problems,
            "support_alerted": list(alerted),
        }),
        encoding="utf-8",
    )


def test_the_worker_records_the_ask_the_record_backs(worker):
    bridge, port = worker
    _health(bridge, {"calendar": "reconnect"})
    status, payload = _call(port, "POST", "/internal/support/reconnect",
                            body={"what": "calendar"})
    assert status == 200
    assert payload == {"recorded": "calendar", "support_told": False}
    cards = connect_cards.recent_notices(bridge.root)
    assert [(c["kind"], c["what"]) for c in cards] == [("reconnect", "calendar")]


def test_the_worker_passes_through_that_support_was_told(worker):
    bridge, port = worker
    _health(bridge, {"email": "reconnect"}, alerted=["email"])
    status, payload = _call(port, "POST", "/internal/support/reconnect",
                            body={"what": "email"})
    assert status == 200
    assert payload == {"recorded": "email", "support_told": True}


def test_the_worker_refuses_what_the_record_does_not_back(worker):
    bridge, port = worker
    _health(bridge, {"calendar": "reconnect"})
    # A connection the record calls healthy, and one it calls a
    # passing failure: neither can be recorded as a reconnect ask.
    for what in ("email",):
        status, payload = _call(port, "POST", "/internal/support/reconnect",
                                body={"what": what})
        assert status == 409 and payload["error"] == "not_recorded"
    _health(bridge, {"email": "retry"})
    status, _ = _call(port, "POST", "/internal/support/reconnect",
                      body={"what": "email"})
    assert status == 409
    # No record at all: also a refusal, never a guess.
    (bridge.root / core_five.CONNECTION_HEALTH_FILE).unlink()
    status, _ = _call(port, "POST", "/internal/support/reconnect",
                      body={"what": "calendar"})
    assert status == 409
    assert connect_cards.recent_notices(bridge.root) == []


def test_the_worker_validates_and_authenticates(worker):
    bridge, port = worker
    _health(bridge, {"calendar": "reconnect"})
    status, payload = _call(port, "POST", "/internal/support/reconnect",
                            body={"what": "drive"})
    assert status == 400 and payload["error"] == "what_needed"
    status, _ = _call(port, "POST", "/internal/support/reconnect",
                      token=None, body={"what": "calendar"})
    assert status == 401


# ─── the web relay ────────────────────────────────────────────────────

from test_web_bridge_wp44 import RunningServer, WorkerFake  # noqa: E402


class SupportWorker(WorkerFake):
    """WP44's worker fake plus the WP81 internal step."""

    def __init__(self):
        super().__init__()
        self.support_result: tuple[int, dict] = (
            200, {"recorded": "calendar", "support_told": False}
        )

    def __call__(self, method, url, token, body, timeout):
        if url.endswith("/internal/support/reconnect"):
            self.calls.append((method, url, token, body))
            return self.support_result
        return super().__call__(method, url, token, body, timeout)


@pytest.fixture()
def web(tmp_path):
    (tmp_path / "web").mkdir()
    running = RunningServer(tmp_path / "web")
    running.worker = SupportWorker()
    running.service._worker_http = running.worker
    yield running
    running.stop()


def test_the_web_relays_only_the_owners_own_ask(web):
    cookie = web.login()
    status, payload = web.post_json("/api/support/reconnect", cookie,
                                    {"what": "calendar"})
    assert status == 200
    assert payload == {"recorded": "calendar", "support_told": False}
    # Exactly {"what": ...} rides to the worker: the workspace is
    # the owner's own by the WP50 mapping, never named in the ask.
    calls = web.worker.calls_to("/internal/support/reconnect")
    assert len(calls) == 1
    method, url, _token, body = calls[0]
    assert method == "POST"
    assert url.endswith("/internal/support/reconnect")
    assert body == {"what": "calendar"}


def test_the_web_validates_before_the_worker(web):
    cookie = web.login()
    status, payload = web.post_json("/api/support/reconnect", cookie,
                                    {"what": "drive"})
    assert status == 400 and payload["error"] == "what_needed"
    assert web.worker.calls_to("/internal/support/reconnect") == []


def test_the_web_passes_the_workers_refusal_through(web):
    web.worker.support_result = (409, {"error": "not_recorded"})
    cookie = web.login()
    status, payload = web.post_json("/api/support/reconnect", cookie,
                                    {"what": "email"})
    assert status == 409 and payload["error"] == "not_recorded"


def test_the_web_requires_a_sign_in(web):
    status, _ = web.post_json("/api/support/reconnect", None,
                              {"what": "calendar"})
    assert status == 401
    assert web.worker.calls_to("/internal/support/reconnect") == []
