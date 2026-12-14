"""WP82b-1: voice serves the right business and never guesses.

- A phone shared by several businesses (one owner, one account) never
  picks one: an outbound job with no business id opens nothing, and a
  business id that names no business is refused (multi-business on).
- A business other than the one this deployment serves never has its
  calls judged by the served business's PIN override.
- With two or more businesses on the owner's phone, the call says which
  business it is for; with one, nothing changes.
- In-app voice works for every business the worker serves.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "shared" / "scripts", ROOT / "voice", ROOT / "tests", ROOT):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from mwp_voice import livekit_worker as lw  # noqa: E402
from mwp_voice.app_voice import app_greeting  # noqa: E402
from mwp_voice.business_registry import BusinessRecord, FileBusinessRegistry  # noqa: E402
from mwp_voice.free_conversation import build_instructions  # noqa: E402
from mwp_voice.pin_gate import hash_pin  # noqa: E402
from mwp_voice.voice_config import morning_greeting, resolve_effective_pin_hash  # noqa: E402

OWNER = "+15550100199"   # fictional
OTHER = "+15550100288"   # fictional
A_ID, B_ID, C_ID = "biz_a", "biz_b", "biz_c"


def _registry(tmp_path, *, shared=True):
    reg = FileBusinessRegistry(tmp_path / "registry.json")
    reg.register(BusinessRecord(business_id=A_ID, business_name="Bella Salon",
                                workspace_root=str(tmp_path / "a"), owner_phone=OWNER,
                                assistant_name="Mia", number="+15550100300"))
    reg.register(BusinessRecord(business_id=B_ID, business_name="Tony's Plumbing",
                                workspace_root=str(tmp_path / "b"),
                                owner_phone=OWNER if shared else OTHER, assistant_name="Mia"))
    return reg


def _out(**meta):
    return json.dumps({"to": OWNER, **meta})


def _log(tmp_path):
    path = tmp_path / "routing-log.jsonl"
    return path.read_text(encoding="utf-8") if path.exists() else ""


# -- no guessing -------------------------------------------------------------------------------


def test_a_shared_phone_names_no_single_business(tmp_path):
    reg = _registry(tmp_path)
    assert [r.business_id for r in reg.owners_sharing(OWNER)] == [A_ID, B_ID]
    assert reg.only_owner_of(OWNER) is None
    assert reg.only_owner_of("+1 (555) 010-0199") is None
    solo = _registry(tmp_path / "solo", shared=False)
    assert solo.only_owner_of(OWNER).business_id == A_ID


def test_an_outbound_job_without_a_business_opens_nothing_on_a_shared_phone(tmp_path):
    reg = _registry(tmp_path)
    found = lw.route_call(reg, is_outbound=True, participants=[], metadata=_out(),
                          caller_number=None, strict=True)
    assert found is None
    log = _log(tmp_path)
    assert "outbound_unrouted" in log and "0199" not in log and "5550100" not in log


def test_an_outbound_job_naming_its_business_opens_that_business(tmp_path):
    reg = _registry(tmp_path)
    for bid in (A_ID, B_ID):
        found = lw.route_call(reg, is_outbound=True, participants=[],
                              metadata=_out(business_id=bid), caller_number=None, strict=True)
        assert found.business_id == bid


def test_a_business_id_that_names_no_business_is_refused_not_reguessed(tmp_path):
    reg = _registry(tmp_path, shared=False)
    found = lw.route_call(reg, is_outbound=True, participants=[],
                          metadata=_out(business_id=C_ID), caller_number=None, strict=True)
    assert found is None


def test_switched_off_routing_is_exactly_as_before(tmp_path):
    reg = _registry(tmp_path)
    found = lw.route_call(reg, is_outbound=True, participants=[], metadata=_out(),
                          caller_number=None, strict=False)
    assert found.business_id == A_ID  # today's first match, unchanged while off


def test_the_routing_log_never_holds_a_phone_number(tmp_path):
    reg = _registry(tmp_path)
    assert lw.resolve_inbound_route(reg, dialed_number="+15550109999",
                                    caller_number=OTHER) is None
    log = _log(tmp_path)
    assert "unknown_number" in log
    assert "5550109999" not in log and "5550100288" not in log


# -- each business's own PIN on its calls ---------------------------------------------------------


def test_another_business_never_uses_the_served_pin_override(tmp_path):
    pilot_hash, b_hash = hash_pin("135790"), hash_pin("246802")
    env = {"MWP_OWNER_PIN_HASH": pilot_hash, "MWP_PILOT_BUSINESS_ID": A_ID,
           "MWP_TTS_VOICE": "pilot-voice"}
    b_config = {"owner": {"pin_hash": b_hash}}
    reg = _registry(tmp_path)
    b_env = lw.call_env_for(reg.by_id(B_ID), env)
    assert "MWP_OWNER_PIN_HASH" not in b_env and "MWP_TTS_VOICE" not in b_env
    assert resolve_effective_pin_hash(b_env, b_config) == b_hash
    # The served business keeps today's behaviour, override first.
    a_env = lw.call_env_for(reg.by_id(A_ID), env)
    assert resolve_effective_pin_hash(a_env, {"owner": {"pin_hash": b_hash}}) == pilot_hash


def test_a_mistyped_served_id_never_strips_the_pilots_own_override(tmp_path):
    reg = _registry(tmp_path)
    typo = {"MWP_OWNER_PIN_HASH": "h", "MWP_PILOT_BUSINESS_ID": "biz_typo",
            "MWP_WORKSPACE_DIR": str(tmp_path / "a")}
    assert lw.call_env_for(reg.by_id(A_ID), typo) is typo
    assert "MWP_OWNER_PIN_HASH" not in lw.call_env_for(reg.by_id(B_ID), typo)


def test_multi_business_on_with_no_served_id_lends_nobody_the_override(tmp_path):
    reg = _registry(tmp_path)
    env = {"MWP_OWNER_PIN_HASH": "h"}
    for bid in (A_ID, B_ID):
        assert "MWP_OWNER_PIN_HASH" not in lw.call_env_for(reg.by_id(bid), env, strict=True)
    # Switched off with no served id: exactly as before.
    assert lw.call_env_for(reg.by_id(B_ID), env) is env


def test_the_call_entrypoint_uses_the_routing_and_pin_rules():
    import inspect
    src = inspect.getsource(lw._entrypoint) if hasattr(lw, "_entrypoint") else inspect.getsource(lw)
    assert "route_call(" in src
    assert "if is_outbound and business is None and strict:" in src
    assert "call_env_for(business, strict=strict)" in src


# -- the call says which business ------------------------------------------------------------------


def test_shared_owner_phone_is_two_or_more(tmp_path):
    reg = _registry(tmp_path)
    assert lw.shared_owner_phone(reg, reg.by_id(B_ID)) is True
    solo = _registry(tmp_path / "solo", shared=False)
    assert lw.shared_owner_phone(solo, solo.by_id(A_ID)) is False
    assert lw.shared_owner_phone(None, reg.by_id(A_ID)) is False


def test_the_morning_line_names_the_business_only_with_two_or_more():
    assert morning_greeting("Tony", "check_in") == "Good morning, Tony. How are you doing?"
    assert morning_greeting("Tony", "business") == "Good morning, Tony."
    assert morning_greeting("Tony", "check_in", assistant_name="Mia",
                            business_name="Tony's Plumbing") == (
        "Good morning, Tony. Mia here, for Tony's Plumbing. How are you doing?")
    assert morning_greeting("Tony", "business", business_name="Tony's Plumbing") == (
        "Good morning, Tony. This is your Tony's Plumbing brief.")
    assert app_greeting("Mia") == "Hi, it's Mia. Want your brief?"
    assert app_greeting("Mia", "Bella Salon").startswith(
        "Hello, this is Mia, your assistant from Bella Salon.")


def test_the_free_prompt_quotes_the_line_that_was_spoken():
    kw = dict(assistant_name="Mia", business_name="Tony's Plumbing", owner_name="Tony",
              morning_call=True)
    named = build_instructions(**kw, name_business=True)
    assert "Mia here, for Tony's Plumbing" in named
    plain = build_instructions(**kw)
    assert "Mia here, for" not in plain
    assert 'You opened by saying "Good morning, Tony. How are you doing?"' in plain


def test_the_scripted_engine_names_the_business_on_a_morning_call():
    from mwp_voice.conversation import ConversationEngine

    class _Bridge:
        def __getattr__(self, name):
            raise AssertionError(name)

    kw = dict(assistant_name="Mia", business_name="Tony's Plumbing", owner_name="Tony",
              opening_style="business")
    named = ConversationEngine(_Bridge(), **kw, name_business=True)
    assert named._greeting_line() == "Good morning, Tony. This is your Tony's Plumbing brief."
    assert ConversationEngine(_Bridge(), **kw)._greeting_line() == "Good morning, Tony."


# -- in-app voice for every served business ---------------------------------------------------------


def test_in_app_voice_for_a_second_business_the_worker_serves(tmp_path):
    from test_app_switcher_wp82a3 import A_ID as WA, B_ID as WB, Recorder, Web
    rec = Recorder()
    rec.answers["/internal/voice-session"] = (200, {"url": "wss://lk.test", "token": "t",
                                                    "room": "r1"})
    web = Web(tmp_path, worker_http=rec)
    try:
        cookie = web.login()
        owner = web.owner_id(cookie)
        web.make_first(owner, WA)
        web.add_second(owner, WB)
        web.json("POST", "/api/businesses/active", cookie, {"business_id": WB}, business=WA)
        status, body = web.json("POST", "/api/voice/session", cookie, {}, business=WB)
        assert status == 200 and body["room"] == "r1"
        named = [c for c in rec.calls if c[1].endswith("/internal/voice-session")]
        assert named and named[-1][2] == WB
        # A tab still on A is stopped before anything is minted.
        before = len(rec.calls)
        status, body = web.json("POST", "/api/voice/session", cookie, {}, business=WA)
        assert status == 409 and len(rec.calls) == before
    finally:
        web.stop()


def test_the_call_screen_says_which_business():
    app = (ROOT / "ui" / "app" / "index.html").read_text(encoding="utf-8")
    assert "'Call for ' + callBiz" in app
