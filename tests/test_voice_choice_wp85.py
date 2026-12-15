"""WP85: voice choice per business. One catalogue drives the app's menu,
the setup wizard and the worker, so the app never offers a voice the worker
can't speak; Amanda is the new default; old choices land honestly; Settings
says when WorkPal support's setting picks the voice; the deployment's own
business speaks its Settings choice on calls too. Fictional data only.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "shared" / "scripts", ROOT / "skills" / "daily-briefing" / "scripts",
           ROOT / "voice", ROOT / "tests"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from mwp_voice import livekit_worker as lw  # noqa: E402
from mwp_voice.business_services import env_for_other_business  # noqa: E402
from mwp_voice.voice_config import (  # noqa: E402
    DEFAULT_TTS_VOICE,
    VOICES,
    resolve_tts,
    resolve_voice_choice,
    resolve_voice_note,
    voice_menu,
    voice_pinned,
    voice_to_store,
)
from test_voice_leftovers_wp82b2a import A_ID, B_ID, _registry  # noqa: E402
from test_voice_settings_wp31 import api, bridge, call  # noqa: E402,F401

DOC = (ROOT / "docs" / "voice-options.md").read_text(encoding="utf-8")
APP = (ROOT / "ui" / "app" / "index.html").read_text(encoding="utf-8")
LANDING = (ROOT / "ui" / "landing" / "index.html").read_text(encoding="utf-8")
AMANDA = "b60048c2-abb5-43fa-b403-90dce232e55e"


def cfg(voice):
    return {"assistant": {"voice": voice}}


# -- the catalogue ------------------------------------------------------------------

def test_nine_voices_amanda_first_and_every_id_is_documented():
    assert [v["key"] for v in VOICES] == [
        "amanda", "allie", "blake", "charlotte", "alistair", "aarti", "krishna", "anele", "pieter"]
    assert DEFAULT_TTS_VOICE == AMANDA
    for v in VOICES:
        assert f"`{v['id']}`" in DOC, v["key"]  # never an invented id
        assert resolve_tts({}, cfg(v["key"])) == f"{v['model']}:{v['id']}"
        assert "nigerian" not in v["label"].lower()


def test_jacqueline_shows_only_for_a_business_that_has_her():
    assert "jacqueline" not in [v["key"] for v in voice_menu("amanda")]
    assert voice_menu("jacqueline")[-1] == {"key": "jacqueline",
                                           "label": "Jacqueline, female, American"}


def test_old_choices_land_honestly():
    assert resolve_voice_choice({}, cfg("female-nigerian")) == "anele"
    assert resolve_voice_note(cfg("female-nigerian")) == "not_nigerian"
    for old in ("allen", "Male · American"):
        # WP85b: a man was asked for; now a man speaks.
        assert resolve_tts({}, cfg(old)) == "cartesia/sonic-3:a167e0f3-df7e-4d52-a9c3-f949145efdab"
        assert resolve_voice_choice({}, cfg(old)) == "blake"
        assert resolve_voice_note(cfg(old)) == "now_blake"
    assert resolve_voice_note(cfg(AMANDA)) == ""


def test_choices_are_stored_as_the_voice_id_an_older_worker_also_speaks():
    assert voice_to_store("allie") == "2747b6cf-fa34-460c-97db-267566918881"
    assert voice_to_store("allen") is None and voice_to_store("female-nigerian") is None
    stored = voice_to_store("pieter")
    assert resolve_voice_choice({}, cfg(stored)) == "pieter"


def test_a_deployment_setting_pins_the_voice():
    assert voice_pinned({"MWP_TTS_VOICE": "x"}) and voice_pinned({"MWP_TTS_MODEL": "m:v"})
    assert not voice_pinned({})
    # The worker image's bare model names the provider only: the owner's
    # choice still speaks (code-review blocker).
    image = {"MWP_TTS_MODEL": "cartesia/sonic-3"}
    assert not voice_pinned(image)
    assert resolve_tts(image, cfg(voice_to_store("allie"))) == \
        f"cartesia/sonic-3:{voice_to_store('allie')}"
    assert resolve_tts(image, {}) == f"cartesia/sonic-3:{AMANDA}"
    # Another business never sees the pilot's model string (it can carry a voice).
    assert "MWP_TTS_MODEL" not in env_for_other_business({"MWP_TTS_MODEL": "m:v"})


# -- the worker's settings routes ------------------------------------------------------

def test_settings_carry_the_menu_the_pin_and_the_note(api, bridge):
    status, payload = call(api, "GET", "/internal/settings")
    s = payload["settings"]
    assert status == 200 and s["voice_pinned"] is False and s["voice_note"] == ""
    assert [v["key"] for v in s["voices"]][:2] == ["amanda", "allie"]


def test_an_unoffered_voice_is_refused_and_the_file_unchanged(api, bridge):
    path = bridge.root / "company.yaml"
    before = path.read_text(encoding="utf-8")
    status, payload = call(api, "POST", "/internal/settings", body={"voice": "allen"})
    assert status == 400 and "voice" in str(payload)
    assert path.read_text(encoding="utf-8") == before


def test_picking_allie_stores_her_id(api, bridge):
    status, _ = call(api, "POST", "/internal/settings", body={"voice": "allie"})
    assert status == 200
    assert bridge.config["assistant"]["voice"] == "2747b6cf-fa34-460c-97db-267566918881"
    assert call(api, "GET", "/internal/settings")[1]["settings"]["voice"] == "allie"


# -- calls ---------------------------------------------------------------------------

def test_the_deployment_s_own_business_speaks_its_settings_choice(tmp_path):
    reg = _registry(tmp_path)
    env = {"MWP_PILOT_BUSINESS_ID": A_ID}
    stored = voice_to_store("allie")
    assert lw.call_tts_for(reg.by_id(A_ID), cfg(stored), strict=True, env=env) == \
        f"cartesia/sonic-3:{stored}"
    # Registry mode with multi-business off: still its own choice.
    assert lw.call_tts_for(reg.by_id(A_ID), cfg(stored), strict=False, env=env) == \
        f"cartesia/sonic-3:{stored}"
    # No choice: the product default, Amanda.
    assert lw.call_tts_for(reg.by_id(A_ID), {}, strict=False, env=env).endswith(AMANDA)


def test_a_pinned_deployment_keeps_today_s_voice(tmp_path):
    reg = _registry(tmp_path)
    env = {"MWP_PILOT_BUSINESS_ID": A_ID, "MWP_TTS_VOICE": "pilot-voice-id"}
    assert lw.call_tts_for(reg.by_id(A_ID), cfg("allie"), strict=True, env=env) is None
    # Another business still gets its own, never the pinned one.
    assert lw.call_tts_for(reg.by_id(B_ID), cfg("allie"), strict=True, session_tts="x",
                           env=env) == f"cartesia/sonic-3:{voice_to_store('allie')}"


# -- the pages -------------------------------------------------------------------------

def test_no_page_promises_a_nigerian_voice():
    for page in (APP, LANDING):
        options = re.findall(r"<option[^>]*>([^<]*)</option>", page)
        labels = re.findall(r"<b>([^<]*)</b>", page)
        assert not any("Nigerian" in x for x in options + labels)
    assert 'value="allen"' not in APP and 'value="Male · American"' not in LANDING


def test_the_app_builds_its_menu_from_the_worker_and_says_why():
    assert "Array.isArray(s.voices)" in APP
    assert "WorkPal support set this voice for you. Ask us to change it." in APP
    assert "Your calls now use Blake, our male American voice." in APP
    assert "male American voice yet" not in APP
    assert "This voice is Anele, from South Africa. We don't offer a Nigerian voice." in APP
    assert "voice: changed === 'voice' && !voicePinned ? fieldValue('voice') : undefined" in APP
    assert "voiceNote('Saved. Your next call uses ' + voiceLabel() + '.')" in APP
    assert 'aria-describedby="set-voice-note"' in APP


def test_the_wizard_offers_amanda_first_with_real_clips_only():
    cards = re.findall(r'name="wz-voice" value="([^"]+)"', LANDING)
    assert cards[:4] == [AMANDA, voice_to_store("blake"), voice_to_store("alistair"),
                         voice_to_store("anele")]
    for clip in re.findall(r'data-play-voice="(assets/[^"]+)"', LANDING):
        assert (ROOT / "ui" / "landing" / clip).is_file()
    assert "voice-female-nigerian.mp3" not in LANDING


def test_an_older_app_resending_the_shown_voice_never_fails_a_save(api, bridge):
    call(api, "POST", "/internal/settings", body={"voice": "anele"})
    # An open tab re-sends what it showed, with a real change beside it.
    status, payload = call(api, "POST", "/internal/settings",
                           body={"voice": "anele", "morning_time": "06:45"})
    assert status == 200 and payload["changed"] == ["morning_time"]


def test_jacqueline_is_refused_unless_the_business_already_has_her(api, bridge):
    assert call(api, "POST", "/internal/settings", body={"voice": "jacqueline"})[0] == 400


def test_the_reply_names_the_stored_id(api, bridge):
    status, payload = call(api, "POST", "/internal/settings", body={"voice": "krishna"})
    assert status == 200 and payload["voice_stored"] == voice_to_store("krishna")
