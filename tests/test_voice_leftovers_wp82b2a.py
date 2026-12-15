"""WP82b-2a: a second business's own call voice, refusing an unmatched
outbound call before it dials, and inbound dispatches that don't add up.

All behind MWP_MULTI_BUSINESS (``strict``); switched off, nothing changes.
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "shared" / "scripts", ROOT / "voice", ROOT / "tests", ROOT):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from mwp_voice import livekit_worker as lw  # noqa: E402
from mwp_voice.business_registry import BusinessRecord, FileBusinessRegistry  # noqa: E402
from mwp_voice.voice_config import DEFAULT_TTS_MODEL, DEFAULT_TTS_VOICE, resolve_tts  # noqa: E402

OWNER = "+15550100199"   # fictional
A_LINE = "+15550100300"  # fictional
A_ID, B_ID = "biz_a", "biz_b"


def _registry(tmp_path, *, shared=True):
    reg = FileBusinessRegistry(tmp_path / "registry.json")
    reg.register(BusinessRecord(business_id=A_ID, business_name="Bella Salon",
                                workspace_root=str(tmp_path / "a"), owner_phone=OWNER,
                                number=A_LINE))
    reg.register(BusinessRecord(business_id=B_ID, business_name="Tony's Plumbing",
                                workspace_root=str(tmp_path / "b"),
                                owner_phone=OWNER if shared else "+15550100288"))
    return reg


PILOT_ENV = {"MWP_PILOT_BUSINESS_ID": A_ID, "MWP_TTS_VOICE": "pilot-voice-id",
             "MWP_OWNER_PIN_HASH": "h", "MWP_TTS_MODEL": "cartesia/sonic-3:pilot-voice-id"}


# -- each business's own call voice ------------------------------------------------------------


def test_another_business_speaks_in_its_own_voice_never_the_pilots(tmp_path):
    reg = _registry(tmp_path)
    b_config = {"assistant": {"voice": "cartesia/sonic-3:tonys-own-voice"}}
    voice = lw.call_tts_for(reg.by_id(B_ID), b_config, strict=True,
                            session_tts="x", env=PILOT_ENV)
    assert voice == "cartesia/sonic-3:tonys-own-voice"
    assert "pilot-voice-id" not in str(voice)


def test_a_business_with_no_voice_gets_the_product_default_not_the_pilots(tmp_path):
    reg = _registry(tmp_path)
    voice = lw.call_tts_for(reg.by_id(B_ID), {}, strict=True, session_tts="x", env=PILOT_ENV)
    assert voice == f"{DEFAULT_TTS_MODEL}:{DEFAULT_TTS_VOICE}"
    assert "pilot-voice-id" not in str(voice)


def test_the_pilot_keeps_exactly_todays_voice(tmp_path):
    reg = _registry(tmp_path)
    assert lw.call_tts_for(reg.by_id(A_ID), {"assistant": {"voice": "warm"}}, strict=True,
                           session_tts="x", env=PILOT_ENV) is None
    # Switched off: nothing changes for anyone.
    assert lw.call_tts_for(reg.by_id(B_ID), {}, strict=False, session_tts="x",
                           env=PILOT_ENV) is None


def test_a_bad_voice_setting_never_ends_the_call(tmp_path, monkeypatch):
    reg = _registry(tmp_path)
    real = lw.resolve_tts

    def broken(env=None, config=None):
        if config:
            raise ValueError("bad voice")
        return real(env=env, config=config)

    monkeypatch.setattr(lw, "resolve_tts", broken)
    voice = lw.call_tts_for(reg.by_id(B_ID), {"assistant": {"voice": "x"}}, strict=True,
                            session_tts="x", env=PILOT_ENV)
    assert voice == f"{DEFAULT_TTS_MODEL}:{DEFAULT_TTS_VOICE}"


def test_the_routed_voice_reaches_both_agents():
    import inspect
    src = inspect.getsource(lw)
    assert "_EngineAgent.build(bridge, engine, tts=agent_tts)" in src
    assert "tts=agent_tts," in src
    assert src.count('**({"tts": tts} if tts is not None else {})') == 2


# -- refused before it dials ----------------------------------------------------------------------


def test_no_business_id_to_a_shared_phone_is_refused_before_dialling(tmp_path):
    reg = _registry(tmp_path)
    assert lw.outbound_refusal(OWNER, None, registry=reg, strict=True) == "shared_phone"
    assert lw.outbound_refusal(OWNER, B_ID, registry=reg, strict=True) is None
    assert lw.outbound_refusal(OWNER, "biz_gone", registry=reg, strict=True) == "unknown_business"
    solo = _registry(tmp_path / "solo", shared=False)
    assert lw.outbound_refusal(OWNER, None, registry=solo, strict=True) is None
    # Switched off, or no registry: exactly as before.
    assert lw.outbound_refusal(OWNER, None, registry=reg, strict=False) is None
    assert lw.outbound_refusal(OWNER, None, registry=None, strict=True) is None


def test_an_unreadable_registry_refuses(tmp_path):
    path = tmp_path / "registry.json"
    path.write_text("{not json", encoding="utf-8")
    assert lw.outbound_refusal(OWNER, None, registry=FileBusinessRegistry(path),
                               strict=True) == "registry_unreadable"


def test_the_dialler_refuses_before_any_livekit_call(tmp_path, monkeypatch):
    reg = _registry(tmp_path)
    monkeypatch.setattr(lw, "_business_registry", lambda: reg)
    monkeypatch.setenv("MWP_MULTI_BUSINESS", "1")

    class _Config:
        provisioned = True
        caller_id = ""

    class _Boom:
        def __getattr__(self, name):
            raise AssertionError("LiveKit was reached: " + name)

    with pytest.raises(lw.OutboundRefused):
        asyncio.run(lw.place_outbound_call_async(OWNER, config=_Config(), lk=_Boom()))


# -- inbound dispatches that don't add up ------------------------------------------------------


def _inbound(reg, meta, strict=True):
    return lw.route_call(reg, is_outbound=False, participants=[],
                         metadata=json.dumps(meta), caller_number=None, strict=strict)


def test_an_inbound_dispatch_naming_an_unknown_business_opens_nothing(tmp_path):
    reg = _registry(tmp_path)
    assert _inbound(reg, {"business_id": "biz_gone", "dialed_number": A_LINE}) is None
    assert "unknown_business" in (tmp_path / "routing-log.jsonl").read_text(encoding="utf-8")
    # Switched off: routed by the dialled number, as before.
    assert _inbound(reg, {"business_id": "biz_gone", "dialed_number": A_LINE},
                    strict=False).business_id == A_ID


def test_an_inbound_dispatch_that_disagrees_with_the_dialled_number_opens_nothing(tmp_path):
    reg = _registry(tmp_path)
    assert _inbound(reg, {"business_id": B_ID, "dialed_number": A_LINE}) is None
    assert _inbound(reg, {"business_id": A_ID, "dialed_number": A_LINE}).business_id == A_ID
    assert _inbound(reg, {"business_id": B_ID}).business_id == B_ID  # no number to disagree
