"""WP63: fixes from the first live in-app call (2026-12-03).

Six findings, verified by RoseDen against the live system:

1. A failed approval vanished silently, and the call kept pointing at
   a card that was gone.
2. Call-path reads failed (expired token, no refresh) while the health
   record said all was well.
3. The voice said an item was waiting when it had failed.
4. "Monday" became Tuesday December 8.
5. WorkPal would not end the call on goodbye.
6. Asked for an unconnected tool, WorkPal gave a flat no.

What held, and must not regress (covered by the WP40/WP44/WP60 suites):
the spoken PIN refused, no invented guest address, an honest empty queue.
"""
from __future__ import annotations

import asyncio
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "voice"))

from mwp_voice import item_watch  # noqa: E402
from mwp_voice.free_conversation import build_instructions  # noqa: E402
from mwp_voice.item_watch import ItemWatch, settled_line, status_words  # noqa: E402

NY = ZoneInfo("America/New_York")
THURSDAY = datetime(2026, 12, 3, 17, 58, tzinfo=NY)


# ---------------------------------------------------------------------------
# 4. A weekday name is looked up, never worked out


def test_the_next_seven_days_are_listed_with_their_dates():
    text = build_instructions(
        assistant_name="Pal", business_name="Sample Co", owner_name="Demo Owner",
        now=THURSDAY, tz=NY, in_app=True,
    )
    assert "It is Thursday, December 3, 2026" in text
    assert "Monday December 7" in text
    assert "Monday December 8" not in text and "Tuesday December 8" in text
    assert "take its date from that list; never work it out" in text


def test_the_invite_tool_points_at_the_list():
    src = (ROOT / "voice" / "mwp_voice" / "livekit_worker.py").read_text(encoding="utf-8")
    assert "for a weekday name, use the date listed for it in your instructions" in src


# ---------------------------------------------------------------------------
# 5. Goodbye ends the call


class _Session:
    def __init__(self, states):
        self._states = list(states)

    @property
    def agent_state(self):
        return self._states.pop(0) if len(self._states) > 1 else self._states[0]


def _run_goodbye(states, max_wait=15.0):
    worker = pytest.importorskip("mwp_voice.livekit_worker")
    hung, slept = [], []

    async def sleep(seconds):
        slept.append(seconds)

    async def hang_up():
        hung.append(1)

    asyncio.run(worker._end_after_goodbye(_Session(states), hang_up, sleep=sleep, max_wait=max_wait))
    return hung, slept


def test_goodbye_hangs_up_after_the_goodbye_has_played():
    hung, slept = _run_goodbye(["speaking", "speaking", "listening", "listening"])
    assert hung == [1]
    assert slept[0] == 1.0 and len(slept) >= 3  # waited through the goodbye


def test_a_goodbye_that_never_finishes_still_ends_the_call():
    hung, slept = _run_goodbye(["speaking"], max_wait=3.0)
    assert hung == [1]
    assert sum(slept) <= 3.0 + 0.25


def test_the_model_can_end_the_call_and_is_told_when():
    src = (ROOT / "voice" / "mwp_voice" / "livekit_worker.py").read_text(encoding="utf-8")
    assert "async def end_call(self) -> str:" in src
    assert "end_call=lambda: _request_end()," in src
    text = build_instructions(assistant_name="Pal", business_name="Sample Co", owner_name="Demo Owner")
    assert "When the caller says goodbye" in text and "call the end_call tool" in text


# ---------------------------------------------------------------------------
# 1 and 3. The call says when an item settles, and checks before it speaks


def test_a_failed_invite_is_named_with_its_reason():
    line = settled_line({"state": "failed", "type": "calendar.create",
                         "error": "NOT_AUTHENTICATED: the stored Google access token has expired"})
    assert "didn't go through" in line and "reconnecting" in line
    assert "nothing was booked" in line and "one business day" in line
    other = settled_line({"state": "failed", "type": "gmail.send", "error": "boom"})
    assert "couldn't confirm" in other and "Sent mail" in other


def test_a_done_item_is_named_and_waiting_ones_are_not():
    assert "booked on your calendar" in settled_line({"state": "executed", "type": "calendar.create"})
    assert settled_line({"state": "executed", "type": "gmail.send"}) == "That email has gone out."
    for state in ("requested", "approved", "executing", "rejected", "cancelled"):
        assert settled_line({"state": state, "type": "calendar.create"}) is None


def test_the_watch_tells_each_item_once():
    states = {"a": {"state": "requested", "type": "calendar.create"}}
    watch = ItemWatch(ids=lambda: ["a"], status_of=states.get, say=None)
    assert watch.due() == []
    states["a"] = {"state": "failed", "type": "calendar.create", "error": "NOT_AUTHENTICATED"}
    first = watch.due()
    assert len(first) == 1 and "didn't go through" in first[0]
    assert watch.due() == []


def test_the_watch_speaks_after_the_line_is_quiet():
    said, quiet = [], []
    status = {"state": "executed", "type": "gmail.send"}
    ticks = {"n": 0}

    async def sleep(_):
        ticks["n"] += 1
        if ticks["n"] > 2:
            raise asyncio.CancelledError

    async def say(line):
        said.append(line)

    async def wait_quiet():
        quiet.append(1)

    watch = ItemWatch(ids=lambda: ["x"], status_of=lambda _: status, say=say,
                      wait_quiet=wait_quiet, sleep=sleep)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(watch.run())
    assert said == ["That email has gone out."] and quiet == [1]


def test_status_words_never_say_waiting_for_a_failed_item():
    words = status_words("a1", {"state": "failed", "type": "calendar.create", "error": "NOT_AUTHENTICATED"})
    assert "failed" in words and "waiting" not in words
    assert "waiting in the review queue" in status_words("a1", {"state": "requested", "type": "x"})
    assert "no item" in status_words("zz", None)


def test_prompt_requires_a_check_before_naming_a_state():
    text = build_instructions(assistant_name="Pal", business_name="Sample Co", owner_name="Demo Owner")
    assert "check it with the item_status tool" in text
    assert "Never say an item is waiting without checking" in text


@pytest.fixture()
def workspace(tmp_path, monkeypatch):
    from mwp_voice.foundation_bridge import VoiceBridge

    monkeypatch.setenv("CHIEF_OF_STAFF_HERMES_HOME", str(tmp_path / "standin-home"))
    with VoiceBridge.sample(tmp_path / "ws") as bridge:
        yield bridge


def test_call_state_tracks_what_it_discussed_and_reports_real_state(workspace):
    from mwp_voice.free_conversation import FreeCallState

    state = FreeCallState(workspace, owner_name="Demo Owner")
    state.propose_email("john@acme.example", "Following up", "Hi John.")
    action_id = state.pending_readback_id
    assert state.discussed_ids == [action_id]
    assert "waiting in the review queue" in state.item_status(action_id)
    assert workspace.action_status(action_id)["state"] == "requested"
    state.execute(action_id)  # not approved: refused, so it is still watched
    assert action_id not in state.run_on_call


def test_a_tool_request_is_noted_not_refused(workspace):
    from mwp_voice.free_conversation import FreeCallState

    state = FreeCallState(workspace, owner_name="Demo Owner")
    reply = state.note_tool_request("HubSpot", "log the call")
    assert "Noted" in reply and "I've noted that you asked for it" in reply
    log = workspace._root / ".audit" / "workspace.log"
    entries = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines() if x.strip()]
    assert any("tool.requested" in json.dumps(e) and "HubSpot" in json.dumps(e) for e in entries)
    text = build_instructions(assistant_name="Pal", business_name="Sample Co", owner_name="Demo Owner")
    assert "never just say no" in text and "note_tool_request" in text


# ---------------------------------------------------------------------------
# 2. Call-path reads reach the health record; a reconnect is said plainly


def test_a_failed_read_on_a_call_is_recorded_and_a_good_one_clears_it(tmp_path):
    from mwp_voice import core_five, owner_brief

    now = datetime.now(timezone.utc)
    failed = {"sources": {"gmail": {"status": "unavailable"}, "calendar": {"status": "unavailable"}}}
    owner_brief.record_read_health(tmp_path, failed, now)
    record = core_five.read_connection_health(tmp_path)
    assert record["problems"] == {"email": "reconnect", "calendar": "reconnect"}
    good = {"sources": {"gmail": {"status": "ok"}, "calendar": {"status": "ok"}}}
    owner_brief.record_read_health(tmp_path, good, now)
    assert core_five.read_connection_health(tmp_path)["problems"] == {}


def test_a_reconnect_on_execute_keeps_the_other_problem(workspace):
    from mwp_voice import core_five, owner_brief

    root = workspace._root
    owner_brief.record_read_health(
        root, {"sources": {"gmail": {"status": "failed"}}}, datetime.now(timezone.utc)
    )
    workspace._note_connection_problem("calendar")
    problems = core_five.read_connection_health(root)["problems"]
    assert problems == {"email": "retry", "calendar": "reconnect"}


def test_an_invite_that_cannot_use_google_says_reconnect_and_is_recorded(workspace):
    """The live-call case: the token could not be refreshed when the
    approved invite ran. Nothing was booked, the owner hears what to do,
    and the app's health record shows the calendar needs reconnecting."""
    from datetime import timedelta
    from unittest.mock import patch

    from mwp_voice import core_five
    from mwp_voice.free_conversation import FreeCallState

    state = FreeCallState(workspace, owner_name="Demo Owner")
    day = (datetime.now(workspace.owner_timezone()) + timedelta(days=1)).date()
    state.propose_calendar_invite("Q", f"{day.isoformat()}T14:00", 30, "dana@x.example")
    action_id = state.pending_readback_id
    workspace.gateway.confirm(action_id, "clear_yes", "owner")

    def refused(*a, **k):
        raise RuntimeError(
            "NOT_AUTHENTICATED: Google refused to refresh the stored token "
            "(invalid_grant)."
        )

    with patch.object(workspace._mailbox, "calendar_create", side_effect=refused):
        outcome = workspace.execute(action_id)
    assert (outcome.ok, outcome.stage) == (False, "reconnect")
    assert "Nothing was booked" in outcome.message
    assert "Connected Apps" not in outcome.message
    assert "within one business day" in outcome.message
    assert workspace.action_state(action_id) == "failed"
    problems = core_five.read_connection_health(workspace._root)["problems"]
    assert problems.get("calendar") == "reconnect"


def test_reconnect_markers_are_recognised():
    from mwp_voice.foundation_bridge import _needs_reconnect

    assert _needs_reconnect("NOT_AUTHENTICATED: the stored Google access token has expired")
    assert _needs_reconnect("Google token request failed (400): invalid_grant")
    assert not _needs_reconnect("HTTP 500 from Google")


# ---------------------------------------------------------------------------
# 2. The worker refreshes with the client that minted the token


def _expired_token(path: Path) -> Path:
    path.write_text(json.dumps({
        "access_token": "old-token", "refresh_token": "test-refresh-token",
        "expires_at": int(time.time()) - 10, "token_type": "Bearer",
        "scope": "https://www.googleapis.com/auth/gmail.readonly",
    }))
    return path


def test_refresh_falls_back_to_the_web_client_id(tmp_path):
    import google_api

    seen = []

    def fake_post(url, data):
        seen.append(data)
        return 200, {"access_token": "new-token", "expires_in": 3600, "token_type": "Bearer"}

    store = google_api.TokenStore(
        _expired_token(tmp_path / "tok.json"),
        environ={"MWP_GOOGLE_OAUTH_CLIENT_SECRET": "s"},
        http_post=fake_post,
    )
    assert store.access_token() == "new-token"
    assert seen[0]["client_id"] == google_api.REGISTERED_CLIENT_ID
    store = google_api.TokenStore(
        _expired_token(tmp_path / "tok2.json"),
        environ={"MWP_GOOGLE_OAUTH_CLIENT_SECRET": "s", "MWP_GOOGLE_CLIENT_ID": "web-id"},
        http_post=fake_post,
    )
    store.access_token()
    assert seen[1]["client_id"] == "web-id"


def test_the_fallback_id_is_the_web_services_id():
    import google_api
    import web_auth

    assert google_api.REGISTERED_CLIENT_ID == web_auth.GOOGLE_CLIENT_ID


def test_a_refused_refresh_is_a_reconnect_not_a_traceback(tmp_path):
    import google_api

    store = google_api.TokenStore(
        _expired_token(tmp_path / "tok.json"),
        environ={"MWP_GOOGLE_OAUTH_CLIENT_SECRET": "s"},
        http_post=lambda url, data: (400, {"error": "invalid_grant"}),
    )
    with pytest.raises(google_api.NotAuthenticatedError) as excinfo:
        store.access_token()
    message = str(excinfo.value)
    assert message.startswith("NOT_AUTHENTICATED") and "invalid_grant" in message
    assert "test-refresh-token" not in message and "'s'" not in message


@pytest.mark.parametrize("status", [429, 500, 503])
def test_a_refresh_outage_is_a_plain_failure_not_a_reconnect(tmp_path, status):
    import google_api

    store = google_api.TokenStore(
        _expired_token(tmp_path / "tok.json"),
        environ={"MWP_GOOGLE_OAUTH_CLIENT_SECRET": "s"},
        http_post=lambda url, data: (status, {"error": "backendError"}),
    )
    with pytest.raises(google_api.GoogleApiError) as excinfo:
        store.access_token()
    assert not isinstance(excinfo.value, google_api.NotAuthenticatedError)
    assert not str(excinfo.value).startswith("NOT_AUTHENTICATED")


# ---------------------------------------------------------------------------
# 1. The app: approvals get time to run, and a failure stays on screen


def test_approve_gets_a_minute_and_everything_else_five_seconds():
    import web_auth

    seen = []

    def fake_http(method, url, token, body, timeout):
        seen.append((url.rsplit("/", 1)[-1], timeout))
        return 200, {}

    client = web_auth.WorkerApiClient(
        web_auth.WorkerApiMapping(base_url="http://w", token="t"), http_json=fake_http
    )
    client.queue()
    client.approve("a1", True)
    assert seen == [("queue", 5.0), ("approve", 60.0)]


def test_the_app_keeps_a_failed_approval_on_screen():
    html = (ROOT / "ui" / "app" / "index.html").read_text(encoding="utf-8")
    assert "function keepOutcome(" in html and "function outcomeCard(" in html
    assert "kept.forEach(function(id){ box.appendChild(outcomeCard(outcomes[id])); });" in html
    assert "'Did not go through'" in html
    # An approval that got no answer may have run: never "nothing was sent".
    assert "function unconfirmed(){" in html
    assert "We couldn’t confirm whether this went through." in html
    approve = html[html.index("function submitApprove(body){"):]
    approve = approve[: approve.index("yesBtn.addEventListener")]
    assert "Nothing was sent" not in approve


def test_a_failed_email_that_reached_gmail_is_never_called_unsent():
    html = (ROOT / "ui" / "app" / "index.html").read_text(encoding="utf-8")
    assert "var mayHaveSent = failed && ['call', 'provider'].indexOf(stage) >= 0;" in html
    # WP72: the place to check comes from the card's kind; email's is Sent mail.
    assert "'We couldn’t confirm whether this went through. Check ' + W.where + ' before asking WorkPal again.'" in html
    assert "where: 'your Sent mail'" in html
    # The 409 "failed" card cannot know how far it got, so it says check.
    assert "'It did not go through. Ask WorkPal to set it up again.'" not in html
