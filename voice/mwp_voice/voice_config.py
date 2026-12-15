#!/usr/bin/env python3
"""Voice-layer configuration: pure functions over the environment.

Everything here is a plain setting an owner (or a deployment) can change
without touching code, resolved in one place so the worker, the tests, and
the docs all agree:

* ``MWP_TTS_MODEL`` / ``MWP_TTS_VOICE`` — which hosted-inference voice
  speaks. LiveKit Inference selects a TTS voice inside the model string:
  ``"cartesia/sonic-3:{voice_id}"`` (the same ``model:voice`` shape works
  for ``deepgram/aura-2:{voice}`` and
  ``elevenlabs/eleven_turbo_v2_5:{voice_id}``). See docs/voice-options.md
  for the shortlist and how an owner switches. WP31: when neither
  variable is set, the workspace config's ``assistant.voice`` speaks
  instead (see :func:`resolve_tts`) — the environment keeps precedence,
  so a deployment can still pin the voice over the owner's choice.
* ``MWP_ASSISTANT_NAME`` — the name the assistant answers to. WP31:
  when unset, the workspace config's ``assistant.name`` is the name
  (see :func:`resolve_assistant_name`); the environment keeps
  precedence. The app's Settings write the config value through the
  workspace API (WP31), so a name the owner picks in the app is the
  name the next call uses.
* ``MWP_CONVERSATION_MODE`` — ``scripted`` (the WP2 conversation engine
  walks the call) or ``free`` (a real LLM converses, with the foundation
  bridge as tools; see free_conversation.py). Unknown values fall back to
  ``scripted``: a typo must never silently change how a live call behaves.
* ``MWP_OWNER_PIN_HASH`` — the salted hash of the owner's call PIN
  (WP19, see pin_gate.py). Only the hash is ever configured; the PIN
  itself is set with ``python -m mwp_voice.pin_gate`` and exists nowhere
  on disk. Unset means no PIN step: critical approvals proceed on a
  clear yes alone, with the gap audit-logged.
* Turn timing (WP19) — ``MWP_MIN_ENDPOINTING_DELAY`` /
  ``MWP_MAX_ENDPOINTING_DELAY`` (how long the session waits after the
  owner stops speaking before the turn counts as ended) and
  ``MWP_MIN_INTERRUPTION_DURATION`` / ``MWP_MIN_INTERRUPTION_WORDS``
  (how much owner speech it takes to stop the assistant mid-line).
  Resolved by :func:`resolve_turn_timing` into the session's
  ``turn_handling``, with the tuned defaults and their reasons recorded
  there. A bad value falls back to the default: a typo must never
  silently change how a live call feels.
* ``MWP_LLM_MODEL`` — the LiveKit Inference LLM string used in free mode.
* Outbound calling (WP7) — ``MWP_OUTBOUND_TRUNK_ID`` (a SIP outbound
  trunk that already exists in the LiveKit project), or the carrier SIP
  settings ``MWP_SIP_TRUNK_ADDRESS`` / ``MWP_SIP_USERNAME`` /
  ``MWP_SIP_PASSWORD`` / ``MWP_CALLER_ID``, from which the worker creates
  the trunk at start. Neither set means outbound is not provisioned and
  dialling raises, as it did before WP7.
* The scheduler driver (WP21) — ``MWP_OWNER_PHONE`` (the owner's number
  in E.164 form; every scheduler call rings this one number),
  ``MWP_SCHEDULER_DRIVER`` (``off`` stops the driver entirely; anything
  else, including unset, leaves it on) and
  ``MWP_SCHEDULER_TICK_SECONDS`` (how often the driver asks the planner
  what is due). The driver is enabled by default but only ever dials
  when outbound is provisioned and an owner phone is set; otherwise it
  idles quietly. See scheduler_driver.py.
* The real workspace (WP22) — ``MWP_WORKSPACE_DIR`` (the owner
  workspace root: the directory holding ``company.yaml``, ``state.db``
  and the ``.audit`` log, the pilot layout). When set, the worker loads
  that workspace once and reuses it for every call, so approvals and
  the audit log survive the call; when unset, calls run on the
  throwaway sample workspace, as before. The path must live on
  persistent storage at deploy time, or the state still dies with the
  container — see voice/README.md.
* The first-boot seed (WP25) — ``MWP_SEED_URL`` / ``MWP_SEED_TOKEN`` /
  ``MWP_SEED_SHA256``: on a fresh volume (no ``company.yaml`` yet) the
  worker downloads the workspace bundle once from the one-time seed
  URL before opening it, so a host with no volume file upload can
  still receive the real workspace. See workspace_seed.py.

* The daily loop (WP26) — ``MWP_DAILY_LOOP`` (``off`` stops the loop
  entirely; anything else, including unset, leaves it on) and
  ``MWP_DAILY_LOOP_TICK_SECONDS`` (how often the loop checks whether
  today's run is due). The loop runs the foundation's own daily
  operating loop over the real workspace (``MWP_WORKSPACE_DIR`` mode
  only; sample mode never runs it), once per day, recorded by the
  engine itself under the workspace's ``.runs``. See daily_loop.py.
* The workspace API (WP30) — ``MWP_WORKSPACE_API_TOKEN`` (the shared
  secret the web service presents when it reads this workspace's queue
  and scan over Railway's private network) and
  ``MWP_WORKSPACE_API_PORT`` (default 8765). The API exists only when
  a token is set AND a real workspace is configured; it is the app's
  one road to the real Review Queue, and its approvals go through the
  same gateway as a call's. See workspace_api.py. WP31 adds its
  settings routes: the app's Settings writes land in the workspace
  ``company.yaml`` through it (the ``call_rules`` section, plus
  ``assistant.name`` / ``assistant.voice``), validated by
  :func:`call_rules_errors` before anything is written.
* The business registry (WP23) — ``MWP_BUSINESS_REGISTRY`` (the path
  of the registry file mapping each business's own phone number to
  its workspace, owner phone and caller ID; see
  business_registry.py). When set, the worker routes every call by
  the number dialled and runs one scheduler driver per business.
  When unset, the worker keeps the single-business behaviour above
  (``MWP_WORKSPACE_DIR`` + ``MWP_OWNER_PHONE``).
* The call rules (WP27) — when the scheduler may ring the owner:
  the morning call time, quiet hours, the daily urgent-call limit
  and the follow-up gap and cap. Until WP27 these were constants in
  scheduler.py's ``CallSettings``; now they resolve from the
  business's own configuration by :func:`resolve_call_rules` — the
  ``call_rules`` section of the workspace ``company.yaml`` in
  single-business mode (with ``delivery.briefing_time`` as the
  morning time's fallback, the field the foundation already kept),
  or the matching optional fields on the business's registry record
  in registry mode. Absent or unusable values fall back to the
  defaults, which are the owner's own design (2026-11-29): morning
  call 08:00, quiet hours 21:00-07:00, urgent limit 3 per day, one
  follow-up 2 hours after a missed item call, at most 2 attempts
  per item per day.

The defaults are the pilot's choices, recorded here once: the TTS voice is
Cartesia's Jacqueline (American female, warm and natural — the voice
LiveKit's own docs use as the sonic-3 example), and the LLM is Gemma 4
31B, the model LiveKit recommends as the default for voice agents.
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from datetime import time, timedelta
from typing import Any, Mapping

logger = logging.getLogger("mwp_voice.voice_config")

# Cartesia Sonic 3 library voice "Jacqueline" — confident, young American
# adult female (LiveKit docs, Cartesia TTS page). Chosen 2026-11-27 after
# the owner rejected the model-default voice as a heavy male.
# WP85 (2026-12-15): the owner moved the product default off Jacqueline
# to Amanda ("Warm Guide"), the first voice he asked to audition.
JACQUELINE_VOICE = "9626c31c-bec5-4cca-baa8-f8ba9e84c8bc"
DEFAULT_TTS_VOICE = "b60048c2-abb5-43fa-b403-90dce232e55e"
DEFAULT_TTS_MODEL = "cartesia/sonic-3"

# LiveKit Inference's recommended default LLM for voice agents
# (docs.livekit.io/agents/models/llm: "Gemma 4 31B is the recommended
# default LLM... latency-optimized, hosted by LiveKit").
DEFAULT_LLM_MODEL = "google/gemma-4-31b-it"

# The pilot default conversation mode. Free mode shipped as the default
# once its mock end-to-end run and the full suite passed (2026-11-27);
# MWP_CONVERSATION_MODE=scripted restores the WP2 engine at any time.
DEFAULT_CONVERSATION_MODE = "free"

_MODES = ("scripted", "free")


# -- the assistant's name and voice (WP31) -------------------------------------
# The assistant's name and speaking voice are the owner's own choices:
# the app's Settings (and the setup wizard before it) collect them, and
# WP31's settings routes write them into the workspace company.yaml's
# ``assistant`` section — ``assistant.name`` and ``assistant.voice``.
# Resolution keeps the deployment's environment first (a deployment
# can pin either over the owner's choice, exactly as it could before
# WP31), then the config, then the standing defaults.
#
# The config voice is a *choice*, not a model string: one of the named
# voices the app offers (its settings keys, or the wizard's labels for
# the same four), a bare Cartesia voice id, or a full model string
# ("cartesia/sonic-3:{id}", "deepgram/aura-2:{voice}", ...). The named
# voices are the catalogue below (WP85); their ids are Cartesia's
# library ids as recorded in docs/voice-options.md. Never invent an id:
# it would speak in a stranger's voice. "allen" (Male · American) had no
# id until WP85b; it now speaks Blake.

DEFAULT_ASSISTANT_NAME = "Pal"

# WP85: the one voice catalogue. The app's menu, the setup wizard and
# the worker all read it, so the app never offers a voice the worker
# can't speak. Each voice names its provider's model string, so moving a
# voice to another provider is an edit here. Ids are Cartesia library ids
# recorded in docs/voice-options.md; never invent one.
VOICES: tuple[dict[str, str], ...] = (
    {"key": "amanda", "label": "Amanda, female, American",
     "model": "cartesia/sonic-3", "id": DEFAULT_TTS_VOICE},
    {"key": "allie", "label": "Allie, female, American",
     "model": "cartesia/sonic-3", "id": "2747b6cf-fa34-460c-97db-267566918881"},
    # WP85b: LiveKit's Cartesia page lists Blake ("Energetic American adult
    # male", cartesia/sonic-3:a167e0f3-df7e-4d52-a9c3-f949145efdab), checked 2026-12-15.
    {"key": "blake", "label": "Blake, male, American",
     "model": "cartesia/sonic-3", "id": "a167e0f3-df7e-4d52-a9c3-f949145efdab"},
    {"key": "charlotte", "label": "Charlotte, female, British",
     "model": "cartesia/sonic-3", "id": "71a7ad14-091c-4e8e-a314-022ece01c121"},
    {"key": "alistair", "label": "Alistair, male, British",
     "model": "cartesia/sonic-3", "id": "c8f7835e-28a3-4f0c-80d7-c1302ac62aae"},
    {"key": "aarti", "label": "Aarti, female, Indian",
     "model": "cartesia/sonic-3", "id": "9cebb910-d4b7-4a4a-85a4-12c79137724c"},
    {"key": "krishna", "label": "Krishna, male, Indian",
     "model": "cartesia/sonic-3", "id": "c63361f8-d142-4c62-8da7-8f8149d973d6"},
    {"key": "anele", "label": "Anele, female, South African",
     "model": "cartesia/sonic-3", "id": "072d954b-8379-4b6b-816a-bb0cd38725f8"},
    {"key": "pieter", "label": "Pieter, male, South African",
     "model": "cartesia/sonic-3", "id": "baf84392-fa95-4d44-8871-d32ee36b0e01"},
)
# Kept for businesses that already chose her; not offered to new ones.
RETIRED_VOICES: tuple[dict[str, str], ...] = (
    {"key": "jacqueline", "label": "Jacqueline, female, American",
     "model": "cartesia/sonic-3", "id": JACQUELINE_VOICE},
)
_ALL_VOICES = VOICES + RETIRED_VOICES
VOICE_BY_KEY: dict[str, dict[str, str]] = {v["key"]: v for v in _ALL_VOICES}

# Choices stored before WP85 -> the voice they speak. "allen" / "Male ·
# American" never had a voice id; since WP85b they speak Blake, the male
# American voice, and the app says so once.
# "female-nigerian" was always Anele (South African); Cartesia has no
# Nigerian voice (WP85c).
LEGACY_VOICE_KEYS: dict[str, str] = {
    "Female · American": "jacqueline",
    "Male · British": "alistair",
    "female-nigerian": "anele",
    "Female · Nigerian": "anele",
    "allen": "blake",
    "Male · American": "blake",
}
# Legacy choice -> the note the app shows until the owner picks again.
VOICE_NOTES: dict[str, str] = {
    "allen": "now_blake", "Male · American": "now_blake",
    "female-nigerian": "not_nigerian", "Female · Nigerian": "not_nigerian",
}

# App key / wizard label / legacy value -> Cartesia voice id.
NAMED_VOICE_IDS: dict[str, str] = {
    **{v["key"]: v["id"] for v in _ALL_VOICES},
    **{old: VOICE_BY_KEY[key]["id"] for old, key in LEGACY_VOICE_KEYS.items()},
}

# Voice id -> the app's settings key, for reporting the resolved voice.
VOICE_KEYS_BY_ID: dict[str, str] = {v["id"]: v["key"] for v in _ALL_VOICES}


def voice_menu(current: str | None = None) -> list[dict[str, str]]:
    """The voices the app offers (key + label), plus a retired voice the
    business already speaks with, so its choice still shows."""
    menu = [{"key": v["key"], "label": v["label"]} for v in VOICES]
    retired = VOICE_BY_KEY.get(current or "")
    if retired is not None and retired in RETIRED_VOICES:
        menu.append({"key": retired["key"], "label": retired["label"]})
    return menu


def voice_to_store(choice: str) -> str | None:
    """WP85: what Settings writes for an offered choice: the bare voice id,
    which older workers also speak (rollback-safe). None when the choice is
    not one this build offers."""
    voice = VOICE_BY_KEY.get(choice.strip())
    return voice["id"] if voice is not None else None


def voice_pinned(env: Mapping[str, str] | None = None) -> bool:
    """True when the deployment's MWP_TTS_* settings pick the voice, so an
    owner's Settings choice can't change it."""
    env = os.environ if env is None else env
    # A bare model (the worker image sets MWP_TTS_MODEL=cartesia/sonic-3)
    # names the provider, not a voice: only a voice pins.
    model = (env.get("MWP_TTS_MODEL") or "").strip()
    return bool((env.get("MWP_TTS_VOICE") or "").strip() or ":" in model)


def resolve_voice_note(config: Mapping[str, Any] | None = None) -> str:
    """The note for a choice stored before WP85 ("" for none)."""
    return VOICE_NOTES.get(_config_text(config, "assistant", "voice"), "")


def _config_section(config: Mapping[str, Any] | None, name: str) -> Mapping[str, Any]:
    """One section of a workspace config mapping; {} when absent."""
    if not isinstance(config, Mapping):
        return {}
    section = config.get(name)
    return section if isinstance(section, Mapping) else {}


def _config_text(config: Mapping[str, Any] | None, section: str, key: str) -> str:
    """A non-empty string from a config section, else ""."""
    value = _config_section(config, section).get(key)
    return value.strip() if isinstance(value, str) else ""


def resolve_assistant_name(
    env: Mapping[str, str] | None = None,
    config: Mapping[str, Any] | None = None,
) -> str:
    """The assistant's name: env, then ``assistant.name``, then "Pal".

    ``MWP_ASSISTANT_NAME`` keeps precedence (the deployment can pin
    the name); the workspace config is where the owner's own choice
    lives (WP31); with neither, the standing default answers.
    """
    env = os.environ if env is None else env
    name = (env.get("MWP_ASSISTANT_NAME") or "").strip()
    if name:
        return name
    return _config_text(config, "assistant", "name") or DEFAULT_ASSISTANT_NAME


def _looks_like_voice_id(value: str) -> bool:
    """True for a bare provider voice id (a UUID, as Cartesia uses)."""
    if len(value) != 36:
        return False
    parts = value.split("-")
    if [len(p) for p in parts] != [8, 4, 4, 4, 12]:
        return False
    return all(c in "0123456789abcdef" for c in value.replace("-", "").lower())


def _tts_from_config_voice(raw: str) -> str | None:
    """A config voice choice as a TTS model string, or None.

    Named choices map to their Cartesia ids on the default model; a
    full model string is honoured in the env path's shape (a voice
    already attached is respected, a bare model gains the pilot
    default voice); a bare voice id rides the default model. Anything
    else — an unrecorded named voice, a typo — resolves
    to None with a warning: the session then speaks with its standing
    default rather than a guessed voice.
    """
    named = NAMED_VOICE_IDS.get(raw)
    if named is not None:
        model = VOICE_BY_KEY.get(VOICE_KEYS_BY_ID.get(named, ""), {}).get(
            "model", DEFAULT_TTS_MODEL)
        return f"{model}:{named}"
    if "/" in raw:
        model, sep, voice = raw.partition(":")
        if sep and voice:
            return raw
        return f"{model}:{DEFAULT_TTS_VOICE}"
    if _looks_like_voice_id(raw):
        return f"{DEFAULT_TTS_MODEL}:{raw}"
    logger.warning(
        "assistant.voice %r is not a voice this build can resolve "
        "(a named voice with no recorded id, or a typo); the standing "
        "default voice speaks",
        raw,
    )
    return None


def resolve_tts(
    env: Mapping[str, str] | None = None,
    config: Mapping[str, Any] | None = None,
) -> str | None:
    """The ``tts`` string for the AgentSession, or None for today's default.

    Rules, in order:

    * Neither variable set and no config voice: ``None`` — the session
      is built exactly as before this setting existed (no ``tts``
      argument at all).
    * ``MWP_TTS_VOICE`` set: that voice is used. With no model set, the
      model is :data:`DEFAULT_TTS_MODEL`.
    * Only ``MWP_TTS_MODEL`` set: the pilot default voice is appended,
      unless the model string already carries a voice (``model:voice``),
      which is respected as-is.
    * Neither variable set (WP31): the workspace config's
      ``assistant.voice`` choice speaks — see
      :func:`_tts_from_config_voice` for the shapes it takes. The
      environment above always wins over it.
    """
    env = os.environ if env is None else env
    model = (env.get("MWP_TTS_MODEL") or "").strip()
    voice = (env.get("MWP_TTS_VOICE") or "").strip()
    configured = _config_text(config, "assistant", "voice")
    if not voice and ":" not in model and configured:
        # WP85: the owner's choice beats a bare model (which only names the
        # provider, e.g. the worker image's MWP_TTS_MODEL=cartesia/sonic-3).
        return _tts_from_config_voice(configured)
    if not model and not voice:
        return None
    if not model:
        model = DEFAULT_TTS_MODEL
    if voice:
        base = model.split(":", 1)[0]
        return f"{base}:{voice}"
    if ":" in model:
        return model
    return f"{model}:{DEFAULT_TTS_VOICE}"


def resolve_voice_choice(
    env: Mapping[str, str] | None = None,
    config: Mapping[str, Any] | None = None,
) -> str | None:
    """The voice the worker will speak with, in the app's vocabulary.

    The answer to "which voice is live" for the settings contract
    (WP31): the app's settings key when the effective voice is one of
    the named voices, the owner's own config string when it is a
    custom choice (a model string or an unrecorded name), the raw
    environment voice when only the deployment set one, and None when
    nothing anywhere names a voice (the session's standing default
    speaks, and there is no choice to report).
    """
    env = os.environ if env is None else env
    env_voice = (env.get("MWP_TTS_VOICE") or "").strip()
    env_model = (env.get("MWP_TTS_MODEL") or "").strip()
    if env_voice:
        return VOICE_KEYS_BY_ID.get(env_voice, env_voice)
    if env_model:
        _, sep, voice = env_model.partition(":")
        if sep and voice:
            return VOICE_KEYS_BY_ID.get(voice, env_model)
        return VOICE_KEYS_BY_ID[DEFAULT_TTS_VOICE]  # a bare model gains the default voice
    configured = _config_text(config, "assistant", "voice")
    if not configured:
        return None
    if configured in NAMED_VOICE_IDS:
        return VOICE_KEYS_BY_ID[NAMED_VOICE_IDS[configured]]
    if _looks_like_voice_id(configured):
        return VOICE_KEYS_BY_ID.get(configured, configured)
    return configured


# The call-opening preference (the owner's own choice, in the
# ``assistant`` section beside the name and voice): how a call with
# the owner begins. "check_in" is the standing opening — a greeting
# and a genuine how-are-you, one short exchange, then business (the
# morning-call script's shape). "business" keeps the greeting and
# goes straight to the brief. Neither is a script: the agent still
# reads the situation, and a rushed owner shortens either opening.
OPENING_STYLES = ("check_in", "business")
DEFAULT_OPENING_STYLE = "check_in"


def morning_greeting(owner_name: str, opening_style: str, *,
                     assistant_name: str = "", business_name: str | None = None) -> str:
    """The morning call's first line. ``business_name`` is given only when
    the owner runs two or more businesses (WP82b), so each call says
    which one it is for; with one business the line is unchanged."""
    if business_name:
        if opening_style == "business":
            return f"Good morning, {owner_name}. This is your {business_name} brief."
        return (f"Good morning, {owner_name}. {assistant_name or 'Pal'} here, "
                f"for {business_name}. How are you doing?")
    if opening_style == "business":
        return f"Good morning, {owner_name}."
    return f"Good morning, {owner_name}. How are you doing?"


def resolve_opening_style(
    config: Mapping[str, Any] | None = None,
) -> str:
    """The owner's call-opening style: ``assistant.opening_style``.

    One of :data:`OPENING_STYLES`; an absent key is the default (the
    standing opening, so a workspace that never chose behaves exactly
    as it did before the setting existed), and an unrecognised value
    is the default too, with a warning — a typo in the config must
    never silently change how a call opens.
    """
    raw = _config_text(config, "assistant", "opening_style")
    if not raw:
        return DEFAULT_OPENING_STYLE
    style = raw.strip().lower()
    if style in OPENING_STYLES:
        return style
    logger.warning(
        "assistant.opening_style %r is not one of %s; the default "
        "opening (%s) is used",
        raw,
        ", ".join(OPENING_STYLES),
        DEFAULT_OPENING_STYLE,
    )
    return DEFAULT_OPENING_STYLE


def resolve_conversation_mode(env: Mapping[str, str] | None = None) -> str:
    """``scripted`` or ``free``; anything unrecognised is ``scripted``."""
    env = os.environ if env is None else env
    mode = (env.get("MWP_CONVERSATION_MODE") or "").strip().lower()
    if not mode:
        return DEFAULT_CONVERSATION_MODE
    return mode if mode in _MODES else "scripted"


def resolve_llm_model(env: Mapping[str, str] | None = None) -> str:
    """The LiveKit Inference LLM model string for free mode."""
    env = os.environ if env is None else env
    return (env.get("MWP_LLM_MODEL") or "").strip() or DEFAULT_LLM_MODEL


def resolve_owner_pin_hash(env: Mapping[str, str] | None = None) -> str | None:
    """The stored hash of the owner's call PIN, or None when unset.

    This is a hash, never the PIN: ``python -m mwp_voice.pin_gate``
    produces it (see pin_gate.py for the gate it feeds). Empty or
    whitespace counts as unset — the not-configured path, in which
    critical approvals proceed on a clear yes with the gap on the
    audit record.
    """
    env = os.environ if env is None else env
    return (env.get("MWP_OWNER_PIN_HASH") or "").strip() or None


def resolve_workspace_pin_hash(
    config: Mapping[str, Any] | None = None,
) -> str | None:
    """The PIN hash stored in a workspace's own config, or None (WP44).

    Provisioning (workspace_provision.py) writes the wizard's hash —
    already a hash, never the PIN — into the workspace company.yaml's
    ``owner.pin_hash`` when the business is set up. A hand-placed
    workspace (the pilot) carries no such key and resolves to None,
    exactly as before WP44.
    """
    return _config_text(config, "owner", "pin_hash") or None


def resolve_effective_pin_hash(
    env: Mapping[str, str] | None = None,
    config: Mapping[str, Any] | None = None,
) -> str | None:
    """The PIN hash an approval door judges against (WP44).

    Resolution order: the deployment's ``MWP_OWNER_PIN_HASH`` first
    (the pilot override — a deployment that sets it behaves exactly
    as it did before WP44), then the business's own workspace hash
    from provisioning. Neither set means no PIN is configured, and
    the WP40 not-configured rules apply.
    """
    return resolve_owner_pin_hash(env) or resolve_workspace_pin_hash(config)


# -- turn timing (WP19) -------------------------------------------------------
# The conversational feel of a call, in one place. The LiveKit Agents
# 1.9 framework defaults (endpointing min 0.5s / max 3.0s, interruption
# min 0.5s) are what the Nov 27, 2026 live tests judged: the assistant
# paused a beat too long before replying, and kept talking a beat too
# long when the owner jumped in. The values below are the tune:
#
# * min_endpointing_delay 0.3s — once the owner has been silent this
#   long, the turn counts as ended and the assistant answers. Shorter
#   feels responsive; much shorter would cut in on natural pauses.
# * max_endpointing_delay 2.0s — the cap when endpointing is unsure the
#   owner finished (a trailing word, a noisy line). The framework's
#   3.0s cap was the robotic gap.
# * min_interruption_duration 0.3s — this much owner speech stops the
#   assistant mid-line and gives them the floor. Shorter yields sooner;
#   with resume_false_interruption on, a cough that produces no words
#   still lets the assistant pick its sentence back up.
# * min_interruption_words 0 — no word-count gate on top of the
#   duration: waiting for transcribed words would delay the yield by
#   exactly the speech-recognition lag the tune is removing.
#
# Endpointing stays VAD-based (silero, loaded by the worker): the
# LiveKit turn-detection model is a separate licensing decision
# (requirements-voice.txt) and is not assumed here. If it is adopted,
# it plugs into the same turn_handling shape.

DEFAULT_MIN_ENDPOINTING_DELAY = 0.3
DEFAULT_MAX_ENDPOINTING_DELAY = 2.0
DEFAULT_MIN_INTERRUPTION_DURATION = 0.3
DEFAULT_MIN_INTERRUPTION_WORDS = 0


@dataclass(frozen=True)
class TurnTiming:
    """The session's turn-taking values, resolved from the environment."""

    min_endpointing_delay: float = DEFAULT_MIN_ENDPOINTING_DELAY
    max_endpointing_delay: float = DEFAULT_MAX_ENDPOINTING_DELAY
    min_interruption_duration: float = DEFAULT_MIN_INTERRUPTION_DURATION
    min_interruption_words: int = DEFAULT_MIN_INTERRUPTION_WORDS
    resume_false_interruption: bool = True

    def session_turn_handling(self) -> dict[str, Any]:
        """The ``turn_handling`` value for the AgentSession (Agents 1.9).

        Plain dicts in the framework's TurnHandlingOptions shape, so
        this module stays free of any livekit import and the values are
        testable in the plain suite.
        """
        return {
            "endpointing": {
                "min_delay": self.min_endpointing_delay,
                "max_delay": self.max_endpointing_delay,
            },
            "interruption": {
                "min_duration": self.min_interruption_duration,
                "min_words": self.min_interruption_words,
                "resume_false_interruption": self.resume_false_interruption,
            },
        }


def _seconds_setting(env: Mapping[str, str], name: str, default: float) -> float:
    """A positive number of seconds from the environment, else the default."""
    raw = (env.get(name) or "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def _words_setting(env: Mapping[str, str], name: str, default: int) -> int:
    """A non-negative word count from the environment, else the default."""
    raw = (env.get(name) or "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value >= 0 else default


def resolve_turn_timing(env: Mapping[str, str] | None = None) -> TurnTiming:
    """Resolve the turn timing; unusable values fall back to the defaults.

    ``max_endpointing_delay`` is never left below the min: an inverted
    pair from the environment is clamped to the min rather than handed
    to the session to reject (or worse, to honour) mid-call.
    """
    env = os.environ if env is None else env
    min_delay = _seconds_setting(
        env, "MWP_MIN_ENDPOINTING_DELAY", DEFAULT_MIN_ENDPOINTING_DELAY
    )
    max_delay = _seconds_setting(
        env, "MWP_MAX_ENDPOINTING_DELAY", DEFAULT_MAX_ENDPOINTING_DELAY
    )
    return TurnTiming(
        min_endpointing_delay=min_delay,
        max_endpointing_delay=max(max_delay, min_delay),
        min_interruption_duration=_seconds_setting(
            env, "MWP_MIN_INTERRUPTION_DURATION", DEFAULT_MIN_INTERRUPTION_DURATION
        ),
        min_interruption_words=_words_setting(
            env, "MWP_MIN_INTERRUPTION_WORDS", DEFAULT_MIN_INTERRUPTION_WORDS
        ),
    )


# The name the worker gives the outbound trunk it creates in the LiveKit
# project, so a restart reuses it instead of piling up duplicates.
OUTBOUND_TRUNK_NAME = "mwp-outbound"

# The carrier settings, all four required together: a trunk address with
# no credentials, or credentials with no caller ID, cannot place a call.
_SIP_ENV_NAMES = (
    "MWP_SIP_TRUNK_ADDRESS",
    "MWP_SIP_USERNAME",
    "MWP_SIP_PASSWORD",
    "MWP_CALLER_ID",
)


@dataclass(frozen=True)
class OutboundConfig:
    """Outbound telephony settings, resolved from the environment.

    Provisioned two ways, in order: an existing trunk id
    (``MWP_OUTBOUND_TRUNK_ID``), or the full carrier SIP set, from which
    the worker creates the trunk at start. ``partial`` names carrier
    settings that were supplied but incomplete, so a half-filled
    configuration is reported as broken rather than read as absent.
    """

    trunk_id: str = ""
    address: str = ""
    username: str = ""
    password: str = ""
    caller_id: str = ""
    partial: tuple[str, ...] = ()

    @property
    def provisioned(self) -> bool:
        if self.trunk_id:
            return True
        return bool(self.address and self.username and self.password and self.caller_id)

    @property
    def needs_trunk_creation(self) -> bool:
        return self.provisioned and not self.trunk_id


def resolve_outbound_config(env: Mapping[str, str] | None = None) -> OutboundConfig:
    """Resolve the outbound settings; empty strings count as unset."""
    env = os.environ if env is None else env

    def _get(name: str) -> str:
        return (env.get(name) or "").strip()

    sip = {name: _get(name) for name in _SIP_ENV_NAMES}
    present = tuple(name for name in _SIP_ENV_NAMES if sip[name])
    partial = present if 0 < len(present) < len(_SIP_ENV_NAMES) else ()
    return OutboundConfig(
        trunk_id=_get("MWP_OUTBOUND_TRUNK_ID"),
        address=sip["MWP_SIP_TRUNK_ADDRESS"],
        username=sip["MWP_SIP_USERNAME"],
        password=sip["MWP_SIP_PASSWORD"],
        caller_id=sip["MWP_CALLER_ID"],
        partial=partial,
    )


# -- the scheduler driver (WP21) ----------------------------------------------
# The driver (scheduler_driver.py) is what turns the planner's decisions
# into ringing phones on a timer. Its settings follow the house pattern:
# plain environment values, resolved here, with a bad value falling back
# to the default rather than changing behaviour silently.

DEFAULT_TICK_SECONDS = 60.0
MIN_TICK_SECONDS = 5.0  # below this the driver would spin against the log

_DRIVER_OFF_VALUES = ("off", "0", "false", "no")


@dataclass(frozen=True)
class DriverSettings:
    """The scheduler driver's switches, resolved from the environment."""

    enabled: bool = True
    tick_seconds: float = DEFAULT_TICK_SECONDS
    owner_phone: str = ""  # E.164; empty means nobody to call, driver idles


def resolve_owner_phone(env: Mapping[str, str] | None = None) -> str:
    """The owner's phone number (``MWP_OWNER_PHONE``), or "" when unset."""
    env = os.environ if env is None else env
    return (env.get("MWP_OWNER_PHONE") or "").strip()


def resolve_driver_settings(env: Mapping[str, str] | None = None) -> DriverSettings:
    """Resolve the driver settings; unusable values fall back safely.

    The driver is on unless ``MWP_SCHEDULER_DRIVER`` says off — but
    "on" only ever means "watching": scheduler_driver additionally
    requires a provisioned outbound configuration and an owner phone
    before anything can ring, so a default deployment is idle, never
    dialling by surprise.
    """
    env = os.environ if env is None else env
    raw_switch = (env.get("MWP_SCHEDULER_DRIVER") or "").strip().lower()
    tick = _seconds_setting(env, "MWP_SCHEDULER_TICK_SECONDS", DEFAULT_TICK_SECONDS)
    return DriverSettings(
        enabled=raw_switch not in _DRIVER_OFF_VALUES,
        tick_seconds=max(tick, MIN_TICK_SECONDS),
        owner_phone=resolve_owner_phone(env),
    )


# -- the daily loop (WP26) -----------------------------------------------------
# The daily loop (daily_loop.py) gives the foundation's daily operating
# loop a schedule inside the worker: once per day it runs the engine's
# own ``daily`` pipeline over the real workspace, so the brief, the
# inbox scan and the queue refresh happen without a human starting
# them. Its settings follow the driver pattern above: on unless the
# switch says off, and a bad tick value falls back to the default.

DEFAULT_DAILY_LOOP_TICK_SECONDS = 300.0
MIN_DAILY_LOOP_TICK_SECONDS = 30.0  # below this the loop would spin against .runs


@dataclass(frozen=True)
class DailyLoopSettings:
    """The daily loop's switches, resolved from the environment."""

    enabled: bool = True
    tick_seconds: float = DEFAULT_DAILY_LOOP_TICK_SECONDS


def resolve_daily_loop_settings(
    env: Mapping[str, str] | None = None,
) -> DailyLoopSettings:
    """Resolve the daily loop settings; unusable values fall back safely.

    The loop is on unless ``MWP_DAILY_LOOP`` says off — but "on" only
    ever means "watching": daily_loop additionally requires a real
    workspace (``MWP_WORKSPACE_DIR``) before anything runs, so a sample
    deployment never touches the engine.
    """
    env = os.environ if env is None else env
    raw_switch = (env.get("MWP_DAILY_LOOP") or "").strip().lower()
    tick = _seconds_setting(
        env, "MWP_DAILY_LOOP_TICK_SECONDS", DEFAULT_DAILY_LOOP_TICK_SECONDS
    )
    return DailyLoopSettings(
        enabled=raw_switch not in _DRIVER_OFF_VALUES,
        tick_seconds=max(tick, MIN_DAILY_LOOP_TICK_SECONDS),
    )


# -- the everyday jobs (WP49) -------------------------------------------------
# The owner's switches for the standing work the daily loop does on
# its own, in company.yaml's ``daily_jobs`` section — the app's
# Settings "Everyday jobs" page writes them through the WP31
# settings road, and the loop reads them back. Four switches:
#
# * ``daily_run`` — the daily scan and brief itself (the engine
#   run). Off, the driver's tick settles without running.
# * ``meeting_notes`` — the WP34 meeting transcript intake step.
# * ``notes_upkeep`` — the WP38 knowledge maintenance step.
# * ``urgent_calls`` — the WP39 urgent step (score the queue and
#   hand threshold-crossers to the scheduler's urgent road).
#
# Every switch defaults to ON: an absent section, an absent key, or
# a value that is not a boolean all resolve to on, so a workspace
# that never heard of WP49 behaves exactly as it did before it.
# The WP47 starter jobs are owner-initiated work and are NOT one
# of these switches: the loop runs them on every tick regardless.

DAILY_JOB_KEYS = ("daily_run", "meeting_notes", "notes_upkeep", "urgent_calls")


@dataclass(frozen=True)
class DailyJobs:
    """The everyday-jobs switches, resolved from a config section."""

    daily_run: bool = True
    meeting_notes: bool = True
    notes_upkeep: bool = True
    urgent_calls: bool = True

    def as_dict(self) -> dict[str, bool]:
        return {key: getattr(self, key) for key in DAILY_JOB_KEYS}


def resolve_daily_jobs(section: Mapping[str, Any] | None) -> DailyJobs:
    """Resolve the everyday jobs from a ``daily_jobs`` config section.

    ``section`` is the section mapping itself; anything that is not
    a mapping counts as an empty section, and every key that is
    absent or not a boolean resolves to on — the pre-WP49 behaviour.
    """
    fields: Mapping[str, Any] = section if isinstance(section, Mapping) else {}
    return DailyJobs(
        **{
            key: fields.get(key) if isinstance(fields.get(key), bool) else True
            for key in DAILY_JOB_KEYS
        }
    )


def daily_jobs_errors(section: Any) -> dict[str, str]:
    """The unusable entries in a candidate ``daily_jobs`` section.

    ``{field: problem}`` for each key that is not one of the four
    everyday jobs, and for each known key whose value is not a
    boolean; an empty dict means the section is usable. An absent
    section and explicit Nones are not errors (they mean "keep the
    current value", as they do in resolution and in WP31's
    call_rules_errors). A section that is not a mapping at all is
    one error under ``daily_jobs`` itself. The workspace API judges
    a settings update with this before writing anything.
    """
    if section is None:
        return {}
    if not isinstance(section, Mapping):
        return {"daily_jobs": "daily_jobs must be a set of switches"}
    errors: dict[str, str] = {}
    for key, value in section.items():
        if key not in DAILY_JOB_KEYS:
            errors[str(key)] = f"daily_jobs.{key} is not an everyday job"
        elif value is not None and not isinstance(value, bool):
            errors[key] = f"daily_jobs.{key} must be true or false"
    return errors


def _company_section(root: Any, name: str) -> Mapping[str, Any]:
    """One section of the workspace's company.yaml; {} when absent."""
    if not root:
        return {}
    try:
        import yaml

        data = yaml.safe_load(
            (Path(str(root)) / "company.yaml").read_text(encoding="utf-8")
        )
    except Exception:
        return {}
    if not isinstance(data, Mapping):
        return {}
    section = data.get(name)
    return section if isinstance(section, Mapping) else {}


def resolve_daily_jobs_for_workspace(root: Any) -> DailyJobs:
    """The everyday jobs as persisted in the workspace's company.yaml.

    The daily loop resolves through this on every tick, so a
    settings write is honoured on the next tick with no restart.
    Anything unreadable resolves to the defaults (all on): a
    damaged file must never silently switch the owner's daily run
    off.
    """
    try:
        return resolve_daily_jobs(_company_section(root, "daily_jobs"))
    except Exception:
        return DailyJobs()


# -- the meeting bot driver (WP37) ---------------------------------------------
# The meeting bot driver (meeting_bot_driver.py) watches the workspace
# calendar and dispatches a meeting-bot service's bot to meetings the
# owner has enabled auto-join for (company.yaml meetings.auto_join,
# default off — the switch here only decides whether the DRIVER runs,
# never whether a bot joins). Its settings follow the daily loop's
# pattern: on unless the switch says off, a bad tick value falls back
# to the default, and a real workspace is required before anything
# runs, so a sample deployment never dispatches a bot.

DEFAULT_MEETING_BOT_TICK_SECONDS = 60.0
MIN_MEETING_BOT_TICK_SECONDS = 10.0  # below this the driver would spin on the calendar


@dataclass(frozen=True)
class MeetingBotSettings:
    """The meeting bot driver's switches, resolved from the environment."""

    enabled: bool = True
    tick_seconds: float = DEFAULT_MEETING_BOT_TICK_SECONDS


def resolve_meeting_bot_settings(
    env: Mapping[str, str] | None = None,
) -> MeetingBotSettings:
    """Resolve the meeting bot settings; unusable values fall back safely.

    The driver is on unless ``MWP_MEETING_BOT`` says off — but "on"
    only ever means "watching": meeting_bot_driver additionally
    requires a real workspace (``MWP_WORKSPACE_DIR``), a configured
    bot provider and the owner's ``meetings.auto_join`` before any
    bot is dispatched.
    """
    env = os.environ if env is None else env
    raw_switch = (env.get("MWP_MEETING_BOT") or "").strip().lower()
    tick = _seconds_setting(
        env, "MWP_MEETING_BOT_TICK_SECONDS", DEFAULT_MEETING_BOT_TICK_SECONDS
    )
    return MeetingBotSettings(
        enabled=raw_switch not in _DRIVER_OFF_VALUES,
        tick_seconds=max(tick, MIN_MEETING_BOT_TICK_SECONDS),
    )


# -- the workspace API (WP30) ---------------------------------------------------
# The app (the web service) cannot read this worker's volume, so the
# worker serves its own workspace over a small internal HTTP API
# (workspace_api.py): the queue, the latest scan, and approvals that
# run through the same gateway as a call's. Two settings gate it: a
# shared-secret token (unset means the API does not exist at all —
# there is no unauthenticated mode) and the port it listens on.

DEFAULT_WORKSPACE_API_PORT = 8765


@dataclass(frozen=True)
class WorkspaceApiSettings:
    """The workspace API's switches, resolved from the environment."""

    token: str | None = None
    port: int = DEFAULT_WORKSPACE_API_PORT

    @property
    def enabled(self) -> bool:
        """The API runs only when a token is configured for it."""
        return self.token is not None


def resolve_workspace_api_settings(
    env: Mapping[str, str] | None = None,
) -> WorkspaceApiSettings:
    """Resolve the workspace API settings; unusable values fall back safely.

    An empty or whitespace token counts as unset (the API stays off).
    A port that does not parse, or parses outside 1-65535, falls back
    to the default rather than taking the worker down with it.
    """
    env = os.environ if env is None else env
    token = (env.get("MWP_WORKSPACE_API_TOKEN") or "").strip() or None
    raw_port = (env.get("MWP_WORKSPACE_API_PORT") or "").strip()
    port = DEFAULT_WORKSPACE_API_PORT
    if raw_port:
        try:
            parsed = int(raw_port)
        except ValueError:
            parsed = -1
        if 1 <= parsed <= 65535:
            port = parsed
        else:
            logger.warning(
                "MWP_WORKSPACE_API_PORT %r is not a usable port; "
                "falling back to %d",
                raw_port,
                DEFAULT_WORKSPACE_API_PORT,
            )
    return WorkspaceApiSettings(token=token, port=port)


# -- the real workspace (WP22) ------------------------------------------------
# Before WP22 every live call built a fresh sample workspace in a temp
# directory and threw it away when the call ended, so approvals and the
# audit log died with the call. MWP_WORKSPACE_DIR names the owner's real
# workspace root instead (the pilot layout: company.yaml, state.db and
# .audit/ under one root). The worker loads it once and reuses it across
# calls (livekit_worker._build_bridge). Unset keeps the sample behaviour
# for demos. The directory must be on persistent storage in the deploy:
# the code can only promise a stable path, not a mounted volume.


def resolve_workspace_dir(env: Mapping[str, str] | None = None) -> str | None:
    """The real workspace root (``MWP_WORKSPACE_DIR``), or None for sample mode."""
    env = os.environ if env is None else env
    return (env.get("MWP_WORKSPACE_DIR") or "").strip() or None


# -- the email connection signal (WP47) ---------------------------------------
# The app's finish-setup checklist (WP46) asks one question this module
# now answers: does the served workspace have a usable email
# connection? Two roads count, matching the two workspace providers:
#
# * Google: a token record at the resolved token path (the
#   MWP_GOOGLE_TOKEN_PATH env var, then the token_path the
#   connections file or the company config names under
#   google.auth.oauth, then ``google-token.json`` in the workspace
#   root) that carries a refresh or access token AND a granted gmail
#   scope. Only the record's scope names and the presence of a token
#   are inspected; token values are never read out of this function.
# * Microsoft 365: an ``m365`` section (company config or the
#   connections file) whose auth mode is ``refresh_token`` and whose
#   named env var (``refresh_token_env``, default M365_REFRESH_TOKEN)
#   holds a value in the worker's environment.
#
# Anything unreadable is simply "not connected": the checklist shows
# the step, and a job that needs email fails with that plain reason.


def _connections_section(root: Any, name: str) -> Mapping[str, Any]:
    """One section of the workspace's connections.yaml; {} when absent."""
    if not root:
        return {}
    try:
        import yaml

        data = yaml.safe_load(
            (Path(str(root)) / "connections.yaml").read_text(encoding="utf-8")
        )
    except Exception:
        return {}
    if not isinstance(data, Mapping):
        return {}
    section = data.get(name)
    return section if isinstance(section, Mapping) else {}


def _oauth_token_path(google: Mapping[str, Any]) -> str:
    """The token_path named under a google section's auth.oauth, or ""."""
    auth = google.get("auth")
    oauth = auth.get("oauth") if isinstance(auth, Mapping) else None
    if not isinstance(oauth, Mapping):
        return ""
    raw = oauth.get("token_path")
    return raw.strip() if isinstance(raw, str) else ""


def _google_token_path(
    config: Mapping[str, Any] | None,
    root: Any,
    env: Mapping[str, str],
) -> Any:
    """The served workspace's Google token path, in resolution order."""
    raw = (env.get("MWP_GOOGLE_TOKEN_PATH") or "").strip()
    if not raw:
        raw = _oauth_token_path(_connections_section(root, "google"))
    if not raw:
        raw = _oauth_token_path(_config_section(config, "google"))
    if raw:
        if root:
            raw = raw.replace("{root}", str(root))
        return Path(raw).expanduser()
    return Path(str(root)) / "google-token.json" if root else None


def _google_email_connected(
    config: Mapping[str, Any] | None,
    root: Any,
    env: Mapping[str, str],
    *,
    granted: Any = None,
) -> bool:
    """True when the workspace's Google token record grants gmail
    (or, with ``granted``, whatever that check asks for)."""
    granted = granted or gmail_read_granted
    import json

    path = _google_token_path(config, root, env)
    if path is None:
        return False
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return False
    if not isinstance(record, Mapping):
        return False
    if record.get("kind") == "composio":
        # WP78: the Composio bridge holds it. Connected only while the
        # bridge is on and the worker has its key; off is the rollback.
        # WP84c: when Composio reported the grant, it must read mail.
        return (
            str(env.get("MWP_COMPOSIO_GOOGLE", "")).strip() == "1"
            and bool(str(env.get("COMPOSIO_API_KEY", "")).strip())
            and bool(str(record.get("connected_account_id") or "").strip())
            and (not record.get("scope") or granted(record.get("scope")))
        )
    if not (
        str(record.get("refresh_token") or "").strip()
        or str(record.get("access_token") or "").strip()
    ):
        return False
    scope = record.get("scope")
    if isinstance(scope, str):
        scopes = scope.split()
    elif isinstance(scope, (list, tuple)):
        scopes = [str(s) for s in scope]
    else:
        scopes = []
    return granted(scopes)


# WP84c: the scopes that let a sign-in read the inbox. gmail.send,
# gmail.compose and gmail.metadata alone cannot search or read messages,
# so a sign-in with only those is not "connected" for the brief.
GMAIL_READ_SCOPES = frozenset({
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.modify",
    "https://mail.google.com/",
})


GOOGLE_SCOPE_PREFIX = "https://www.googleapis.com/auth/"

# The scopes that let a sign-in read the owner's calendar.
CALENDAR_READ_SCOPES = frozenset({
    GOOGLE_SCOPE_PREFIX + "calendar",
    GOOGLE_SCOPE_PREFIX + "calendar.readonly",
    GOOGLE_SCOPE_PREFIX + "calendar.events",
    GOOGLE_SCOPE_PREFIX + "calendar.events.readonly",
})


def _scope_names(scopes: Any) -> list[str] | None:
    """Full scope URLs from a string (spaces or commas) or a list; short
    names ("gmail.readonly") get Google's prefix. None when unreadable."""
    if isinstance(scopes, str):
        import re

        scopes = [s for s in re.split(r"[\s,]+", scopes) if s]
    if not isinstance(scopes, (list, tuple, set, frozenset)):
        return None
    out = []
    for raw in scopes:
        s = str(raw).strip()
        if s and "://" not in s:
            s = GOOGLE_SCOPE_PREFIX + s
        if s:
            out.append(s)
    return out


def gmail_read_granted(scopes: Any) -> bool:
    """True when the granted scopes let the brief read the owner's mail."""
    names = _scope_names(scopes) or []
    return any(s in GMAIL_READ_SCOPES for s in names)


def calendar_read_granted(scopes: Any) -> bool:
    """True when the granted scopes let a job read the owner's calendar."""
    names = _scope_names(scopes) or []
    return any(s in CALENDAR_READ_SCOPES for s in names)


def _m365_email_connected(
    config: Mapping[str, Any] | None,
    root: Any,
    env: Mapping[str, str],
) -> bool:
    """True when an m365 section selects refresh_token auth and has one."""
    for m365 in (
        _config_section(config, "m365"),
        _connections_section(root, "m365"),
    ):
        if not m365:
            continue
        if str(m365.get("auth") or "") != "refresh_token":
            continue
        var = str(m365.get("refresh_token_env") or "M365_REFRESH_TOKEN")
        if (env.get(var) or "").strip():
            return True
    return False


def resolve_email_connected(
    config: Mapping[str, Any] | None,
    root: Any,
    env: Mapping[str, str] | None = None,
) -> bool:
    """Whether the workspace at ``root`` has a usable email connection.

    See the section note above. ``root`` is the workspace directory
    (a path or path-like); ``config`` is the workspace's company
    config mapping when the caller has one loaded.
    """
    env = os.environ if env is None else env
    try:
        return _google_email_connected(
            config, root, env
        ) or _m365_email_connected(config, root, env)
    except Exception:
        return False


def resolve_email_read_missing(
    config: Mapping[str, Any] | None,
    root: Any,
    env: Mapping[str, str] | None = None,
) -> bool:
    """WP84e: Google is connected, but its grant can't read mail.

    True only when the workspace holds a live Google connection whose
    reported scopes are known and lack every mail-read scope (e.g. a
    send-only grant). Unknown scopes, no connection, or a grant that can
    read all give False, so the app never shows this on a guess.
    """
    import json

    env = os.environ if env is None else env
    try:
        path = _google_token_path(config, root, env)
        if path is None or not path.is_file():
            return False
        record = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(record, Mapping):
            return False
        scope = record.get("scope")
        if not scope or _scope_names(scope) is None:
            return False
        if record.get("kind") == "composio":
            live = (
                str(env.get("MWP_COMPOSIO_GOOGLE", "")).strip() == "1"
                and bool(str(env.get("COMPOSIO_API_KEY", "")).strip())
                and bool(str(record.get("connected_account_id") or "").strip())
            )
        else:
            live = bool(
                str(record.get("refresh_token") or "").strip()
                or str(record.get("access_token") or "").strip()
            )
        return live and not gmail_read_granted(scope)
    except Exception:
        return False


def resolve_calendar_connected(
    config: Mapping[str, Any] | None,
    root: Any,
    env: Mapping[str, str] | None = None,
) -> bool:
    """WP84c: whether the workspace can read its calendar (not its mail)."""
    env = os.environ if env is None else env
    try:
        return _google_email_connected(
            config, root, env, granted=calendar_read_granted
        ) or _m365_email_connected(config, root, env)
    except Exception:
        return False


# -- the business registry (WP23) ---------------------------------------------
# MWP_BUSINESS_REGISTRY names the registry file (business_registry.py):
# the central map from each business's own phone number to its
# workspace root, owner phone and outbound caller ID. With it set, the
# worker is multi-customer: inbound calls route by the number dialled,
# each business's calls run on its own workspace, and the scheduler
# runs one driver per business. Without it, nothing about WP20-WP22
# changes: one workspace, one owner phone, one caller ID.


def resolve_business_registry(env: Mapping[str, str] | None = None) -> str | None:
    """The business registry file (``MWP_BUSINESS_REGISTRY``), or None."""
    env = os.environ if env is None else env
    return (env.get("MWP_BUSINESS_REGISTRY") or "").strip() or None


# -- the call rules (WP27) ------------------------------------------------------
# When the scheduler may ring the owner used to live only as defaults on
# scheduler.CallSettings: to change quiet hours or the morning call time
# someone had to edit code. The rules are the owner's own design
# (2026-11-29) — quiet hours 21:00-07:00, at most 3 urgent calls a day,
# one follow-up 2 hours after a missed item call, at most 2 attempts per
# item per day, the morning call at 08:00 — so they belong in the
# business's configuration, resolved here like everything else:
#
# * single-business mode: the ``call_rules`` section of the workspace
#   company.yaml. The morning time may instead come from the config's
#   existing ``delivery.briefing_time`` (the foundation's daily-brief
#   field, which nothing read for calls before WP27); an explicit
#   ``call_rules.morning_time`` wins over it.
# * registry mode (WP23): the matching optional fields on the
#   business's registry record, handed over as the same section shape
#   (BusinessRecord.call_rules_section).
#
# Section keys: ``morning_time``, ``quiet_start``, ``quiet_end``
# ("HH:MM" 24-hour strings), ``urgent_limit``, ``followup_cap``
# (non-negative counts) and ``followup_gap_hours`` (a non-negative
# number of hours). WP39 adds the call brain's keys: ``min_gap_minutes``
# (a non-negative number of minutes), ``batch_threshold`` and
# ``urgent_threshold`` (scores in 0..100), and ``urgent_types`` /
# ``muted_types`` (lists of action-type names the scorer boosts or
# quiets). WP40 adds the PIN gate's keys: ``pin_failure_limit``
# (a count) and ``pin_failure_window_minutes`` / ``pin_lockout_minutes``
# (minutes), read by the bridge when it builds the PIN gate. Every
# field is optional; an absent field keeps the
# default, and an unusable one falls back to the default with a logged
# warning naming the field — a typo in a config file must never
# silently change when a live phone rings, and must never crash the
# driver either.

DEFAULT_MORNING_CALL_TIME = time(8, 0)
DEFAULT_QUIET_START = time(21, 0)
DEFAULT_QUIET_END = time(7, 0)
DEFAULT_URGENT_DAILY_LIMIT = 3
DEFAULT_FOLLOWUP_GAP = timedelta(hours=2)
DEFAULT_FOLLOWUP_DAILY_CAP = 2
# WP39: the call brain's rules. The minimum gap keeps two attention
# calls from ringing back to back; the thresholds are scores on the
# brain's 0-100 scale (call_brain.py): at or above batch_threshold an
# item joins a batched call, at or above urgent_threshold it warrants
# one on its own.
DEFAULT_MIN_CALL_GAP = timedelta(minutes=20)
DEFAULT_BATCH_THRESHOLD = 20
DEFAULT_URGENT_THRESHOLD = 40
# WP40: the PIN gate's account-wide failure limit. Failed PIN
# attempts (any action, spoken or keypad) inside the window lock
# call PIN approvals for the cooldown. Read by the bridge when it
# builds the gate (pin_gate.py carries the same defaults), not by
# the planner, so they are not part of settings_kwargs either.
DEFAULT_PIN_FAILURE_LIMIT = 5
DEFAULT_PIN_FAILURE_WINDOW = timedelta(hours=1)
DEFAULT_PIN_LOCKOUT_COOLDOWN = timedelta(minutes=30)


@dataclass(frozen=True)
class CallRules:
    """The owner's call rules, resolved from their configuration.

    Field names and defaults deliberately mirror scheduler's
    ``CallSettings``, so the driver can build its settings with
    :meth:`settings_kwargs` and the two can never drift in shape.
    """

    morning_call_time: time = DEFAULT_MORNING_CALL_TIME
    quiet_start: time = DEFAULT_QUIET_START
    quiet_end: time = DEFAULT_QUIET_END
    urgent_daily_limit: int = DEFAULT_URGENT_DAILY_LIMIT
    followup_gap: timedelta = DEFAULT_FOLLOWUP_GAP
    followup_daily_cap: int = DEFAULT_FOLLOWUP_DAILY_CAP
    min_call_gap: timedelta = DEFAULT_MIN_CALL_GAP
    batch_threshold: int = DEFAULT_BATCH_THRESHOLD
    urgent_threshold: int = DEFAULT_URGENT_THRESHOLD
    # WP39 scoring adjustments: action types the owner marked as
    # always worth a ring, and types that should stay quiet. Read by
    # call_brain's scorer, not by the planner, so they are not part
    # of settings_kwargs.
    urgent_types: tuple[str, ...] = ()
    muted_types: tuple[str, ...] = ()
    # WP40: the PIN gate's account-wide failure limit (see the
    # defaults above). Read by the bridge's gate construction, not
    # by the planner, so not part of settings_kwargs.
    pin_failure_limit: int = DEFAULT_PIN_FAILURE_LIMIT
    pin_failure_window: timedelta = DEFAULT_PIN_FAILURE_WINDOW
    pin_lockout_cooldown: timedelta = DEFAULT_PIN_LOCKOUT_COOLDOWN

    def settings_kwargs(self) -> dict[str, Any]:
        """The CallSettings keyword arguments these rules stand for."""
        return {
            "morning_call_time": self.morning_call_time,
            "quiet_start": self.quiet_start,
            "quiet_end": self.quiet_end,
            "urgent_daily_limit": self.urgent_daily_limit,
            "followup_gap": self.followup_gap,
            "followup_daily_cap": self.followup_daily_cap,
            "min_call_gap": self.min_call_gap,
            "batch_threshold": self.batch_threshold,
            "urgent_threshold": self.urgent_threshold,
        }


def _parse_time_value(value: Any) -> time | None:
    """An "HH:MM" clock time (or a time object); None when unusable."""
    if isinstance(value, time):
        return value
    if isinstance(value, str):
        parts = value.strip().split(":")
        if len(parts) == 2:
            try:
                hour, minute = int(parts[0]), int(parts[1])
            except ValueError:
                return None
            if 0 <= hour <= 23 and 0 <= minute <= 59:
                return time(hour, minute)
    return None


def _parse_count_value(value: Any) -> int | None:
    """A non-negative count; None when unusable (bools included)."""
    number: int | None = None
    if isinstance(value, bool):
        number = None  # True/False in a count field is a config typo
    elif isinstance(value, int):
        number = value
    elif isinstance(value, float) and value.is_integer():
        number = int(value)
    elif isinstance(value, str):
        try:
            number = int(value.strip())
        except ValueError:
            number = None
    return number if number is not None and number >= 0 else None


def _parse_gap_value(value: Any) -> timedelta | None:
    """A non-negative number of hours as a timedelta; None when unusable."""
    hours: float | None = None
    if isinstance(value, bool):
        hours = None
    elif isinstance(value, (int, float)):
        hours = float(value)
    elif isinstance(value, str):
        try:
            hours = float(value.strip())
        except ValueError:
            hours = None
    return timedelta(hours=hours) if hours is not None and hours >= 0 else None


def _time_setting(value: Any, field: str, default: time) -> time:
    """An "HH:MM" clock time (or a time object), else the default.

    Absent (None) is not an error. Anything present but unusable —
    a bad format, an out-of-range hour — falls back to the default
    with a warning naming the field, per the WP27 rule above.
    """
    if value is None:
        return default
    parsed = _parse_time_value(value)
    if parsed is not None:
        return parsed
    logger.warning(
        "call rules: %s value %r is not a usable HH:MM time; using the default %s",
        field,
        value,
        default.strftime("%H:%M"),
    )
    return default


def _count_setting(value: Any, field: str, default: int) -> int:
    """A non-negative count, else the default (same warning rule)."""
    if value is None:
        return default
    parsed = _parse_count_value(value)
    if parsed is not None:
        return parsed
    logger.warning(
        "call rules: %s value %r is not a usable non-negative count; "
        "using the default %d",
        field,
        value,
        default,
    )
    return default


def _gap_setting(value: Any, field: str, default: timedelta) -> timedelta:
    """A non-negative number of hours as a timedelta, else the default."""
    if value is None:
        return default
    parsed = _parse_gap_value(value)
    if parsed is not None:
        return parsed
    logger.warning(
        "call rules: %s value %r is not a usable non-negative number of "
        "hours; using the default %s",
        field,
        value,
        default,
    )
    return default


def _parse_minutes_value(value: Any) -> timedelta | None:
    """A non-negative number of minutes as a timedelta; None when unusable."""
    minutes: float | None = None
    if isinstance(value, bool):
        minutes = None
    elif isinstance(value, (int, float)):
        minutes = float(value)
    elif isinstance(value, str):
        try:
            minutes = float(value.strip())
        except ValueError:
            minutes = None
    return timedelta(minutes=minutes) if minutes is not None and minutes >= 0 else None


def _minutes_setting(value: Any, field: str, default: timedelta) -> timedelta:
    """A non-negative number of minutes as a timedelta, else the default."""
    if value is None:
        return default
    parsed = _parse_minutes_value(value)
    if parsed is not None:
        return parsed
    logger.warning(
        "call rules: %s value %r is not a usable non-negative number of "
        "minutes; using the default %s",
        field,
        value,
        default,
    )
    return default


def _parse_threshold_value(value: Any) -> int | None:
    """A score threshold in 0..100; None when unusable.

    A count outside the brain's 0-100 scale is a config typo, not a
    choice: 500 would silence every call, so it is unusable here.
    """
    parsed = _parse_count_value(value)
    return parsed if parsed is not None and parsed <= 100 else None


def _threshold_setting(value: Any, field: str, default: int) -> int:
    """A score threshold in 0..100, else the default (same warning rule)."""
    if value is None:
        return default
    parsed = _parse_threshold_value(value)
    if parsed is not None:
        return parsed
    logger.warning(
        "call rules: %s value %r is not a usable score threshold "
        "(0-100); using the default %d",
        field,
        value,
        default,
    )
    return default


def _parse_type_list_value(value: Any) -> tuple[str, ...] | None:
    """A list of action-type names; None when the value is not a list.

    Entries that are not usable strings are dropped, not fatal: one
    typo'd entry must not silence the whole list. A bare string is a
    common config slip and counts as a one-entry list.
    """
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple)):
        return None
    return tuple(
        str(entry).strip()
        for entry in value
        if isinstance(entry, str) and entry.strip()
    )


def _type_list_setting(value: Any, field: str) -> tuple[str, ...]:
    """An action-type list, else empty (same warning rule)."""
    if value is None:
        return ()
    parsed = _parse_type_list_value(value)
    if parsed is not None:
        return parsed
    logger.warning(
        "call rules: %s value %r is not a usable list of action types; "
        "using an empty list",
        field,
        value,
    )
    return ()


# The call-rules section keys, with the parser and the plain-language
# problem each unusable value earns. Shared by resolve_call_rules
# (which falls back per field) and call_rules_errors (which refuses
# the whole update), so the two can never disagree about what a
# usable value is.
_CALL_RULE_PARSERS = {
    "morning_time": (_parse_time_value, "not a usable HH:MM time"),
    "quiet_start": (_parse_time_value, "not a usable HH:MM time"),
    "quiet_end": (_parse_time_value, "not a usable HH:MM time"),
    "urgent_limit": (_parse_count_value, "not a usable non-negative count"),
    "followup_gap_hours": (
        _parse_gap_value,
        "not a usable non-negative number of hours",
    ),
    "followup_cap": (_parse_count_value, "not a usable non-negative count"),
    "min_gap_minutes": (
        _parse_minutes_value,
        "not a usable non-negative number of minutes",
    ),
    "batch_threshold": (
        _parse_threshold_value,
        "not a usable score threshold (0-100)",
    ),
    "urgent_threshold": (
        _parse_threshold_value,
        "not a usable score threshold (0-100)",
    ),
    "urgent_types": (_parse_type_list_value, "not a usable list of action types"),
    "muted_types": (_parse_type_list_value, "not a usable list of action types"),
    "pin_failure_limit": (
        _parse_count_value,
        "not a usable non-negative count",
    ),
    "pin_failure_window_minutes": (
        _parse_minutes_value,
        "not a usable non-negative number of minutes",
    ),
    "pin_lockout_minutes": (
        _parse_minutes_value,
        "not a usable non-negative number of minutes",
    ),
}


def call_rules_errors(section: Mapping[str, Any] | None) -> dict[str, str]:
    """The unusable fields in a candidate ``call_rules`` section.

    ``{field: problem}`` for each known key present in ``section``
    whose value :func:`resolve_call_rules` would have to fall back
    on; an empty dict means every given value is usable. Absent keys
    and explicit Nones are not errors (they mean "keep the current
    value", as they do in resolution). The workspace API (WP31) judges
    a settings update with this before writing anything: a bad field
    refuses the whole update, naming the field, where resolution on
    its own would have silently kept a default the owner never chose.
    """
    if not isinstance(section, Mapping):
        return {}
    errors: dict[str, str] = {}
    for key, (parser, problem) in _CALL_RULE_PARSERS.items():
        if key not in section or section[key] is None:
            continue
        if parser(section[key]) is None:
            errors[key] = f"call_rules.{key} is {problem}"
    return errors


def resolve_call_rules(
    section: Mapping[str, Any] | None, *, briefing_time: Any = None
) -> CallRules:
    """Resolve the call rules from a ``call_rules`` config section.

    ``section`` is the section mapping itself (the company.yaml
    ``call_rules`` section, or a registry record's section in the same
    shape); anything that is not a mapping counts as an empty section.
    ``briefing_time`` is the workspace config's
    ``delivery.briefing_time``: the morning call time's fallback when
    the section does not set ``morning_time`` itself.
    """
    fields: Mapping[str, Any] = section if isinstance(section, Mapping) else {}
    if "morning_time" in fields:
        morning = _time_setting(
            fields.get("morning_time"),
            "call_rules.morning_time",
            DEFAULT_MORNING_CALL_TIME,
        )
    else:
        morning = _time_setting(
            briefing_time, "delivery.briefing_time", DEFAULT_MORNING_CALL_TIME
        )
    return CallRules(
        morning_call_time=morning,
        quiet_start=_time_setting(
            fields.get("quiet_start"), "call_rules.quiet_start", DEFAULT_QUIET_START
        ),
        quiet_end=_time_setting(
            fields.get("quiet_end"), "call_rules.quiet_end", DEFAULT_QUIET_END
        ),
        urgent_daily_limit=_count_setting(
            fields.get("urgent_limit"),
            "call_rules.urgent_limit",
            DEFAULT_URGENT_DAILY_LIMIT,
        ),
        followup_gap=_gap_setting(
            fields.get("followup_gap_hours"),
            "call_rules.followup_gap_hours",
            DEFAULT_FOLLOWUP_GAP,
        ),
        followup_daily_cap=_count_setting(
            fields.get("followup_cap"),
            "call_rules.followup_cap",
            DEFAULT_FOLLOWUP_DAILY_CAP,
        ),
        min_call_gap=_minutes_setting(
            fields.get("min_gap_minutes"),
            "call_rules.min_gap_minutes",
            DEFAULT_MIN_CALL_GAP,
        ),
        batch_threshold=_threshold_setting(
            fields.get("batch_threshold"),
            "call_rules.batch_threshold",
            DEFAULT_BATCH_THRESHOLD,
        ),
        urgent_threshold=_threshold_setting(
            fields.get("urgent_threshold"),
            "call_rules.urgent_threshold",
            DEFAULT_URGENT_THRESHOLD,
        ),
        urgent_types=_type_list_setting(
            fields.get("urgent_types"), "call_rules.urgent_types"
        ),
        muted_types=_type_list_setting(
            fields.get("muted_types"), "call_rules.muted_types"
        ),
        pin_failure_limit=_count_setting(
            fields.get("pin_failure_limit"),
            "call_rules.pin_failure_limit",
            DEFAULT_PIN_FAILURE_LIMIT,
        ),
        pin_failure_window=_minutes_setting(
            fields.get("pin_failure_window_minutes"),
            "call_rules.pin_failure_window_minutes",
            DEFAULT_PIN_FAILURE_WINDOW,
        ),
        pin_lockout_cooldown=_minutes_setting(
            fields.get("pin_lockout_minutes"),
            "call_rules.pin_lockout_minutes",
            DEFAULT_PIN_LOCKOUT_COOLDOWN,
        ),
    )
