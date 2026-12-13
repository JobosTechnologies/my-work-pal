"""WP79d-2b-2: email one person a one-time Calendly booking link, from the
owner's Gmail, after the owner's yes and PIN.

ONE action, ONE read-back, ONE yes, ONE audit row, but two writes: Calendly
makes the single-use link, then the owner's Gmail sends it to the approved
address only. The signed grant holds both (workspace_guardrails'
_GRANT_STEPS): each once, in that order, the email to nobody else. The link
is made only after the yes; its address comes only from Calendly's reply
and only as an https calendly.com address, or nothing is sent. Its own
switch (``calendly_links``), off until the proof. Gmail only.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "tests", ROOT / "shared" / "scripts", ROOT / "voice"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import composio_reads as cr  # noqa: E402
import composio_writes as cw  # noqa: E402
import state_db  # noqa: E402
from test_calendly_cancel_wp79d2b1 import SWITCHED as CANCELS  # noqa: E402
from test_calendly_cancel_wp79d2b1 import cal  # noqa: E402,F401 - the cancel fixture
from test_calendly_reads_wp79d2a import USER_URI  # noqa: E402
from test_composio_writes_wp79b import (  # noqa: E402,F401 - shared fixtures
    ALL, _connect, _item, _ok, _yes, call, fake)
from test_composio_writes_wp79d1b2 import _route  # noqa: E402

LINKS = ALL + ",calendly,calendly_links"
CREATE = "CALENDLY_CREATE_SINGLE_USE_SCHEDULING_LINK"
TYPES = "CALENDLY_LIST_EVENT_TYPES"
URL = "https://calendly.com/d/abcd-1234/consultation"
OWNER_MAIL = "owner@example.com"
NOTE = "Sorry we had to move things. Pick any time that suits you."


def _type(uid, name, minutes=30, active=True, kind="solo", pooling=None):
    return {"uri": f"https://api.calendly.com/event_types/{uid}", "name": name,
            "active": active, "duration": minutes, "kind": kind, "pooling_type": pooling,
            "scheduling_url": f"https://calendly.com/ada/{uid}"}


def _types(fake, rows):
    _route(fake, TYPES, lambda args: _ok({"collection": rows,
                                          "pagination": {"next_page_token": None}}))


@pytest.fixture()
def link(call, monkeypatch):
    """Calendly connected with three event types: Consultation (30 min),
    Site walk (60 min) and a group Workshop; a turned-off Intro call."""
    bridge, state, fake = call
    monkeypatch.setenv("MWP_COMPOSIO_AUTH_CALENDLY", "ac_calendly01")
    monkeypatch.setenv(cw.FLAG, LINKS)
    monkeypatch.setenv("MWP_OWNER_NAME", "Ada Owner")
    monkeypatch.setattr(cr, "_USER_CACHE", {})
    monkeypatch.setitem(bridge._config, "accounts", {"mail": OWNER_MAIL})
    _connect(bridge.root, fake, "calendly")
    rows = [_type("et-cons-0001", "Consultation"), _type("et-walk-0002", "Site walk", 60),
            _type("et-work-0003", "Workshop", 90, kind="group"),
            _type("et-intr-0004", "Intro call", 15, active=False)]
    fake.answers["CALENDLY_GET_USER"] = _ok({"resource": {"uri": USER_URI}})
    _types(fake, rows)
    fake.answers[CREATE] = _ok({"resource": {"booking_url": URL, "owner_type": "EventType"}})
    return bridge, state, fake, rows


def _queue(bridge, event_type="Consultation", to="dana@example.com", note=NOTE, name="Dana Ruiz"):
    action = bridge.propose_booking_link(event_type, to, note, name)
    return action["id"], state_db.get_pending_action(bridge._config, action["id"])


def _run(bridge, state, action_id):
    state.read_back(action_id)
    _yes(bridge, state, action_id)
    return state.execute(action_id)


def _sent(bridge):
    return list(getattr(bridge._mailbox, "sent", []))


@pytest.fixture()
def bodies(link, monkeypatch):
    """Every email body the owner's (stand-in) Gmail sends, through the real guard."""
    from workspace_guardrails import guarded

    bridge = link[0]
    out: list[dict] = []
    cls = type(bridge._mailbox)

    @guarded("gmail.send", target_arg="to", audit_provider="demo", audit_tool="demo-mailbox")
    def mail_send(self, to, subject, body, cc=None):
        out.append({"to": to, "subject": subject, "body": body})
        return {"message_id": f"demo-{len(out):04d}"}

    monkeypatch.setattr(cls, "mail_send", mail_send)
    return out


# -- the switch -------------------------------------------------------------------------------


def test_dark_until_its_own_switch(link, monkeypatch):
    bridge, state, fake, _ = link
    monkeypatch.setenv(cw.FLAG, ALL + ",calendly")         # cancels on, links not
    assert not cw.type_on(cw.LINK_EMAIL)
    assert cw.LINK_EMAIL not in cw.offered(bridge._root)
    with pytest.raises(cw.WriteRefused, match="can't email Calendly links here yet"):
        bridge.propose_booking_link("Consultation", "dana@example.com")
    monkeypatch.setenv(cw.FLAG, LINKS)
    assert cw.LINK_EMAIL in cw.offered(bridge._root)
    assert fake.executed(CREATE) == [] and _sent(bridge) == []


def test_never_from_a_mailbox_that_is_not_gmail(link, monkeypatch):
    bridge, state, fake, _ = link
    monkeypatch.setattr(bridge, "_provider", "m365")
    with pytest.raises(cw.WriteRefused, match="I can only send booking links from Gmail for "
                                              "now, and your main email isn't Gmail."):
        bridge.propose_booking_link("Consultation", "dana@example.com")
    assert fake.executed(TYPES) == []


# -- proposing --------------------------------------------------------------------------------


def test_the_item_reads_back_the_address_subject_and_note_with_the_pin(link):
    bridge, state, fake, _ = link
    new, row = _queue(bridge)
    body = ("Hi Dana,\n\n" + NOTE + "\n\nHere's a link to book a Consultation with me. It works "
            "for one booking:\n[one-time booking link]\n\nAda")
    assert row["payload"] == {
        "account": "ca_calendly01", "event_type": "https://api.calendly.com/event_types/et-cons-0001",
        "kind": "Consultation", "minutes": 30, "to": "dana@example.com", "guest": "Dana Ruiz",
        "sender": OWNER_MAIL, "note": NOTE, "subject": "A link to book a time", "body": body,
        "source_action_id": ""}
    assert row["target"] == "dana@example.com"
    assert row["summary"] == ("Email dana@example.com a one-time link to book your Consultation "
                              "(from your Gmail)")
    assert row["binding"]["account"] == OWNER_MAIL      # the Gmail account, checked at the claim
    item = _item(bridge, new)
    assert item.risk_level == "high"
    assert item.readback() == (
        "Email Dana, at dana@example.com, a one-time link to book your Consultation? It goes "
        f"from your Gmail. Your note says: \"{NOTE}\". Send it?")
    assert item.card["rows"] == [
        ["From", f"Your Gmail ({OWNER_MAIL})"], ["To", "Dana Ruiz (dana@example.com)"],
        ["Calendly event", "Consultation (30 min)"],
        ["Link", "Made after your yes; works for one booking"],
        ["Subject", "A link to book a time"], ["Message", body]]
    assert "edit" not in item.card
    assert item.card["undo"].startswith("can't be unsent.")
    assert fake.executed(CREATE) == [] and _sent(bridge) == []   # nothing made or sent yet


def test_no_name_no_note_and_one_event_type_need_nothing_more(link):
    bridge, state, fake, rows = link
    _types(fake, [rows[0], rows[3]])                    # one turned on
    _, row = _queue(bridge, event_type="", note="", name="")
    assert row["payload"]["kind"] == "Consultation"
    assert row["payload"]["body"] == ("Hi there,\n\nHere's a link to book a Consultation with "
                                      "me. It works for one booking:\n[one-time booking link]"
                                      "\n\nAda")
    assert _item(bridge, row["id"]).readback() == (
        "Email dana@example.com a one-time link to book your Consultation? It goes from your "
        "Gmail. Send it?")


@pytest.mark.parametrize("event_type, words", [
    ("", r"you have 3 that match: Consultation \(30 min\), Site walk \(60 min\), Workshop "
         r"\(90 min\)\. Which one\?"),
    ("Intro", "your Intro call is turned off in Calendly, so I can't make a link for it."),
    ("Workshop", "your Workshop is a group or shared event. I can only make links for "
                 "one-to-one events for now."),
    ("Massage", "I can't find a Calendly event called Massage. Yours are: Consultation, Site "
                "walk, Workshop."),
])
def test_unclear_off_group_and_unknown_events_queue_nothing(link, event_type, words):
    bridge, state, fake, _ = link
    with pytest.raises(cw.WriteRefused, match=words):
        bridge.propose_booking_link(event_type, "dana@example.com")
    assert not any(a["type"] == cw.LINK_EMAIL for a in state_db.list_pending_actions(bridge._config))


def test_two_that_match_are_named_and_an_exact_name_wins(link):
    bridge, state, fake, rows = link
    _types(fake, rows + [_type("et-cons-0005", "Consultation call", 60)])
    _, row = _queue(bridge, event_type="consultation")
    assert row["payload"]["event_type"].endswith("et-cons-0001")
    _types(fake, [rows[1], _type("et-walk-0006", "Site walk long", 90)])
    with pytest.raises(cw.WriteRefused, match=r"you have 2 that match: Site walk \(60 min\) and "
                                               r"Site walk long \(90 min\)\. Which one\?"):
        bridge.propose_booking_link("walk", "dana@example.com")


@pytest.mark.parametrize("to, note, words", [
    ("dana", "", "I need the exact email address to send the link to"),
    ("", "", "I need the exact email address to send the link to"),
    ("dana@example.com", "x" * 301, "that note is too long to send"),
    ("dana@example.com", "here: [one-time booking link]", "characters I can't send"),
    ("dana@example.com", "bell\a", "characters I can't send"),
])
def test_the_address_and_note_are_checked(link, to, note, words):
    bridge, *_ = link
    with pytest.raises(cw.WriteRefused, match=words):
        bridge.propose_booking_link("Consultation", to, note)


# -- running ----------------------------------------------------------------------------------


def test_after_the_yes_one_link_is_made_and_one_email_goes_to_that_address(link, bodies):
    bridge, state, fake, _ = link
    new, row = _queue(bridge)
    said = _run(bridge, state, new)
    assert said.endswith("Sent from your Gmail. Dana can book a Consultation with the link; it "
                         "works once.")
    [made] = fake.executed(CREATE)
    assert made["arguments"] == {"owner": "https://api.calendly.com/event_types/et-cons-0001",
                                 "owner_type": "EventType", "max_event_count": 1}
    assert made["version"] == cr.CALENDLY_VERSION
    [mail] = bodies
    assert mail["to"] == "dana@example.com" and mail["subject"] == "A link to book a time"
    assert mail["body"] == row["payload"]["body"].replace("[one-time booking link]", URL)
    assert mail["body"].count(URL) == 1 and "[one-time booking link]" not in mail["body"]
    assert state_db.get_pending_action(bridge._config, new)["state"] == "executed"


@pytest.mark.parametrize("reply", [
    {"resource": {"booking_url": "http://calendly.com/d/abcd"}},         # not https
    {"resource": {"booking_url": "https://calendly.com.evil.example/d/x"}},
    {"resource": {"booking_url": "https://calendly.com/d/x?next=https://evil"}},
    {"resource": {"scheduling_url": URL}},                               # not booking_url
    {"resource": {}},
])
def test_without_a_plain_calendly_link_nothing_is_emailed(link, bodies, reply):
    bridge, state, fake, _ = link
    fake.answers[CREATE] = _ok(reply)
    new, _ = _queue(bridge)
    said = _run(bridge, state, new)
    assert "I couldn't confirm Calendly made the link, so nothing was emailed to Dana." in said
    assert bodies == []
    assert state_db.get_pending_action(bridge._config, new)["state"] == "failed"


def test_a_refused_key_is_nothing_made_nothing_sent(link, bodies):
    bridge, state, fake, _ = link
    fake.answers[CREATE] = (401, {"error": {"message": "bad key"}})
    new, _ = _queue(bridge)
    said = _run(bridge, state, new)
    assert said.endswith("Calendly wouldn't make the link, so nothing was sent to Dana.")
    assert bodies == []
    assert state_db.get_pending_action(bridge._config, new)["state"] != "executed"


def test_a_link_with_no_answer_is_never_retried(link, bodies):
    bridge, state, fake, _ = link
    fake.answers[CREATE] = TimeoutError("read timed out")
    new, _ = _queue(bridge)
    said = _run(bridge, state, new)
    assert "I couldn't confirm Calendly made the link, so nothing was emailed to Dana." in said
    assert bodies == []
    assert state_db.get_pending_action(bridge._config, new)["state"] == "failed"
    assert state_db.final_on_failure(cw.LINK_EMAIL)


def test_a_send_that_fails_after_the_link_says_check_sent(link, monkeypatch):
    from workspace_guardrails import guarded

    bridge, state, fake, _ = link

    @guarded("gmail.send", target_arg="to", audit_provider="demo", audit_tool="demo-mailbox")
    def mail_send(self, to, subject, body, cc=None):
        raise RuntimeError("socket closed")

    monkeypatch.setattr(type(bridge._mailbox), "mail_send", mail_send)
    new, _ = _queue(bridge)
    said = _run(bridge, state, new)
    assert said.endswith("I made the link, but I couldn't confirm the email went. Please check "
                         "Sent in your Gmail before asking again.")
    assert len(fake.executed(CREATE)) == 1
    assert state_db.get_pending_action(bridge._config, new)["state"] == "failed"


def test_an_email_to_anyone_else_is_refused_by_the_grant_before_it_goes(link, monkeypatch):
    """A client that tries another address: the signed grant refuses it, and
    the owner hears that nothing reached Dana."""
    from workspace_guardrails import guarded

    bridge, state, fake, _ = link
    went: list[str] = []

    @guarded("gmail.send", target_arg="to", audit_provider="demo", audit_tool="demo-mailbox")
    def real_send(self, to, subject, body, cc=None):
        went.append(to)
        return {"message_id": "x"}

    def mail_send(self, to, subject, body, cc=None):
        return real_send(self, "someone.else@example.com", subject, body)

    monkeypatch.setattr(type(bridge._mailbox), "mail_send", mail_send)
    new, _ = _queue(bridge)
    said = _run(bridge, state, new)
    assert said.endswith("I made the link, but the email didn't go. Nothing reached Dana.")
    assert went == []


@pytest.mark.parametrize("change, said", [
    (lambda rows: rows[0].update(active=False),
     "Your Consultation is turned off in Calendly now. Nothing was sent."),
    (lambda rows: rows[0].update(name="Paid consult"),
     "Your Consultation changed in Calendly since I read this back. Ask me again."),
    (lambda rows: rows[0].update(kind="group"),
     "Your Consultation changed in Calendly since I read this back. Ask me again."),
    (lambda rows: rows.pop(0),
     "I couldn't find your Consultation in Calendly any more. Nothing was sent."),
])
def test_a_change_in_calendly_after_the_read_back_stops_it(link, bodies, change, said):
    bridge, state, fake, rows = link
    new, _ = _queue(bridge)
    change(rows)
    assert said in _run(bridge, state, new)
    assert fake.executed(CREATE) == [] and bodies == []


def test_switched_off_reconnected_or_no_longer_gmail_after_the_yes_it_never_runs(link, bodies,
                                                                              monkeypatch):
    bridge, state, fake, _ = link
    new, row = _queue(bridge)
    writer = cw.AppWriter(bridge._root, bridge._config)
    action = {"type": cw.LINK_EMAIL, "payload": row["payload"]}
    monkeypatch.setenv(cw.FLAG, ALL + ",calendly")
    assert writer.check(action) == "Changes in Calendly are switched off right now."
    monkeypatch.setenv(cw.FLAG, LINKS)
    moved = {**row["payload"], "account": "ca_calendly99"}
    assert writer.check({"type": cw.LINK_EMAIL, "payload": moved}) == (
        "Calendly was reconnected since you approved this. Ask me again.")
    monkeypatch.setattr(bridge, "_provider", "m365")
    assert "Your main email isn't Gmail any more. Nothing was sent." in _run(bridge, state, new)
    assert fake.executed(CREATE) == [] and bodies == []


def test_the_app_writer_never_runs_it_alone(link):
    from action_execution import NotAttempted

    bridge, state, fake, _ = link
    _, row = _queue(bridge)
    with pytest.raises(NotAttempted):
        cw.AppWriter(bridge._root, bridge._config).call(None, {"type": cw.LINK_EMAIL,
                                                               "payload": row["payload"]})
    assert fake.executed(CREATE) == []


# -- the grant: two writes under one signed approval -------------------------------------------


@pytest.fixture()
def granted(link):
    """A signed, approved, executing booking link, and its grant open."""
    from approval_signing import enforced
    from workspace_guardrails import execution_grant

    bridge, state, fake, _ = link
    new, row = _queue(bridge)
    state.read_back(new)
    _yes(bridge, state, new)
    assert enforced(bridge._config)
    assert state_db.mark_executing(bridge._config, new)
    with execution_grant(bridge._config, new):
        yield bridge, row


def _ok_to(action, cfg, **details):
    from workspace_guardrails import confirm_action

    return confirm_action(action, config=cfg, **details)


def test_the_grant_allows_the_link_then_one_email_to_that_address_only(granted):
    from workspace_guardrails import grant_refused

    bridge, row = granted
    cfg, p = bridge._config, row["payload"]
    assert not _ok_to("gmail.send", cfg, to="dana@example.com")        # never before the link
    assert grant_refused("gmail.send")
    assert _ok_to(cw.LINK_EMAIL, cfg, target=p["event_type"])
    assert not _ok_to(cw.LINK_EMAIL, cfg, target=p["event_type"])      # one link
    assert not _ok_to("gmail.send", cfg, to="someone.else@example.com")
    assert not _ok_to("gmail.send", cfg, to="dana@example.com, someone.else@example.com")
    assert not _ok_to("gmail.send", cfg)                               # must name the recipient
    assert not _ok_to("calendar.create", cfg, title="x")
    assert _ok_to("gmail.send", cfg, to="Dana@Example.com")
    assert not _ok_to("gmail.send", cfg, to="dana@example.com")        # one email
    assert not _ok_to(cw.LINK_EMAIL, cfg, target=p["event_type"])


def test_the_link_step_takes_only_this_event_type(granted):
    bridge, row = granted
    assert not _ok_to(cw.LINK_EMAIL, bridge._config,
                      target="https://api.calendly.com/event_types/et-walk-0002")
    assert not _ok_to(cw.LINK_EMAIL, bridge._config, target="dana@example.com")
    assert not _ok_to(cw.LINK_EMAIL, bridge._config)               # must name the event type


def test_a_refused_step_is_final_even_with_the_break_glass_flags(granted, monkeypatch):
    """The steps hold whatever the environment says: a bad step is never
    let through by CHIEF_OF_STAFF_* flags (as run_approved sets on an
    unenforced store), and an allowed write is never recorded as refused."""
    from workspace_guardrails import grant_refused

    bridge, row = granted
    monkeypatch.setenv("CHIEF_OF_STAFF_AUTO_APPROVE", "1")
    monkeypatch.setenv("CHIEF_OF_STAFF_ALLOW_DESTRUCTIVE", "1")
    assert not _ok_to("gmail.send", bridge._config, to="dana@example.com")   # before the link
    assert grant_refused("gmail.send")
    assert _ok_to(cw.LINK_EMAIL, bridge._config, target=row["payload"]["event_type"])
    assert not _ok_to("gmail.send", bridge._config, to="someone.else@example.com")
    assert _ok_to("gmail.send", bridge._config, to="dana@example.com")
    assert not grant_refused("gmail.send")                          # the last word was a yes


def test_any_other_action_keeps_its_one_write(call):
    """The two-step grant is this type's only: a plain email still gets one send."""
    from workspace_guardrails import _grant_steps

    assert _grant_steps({"type": "gmail.send", "payload": {"to": "a@example.com"}}) is None
    assert _grant_steps({"type": cw.CANCEL, "payload": {}}) is None
    steps = _grant_steps({"type": cw.LINK_EMAIL, "payload": {"to": "A@example.com"}})
    assert [sorted(s["allowed"]) for s in steps] == [[cw.LINK_EMAIL], ["gmail.send", "mail.send"]]
    assert steps[0]["targets"] == set() and steps[0]["exact"]      # no event type in this payload
    assert steps[1]["targets"] == {"a@example.com"} and steps[1]["exact"]


def test_the_grant_ends_when_the_action_leaves_executing(granted):
    bridge, row = granted
    assert _ok_to(cw.LINK_EMAIL, bridge._config, target=row["payload"]["event_type"])
    state_db.mark_failed(bridge._config, row["id"], "stopped")
    assert not _ok_to("gmail.send", bridge._config, to="dana@example.com")


# -- after a cancel: offered once -------------------------------------------------------------


@pytest.fixture()
def cancelled(cal, monkeypatch):
    bridge, state, fake, events, guests, when = cal
    monkeypatch.setenv(cw.FLAG, CANCELS + ",calendly_links")
    monkeypatch.setenv("MWP_OWNER_NAME", "Ada Owner")
    monkeypatch.setitem(bridge._config, "accounts", {"mail": OWNER_MAIL})
    _types(fake, [_type("et-walk-0002", "Site walk", 60), _type("et-cons-0001", "Consultation")])
    fake.answers[CREATE] = _ok({"resource": {"booking_url": URL}})
    action = bridge.propose_booking_cancel("Dana", "", "", "")
    return bridge, state, fake, action["id"]


def test_after_a_cancel_a_new_link_is_offered_once_and_only_proposed(cancelled):
    bridge, state, fake, cancel_id = cancelled
    said = _run(bridge, state, cancel_id)
    assert said.endswith("Cancelled. Calendly is emailing Dana Ruiz that the Site walk is off. "
                         "Want me to email Dana Ruiz a link to book a new time?")
    assert fake.executed(CREATE) == []                                 # an offer, nothing else
    assert bridge.relink_offer(cancel_id)
    new = bridge.propose_new_booking_link(cancel_id)
    row = state_db.get_pending_action(bridge._config, new["id"])
    assert row["payload"]["to"] == "dana@example.com"
    assert row["payload"]["kind"] == "Site walk" and row["payload"]["guest"] == "Dana Ruiz"
    assert row["payload"]["source_action_id"] == cancel_id
    assert row["state"] == "requested"                                 # its own yes and PIN
    assert not bridge.relink_offer(cancel_id)
    with pytest.raises(cw.WriteRefused, match="I already set up a new link for Dana Ruiz after "
                                              "that cancel"):
        bridge.propose_new_booking_link(cancel_id)


def test_no_offer_when_links_are_off_or_the_cancel_did_not_run(cancelled, monkeypatch):
    bridge, state, fake, cancel_id = cancelled
    with pytest.raises(cw.WriteRefused, match="that booking wasn't cancelled"):
        bridge.propose_new_booking_link(cancel_id)
    monkeypatch.setenv(cw.FLAG, CANCELS)
    said = _run(bridge, state, cancel_id)
    assert "a link to book a new time" not in said
    assert not bridge.relink_offer(cancel_id)


def test_only_a_cancel_can_be_the_reason_for_a_new_link(link):
    bridge, state, fake, _ = link
    new, _ = _queue(bridge)
    with pytest.raises(cw.WriteRefused, match="only offer a new link after cancelling"):
        bridge.propose_new_booking_link(new)
    with pytest.raises(cw.WriteRefused, match="can't find that cancelled booking"):
        bridge.propose_new_booking_link("no-such-id")


def test_the_app_shows_the_offer_and_its_button_queues_only(cancelled, monkeypatch):
    import serve_web
    from mwp_voice.pin_gate import PinGate, hash_pin
    from mwp_voice.workspace_api import _ACTION_ROUTE, WorkspaceApiService

    bridge, state, fake, cancel_id = cancelled
    assert serve_web._QUEUE_ACTION.match("/api/queue/a1/new_link").group(2) == "new_link"
    assert _ACTION_ROUTE.match("/internal/queue/a1/new_link").group(2) == "new_link"
    monkeypatch.setattr(bridge, "make_pin_gate", lambda h: PinGate(h, audit=bridge.note_pin_audit))
    pinned = WorkspaceApiService(bridge, pin_hash=hash_pin("135790"), env={})
    status, out = pinned.approve(cancel_id, {"readback_confirmed": True, "pin": "135790"})
    assert status == 200 and out["state"] == "executed" and out["offer"] == "booking_link"
    status, out = pinned.new_link(cancel_id)
    assert status == 200 and out["new_id"]
    assert _item(bridge, out["new_id"]).risk_level == "high"
    assert fake.executed(CREATE) == []
    status, again = pinned.new_link(cancel_id)
    assert status == 409 and again["message"] == (
        "Nothing was queued: I already set up a new link for Dana Ruiz after that cancel. "
        "Check your queue and Sent in your Gmail.")


# -- shapes -----------------------------------------------------------------------------------


GOOD = {"account": "ca_calendly01", "event_type": "https://api.calendly.com/event_types/et-cons-0001",
        "kind": "Consultation", "minutes": 30, "to": "dana@example.com", "guest": "Dana Ruiz",
        "sender": OWNER_MAIL, "note": "See you.", "subject": "A link to book a time",
        "body": "Hi Dana,\n\nSee you.\n\nHere's a link:\n[one-time booking link]\n\nAda",
        "source_action_id": ""}


@pytest.mark.parametrize("change", [
    {"event_type": "https://evil.example/event_types/et-1"}, {"to": "dana"},
    {"sender": "nobody"}, {"subject": "Something else"}, {"minutes": "30"}, {"minutes": True},
    {"kind": ""}, {"kind": "x" * 61}, {"note": "x" * 301}, {"guest": 5},
    {"body": "no slot"}, {"body": "[one-time booking link] [one-time booking link]"},
    {"note": "Not in the body"}, {"body": "bell\a [one-time booking link]"},
    {"source_action_id": 5}, {"extra": "1"},
])
def test_a_link_in_another_shape_never_runs(change):
    assert cw.payload_problem(cw.LINK_EMAIL, GOOD) is None
    assert cw.payload_problem(cw.LINK_EMAIL, {**GOOD, **change}) is not None


@pytest.mark.parametrize("data, url", [
    ({"resource": {"booking_url": URL}}, URL),
    ({"data": {"resource": {"booking_url": URL}}}, URL),
    ({"booking_url": URL}, URL),
    ({"resource": {"booking_url": "https://calendly.com/d/a b"}}, ""),
    ({"resource": {"booking_url": "javascript:alert(1)"}}, ""),
    ({"resource": {"booking_url": 5}}, ""),
    ({"resource": {"booking_url": URL + "\n"}}, ""),
    ({"one": {"booking_url": URL}, "two": {}}, ""),
    ([URL], ""),
])
def test_the_link_comes_only_from_booking_url(data, url):
    assert cw.booking_url(data) == url


def test_the_link_fills_its_one_place_or_nothing():
    assert cw.filled_body(GOOD, URL).count(URL) == 1
    with pytest.raises(ValueError):
        cw.filled_body(GOOD, "https://evil.example/x")
    with pytest.raises(ValueError):
        cw.filled_body({**GOOD, "body": "no place"}, URL)


# -- registration -----------------------------------------------------------------------------


def test_registered_with_the_pin_the_guardrail_the_gmail_account_and_its_own_switch():
    import action_risk
    import app_switches
    import company_registry
    import web_auth
    import workspace_guardrails

    assert cw.LINK_EMAIL in action_risk.HIGH_RISK_TYPES
    assert cw.LINK_EMAIL in workspace_guardrails.WRITE_ACTIONS
    assert cw.LINK_EMAIL in workspace_guardrails.DESTRUCTIVE_ACTIONS
    assert cw.kind_of(cw.LINK_EMAIL) == "calendly_links"
    assert app_switches.KINDS["calendly_links"] == "calendly"
    assert app_switches.NOT_READY_UNTIL["calendly_links"] == "2027-01-04"
    assert "calendly_links" in web_auth.AuthService.SWITCH_KINDS
    assert cw.TOOLS[cw.LINK_EMAIL] == (CREATE, "20261210_00")
    assert company_registry.expected_account({"accounts": {"mail": OWNER_MAIL}},
                                             cw.LINK_EMAIL) == OWNER_MAIL
    # A cancel stays unbound: only the link's email is the owner's Gmail.
    assert company_registry.expected_account({"accounts": {"mail": OWNER_MAIL}},
                                             cw.CANCEL) is None


def test_the_claim_refuses_another_gmail_account(link, monkeypatch):
    bridge, state, fake, _ = link
    new, _ = _queue(bridge)
    monkeypatch.setattr(type(bridge._mailbox), "acting_identity",
                        lambda self, family: "someone.else@example.com")
    said = _run(bridge, state, new)
    assert fake.executed(CREATE) == []
    assert "(preflight)" in said and said.endswith("Nothing was sent.")
    assert state_db.get_pending_action(bridge._config, new)["state"] != "executed"


def test_the_call_slack_and_app_carry_it():
    from mwp_voice.free_conversation import FreeCallState
    from mwp_voice.slack_chat import SLACK_TOOLS, _PROPOSALS

    assert set(SLACK_TOOLS["propose_booking_link"]["parameters"]["properties"]) == {
        "to", "event_type", "name", "note"}
    assert set(SLACK_TOOLS["propose_new_booking_link"]["parameters"]["properties"]) == {
        "action_id", "note"}
    assert {"propose_booking_link", "propose_new_booking_link"} <= _PROPOSALS
    assert hasattr(FreeCallState, "propose_booking_link")
    assert hasattr(FreeCallState, "propose_new_booking_link")
    worker = (ROOT / "voice" / "mwp_voice" / "livekit_worker.py").read_text(encoding="utf-8")
    assert "async def propose_booking_link(self, to: str, event_type: str = \"\"" in worker
    assert "async def propose_new_booking_link(self, action_id: str, note: str = \"\")" in worker
    html = (ROOT / "ui" / "app" / "index.html").read_text(encoding="utf-8")
    assert "'calendly.link_email': { approve: 'Approve and send link', yes: 'Yes, send the link'" in html
    assert "gate: 'No link is made and nothing is sent'" in html
    assert "calendly_links: ['Booking links'," in html
    assert "booking_link: { label: 'Send a new link'" in html


def test_the_call_tool_queues_through_the_bridge(link):
    bridge, state, fake, _ = link
    reply = state.propose_booking_link("dana@example.com", "Consultation", "Dana Ruiz", "")
    assert reply.startswith("Proposed")
    assert fake.executed(CREATE) == []


# -- the probe --------------------------------------------------------------------------------


def test_the_probe_makes_a_test_link_only_with_both_flags_and_never_prints_it(monkeypatch, capsys):
    import json

    import composio_bridge as cb
    import probe_calendly_wp79d2 as probe
    from test_calendly_reads_wp79d2a import ProbeClient

    assert probe.main(["--account", "ca_calendly01", "--user", "biz-test-1",
                       "--create-test-link", "et-cons-0001"]) == 2
    assert "Nothing was run" in capsys.readouterr().out

    class LinkClient(ProbeClient):
        def execute_tool(self, slug, account, user, args, version, timeout=30):
            if slug == CREATE:
                self.calls.append((slug, json.loads(json.dumps(args)), version))
                return {"resource": {"booking_url": URL}}
            return super().execute_tool(slug, account, user, args, version, timeout)

    client = LinkClient()
    monkeypatch.setenv("COMPOSIO_API_KEY", "ak_test_never_printed")
    monkeypatch.setattr(cb.ComposioClient, "from_env",
                        classmethod(lambda cls, env=None, http=None: client))
    assert probe.main(["--account", "ca_calendly01", "--user", "biz-test-1",
                       "--create-test-link", "et-cons-0001", "--this-is-a-test-account"]) == 0
    text = capsys.readouterr().out
    assert URL not in text and "abcd-1234" not in text and "Never printed" not in text
    out = json.loads(text)
    assert out["create_test_link"]["workpal_found_booking_url"] is True
    [made] = [c for c in client.calls if c[0] == CREATE]
    assert made[1] == {"owner": "https://api.calendly.com/event_types/et-cons-0001",
                       "owner_type": "EventType", "max_event_count": 1}
