"""WP61: call WorkPal from the app (an open-line internet call, over LiveKit).

Proven here, with no live LiveKit:

* **Minting.** The worker mints a token for one fresh room:
  - for the identity ``owner`` only;
  - microphone only, with no data publishing;
  - short-lived;
  - with this worker's agent dispatched by the token's room
    configuration, stamped with this workspace's own id.

  The token is decoded and signature-checked.
* **The internal route.** It answers behind the shared token, is a 503
  when LiveKit or the workspace id is missing, and closes the previous
  room on a new call.
* **Registry business ids.** One is stamped only when it is this
  workspace's.
* **App-call acceptance.** It needs the metadata, this worker's own
  workspace id, and a non-SIP ``owner`` participant. Every spoof fails
  closed, including a call minted for another workspace.
* **The workspace id.** It is created once, kept, and differs between
  workspaces even when they share a path name.
* **Quiet calls.** A reminder after silence, then a wrap-up that is
  recorded and hangs up. Speech cancels it, and a broken line still
  hangs up.
* **In-app wording.** The wording for a critical yes in both
  conversation layers and the free-mode prompt; the phone wording is
  unchanged.
* **The safety cap.** It warns, closes and hangs up.
* **The web route.** Sign-in is required, unmapped and old workers are a
  soft 503, there is a rate limit, and the pass-through is no-store.
* **The app.** The vendored client's hashes, signed-in-only behaviour,
  and the copy.
"""
from __future__ import annotations

import asyncio
import http.client
import json
import sys
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
for extra in (ROOT, ROOT / "voice"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

from mwp_voice import app_voice  # noqa: E402
from mwp_voice.app_voice import (  # noqa: E402
    APP_IDENTITY,
    IN_APP_CRITICAL_LINE,
    VoiceNotConfigured,
    app_dispatch_metadata,
    app_greeting,
    app_session_metadata,
    app_session_refusal,
    client_url,
    is_app_session,
    workspace_id,
)
from mwp_voice.idle_watch import (  # noqa: E402
    NO_RESPONSE_REASON,
    REMINDER_LINE,
    WRAP_UP_LINE,
    IdleTiming,
    IdleWatch,
    resolve_idle_timing,
)

ENV = {
    "LIVEKIT_URL": "wss://example-project.livekit.cloud",
    "LIVEKIT_API_KEY": "APItestkey",
    "LIVEKIT_API_SECRET": "test-secret-that-is-long-enough-for-hs256-0123456789",
}
WS = "ws-0123456789abcdef01234567"


def _api():
    return pytest.importorskip("livekit.api")


# ---------------------------------------------------------------------------
# Minting


def test_mint_is_room_scoped_owner_microphone_only_with_agent_dispatch():
    api = _api()
    session = app_voice.mint_app_session(ENV, agent_name="my-work-pal", workspace=WS)
    assert session["url"] == ENV["LIVEKIT_URL"]
    assert session["room"].startswith("mwp-app-")
    assert session["expires_in"] == app_voice.TOKEN_TTL_SECONDS <= 120
    claims = api.TokenVerifier(ENV["LIVEKIT_API_KEY"], ENV["LIVEKIT_API_SECRET"]).verify(
        session["token"]
    )
    assert claims.identity == APP_IDENTITY
    video = claims.video
    assert video.room_join is True
    assert video.room == session["room"]
    assert video.can_publish is True and video.can_subscribe is True
    assert not video.can_publish_data
    assert list(video.can_publish_sources) == ["microphone"]
    assert not video.room_admin and not video.room_create and not video.room_list
    assert not video.room_record and not video.hidden
    assert not video.can_update_own_metadata
    config = claims.room_config
    assert config.max_participants == 2
    assert len(config.agents) == 1
    assert config.agents[0].agent_name == "my-work-pal"
    assert json.loads(config.agents[0].metadata) == {
        "channel": "app",
        "participant": "owner",
        "workspace": WS,
    }
    # The secret is nowhere in the answer.
    assert ENV["LIVEKIT_API_SECRET"] not in json.dumps(session)


def test_mint_rooms_are_fresh_each_time():
    _api()
    a = app_voice.mint_app_session(ENV, agent_name="my-work-pal", workspace=WS)
    b = app_voice.mint_app_session(ENV, agent_name="my-work-pal", workspace=WS)
    assert a["room"] != b["room"]


def test_mint_refuses_without_livekit_settings_or_workspace():
    for name in ENV:
        env = dict(ENV)
        env[name] = "  "
        with pytest.raises(VoiceNotConfigured):
            app_voice.mint_app_session(env, agent_name="my-work-pal", workspace=WS)
    with pytest.raises(VoiceNotConfigured):
        app_voice.mint_app_session(ENV, agent_name="my-work-pal", workspace="")


def test_client_url_turns_https_into_wss():
    assert client_url("https://x.livekit.cloud") == "wss://x.livekit.cloud"
    assert client_url("http://localhost:7880") == "ws://localhost:7880"
    assert client_url("wss://x.livekit.cloud") == "wss://x.livekit.cloud"


def test_agent_name_is_defined_once():
    worker = pytest.importorskip("mwp_voice.livekit_worker")
    assert worker.AGENT_NAME == app_voice.AGENT_NAME == "my-work-pal"


# ---------------------------------------------------------------------------
# The workspace id


def test_workspace_id_is_created_once_and_kept(tmp_path):
    first = workspace_id(tmp_path)
    assert first and first.startswith("ws-")
    assert workspace_id(tmp_path) == first
    assert (tmp_path / app_voice.WORKSPACE_ID_FILE).read_text().strip() == first


def test_workspace_ids_differ_between_workspaces(tmp_path):
    a, b = tmp_path / "a" / "jobos", tmp_path / "b" / "jobos"
    a.mkdir(parents=True)
    b.mkdir(parents=True)
    assert workspace_id(a) != workspace_id(b)


def test_no_workspace_no_id():
    assert workspace_id(None) is None
    assert workspace_id("") is None


# ---------------------------------------------------------------------------
# Acceptance


def _participant(identity, *, sip=False, kind=0):
    attributes = {"sip.phoneNumber": "+15550100"} if sip else {}
    return SimpleNamespace(identity=identity, attributes=attributes, kind=kind)


APP_META = json.dumps(app_dispatch_metadata(WS))


def test_app_call_needs_metadata_workspace_and_the_owner_on_webrtc():
    assert is_app_session(APP_META, [_participant("owner")], own_workspace=WS)


@pytest.mark.parametrize(
    "metadata, participants, own, reason",
    [
        (None, [_participant("owner")], WS, "not_app"),
        ("not json", [_participant("owner")], WS, "not_app"),
        (json.dumps({"channel": "phone", "participant": "owner", "workspace": WS}), [_participant("owner")], WS, "not_app"),
        (json.dumps({"channel": "app", "participant": "someone", "workspace": WS}), [_participant("owner")], WS, "not_app"),
        (
            json.dumps({"channel": "app", "participant": "owner", "workspace": WS, "direction": "outbound"}),
            [_participant("owner")], WS, "not_app",
        ),
        # Minted for another business's workspace, answered here.
        (json.dumps(app_dispatch_metadata("ws-someone-else")), [_participant("owner")], WS, "wrong_workspace"),
        (json.dumps({"channel": "app", "participant": "owner"}), [_participant("owner")], WS, "wrong_workspace"),
        (APP_META, [_participant("owner")], None, "wrong_workspace"),
        (APP_META, [], WS, "no_owner"),
        (APP_META, [_participant("sip-+15550100", sip=True)], WS, "no_owner"),
        (APP_META, [_participant("owner"), _participant("owner")], WS, "no_owner"),
        (APP_META, [_participant("owner", sip=True)], WS, "sip_owner"),
        (APP_META, [_participant("owner", kind=3)], WS, "sip_owner"),
        (APP_META, [_participant("owner", kind=SimpleNamespace(name="SIP"))], WS, "sip_owner"),
    ],
)
def test_app_call_spoofs_fail_closed(metadata, participants, own, reason):
    assert app_session_refusal(metadata, participants, own_workspace=own) == reason
    assert not is_app_session(metadata, participants, own_workspace=own)


def test_sip_kind_matches_livekit():
    rtc = pytest.importorskip("livekit.rtc")
    assert rtc.ParticipantKind.PARTICIPANT_KIND_SIP == app_voice._SIP_KIND


def test_metadata_reader_keeps_business_id():
    meta = app_session_metadata(json.dumps(app_dispatch_metadata(WS, "biz-1")))
    assert meta == {"channel": "app", "participant": "owner", "workspace": WS, "business_id": "biz-1"}


def test_greeting_uses_the_assistant_name():
    assert app_greeting("Pal") == "Hi, it's Pal. Want your brief?"
    assert app_greeting("") == "Hi, it's WorkPal. Want your brief?"


# ---------------------------------------------------------------------------
# Quiet calls


class _Recorder:
    def __init__(self, fail_say=False):
        self.said, self.records, self.hung, self.slept = [], [], 0, []
        self.fail_say = fail_say

    async def say(self, line):
        if self.fail_say:
            raise RuntimeError("line broken")
        self.said.append(line)

    def record(self, reason):
        self.records.append(reason)

    async def hang_up(self):
        self.hung += 1

    async def sleep(self, seconds):
        self.slept.append(seconds)
        await asyncio.sleep(0)


def _watch(rec, **kwargs):
    return IdleWatch(
        say=rec.say, record=rec.record, hang_up=rec.hang_up,
        timing=IdleTiming(20, 15), sleep=rec.sleep, **kwargs,
    )


def test_quiet_call_reminds_then_wraps_up_records_and_hangs_up():
    rec = _Recorder()

    async def run():
        watch = _watch(rec)
        watch.on_user_state("away")
        for _ in range(10):
            await asyncio.sleep(0)
        return watch

    watch = asyncio.run(run())
    assert rec.said == [REMINDER_LINE, WRAP_UP_LINE]
    assert rec.slept == [15]
    assert rec.records == [NO_RESPONSE_REASON]
    assert rec.hung == 1
    assert watch.ended


def test_speech_after_the_reminder_cancels_the_wrap_up():
    rec = _Recorder()

    async def slow_sleep(seconds):
        rec.slept.append(seconds)
        await asyncio.sleep(3600)

    async def run():
        watch = IdleWatch(
            say=rec.say, record=rec.record, hang_up=rec.hang_up,
            timing=IdleTiming(20, 15), sleep=slow_sleep,
        )
        watch.on_user_state("away")
        for _ in range(5):
            await asyncio.sleep(0)
        watch.on_user_state("speaking")
        for _ in range(5):
            await asyncio.sleep(0)
        # Silence again later: a fresh reminder, not an instant hang-up.
        watch.on_user_state("away")
        for _ in range(5):
            await asyncio.sleep(0)
        watch.cancel()
        return watch

    watch = asyncio.run(run())
    assert rec.said == [REMINDER_LINE, REMINDER_LINE]
    assert rec.records == [] and rec.hung == 0
    assert not watch.ended


def test_a_broken_line_still_wraps_up():
    rec = _Recorder(fail_say=True)

    async def run():
        watch = _watch(rec)
        watch.on_user_state("away")
        for _ in range(10):
            await asyncio.sleep(0)

    asyncio.run(run())
    assert rec.records == [NO_RESPONSE_REASON]
    assert rec.hung == 1


def test_a_transcript_alone_cancels_the_wrap_up():
    # A final transcript moves the caller back to "listening" even when
    # voice activity detection missed the speech: that is a sign of
    # life too, so the call is not ended.
    rec = _Recorder()

    async def run():
        watch = _watch(rec)
        watch.on_user_state("away")
        watch.on_user_state("listening")
        for _ in range(10):
            await asyncio.sleep(0)

    asyncio.run(run())
    assert rec.hung == 0 and rec.records == []


def test_idle_timing_settings():
    assert resolve_idle_timing({}) == IdleTiming(20.0, 15.0)
    assert resolve_idle_timing(
        {"MWP_IDLE_REMINDER_SECONDS": "30", "MWP_IDLE_WRAPUP_SECONDS": "10"}
    ) == IdleTiming(30.0, 10.0)
    # Nonsense and out-of-range values fall back to the defaults.
    assert resolve_idle_timing(
        {"MWP_IDLE_REMINDER_SECONDS": "soon", "MWP_IDLE_WRAPUP_SECONDS": "1"}
    ) == IdleTiming(20.0, 15.0)
    # Nothing shorter than ten seconds: too eager for a real caller.
    assert resolve_idle_timing({"MWP_IDLE_REMINDER_SECONDS": "6"}).reminder_after == 20.0


def test_wrap_up_is_on_the_audit_record(tmp_path, monkeypatch):
    from mwp_voice.foundation_bridge import VoiceBridge

    monkeypatch.setenv("CHIEF_OF_STAFF_HERMES_HOME", str(tmp_path / "standin-home"))
    with VoiceBridge.sample(tmp_path / "ws") as bridge:
        bridge.note_call_event("app", NO_RESPONSE_REASON)
        log = bridge._root / ".audit" / "workspace.log"
        entries = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]
    ended = [e for e in entries if NO_RESPONSE_REASON in json.dumps(e) and "call.ended" in json.dumps(e)]
    assert len(ended) == 1
    assert "app" in json.dumps(ended[0])


# ---------------------------------------------------------------------------
# The safety cap


def test_cap_warns_then_closes_and_hangs_up(monkeypatch):
    worker = pytest.importorskip("mwp_voice.livekit_worker")
    said, slept, hung = [], [], []

    class Session:
        def say(self, line, allow_interruptions=True):
            said.append(line)

            async def done():
                return None

            return done()

    async def fake_sleep(seconds):
        slept.append(seconds)

    async def fake_hang_up(ctx):
        hung.append(ctx)

    monkeypatch.setattr(worker, "_hang_up", fake_hang_up)
    voided = []
    asyncio.run(
        worker._app_session_cap(
            "ctx", Session(), sleep=fake_sleep,
            before_line=lambda: voided.append(len(said)),
        )
    )
    # The read-back is voided before the warning, so a yes to "a
    # minute left" can never approve anything.
    assert voided == [0]
    assert said == [app_voice.CAP_WARNING_LINE, app_voice.CAP_END_LINE]
    assert slept == [app_voice.SESSION_WARNING_SECONDS, 60]
    assert hung == ["ctx"]
    assert app_voice.SESSION_CAP_SECONDS == 30 * 60


# ---------------------------------------------------------------------------
# In-app wording for a critical yes


def test_free_prompt_in_app_skips_the_identity_check_and_points_at_the_card():
    from mwp_voice.free_conversation import build_instructions

    in_app = build_instructions(
        assistant_name="Pal", business_name="Ruiz Builders", owner_name="Dana", in_app=True
    )
    phone = build_instructions(
        assistant_name="Pal", business_name="Ruiz Builders", owner_name="Dana"
    )
    assert "in-app call" in in_app and "not a phone call" in in_app
    assert "tap to talk" not in in_app
    assert IN_APP_CRITICAL_LINE in in_app
    assert "checking that you are speaking with Dana" not in in_app
    assert "checking that you are speaking with Dana" in phone
    assert IN_APP_CRITICAL_LINE not in phone
    assert "speaking on a phone call." in phone


from test_voice_pin_wp40 import PIN, _free_state, _propose, _statuses, workspace  # noqa: E402,F401


def test_free_mode_in_app_refusal_points_at_the_card(workspace):
    from mwp_voice.pin_gate import PinGate
    from web_auth import hash_pin

    gate = PinGate(hash_pin(PIN), audit=workspace.note_pin_audit)
    state = _free_state(workspace, gate, keypad_available=False, in_app=True)
    action_id = _propose(state)
    assert IN_APP_CRITICAL_LINE in state.read_back(action_id)
    assert state.note_owner_utterance("Yes, go ahead") is None
    assert workspace.action_state(action_id) == "requested"
    assert workspace.sent == []
    assert "pin_no_keypad" in _statuses(workspace, action_id)
    refusal = state.execute(action_id)
    assert IN_APP_CRITICAL_LINE in refusal and "still waiting, unsent" in refusal


def test_engine_in_app_refusal_points_at_the_card(workspace):
    from mwp_voice.conversation import ConversationEngine
    from mwp_voice.pin_gate import PinGate
    from web_auth import hash_pin

    action = workspace.seed_follow_up()
    gate = PinGate(hash_pin(PIN), audit=workspace.note_pin_audit)
    engine = ConversationEngine(
        workspace,
        assistant_name="Pal",
        business_name="Sample Co",
        owner_name="Demo Owner",
        pin_gate=gate,
        keypad_available=False,
        in_app=True,
    )
    engine.start(owner_confirmed=True)
    engine.note_readback_delivered()
    result = engine.hear("Yes, go ahead")
    assert workspace.sent == []
    assert workspace.action_state(action["id"]) == "requested"
    assert result.say[0] == IN_APP_CRITICAL_LINE
    assert "keypad" not in " ".join(result.say)


# ---------------------------------------------------------------------------
# The internal route


class _Bridge:
    config = {}


def _service(env, **kwargs):
    from mwp_voice.workspace_api import WorkspaceApiService

    return WorkspaceApiService(_Bridge(), env=env, **kwargs)


def test_service_stamps_this_workspace_and_closes_the_previous_room(tmp_path):
    service = _service(dict(ENV, MWP_WORKSPACE_DIR=str(tmp_path)))
    closed, stamped = [], []
    rooms = iter(["mwp-app-1", "mwp-app-2"])

    def mint(env, agent_name, workspace, business_id):
        stamped.append(workspace)
        return {"url": "wss://u", "token": "t", "room": next(rooms), "expires_in": 120}

    service._mint = mint
    service._close_room = lambda env, room: closed.append(room)
    status, payload = service.voice_session({})
    assert status == 200 and payload["room"] == "mwp-app-1"
    assert closed == []
    service.voice_session({})
    assert closed == ["mwp-app-1"]
    assert stamped == [workspace_id(tmp_path)] * 2


def test_service_is_503_without_livekit(tmp_path):
    service = _service({"MWP_WORKSPACE_DIR": str(tmp_path)})
    assert service.voice_session({}) == (503, {"error": "voice_not_configured"})


def test_service_is_503_without_a_workspace():
    _api()
    service = _service(dict(ENV))
    assert service.voice_session({}) == (503, {"error": "voice_not_configured"})


def test_business_id_ignored_without_a_registry(tmp_path):
    service = _service(dict(ENV, MWP_WORKSPACE_DIR=str(tmp_path)))
    seen = []
    service._mint = lambda env, agent_name, workspace, business_id: seen.append(business_id) or {
        "url": "wss://u", "token": "t", "room": "r", "expires_in": 120,
    }
    service.voice_session({"business_id": "someone-else"})
    assert seen == [None]


def test_business_id_stamped_only_for_this_workspace(tmp_path):
    from mwp_voice.business_registry import BusinessRecord, FileBusinessRegistry

    mine, other = tmp_path / "mine", tmp_path / "other"
    mine.mkdir()
    other.mkdir()
    registry_path = tmp_path / "registry.json"
    registry = FileBusinessRegistry(registry_path)
    for bid, root in (("biz-mine", mine), ("biz-other", other)):
        registry.register(
            BusinessRecord(
                business_id=bid,
                business_name=bid,
                workspace_root=str(root),
                owner_phone="+15550100",
                number="+1555010" + ("1" if bid == "biz-mine" else "2"),
            )
        )
    env = dict(ENV, MWP_BUSINESS_REGISTRY=str(registry_path), MWP_WORKSPACE_DIR=str(mine))
    service = _service(env)
    assert service._app_business_id("biz-mine") == "biz-mine"
    assert service._app_business_id("biz-other") is None
    assert service._app_business_id("nope") is None
    assert service._app_business_id(None) is None


def test_route_is_behind_the_shared_token(tmp_path):
    from mwp_voice.workspace_api import make_handler

    service = _service(dict(ENV, MWP_WORKSPACE_DIR=str(tmp_path)))
    service._mint = lambda env, agent_name, workspace, business_id: {
        "url": "wss://u", "token": "room-token", "room": "mwp-app-x", "expires_in": 120,
    }
    service._close_room = lambda env, room: None
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(service, "shared"))
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        def post(auth):
            conn = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=5)
            headers = {"Content-Type": "application/json"}
            if auth:
                headers["Authorization"] = auth
            conn.request("POST", "/internal/voice-session", body=b"{}", headers=headers)
            resp = conn.getresponse()
            out = resp.status, json.loads(resp.read())
            conn.close()
            return out

        assert post(None) == (401, {"error": "unauthorized"})
        assert post("Bearer wrong") == (401, {"error": "unauthorized"})
        status, payload = post("Bearer shared")
        assert status == 200 and payload["token"] == "room-token"
    finally:
        httpd.shutdown()
        httpd.server_close()


# ---------------------------------------------------------------------------
# The web route


@pytest.fixture()
def web(tmp_path):
    from test_web_queue_wp30 import RunningServer

    running = RunningServer(tmp_path)
    answers = {"result": (200, {"url": "wss://u", "token": "room-token", "room": "mwp-app-x", "expires_in": 120})}
    original = running.worker.__call__

    def worker(method, url, token, body, timeout):
        if url.endswith("/internal/voice-session"):
            running.worker.calls.append((method, url, token, body))
            result = answers["result"]
            if isinstance(result, Exception):
                raise result
            return result
        return original(method, url, token, body, timeout)

    running.service._worker_http = worker
    running.answers = answers
    yield running
    running.stop()


def test_web_route_requires_signin(web):
    status, _, body = web.request("POST", "/api/voice/session", body=b"")
    assert status == 401


def test_web_route_passes_the_room_through_without_caching(web):
    cookie = web.login("google")
    status, headers, body = web.request("POST", "/api/voice/session", cookie=cookie, body=b"")
    assert status == 200
    assert json.loads(body) == {"url": "wss://u", "token": "room-token", "room": "mwp-app-x"}
    assert headers.get("Cache-Control") == "no-store"
    method, url, token, sent = web.worker.calls[-1]
    assert url.endswith("/internal/voice-session") and method == "POST"
    assert sent.get("business_id")


@pytest.mark.parametrize("answer", [(404, {"error": "not_found"}), (503, {"error": "voice_not_configured"})])
def test_web_route_old_or_unconfigured_worker_is_not_ready(web, answer):
    cookie = web.login("google")
    web.answers["result"] = answer
    assert web.post_json("/api/voice/session", cookie) == (503, {"error": "voice_not_ready"})


def test_web_route_unmapped_owner_is_not_ready(tmp_path):
    from test_web_queue_wp30 import RunningServer

    running = RunningServer(tmp_path, worker_api_base="", worker_api_token="")
    try:
        cookie = running.login("google")
        assert running.post_json("/api/voice/session", cookie) == (503, {"error": "voice_not_ready"})
    finally:
        running.stop()


def test_web_route_silent_worker_is_502(web):
    from web_auth import WorkerApiUnreachable

    cookie = web.login("google")
    web.answers["result"] = WorkerApiUnreachable("no answer")
    assert web.post_json("/api/voice/session", cookie) == (502, {"error": "voice_unreachable"})


def test_web_route_rate_limits_each_owner(web):
    cookie = web.login("google")
    for _ in range(6):
        assert web.post_json("/api/voice/session", cookie)[0] == 200
    assert web.post_json("/api/voice/session", cookie) == (429, {"error": "voice_rate_limited"})


def test_rate_limit_window_slides():
    from web_auth import VoiceRateLimit

    limit = VoiceRateLimit(limit=2, window=60)
    assert limit.allow("a", now=0) and limit.allow("a", now=1)
    assert not limit.allow("a", now=2)
    assert limit.allow("b", now=2)
    assert limit.allow("a", now=61)


# ---------------------------------------------------------------------------
# The app: the vendored client and the live call


APP = ROOT / "ui" / "app" / "index.html"
VENDORED = ROOT / "ui" / "app" / "vendor" / "livekit-client-2.26.2.umd.js"


def test_vendored_client_matches_its_recorded_hashes():
    import base64
    import hashlib

    raw = VENDORED.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == (
        "98f28b9999472f45fb933b1ee566fefb6abed399f8154345642fce8de4aa2494"
    )
    sri = "sha384-" + base64.b64encode(hashlib.sha384(raw).digest()).decode()
    html = APP.read_text(encoding="utf-8")
    assert f"var LK_SRI = '{sri}';" in html
    assert "var LK_SRC = '/app/vendor/livekit-client-2.26.2.umd.js';" in html
    assert (VENDORED.parent / "LICENSE-livekit-client").exists()


def test_app_live_call_is_signed_in_only():
    html = APP.read_text(encoding="utf-8")
    # The client is never a static <script src>; it loads only once a
    # signed-in owner opens the call view.
    assert '<script src="/app/vendor/' not in html
    assert html.count("'/api/voice/session'") == 1
    assert "if (me && me.email) enterLive(me);" in html
    assert "if (live && document.body.dataset.view === 'call') loadLK()" in html
    # No tap-to-talk leftovers.
    for gone in ("start_turn", "end_turn", "pressStart", "Let go to send"):
        assert gone not in html, gone


def test_app_live_copy():
    html = APP.read_text(encoding="utf-8")
    for line in (
        "Your microphone is blocked for this site. Allow it in your browser settings, then tap to try again.",
        r"Voice isn’t ready for your business yet. Your brief and approvals still work on Home.",
        "Call dropped. Anything waiting is still in your queue. Tap to call again.",
        "Calls stop at 30 minutes. Tap to call again.",
        "Call WorkPal right here in the app. No number needed. WorkPal answers.",
        "'Just talk. Tap to mute'",
        "'Tap to unmute'",
        "'Talk any time to cut in'",
    ):
        assert line in html, line
    assert 'id="call-queue"' in html and "data-call-queue" in html


def test_a_muted_owner_is_never_hung_up_on_for_silence():
    rec = _Recorder()

    async def slow_sleep(seconds):
        rec.slept.append(seconds)
        await asyncio.sleep(3600)

    async def run():
        watch = IdleWatch(
            say=rec.say, record=rec.record, hang_up=rec.hang_up,
            timing=IdleTiming(20, 15), sleep=slow_sleep,
        )
        watch.set_paused(True)
        watch.on_user_state("away")
        for _ in range(5):
            await asyncio.sleep(0)
        assert rec.said == []
        # A reminder in flight is cancelled by a mute, too.
        watch.set_paused(False)
        watch.on_user_state("away")
        for _ in range(5):
            await asyncio.sleep(0)
        watch.set_paused(True)
        for _ in range(5):
            await asyncio.sleep(0)
        return watch

    watch = asyncio.run(run())
    assert rec.said == [REMINDER_LINE]
    assert rec.records == [] and rec.hung == 0 and not watch.ended


# ---------------------------------------------------------------------------
# A yes to "Are you still there?" is not a yes to the read-back


def test_free_mode_yes_after_the_reminder_approves_nothing(workspace):
    import state_db
    from mwp_voice.pin_gate import PinGate
    from web_auth import hash_pin

    gate = PinGate(hash_pin(PIN), audit=workspace.note_pin_audit)
    state = _free_state(workspace, gate, keypad_available=False, in_app=True)
    action = state_db.create_pending_action(
        workspace._config,
        "gmail.label",
        "demo",
        "jane@beta.example",
        {"to": "jane@beta.example", "subject": "Hello", "body": "Hi Jane."},
        summary="A low-risk item",
    )
    state.read_back(action["id"])
    state.note_readback_delivered()
    # Quiet line: WorkPal asks "Are you still there?" and the owner
    # answers "Yes". That yes answers the reminder, nothing else.
    state.forget_readback_delivery()
    assert state.note_owner_utterance("Yes") is None
    assert workspace.action_state(action["id"]) == "requested"
    # Heard again in full, a yes approves as before.
    state.read_back(action["id"])
    state.note_readback_delivered()
    assert state.note_owner_utterance("Yes, go ahead") == action["id"]


def test_engine_yes_after_the_reminder_approves_nothing(workspace):
    from mwp_voice.conversation import ConversationEngine
    from mwp_voice.pin_gate import PinGate
    from web_auth import hash_pin

    action = workspace.seed_follow_up()
    engine = ConversationEngine(
        workspace,
        assistant_name="Pal",
        business_name="Sample Co",
        owner_name="Demo Owner",
        pin_gate=PinGate(hash_pin(PIN), audit=workspace.note_pin_audit),
    )
    engine.start(owner_confirmed=True)
    engine.note_readback_delivered()
    engine.forget_readback_delivery()
    result = engine.hear("Yes")
    assert workspace.sent == []
    assert workspace.action_state(action["id"]) == "requested"
    assert getattr(engine, "pin_pending_id", None) is None
    assert "finish reading that back" in " ".join(result.say)


def test_worker_voids_the_read_back_before_any_reminder_line():
    src = (ROOT / "voice" / "mwp_voice" / "livekit_worker.py").read_text(encoding="utf-8")
    body = src.split("async def _say_and_wait(line: str) -> None:", 1)[1]
    assert body.lstrip().startswith("_void_readback()")
    assert "before_line=_void_readback" in src


# ---------------------------------------------------------------------------
# The job filter: the right worker answers, once


class _Req:
    def __init__(self, metadata, room="mwp-app-abc"):
        self.job = SimpleNamespace(metadata=metadata, room=SimpleNamespace(name=room))
        self.outcome = None

    async def accept(self, *args, **kwargs):
        self.outcome = "accept"

    async def reject(self, *args, **kwargs):
        self.outcome = "reject"


def _filter_worker(monkeypatch, tmp_path):
    worker = pytest.importorskip("mwp_voice.livekit_worker")
    monkeypatch.setattr(worker, "_business_registry", lambda: None)
    monkeypatch.setattr(worker, "resolve_workspace_dir", lambda: tmp_path)
    return worker, workspace_id(tmp_path)


def test_request_filter(monkeypatch, tmp_path):
    worker, mine = _filter_worker(monkeypatch, tmp_path)
    assert mine
    room = "mwp-app-" + tmp_path.name

    def run(metadata, room=room):
        req = _Req(metadata, room)
        asyncio.run(worker._request_fnc(req))
        return req.outcome

    # Phone jobs are untouched.
    assert run('{"direction": "outbound"}', room="call-1") == "accept"
    assert run(None, room="call-2") == "accept"
    # Another workspace's app call is passed on, before the job starts.
    assert run(json.dumps(app_dispatch_metadata("ws-" + "0" * 24))) == "reject"
    # This workspace's call is answered once; a replayed token is not.
    assert run(json.dumps(app_dispatch_metadata(mine))) == "accept"
    assert run(json.dumps(app_dispatch_metadata(mine))) == "reject"


def test_keypad_and_unmute_rearm_the_quiet_timer():
    src = (ROOT / "voice" / "mwp_voice" / "livekit_worker.py").read_text(encoding="utf-8")
    dtmf = src.split("def _on_dtmf(dtmf: Any) -> None:", 1)[1].split(chr(10) * 2, 1)[0]
    assert "reset_away_timer" in dtmf
    assert "if not muted and callable(reset)" in src
    assert "request_fnc=_request_fnc" in src
