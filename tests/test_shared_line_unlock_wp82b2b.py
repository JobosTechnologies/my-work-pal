"""WP82b-2b: calling in on a line two or more businesses share.

Caller ID can't say who is calling when one mobile belongs to several
businesses, so (with MWP_SHARED_LINE_PIN on) such a call opens locked:
who is answering, the keypad offer, and a message; nothing private until
this business's call PIN is typed on the keypad. Speech, a transcript or
a model tool can never unlock it.

Fictional numbers only (555-01xx).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "shared" / "scripts", ROOT / "skills" / "daily-briefing" / "scripts",
           ROOT / "voice"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from mwp_voice import call_unlock as cu  # noqa: E402
from mwp_voice.conversation import ConversationEngine  # noqa: E402
from mwp_voice.foundation_bridge import VoiceBridge  # noqa: E402
from mwp_voice.free_conversation import FreeCallState, build_instructions  # noqa: E402
from mwp_voice.pin_gate import PinGate, hash_pin  # noqa: E402

PHONE = "+1 609 555 0142"
PIN = "246810"


class Clock:
    def __init__(self, now=1_800_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture()
def reg(tmp_path):
    path = tmp_path / "registry" / "businesses.json"
    path.parent.mkdir(parents=True)
    return path


def _record(reg, clock=None, phone=PHONE):
    return cu.CallUnlockRecord(reg, phone, clock=clock or Clock())


def _right(digits):
    return digits == PIN


@pytest.fixture()
def bridge(tmp_path, monkeypatch):
    monkeypatch.setenv("CHIEF_OF_STAFF_HERMES_HOME", str(tmp_path / "standin-home"))
    with VoiceBridge.sample(tmp_path / "ws") as b:
        yield b


# -- the shared-phone record ------------------------------------------------------------


def test_five_wrong_tries_pause_calling_in_and_a_new_call_does_not_reset_them(reg):
    clock = Clock()
    for _ in range(4):
        assert _record(reg, clock).judge("111111", _right) == "wrong"
    # A fifth try on a brand-new call (a new record object) still counts.
    assert _record(reg, clock).judge("111111", _right) == "locked"
    assert _record(reg, clock).state() == "locked"
    # Even the right PIN is refused while paused, and isn't even checked.
    checked = []
    assert _record(reg, clock).judge(PIN, lambda d: checked.append(d) or True) == "locked"
    assert checked == []
    clock.now += cu.LOCK_SECONDS + 1
    assert _record(reg, clock).judge(PIN, _right) == "ok"


def test_the_third_pause_in_a_day_holds_calling_in_until_the_app_reset(reg, tmp_path):
    clock = Clock()
    for pause in range(cu.CEILING_PAUSES):
        for _ in range(cu.FAILURE_LIMIT):
            result = _record(reg, clock).judge("111111", _right)
        clock.now += cu.LOCK_SECONDS + 1
    assert result == "held"
    clock.now += 6 * 3600
    assert _record(reg, clock).state() == "held"
    assert _record(reg, clock).judge(PIN, _right) == "held"
    _record(reg, clock).reset()
    assert _record(reg, clock).judge(PIN, _right) == "ok"


def test_a_correct_unlock_clears_recent_tries_but_never_a_pause_history(reg):
    clock = Clock()
    for _ in range(cu.FAILURE_LIMIT):
        _record(reg, clock).judge("111111", _right)
    clock.now += cu.LOCK_SECONDS + 1
    assert _record(reg, clock).judge(PIN, _right) == "ok"
    data = json.loads((reg.parent / cu.FILE_NAME).read_text())
    (entry,) = data.values()
    assert entry["failures"] == [] and len(entry["pauses"]) == 1


def test_the_record_holds_no_phone_number_and_is_keyed_on_the_shared_phone(reg):
    _record(reg).judge("111111", _right)
    text = (reg.parent / cu.FILE_NAME).read_text()
    assert "555" not in text and "0142" not in text and "111111" not in text
    # Same phone written another way: the same record.
    assert _record(reg, phone="(609) 555-0142").judge("111111", _right) == "wrong"
    (entry,) = json.loads(text and (reg.parent / cu.FILE_NAME).read_text()).values()
    assert len(entry["failures"]) == 2


def test_an_unreadable_record_refuses_every_unlock_and_a_missing_one_is_clean(reg):
    assert _record(reg).state() == "open"
    (reg.parent / cu.FILE_NAME).write_text("{not json")
    assert _record(reg).state() == "unreadable"
    assert _record(reg).judge(PIN, _right) == "unreadable"
    _record(reg).reset()  # the app reset is the proof: it starts clean
    assert _record(reg).judge(PIN, _right) == "ok"


def test_a_pin_outside_6_to_12_ascii_digits_is_wrong_without_checking(reg):
    seen = []
    results = [_record(reg).judge(bad, lambda d: seen.append(d) or True)
               for bad in ("12345", "1" * 13, "١٢٣٤٥٦", "12a456", None)]
    assert results == ["wrong"] * 4 + ["locked"]  # each counts as a wrong try
    assert seen == []


# -- one locked call ----------------------------------------------------------------------


def _session(reg, clock=None, refuses=lambda: False, root=None):
    return cu.CallUnlockSession(_record(reg, clock), _right, owner_name="Ada",
                                business_name="Tony's Plumbing", workspace_root=root,
                                gate_refuses=refuses)


def test_the_owner_hears_the_agreed_lines_try_by_try(reg):
    s = _session(reg)
    lines = [s.enter("111111")[1] for _ in range(4)]
    assert lines == [cu.WRONG_LINE] * 3 + [cu.LAST_TRY_LINE]
    assert cu.WRONG_LINE == "That PIN didn't match. Try again."
    assert cu.LAST_TRY_LINE == "That PIN didn't match. One more try."
    outcome, line = s.enter("111111")
    assert outcome == "locked"
    assert line == ("Calling in is paused for Tony's Plumbing after too many tries. "
                    "Try again later, or reset your PIN in the app. I can take a message "
                    "instead.")


def test_one_more_try_counts_the_tries_earlier_calls_used(reg):
    clock = Clock()
    for _ in range(3):
        _record(reg, clock).judge("111111", _right)
    s = _session(reg, clock)
    assert s.enter("111111") == ("wrong", cu.LAST_TRY_LINE)
    assert s.enter("111111")[0] == "locked"


def test_a_held_phone_says_reset_your_pin(reg):
    clock = Clock()
    for _ in range(cu.CEILING_PAUSES):
        for _ in range(cu.FAILURE_LIMIT):
            _record(reg, clock).judge("111111", _right)
        clock.now += cu.LOCK_SECONDS + 1
    assert _session(reg, clock).opening_state() == (
        "Calling in is paused for Tony's Plumbing after too many tries. Reset your PIN in "
        "the app to turn it back on. I can take a message instead.")


def test_the_right_pin_opens_the_call_with_the_thanks_line(reg):
    s = _session(reg)
    assert s.enter(PIN) == ("ok", "Thanks, Ada. This is your Tony's Plumbing brief.")
    assert s.pending is False
    assert s.enter(PIN) == ("done", None)


def test_one_call_stops_after_its_own_try_limit(reg):
    clock = Clock()
    s = _session(reg, clock)
    for _ in range(cu.FAILURE_LIMIT - 1):
        s.enter("111111")
    clock.now += cu.WINDOW_SECONDS + 1  # the shared record forgets; the call doesn't
    assert s.enter("111111") == ("paused", cu.CALL_CAP_LINE)
    assert s.enter(PIN) == ("paused", cu.CALL_CAP_LINE)
    assert cu.CALL_CAP_LINE == ("That's too many tries for this call. I can take a message "
                                "instead.")
    assert _record(reg, clock).state() == "open"  # the next call opens normally


def test_nothing_unlocks_while_the_approval_pin_record_is_paused_or_locked(reg):
    s = _session(reg, refuses=lambda: True)
    assert s.enter(PIN) == ("unreadable", cu.UNREADABLE_LINE)
    assert s.pending


def test_a_pause_tells_the_owner_in_the_brief_without_a_number(reg, tmp_path):
    root = tmp_path / "tony"
    s = _session(reg, root=root)
    for _ in range(cu.FAILURE_LIMIT):
        s.enter("111111")
    alert = cu.read_alert(root)
    assert alert["state"] == "locked"
    assert "555" not in (root / cu.ALERT_FILE).read_text()
    assert cu.alert_line(alert) == ("Calling in is paused for 30 minutes after 5 wrong call "
                                    "PINs. If that wasn't you, reset your PIN in the app")


def test_a_pause_reaches_the_brief_of_every_business_on_the_account(tmp_path):
    reg, tony, bella, stranger = _three(tmp_path)
    _locked, s = _build(reg, business=tony)
    for _ in range(cu.FAILURE_LIMIT):
        s.enter("111111")
    assert cu.read_alert(tony.workspace_root)["state"] == "locked"
    assert cu.read_alert(bella.workspace_root)["state"] == "locked"
    assert cu.read_alert(stranger.workspace_root) is None


def test_a_call_that_starts_paused_says_so_first(reg):
    clock = Clock()
    for _ in range(cu.FAILURE_LIMIT):
        _record(reg, clock).judge("111111", _right)
    assert _session(reg, clock).opening_state().startswith("Calling in is paused")
    (reg.parent / cu.FILE_NAME).write_text("garbage")
    assert _session(reg, clock).opening_state() == cu.UNREADABLE_LINE


def test_talking_is_not_a_wrong_try_unless_the_owner_rules_so(reg, monkeypatch):
    s = _session(reg)
    for _ in range(10):
        s.heard_talk(True)
    assert _record(reg).state() == "open" and not (reg.parent / cu.FILE_NAME).exists()
    assert cu.UNLOCK_TALK_COUNTS is False
    monkeypatch.setattr(cu, "UNLOCK_TALK_COUNTS", True)
    for _ in range(cu.FAILURE_LIMIT):
        s.heard_talk(True)
    assert s.paused and _record(reg).state() == "locked"


def test_the_unlock_step_is_never_an_action_id():
    assert cu.UNLOCK_STEP == "call-unlock:"
    assert not cu.UNLOCK_STEP.startswith(("run:", "act_"))


# -- the approval PIN is never touched ------------------------------------------------------


def test_the_unlock_match_records_nothing_on_the_approval_pin(tmp_path):
    gate = PinGate(hash_pin(PIN))
    for _ in range(20):
        assert gate.matches_for_call_unlock("111111") is False
    assert gate.account_locked() is False
    assert gate.matches_for_call_unlock(PIN) is True
    assert gate.matches_for_call_unlock("١٣٥٧٩٠") is False
    assert PinGate(None).matches_for_call_unlock(PIN) is False


# -- who opens locked -------------------------------------------------------------------------


def _gate(configured=True):
    return SimpleNamespace(configured=configured, store_unreadable=False,
                           account_locked=lambda: False,
                           matches_for_call_unlock=lambda d: d == PIN)


ACCOUNT = "a" * 24
OTHER = "e" * 24


def _biz(reg, bid, name, num, account=ACCOUNT, phone=PHONE):
    from mwp_voice.business_registry import BusinessRecord, FileBusinessRegistry

    return FileBusinessRegistry(reg).register(BusinessRecord(
        business_id=bid, business_name=name, workspace_root=str(Path(reg).parent / bid),
        owner_phone=phone, number=num, account=account))


def _three(tmp_path):
    """Tony and Bella on Ada's account, and a stranger's account that typed
    Ada's mobile into its own business."""
    reg = tmp_path / "registry.json"
    tony = _biz(reg, "biz_t", "Tony's Plumbing", "+16095550101")
    bella = _biz(reg, "biz_b", "Bella Salon", "+16095550102")
    stranger = _biz(reg, "biz_x", "Eve's Shop", "+16095550103", account=OTHER)
    return reg, tony, bella, stranger


def _build(reg, **kw):
    from mwp_voice.business_registry import FileBusinessRegistry

    registry = FileBusinessRegistry(reg)
    args = dict(registry_path=reg, registry=registry, business=registry.by_id("biz_t"),
                pin_gate=_gate(), owner_name="Ada", business_name="Tony's Plumbing",
                keypad=True)
    args.update(kw)
    return cu.build_session(**args)


def test_only_a_line_shared_on_one_account_opens_locked(tmp_path):
    reg = tmp_path / "registry.json"
    _biz(reg, "biz_t", "Tony's Plumbing", "+16095550101")
    _biz(reg, "biz_x", "Eve's Shop", "+16095550103", account=OTHER)
    # A stranger typing Ada's mobile into another account never makes it shared.
    assert _build(reg) == (False, None)
    _biz(reg, "biz_b", "Bella Salon", "+16095550102")
    locked, session = _build(reg)
    assert locked and isinstance(session, cu.CallUnlockSession)


def test_a_business_registered_before_the_account_tag_stands_alone(tmp_path):
    reg = tmp_path / "registry.json"
    _biz(reg, "biz_t", "Tony's Plumbing", "+16095550101", account="")
    _biz(reg, "biz_b", "Bella Salon", "+16095550102", account="")
    assert _build(reg) == (False, None)


def test_every_account_mode_is_one_setting(tmp_path):
    reg = tmp_path / "registry.json"
    _biz(reg, "biz_t", "Tony's Plumbing", "+16095550101")
    locked, session = _build(reg, scope="all")
    assert locked and session is not None
    assert cu.SHARED_LINE_SCOPE == "shared"


def test_no_call_pin_or_no_keypad_is_todays_limited_call(tmp_path):
    reg, *_ = _three(tmp_path)
    assert _build(reg, pin_gate=_gate(configured=False)) == (True, None)
    assert _build(reg, keypad=False) == (True, None)


def test_the_worker_decision_never_trusts_caller_id_on_a_locked_line(tmp_path, monkeypatch):
    from mwp_voice.business_registry import FileBusinessRegistry

    reg, *_ = _three(tmp_path)
    registry = FileBusinessRegistry(reg)
    tony = registry.by_id("biz_t")
    args = dict(in_app=False, is_outbound=False, business=tony, registry=registry,
                registry_path=reg, multi_business=True, pin_gate=_gate(), owner_name="Ada",
                business_name="Tony's Plumbing", keypad=True, caller_verified=True)
    on = {cu.FLAG: "1"}
    verified, session, paused = cu.for_call(env=on, **args)
    assert verified is False and session is not None and paused is None
    # Off, outbound, in the app, or without multi-business: exactly today.
    assert cu.for_call(env={}, **args) == (True, None, None)
    assert cu.for_call(env=on, **{**args, "is_outbound": True}) == (True, None, None)
    assert cu.for_call(env=on, **{**args, "in_app": True}) == (True, None, None)
    assert cu.for_call(env=on, **{**args, "multi_business": False}) == (True, None, None)
    # No call PIN yet: locked, today's limited call, nothing to unlock.
    assert cu.for_call(env=on, **{**args, "pin_gate": _gate(False)}) == (False, None, None)


def test_the_worker_uses_the_decision_and_the_keypad_route():
    source = (ROOT / "voice" / "mwp_voice" / "livekit_worker.py").read_text(encoding="utf-8")
    entry = source.split("async def _entrypoint", 1)[1]
    assert "caller_verified, unlock, unlock_paused_line = call_unlock.for_call(" in entry
    assert entry.index("call_unlock.for_call(") < entry.index("state = FreeCallState(")
    dtmf = entry.split("def _on_dtmf", 1)[1].split("ctx.room.on(", 1)[0]
    # The unlock route is checked before any approval PIN step.
    assert dtmf.index("call_unlock.keypad_route(") < dtmf.index("isinstance(delivery_sink, FreeCallState)")


def test_the_keypad_belongs_to_the_unlock_only_while_locked(reg):
    s = _session(reg)
    assert cu.keypad_route(s, "act_123") == cu.UNLOCK_STEP
    s.enter(PIN)
    assert cu.keypad_route(s, "act_123") is None
    assert cu.keypad_route(None, "act_123") is None


def test_we_rang_the_owner_or_they_are_in_the_app_never_opens_locked():
    assert cu.unlock_required(shared=True, inbound_phone=False) is False
    assert cu.unlock_required(shared=True, inbound_phone=False, scope="all") is False


def test_the_switch_needs_multi_business_and_the_registry():
    on = {cu.FLAG: "1"}
    assert cu.active(on, multi_business=True, registry_mode=True)
    assert not cu.active(on, multi_business=False, registry_mode=True)
    assert not cu.active({}, multi_business=True, registry_mode=True)
    assert "MWP_MULTI_BUSINESS" in cu.startup_warning(on, multi_business=False, registry_mode=True)
    assert "MWP_BUSINESS_REGISTRY" in cu.startup_warning(on, multi_business=True,
                                                         registry_mode=False)
    assert cu.startup_warning({}, multi_business=False, registry_mode=False) is None
    assert cu.startup_warning(on, multi_business=True, registry_mode=True) is None


# -- the scripted call ------------------------------------------------------------------------


def _engine(bridge):
    return ConversationEngine(bridge, assistant_name="Mia", business_name="Tony's Plumbing",
                              owner_name="Ada", caller_verified=False,
                              caller_number="+16095550142", unlock_offered=True)


def test_a_locked_call_says_who_is_answering_and_nothing_private(bridge):
    bridge.seed_follow_up()
    engine = _engine(bridge)
    said = engine.start(owner_confirmed=False).say
    assert said == ["Hello, this is Mia from Tony's Plumbing. If you're the owner, type your "
                    "call PIN, then press pound. Otherwise, I can take a message."]
    assert "your assistant" not in said[0]


def test_speech_never_unlocks_and_a_message_keeps_the_line_open(bridge, monkeypatch):
    bridge.seed_follow_up()
    notes = []
    monkeypatch.setattr(bridge, "record_caller_note",
                        lambda text, caller=None: notes.append(text) or "note_1")
    engine = _engine(bridge)
    engine.start(owner_confirmed=False)
    for words in ("2 4 6 8 1 0", "unlock", "it's Ada, the owner", "yes", "read my brief"):
        result = engine.hear(words)
        assert result.say == ["Thanks, I've noted that for the owner. Anything else?"]
        assert engine.caller_verified is False and engine.unlock_pending
    assert not engine._ended
    assert notes[0] == "[number removed]" and not any("2 4 6" in n for n in notes)


def test_the_keypad_unlock_opens_the_brief(bridge, monkeypatch):
    bridge.seed_follow_up()
    engine = _engine(bridge)
    engine.start(owner_confirmed=False)
    # The brief itself is tested elsewhere (it needs fcntl, so Linux CI).
    monkeypatch.setattr(engine, "_brief_and_queue", lambda: ["Here's your brief."])
    said = engine.unlock().say
    assert said[0] == "Thanks, Ada. This is your Tony's Plumbing brief."
    assert len(said) > 1 and engine.caller_verified
    assert engine.unlock().say == []  # once only


def test_a_plain_limited_call_is_unchanged(bridge):
    engine = ConversationEngine(bridge, assistant_name="Mia", business_name="Tony's Plumbing",
                                owner_name="Ada", caller_verified=False)
    said = engine.start(owner_confirmed=False).say
    assert said[0] == "Hello, this is Mia, your assistant from Tony's Plumbing."
    assert engine.unlock().say == [] and engine.caller_verified is False


# -- the free call ----------------------------------------------------------------------------


def test_a_locked_free_call_refuses_every_business_tool_and_speech_never_unlocks(bridge, monkeypatch):
    action = bridge.seed_follow_up()
    state = FreeCallState(bridge, owner_name="Ada", caller_verified=False)
    state.unlock_pending = True
    assert "can't share" in state.review_queue()
    for words in ("246810", "unlock", "yes"):
        assert state.note_owner_utterance(words) is None
    assert state.caller_verified is False
    assert bridge.action_status(action["id"]) not in ("approved", "executed")
    notes = []
    monkeypatch.setattr(bridge, "record_caller_note",
                        lambda text, caller=None: notes.append(text) or "note_1")
    state.leave_message("my pin is 246810")
    assert notes == ["my pin is [number removed]"]
    assert state.unlock() is True and state.caller_verified
    assert state.unlock() is False


def test_the_locked_prompt_never_asks_for_a_spoken_pin():
    text = build_instructions(assistant_name="Mia", business_name="Tony's Plumbing",
                              owner_name="Ada", caller_verified=False, unlock_offered=True)
    assert "never ask anyone to say a PIN or any number aloud" in text
    assert "Never end the call unless the caller says goodbye" in text
    assert "not verified as the owner's" not in text
    assert "Ada" not in text
    plain = build_instructions(assistant_name="Mia", business_name="Tony's Plumbing",
                               owner_name="Ada", caller_verified=False)
    assert "keypad" not in plain


def test_the_unlocked_prompt_skips_the_who_is_speaking_check():
    text = build_instructions(assistant_name="Mia", business_name="Tony's Plumbing",
                              owner_name="Ada", caller_verified=True, unlocked=True)
    assert "by typing the call PIN on the keypad" in text
    assert "checking that you are speaking with" not in text


# -- the app reset and the brief ------------------------------------------------------------


def test_the_app_pin_reset_turns_calling_in_back_on_for_this_account_only(tmp_path):
    reg, tony, bella, stranger = _three(tmp_path)
    clock = Clock()

    def ada():
        return cu.CallUnlockRecord(reg, PHONE, scope=ACCOUNT, clock=clock)

    def eve():
        return cu.CallUnlockRecord(reg, PHONE, scope=OTHER, clock=clock)

    for _ in range(cu.FAILURE_LIMIT):
        ada().judge("111111", _right)
        eve().judge("111111", _right)
    for b in (tony, bella, stranger):
        cu.write_alert(b.workspace_root, "locked", b.business_name)
    # The stranger's own reset never touches Ada's lock (security review).
    assert cu.reset_for_workspace(reg, stranger.workspace_root) is True
    assert ada().state() == "locked" and eve().state() == "open"
    assert cu.read_alert(tony.workspace_root) is not None
    # Ada's reset in Tony clears Tony and Bella.
    assert cu.reset_for_workspace(reg, tony.workspace_root) is True
    assert ada().state() == "open"
    assert cu.read_alert(tony.workspace_root) is None
    assert cu.read_alert(bella.workspace_root) is None


def test_a_failed_calling_in_reset_is_said_not_swallowed(tmp_path):
    reg = tmp_path / "registry.json"
    reg.write_text("{not json")
    assert cu.reset_for_workspace(reg, tmp_path / "tony") is False
    source = (ROOT / "voice" / "mwp_voice" / "workspace_api.py").read_text(encoding="utf-8")
    assert '"calling_in_paused": True' in source


def test_a_disk_error_reads_as_unreadable_not_a_crash(reg, monkeypatch):
    def boom(_p):
        raise PermissionError("no")
    monkeypatch.setattr(cu, "_read", boom)
    assert _record(reg).state() == "unreadable"
    assert _session(reg).opening_state() == cu.UNREADABLE_LINE


def test_a_pin_said_aloud_on_a_locked_call_never_lands_in_a_note():
    assert cu.scrub_digits("it's 2 4 6 8 1 0, call me") == "it's [number removed], call me"
    assert cu.scrub_digits("246810") == "[number removed]"
    assert cu.scrub_digits("back at 5 pm, room 12") == "back at 5 pm, room 12"


def test_provisioning_really_stores_the_account_tag(tmp_path):
    """The body cleaner drops unknown fields: the tag must survive it."""
    from mwp_voice.business_registry import FileBusinessRegistry
    from mwp_voice.workspace_provision import WorkspaceProvisioner

    registry = FileBusinessRegistry(tmp_path / "registry.json")
    prov = WorkspaceProvisioner(registry_path=tmp_path / "registry.json",
                                workspaces_root=tmp_path / "workspaces",
                                default_root=tmp_path / "default")
    tag = "a" * 24
    status, _ = prov.provision({"business_id": "biz_t", "business_name": "Tony's Plumbing",
                                "owner_mobile": PHONE, "account": tag})
    assert status == 200
    assert registry.by_id("biz_t").account == tag
    # A malformed tag is never stored.
    prov.provision({"business_id": "biz_u", "business_name": "U", "owner_mobile": PHONE,
                    "account": "x y"})
    assert registry.by_id("biz_u").account == ""


def test_provisioning_keeps_the_account_tag_and_the_web_sends_only_a_tag():
    import web_auth

    tag = web_auth._account_tag("owner-123")
    assert len(tag) == 24 and "owner-123" not in tag
    assert web_auth._account_tag("owner-123") == tag != web_auth._account_tag("owner-456")
    source = (ROOT / "voice" / "mwp_voice" / "workspace_provision.py").read_text(
        encoding="utf-8")
    assert 'base["account"] = account' in source


def test_the_worker_pin_reset_calls_the_calling_in_reset():
    source = (ROOT / "voice" / "mwp_voice" / "workspace_api.py").read_text(encoding="utf-8")
    body = source.split("def reset_pin", 1)[1].split("def _write_pin_hash", 1)[0]
    assert "call_unlock.reset_for_workspace(" in body


def test_a_held_alert_stays_until_reset_and_a_short_pause_expires(tmp_path, monkeypatch):
    cu.write_alert(tmp_path, "held", "Tony's Plumbing")
    assert "Reset your PIN in the app" in cu.alert_line(cu.read_alert(tmp_path))
    cu.write_alert(tmp_path, "locked", "Tony's Plumbing", now=1.0)
    assert cu.read_alert(tmp_path) is None


# -- the app card ------------------------------------------------------------------------------


def _auth(records, *, multi=True, shared_line=True):
    from web_auth import AuthService

    svc = AuthService.__new__(AuthService)  # only config and the store are read
    svc.config = SimpleNamespace(multi_business=multi, shared_line_pin=shared_line)
    svc.store = SimpleNamespace(businesses_for=lambda _o: records)
    return lambda business: svc.call_pin_needed("owner", business)


def test_the_set_a_call_pin_card_shows_only_when_it_is_needed():
    tony = {"business_id": "t", "wizard": {"owner_mobile": "(609) 555-0142"}}
    bella = {"business_id": "b", "owner_phone": "+16095550142", "pin_hash": "x"}
    other = {"business_id": "o", "owner_phone": "+16095550199"}
    assert _auth([tony, bella])(tony) is True
    assert _auth([tony, bella])(bella) is False            # has a PIN
    assert _auth([tony, other])(tony) is False             # phone not shared
    assert _auth([tony, bella], shared_line=False)(tony) is False
    assert _auth([tony, bella], multi=False)(tony) is False


def test_the_app_and_the_worker_agree_on_a_shared_phone():
    from mwp_voice.business_registry import numbers_match
    from web_auth import AuthService

    cases = ["+1 609 555 0142", "(609) 555-0142", "16095550142", "6095550142",
             "5550142", "15550142", "+44 609 555 0142", "", "+1 609 555 0199"]
    for a in cases:
        for b in cases:
            web = AuthService._same_phone(AuthService._phone_tail({"owner_phone": a}),
                                          AuthService._phone_tail({"owner_phone": b}))
            assert web == numbers_match(a, b), (a, b)


def test_the_pin_section_says_it_opens_calls_on_a_shared_phone():
    page = (ROOT / "ui" / "app" / "index.html").read_text(encoding="utf-8")
    assert ('id="pin-shared-note" hidden>It also opens calls on a phone you share across '
            'businesses.</p>') in page
    assert "sharedNote.hidden = !me.shared_line;" in page


def test_the_card_words_and_where_it_lives():
    page = (ROOT / "ui" / "app" / "index.html").read_text(encoding="utf-8")
    assert 'id="call-pin-card" hidden' in page
    assert ("'Calling in? Set a call PIN for ' + current + '. When you run more than one "
            "business, your phone number alone won\\u2019t open it.'") in page
    assert ">Set call PIN</a>" in page
    serve = (ROOT / "serve_web.py").read_text(encoding="utf-8")
    assert 'me["call_pin_needed"] = self._auth.call_pin_needed(' in serve
