"""WP70a: the owner talks to WorkPal in Slack.

Proven here, on a real sample workspace with Slack and the model faked:
the Slack tool list is a fixed allowlist with no approve, execute,
cancel or read-back (the one way it cancels is switching a kind off,
WP79g-3a, after the owner's typed yes to that question); a proposal made
in Slack waits in the queue and a
"yes" typed in Slack approves nothing; the owner's answers only ever go
to the owner's own DM (a channel @mention included); a teammate gets one
fixed line and no data, the model never runs for them, and the owner
gets a note; events are deduped, filtered and capped per day; the
provider's two narrow writes cannot reach anywhere else; and the web
door checks Slack's signature, refuses replays, answers the URL check,
drops retries, and forwards a slim event.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import sys
import time
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "tests", ROOT / "shared" / "scripts", ROOT / "voice"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from mwp_voice import slack_chat, slack_events  # noqa: E402
from mwp_voice.slack_chat import SLACK_TOOLS, SlackOwnerChat  # noqa: E402
from mwp_voice.slack_events import SlackEventService  # noqa: E402

TEAM, OWNER, MATE, BOT = "T0TEAM", "U0OWNER", "U0MATE", "U0BOT"
ON = {slack_events.FLAG: "1"}


# -- fakes ---------------------------------------------------------------------


class ScriptedModel:
    """Returns the scripted steps in order; records what it was shown."""

    def __init__(self, *steps: dict[str, Any]) -> None:
        self.steps = list(steps)
        self.seen: list[list[dict[str, Any]]] = []
        self.tools_offered: list[set[str]] = []

    async def step(self, messages, tools):
        self.seen.append([dict(m) for m in messages])
        self.tools_offered.append(set(tools))
        return self.steps.pop(0) if self.steps else {"text": "Done.", "calls": []}


def call(name: str, **args: Any) -> dict[str, Any]:
    return {"text": "", "calls": [{"id": f"c-{name}", "name": name, "arguments": json.dumps(args)}]}


def say(text: str) -> dict[str, Any]:
    return {"text": text, "calls": []}


class FakeSlack:
    def __init__(self) -> None:
        self.owner_posts: list[dict[str, Any]] = []
        self.notices: list[dict[str, Any]] = []

    def bot_user_id(self) -> str:
        return BOT

    def owner_first_name(self) -> str:
        return "Ada"

    def user_name(self, user: str) -> str:
        return {"U0MATE": "Dana"}.get(user, user)

    def reply_to_owner(self, text, thread_ts=None):
        self.owner_posts.append({"text": text, "thread_ts": thread_ts})
        return {"channel": "D0OWNER", "ts": "1.1"}

    def teammate_notice(self, channel, line, thread_ts=None):
        self.notices.append({"channel": channel, "line": line, "thread_ts": thread_ts})
        return {"channel": channel, "ts": "1.2"}


@pytest.fixture()
def bridge(tmp_path, monkeypatch):
    from mwp_voice.foundation_bridge import VoiceBridge

    monkeypatch.setenv("CHIEF_OF_STAFF_HERMES_HOME", str(tmp_path / "standin-home"))
    with VoiceBridge.sample(tmp_path / "ws") as b:
        yield b


def _service(bridge, model=None, env=None, slack=None, **kw):
    svc = SlackEventService(
        bridge, env=dict(ON if env is None else env), client=slack or FakeSlack(),
        model=model or ScriptedModel(), run_in_background=False,
        names={"assistant_name": "Pal", "business_name": "Ada's Bakery", "owner_name": "Ada"},
        **kw,
    )
    svc._section = lambda: {"team_id": TEAM, "owner_user_id": OWNER}
    return svc


_ids = iter(range(1, 10_000))


def _event(user=OWNER, text="what's waiting for me?", channel="D0OWNER", channel_type="im",
           kind="message", event_id=None, team=TEAM, **extra):
    event = {"type": kind, "user": user, "text": text, "channel": channel, "ts": "100.1"}
    if channel_type:
        event["channel_type"] = channel_type
    event.update(extra)
    return {"team_id": team, "event_id": event_id or f"Ev{next(_ids)}", "event": event}


# -- the allowlist -------------------------------------------------------------


def test_the_slack_tools_are_a_fixed_allowlist_with_no_way_to_approve():
    assert set(SLACK_TOOLS) == {
        "morning_brief", "review_queue", "item_status", "find_contact",
        "propose_email", "propose_calendar_invite", "find_files", "read_sheet",
        "read_doc", "propose_sheet_row", "propose_doc", "note_tool_request",
        # WP71: the owner's word on which meetings get notes.
        "upcoming_meetings", "take_meeting_notes", "skip_meeting_notes",
        "search_meetings",  # WP71b
        "hub_sources",  # WP67
        "hub_lookup",  # WP67
        # WP79b: changes in connected apps, proposed only (queued, never run here).
        "propose_outlook_draft", "propose_deal_update", "propose_invoice_send",
        # WP79b-2: new HubSpot records, proposed only.
        "propose_deal_note", "propose_deal_task", "propose_new_contact", "propose_new_deal",
        # WP79d-1a: QuickBooks records, proposed only.
        "propose_invoice", "propose_payment",
        "propose_customer",  # WP79d-1b
        "propose_billing_email",  # WP79d-1d: only the sent item's id, never an address
        "propose_invoice_message",  # WP79d-1c-3a
        # WP79c-2: the owner's own brief questions (WorkPal's own setting, not the queue).
        "brief_questions", "check_brief_question", "add_brief_question",
        "remove_brief_question",
        # WP79g-3a: the owner's own on/off for a kind of change (not the queue).
        "switch_app_change", "apply_app_switch",
        # WP79e-1b-1: routines (only drafts; never the queue).
        "set_up_routine", "change_routine", "remove_routine", "pause_routine",
        "resume_routine", "apply_routine",
    }
    for never in ("execute", "execute_action", "cancel", "cancel_action", "read_back",
                  "approve", "note_owner_utterance", "leave_message", "audit_lookup"):
        assert never not in SLACK_TOOLS


def test_a_tool_outside_the_list_is_refused_and_never_runs(bridge):
    action = bridge.seed_follow_up()
    bridge.approve_action = None  # would explode if anything reached for it
    chat = SlackOwnerChat(bridge, assistant_name="Pal", business_name="B", owner_name="Ada")
    for name in ("execute", "cancel", "read_back", "note_owner_utterance"):
        out = chat.call_tool(name, {"action_id": action["id"]})
        assert "no tool called" in out
    assert bridge.action_state(action["id"]) == "requested"


def test_the_model_is_offered_only_the_allowlist(bridge):
    model = ScriptedModel(say("Hi."))
    chat = SlackOwnerChat(bridge, assistant_name="Pal", business_name="B", owner_name="Ada")
    asyncio.run(chat.answer("hi", model))
    assert model.tools_offered == [set(SLACK_TOOLS)]


# -- the owner -----------------------------------------------------------------


def test_the_owner_asks_and_gets_the_real_queue_in_their_dm(bridge):
    action = bridge.seed_follow_up()
    model = ScriptedModel(call("review_queue"), say("One thing waits: the follow-up."))
    slack = FakeSlack()
    status, out = _service(bridge, model, slack=slack).accept(_event())
    assert (status, out) == (200, {"accepted": True})
    tool_result = [m for m in model.seen[1] if m["role"] == "tool"][0]["content"]
    assert action["id"] in tool_result  # the answer came from the real queue
    assert slack.owner_posts == [{"text": "One thing waits: the follow-up.", "thread_ts": None}]
    assert slack.notices == []


def test_a_proposal_in_slack_waits_and_a_typed_yes_approves_nothing(bridge):
    model = ScriptedModel(
        call("propose_email", to="dana@example.com", subject="Invoice", body="Attached."),
        say("Queued: an email to Dana. Approve it in the app or on a call."),
        say("I can't approve from Slack. It's waiting in your queue."),
    )
    slack = FakeSlack()
    svc = _service(bridge, model, slack=slack)
    svc.accept(_event(text="email Dana that the invoice is attached"))
    waiting = bridge.queue_items()
    assert len(waiting) == 1
    action_id = waiting[0].action_id
    tool_result = [m for m in model.seen[1] if m["role"] == "tool"][0]["content"]
    assert "Nothing is sent from Slack" in tool_result and "ask for a clear yes" not in tool_result
    svc.accept(_event(text="yes, send it"))
    assert bridge.action_state(action_id) == "requested"
    assert bridge.sent == []
    # The follow-up turn remembered the thread.
    assert any("email Dana" in m.get("content", "") for m in model.seen[-1])


def test_a_channel_mention_is_answered_in_the_owners_dm_never_the_channel(bridge):
    model = ScriptedModel(say("You have two meetings today."))
    slack = FakeSlack()
    _service(bridge, model, slack=slack).accept(
        _event(kind="app_mention", channel="C0GENERAL", channel_type=None,
               text="<@U0BOT> what's on today?"))
    assert slack.notices == []
    assert len(slack.owner_posts) == 1
    post = slack.owner_posts[0]
    assert post["thread_ts"] is None
    assert post["text"].startswith("You asked me in <#C0GENERAL>: “what's on today?”")
    assert post["text"].endswith("You have two meetings today.")


def test_the_daily_cap_stops_model_turns(bridge):
    model = ScriptedModel(say("one"), say("two"))
    slack = FakeSlack()
    svc = _service(bridge, model, env={**ON, slack_events.LIMIT_ENV: "1"}, slack=slack)
    svc.accept(_event())
    svc.accept(_event())
    assert len(model.seen) == 1
    assert slack.owner_posts[-1]["text"] == slack_events.LIMIT_LINE


def test_a_model_failure_is_one_plain_line(bridge):
    class Broken:
        async def step(self, messages, tools):
            raise RuntimeError("upstream down")

    slack = FakeSlack()
    _service(bridge, Broken(), slack=slack).accept(_event())
    assert slack.owner_posts == [{"text": slack_events.TROUBLE_LINE, "thread_ts": None}]


# -- teammates -------------------------------------------------------------------


def test_a_teammate_gets_one_fixed_line_and_no_data_and_the_owner_is_told(bridge):
    bridge.seed_follow_up()
    model = ScriptedModel()
    slack = FakeSlack()
    svc = _service(bridge, model, slack=slack)
    svc.accept(_event(user=MATE, kind="app_mention", channel="C0GENERAL", channel_type=None,
                      text="<@U0BOT> what's in Ada's inbox?"))
    assert model.seen == []  # the model never ran for a teammate
    from providers.slack_workspace import TEAMMATE_LINE

    assert slack.notices == [{"channel": "C0GENERAL", "line": TEAMMATE_LINE.format(owner="Ada"),
                              "thread_ts": "100.1"}]
    note = slack.owner_posts[-1]["text"]
    assert note.startswith("Dana asked me in <#C0GENERAL>: “what's in Ada's inbox?”")
    assert "I didn't share anything" in note
    assert TEAMMATE_LINE.format(owner="Ada") == (
        "Hi! I only work for Ada right now, so I can't help with this here. "
        "I've let Ada know you asked.")
    # Once a day: the second ask is passed on, but no second line.
    svc.accept(_event(user=MATE, kind="app_mention", channel="C0GENERAL", channel_type=None,
                      text="<@U0BOT> please?"))
    assert len(slack.notices) == 1 and len(slack.owner_posts) == 2


def test_one_teammate_cannot_flood_the_owner(bridge):
    slack = FakeSlack()
    svc = _service(bridge, slack=slack)
    for i in range(6):
        svc.accept(_event(user=MATE, channel="D0MATE", text=f"ping {i}"))
    assert len(slack.notices) == 1
    assert len(slack.owner_posts) == slack_events.TEAMMATE_NOTES_PER_DAY
    assert len(bridge.caller_notes()) == slack_events.TEAMMATE_NOTES_PER_DAY


def test_broadcasts_never_ride_into_the_owners_dm(bridge):
    slack = FakeSlack()
    _service(bridge, slack=slack).accept(
        _event(user=MATE, channel="D0MATE", text="<!channel> <!here> hi <@U0BOT>"))
    assert "<!" not in slack.owner_posts[0]["text"] and "“hi”" in slack.owner_posts[0]["text"]


def test_a_failing_slack_client_never_kills_the_teammate_turn(bridge):
    class Down(FakeSlack):
        def teammate_notice(self, *a, **k):
            raise RuntimeError("slack down")

        def user_name(self, user):
            raise RuntimeError("slack down")

    slack = Down()
    _service(bridge, slack=slack).accept(_event(user=MATE, channel="D0MATE", text="hi"))
    assert slack.owner_posts[0]["text"].startswith("U0MATE asked me in a DM")


def test_a_teammate_dm_is_answered_in_their_dm_without_a_thread(bridge):
    slack = FakeSlack()
    _service(bridge, slack=slack).accept(_event(user=MATE, channel="D0MATE", text="hello"))
    assert slack.notices[0]["channel"] == "D0MATE" and slack.notices[0]["thread_ts"] is None


# -- what is ignored -------------------------------------------------------------


@pytest.mark.parametrize("change, reason", [
    ({"team": "T0OTHER"}, "other_team"),
    ({"bot_id": "B1"}, "not_a_person"),
    ({"subtype": "message_changed"}, "not_a_person"),
    ({"user": BOT}, "own_message"),
    ({"channel_type": "channel"}, "not_a_dm"),
    ({"kind": "reaction_added"}, "not_a_question"),
    ({"text": "   "}, "empty"),
])
def test_events_that_are_not_a_person_asking_are_ignored(bridge, change, reason):
    model, slack = ScriptedModel(), FakeSlack()
    status, out = _service(bridge, model, slack=slack).accept(_event(**change))
    assert (status, out) == (200, {"accepted": False, "reason": reason})
    assert model.seen == [] and slack.owner_posts == [] and slack.notices == []


def test_each_event_is_handled_once(bridge):
    model, slack = ScriptedModel(say("a"), say("b")), FakeSlack()
    svc = _service(bridge, model, slack=slack)
    assert svc.accept(_event(event_id="Ev-same"))[1] == {"accepted": True}
    assert svc.accept(_event(event_id="Ev-same"))[1] == {"accepted": False, "reason": "duplicate"}
    assert len(slack.owner_posts) == 1


def test_off_or_unconfigured_does_nothing(bridge):
    assert _service(bridge, env={}).accept(_event())[0] == 404
    svc = _service(bridge)
    svc._section = lambda: {"team_id": TEAM}
    assert svc.accept(_event())[1] == {"accepted": False, "reason": "not_configured"}


def test_the_worker_route_is_off_by_default(bridge, monkeypatch):
    from mwp_voice.workspace_api import WorkspaceApiService

    monkeypatch.delenv(slack_events.FLAG, raising=False)
    svc = WorkspaceApiService(bridge, env={})
    assert svc.slack_event(_event()) == (404, {"error": "not_found"})


# -- the provider's two narrow writes ----------------------------------------------


class FakeHttp:
    def __init__(self):
        self.calls = []

    def request(self, method, url, *, params=None, json_body=None, data=None, headers=None, timeout=45):
        self.calls.append((url.rsplit("/", 1)[1], json_body))
        if url.endswith("conversations.open"):
            return 200, {"ok": True, "channel": {"id": "D0OWNER"}}
        return 200, {"ok": True, "ts": "9.9"}


def _client(section=None):
    from providers.slack_workspace import SlackWorkspaceClient

    http = FakeHttp()
    config = {"connections": {"slack": section if section is not None else
                              {"owner_user_id": OWNER, "owner_name": "Ada Lovelace"}}}
    return SlackWorkspaceClient(config, env={"SLACK_BOT_TOKEN": "xoxb-" + "test"}, http=http), http


def test_reply_to_owner_can_only_reach_the_owners_own_dm():
    client, http = _client()
    client.reply_to_owner("hello", thread_ts="5.5")
    assert http.calls == [
        ("conversations.open", {"users": OWNER}),
        ("chat.postMessage", {"channel": "D0OWNER", "text": "hello", "thread_ts": "5.5",
                              "unfurl_links": False, "unfurl_media": False}),
    ]
    with pytest.raises(TypeError):
        client.reply_to_owner("hello", channel="C0GENERAL")  # no channel argument exists


def test_reply_to_owner_needs_the_owner_id():
    from providers.slack_workspace import SlackNotConfiguredError

    client, http = _client({})
    with pytest.raises(SlackNotConfiguredError):
        client.reply_to_owner("hello")
    assert http.calls == []


def test_the_teammate_road_carries_only_the_fixed_line():
    from providers.slack_workspace import TEAMMATE_LINE

    client, http = _client()
    with pytest.raises(ValueError):
        client.teammate_notice("C0GENERAL", "Ada's inbox says: ...")
    assert http.calls == []
    client.teammate_notice("C0GENERAL", TEAMMATE_LINE.format(owner="Ada"), thread_ts="1.0")
    assert http.calls[0][1]["text"] == TEAMMATE_LINE.format(owner="Ada")


# -- the web door ----------------------------------------------------------------


SECRET = "sign" + "ing-secret-test"


def _signed(body: dict, secret=SECRET, ts=None, retry=None):
    raw = json.dumps(body).encode()
    ts = str(int(time.time()) if ts is None else ts)
    sig = "v0=" + hmac.new(secret.encode(), b"v0:" + ts.encode() + b":" + raw,
                           hashlib.sha256).hexdigest()
    headers = {"X-Slack-Request-Timestamp": ts, "X-Slack-Signature": sig}
    if retry:
        headers["X-Slack-Retry-Num"] = retry
    return raw, headers


def _door(raw, headers, enabled=True, secret=SECRET):
    import web_slack

    sent = []
    status, out = web_slack.handle(raw, headers, enabled=enabled, secret=secret, forward=sent.append)
    return status, out, sent


def test_the_door_answers_slacks_url_check():
    status, out, sent = _door(*_signed({"type": "url_verification", "challenge": "ch-1"}))
    assert (status, out, sent) == (200, {"challenge": "ch-1"}, [])


def test_the_door_forwards_a_slim_event():
    envelope = {"type": "event_callback", "team_id": TEAM, "event_id": "Ev1",
                "authorizations": [{"user_id": "x"}],
                "event": {"type": "message", "user": OWNER, "text": "hi", "channel": "D1",
                          "channel_type": "im", "ts": "1.0", "blocks": [{"big": "payload"}]}}
    status, out, sent = _door(*_signed(envelope))
    assert status == 200
    assert sent == [{"team_id": TEAM, "event_id": "Ev1", "event": {
        "type": "message", "user": OWNER, "text": "hi", "channel": "D1",
        "channel_type": "im", "ts": "1.0"}}]


@pytest.mark.parametrize("tamper", ["secret", "old", "body"])
def test_the_door_refuses_a_forged_or_replayed_request(tamper):
    body = {"type": "event_callback", "team_id": TEAM, "event_id": "Ev1", "event": {}}
    if tamper == "secret":
        raw, headers = _signed(body, secret="wrong")
    elif tamper == "old":
        raw, headers = _signed(body, ts=int(time.time()) - 600)
    else:
        raw, headers = _signed(body)
        raw = raw.replace(b"Ev1", b"Ev2")
    status, _, sent = _door(raw, headers)
    assert status == 401 and sent == []


def test_the_door_forwards_retries_for_the_worker_to_dedupe_and_is_shut_when_off():
    body = {"type": "event_callback", "team_id": TEAM, "event_id": "Ev1", "event": {}}
    status, _, sent = _door(*_signed(body, retry="1"))
    assert status == 200 and [e["event_id"] for e in sent] == ["Ev1"]
    assert _door(*_signed(body), enabled=False)[0] == 404
    assert _door(*_signed(body), secret="")[0] == 503


def test_the_web_route_forwards_to_the_worker(tmp_path):
    import threading

    from test_web_bridge_wp44 import RunningServer, WorkerFake

    got = threading.Event()
    seen = []

    class Worker(WorkerFake):
        def __call__(self, method, url, token, body, timeout):
            if url.endswith("/internal/slack/event"):
                seen.append(body)
                got.set()
                return 200, {"accepted": True}
            return super().__call__(method, url, token, body, timeout)

    server = RunningServer(tmp_path, slack_events=True, slack_signing_secret=SECRET)
    server.service._worker_http = Worker()
    try:
        raw, headers = _signed({"type": "event_callback", "team_id": TEAM, "event_id": "Ev9",
                                "event": {"type": "message", "user": OWNER, "text": "hi",
                                          "channel": "D1", "channel_type": "im"}})
        headers["Content-Type"] = "application/json"
        status, _, body = server.request("POST", "/slack/events", body=raw, headers=headers)
        assert status == 200 and json.loads(body) == {"ok": True}
        assert got.wait(5)
        assert seen[0]["event_id"] == "Ev9"
        status, _, _ = server.request("POST", "/slack/events", body=raw,
                                      headers={**headers, "X-Slack-Signature": "v0=bad"})
        assert status == 401
    finally:
        server.stop()


# -- the LiveKit adapter -------------------------------------------------------------


def test_the_livekit_adapter_turns_the_chat_into_its_context_and_reads_tool_calls():
    pytest.importorskip("livekit.agents")
    from livekit.agents.llm import ChatChunk, ChoiceDelta, FunctionToolCall

    shown = {}

    class Stream:
        def __init__(self, chunks):
            self._chunks = chunks

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        def __aiter__(self):
            async def gen():
                for c in self._chunks:
                    yield c
            return gen()

    class FakeLLM:
        def chat(self, *, chat_ctx, tools):
            shown["messages"] = chat_ctx.to_provider_format("openai")[0]
            shown["tools"] = sorted(t.info.name for t in tools)
            return Stream([
                ChatChunk(id="1", delta=ChoiceDelta(role="assistant", content="Let me look.")),
                ChatChunk(id="1", delta=ChoiceDelta(role="assistant", tool_calls=[
                    FunctionToolCall(name="review_queue", arguments="{}", call_id="k1")])),
            ])

        async def aclose(self):
            shown["closed"] = True

    model = slack_chat.LiveKitTextModel("m", factory=lambda name: FakeLLM())
    messages = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "c0", "name": "morning_brief", "arguments": "{}"}]},
        {"role": "tool", "tool_call_id": "c0", "name": "morning_brief", "content": "brief"},
    ]
    out = asyncio.run(model.step(messages, SLACK_TOOLS))
    assert out == {"text": "Let me look.",
                   "calls": [{"id": "k1", "name": "review_queue", "arguments": "{}"}]}
    assert shown["tools"] == sorted(SLACK_TOOLS) and shown["closed"]
    assert shown["messages"][-1] == {"role": "tool", "tool_call_id": "c0", "content": "brief"}
