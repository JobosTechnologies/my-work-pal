"""WP31: settings drive the worker — the worker side.

The app's Settings stop being browser-local: their writes land in
the workspace company.yaml through the workspace API's settings
routes, and the worker resolves and re-resolves from that same
config. Proven here: the resolution precedence for the assistant's
name and voice (environment, then the config's ``assistant``
section, then the defaults); the settings GET reporting the
worker's resolved truth (WP27 defaults included); a settings POST
updating company.yaml's ``call_rules`` and ``assistant`` sections
with every other line preserved; an invalid field refusing the
whole update with the file byte-identical; and the scheduler
driver's next planning cycle using an updated morning time and
quiet hours with no restart, because it re-resolves per tick.
"""
from __future__ import annotations

import asyncio
import json
import sys
import threading
import urllib.error
import urllib.request
from datetime import datetime, time, timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "shared" / "scripts", ROOT / "skills" / "daily-briefing" / "scripts", ROOT / "voice"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from mwp_voice.foundation_bridge import VoiceBridge  # noqa: E402
from mwp_voice.scheduler import CallLog, CallSettings, OutboundPlanner  # noqa: E402
from mwp_voice.scheduler_driver import (  # noqa: E402
    SchedulerDriver,
    build_driver_from_env,
)
from mwp_voice.voice_config import (  # noqa: E402
    OutboundConfig,
    call_rules_errors,
    resolve_assistant_name,
    resolve_call_rules,
    resolve_tts,
    resolve_voice_choice,
)
from mwp_voice.workspace_api import (  # noqa: E402
    WorkspaceApiService,
    apply_settings_to_company_yaml,
    make_handler,
)

TOKEN = "test-token"
ET = ZoneInfo("America/New_York")
PHONE = "+15550101010"
PROVISIONED = OutboundConfig(trunk_id="ST_test")
JACQUELINE = "9626c31c-bec5-4cca-baa8-f8ba9e84c8bc"
AMANDA = "b60048c2-abb5-43fa-b403-90dce232e55e"  # WP85: the default
ALISTAIR = "c8f7835e-28a3-4f0c-80d7-c1302ac62aae"
ANELE = "072d954b-8379-4b6b-816a-bb0cd38725f8"


def _at(hour: int, minute: int = 0, *, day: int = 1) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=ET)


# -- name and voice resolution ------------------------------------------------------


def test_assistant_name_precedence():
    config = {"assistant": {"name": "Wanda"}}
    assert resolve_assistant_name({"MWP_ASSISTANT_NAME": "Env"}, config) == "Env"
    assert resolve_assistant_name({}, config) == "Wanda"
    assert resolve_assistant_name({"MWP_ASSISTANT_NAME": "  "}, config) == "Wanda"
    assert resolve_assistant_name({}, {}) == "Pal"
    assert resolve_assistant_name({}, None) == "Pal"
    assert resolve_assistant_name({}, {"assistant": {"name": "  "}}) == "Pal"


def test_tts_environment_behaviour_is_unchanged():
    assert resolve_tts({}) is None
    assert resolve_tts({"MWP_TTS_VOICE": "v-1"}) == "cartesia/sonic-3:v-1"
    assert (
        resolve_tts({"MWP_TTS_MODEL": "deepgram/aura-2"})
        == f"deepgram/aura-2:{AMANDA}"
    )
    assert (
        resolve_tts({"MWP_TTS_MODEL": "deepgram/aura-2:thalia-en"})
        == "deepgram/aura-2:thalia-en"
    )


def test_tts_config_voice_speaks_when_the_environment_is_silent():
    def cfg(voice):
        return {"assistant": {"voice": voice}}

    assert resolve_tts({}, cfg("alistair")) == f"cartesia/sonic-3:{ALISTAIR}"
    # The wizard's labels name the same voices as the app's keys.
    assert resolve_tts({}, cfg("Female · American")) == f"cartesia/sonic-3:{JACQUELINE}"
    assert resolve_tts({}, cfg("Male · British")) == f"cartesia/sonic-3:{ALISTAIR}"
    assert resolve_tts({}, cfg("female-nigerian")) == f"cartesia/sonic-3:{ANELE}"
    # A bare voice id rides the default model; a full model string is
    # honoured in the env path's shape.
    assert (
        resolve_tts({}, cfg("12345678-1234-1234-1234-123456789abc"))
        == "cartesia/sonic-3:12345678-1234-1234-1234-123456789abc"
    )
    assert resolve_tts({}, cfg("deepgram/aura-2:thalia-en")) == "deepgram/aura-2:thalia-en"
    assert resolve_tts({}, cfg("deepgram/aura-2")) == f"deepgram/aura-2:{AMANDA}"
    # "allen" is a named voice whose Cartesia id this repo never
    # recorded: it resolves to no voice rather than an invented one.
    # WP85: "allen" never had a voice; it speaks the default (Amanda) and the app says so.
    assert resolve_tts({}, cfg("allen")) == f"cartesia/sonic-3:{AMANDA}"
    assert resolve_tts({}, cfg("not a voice")) is None
    # The environment always wins over the config.
    assert (
        resolve_tts({"MWP_TTS_VOICE": "v-9"}, cfg("alistair"))
        == "cartesia/sonic-3:v-9"
    )


def test_voice_choice_reports_in_the_apps_vocabulary():
    assert resolve_voice_choice({}, None) is None
    assert resolve_voice_choice({}, {"assistant": {"voice": "alistair"}}) == "alistair"
    assert (
        resolve_voice_choice({}, {"assistant": {"voice": "Female · Nigerian"}})
        == "anele"  # WP85: shown by its real name
    )
    assert resolve_voice_choice({"MWP_TTS_VOICE": JACQUELINE}, None) == "jacqueline"
    assert (
        resolve_voice_choice({"MWP_TTS_MODEL": "deepgram/aura-2:thalia-en"}, None)
        == "deepgram/aura-2:thalia-en"
    )
    custom = "12345678-1234-1234-1234-123456789abc"
    assert resolve_voice_choice({}, {"assistant": {"voice": custom}}) == custom


def test_call_rules_errors_names_only_the_unusable_fields():
    assert call_rules_errors({}) == {}
    assert call_rules_errors({"morning_time": "06:30", "urgent_limit": 5}) == {}
    # Absent and explicit-None fields are "keep the current value".
    assert call_rules_errors({"morning_time": None}) == {}
    errors = call_rules_errors(
        {
            "morning_time": "25:99",
            "quiet_start": "9pm",
            "urgent_limit": -1,
            "followup_gap_hours": -2,
            "followup_cap": True,
            "quiet_end": "07:00",
            "something_else": "ignored",
        }
    )
    assert set(errors) == {
        "morning_time",
        "quiet_start",
        "urgent_limit",
        "followup_gap_hours",
        "followup_cap",
    }
    assert all("call_rules." in problem for problem in errors.values())


# -- the YAML writer ------------------------------------------------------------------


def test_yaml_writer_appends_missing_sections_and_keeps_comments():
    text = (
        "# The owner's own file\n"
        "company:\n"
        '  name: "Sample Co"\n'
        "\n"
        "# call_rules:\n"
        '#   morning_time: "08:00"\n'
    )
    out = apply_settings_to_company_yaml(
        text,
        call_rules={"morning_time": "06:30", "urgent_limit": 5},
        assistant={"name": "Wanda"},
    )
    # The commented example is not mistaken for a section; a real one
    # is appended, and everything the owner wrote survives verbatim.
    assert '#   morning_time: "08:00"' in out
    assert '  name: "Sample Co"' in out
    assert '\ncall_rules:\n  morning_time: "06:30"\n  urgent_limit: 5\n' in out
    assert '\nassistant:\n  name: "Wanda"\n' in out
    assert out.endswith("\n")


def test_yaml_writer_rewrites_in_place_and_extends_an_existing_section():
    text = (
        "company:\n"
        '  name: "Sample Co"\n'
        "call_rules:\n"
        '  morning_time: "08:00"  # the old time\n'
        "delivery:\n"
        '  briefing_time: "08:00"\n'
    )
    out = apply_settings_to_company_yaml(
        text, call_rules={"morning_time": "06:30", "quiet_start": "22:00"}
    )
    lines = out.split("\n")
    assert '  morning_time: "06:30"' in lines
    # The new key joins the section's own lines, before delivery:.
    assert lines.index('  quiet_start: "22:00"') < lines.index("delivery:")
    assert '  briefing_time: "08:00"' in lines


# -- the settings routes, over HTTP ----------------------------------------------------


def call(port, method, path, token=TOKEN, body=None):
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


def serve(service):
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(service, TOKEN))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, server.server_address[1]


@pytest.fixture()
def bridge(tmp_path, monkeypatch):
    monkeypatch.setenv("CHIEF_OF_STAFF_HERMES_HOME", str(tmp_path / "standin-home"))
    with VoiceBridge.sample(tmp_path / "ws") as br:
        yield br


@pytest.fixture()
def api(bridge):
    service = WorkspaceApiService(bridge, pin_configured=False, env={})
    server, port = serve(service)
    yield port
    server.shutdown()
    server.server_close()


def test_settings_routes_require_auth(api):
    for method, path in (("GET", "/internal/settings"), ("POST", "/internal/settings")):
        status, payload = call(api, method, path, token=None, body={})
        assert status == 401, (method, path)
        assert payload["error"] == "unauthorized"
        status, _ = call(api, method, path, token="wrong-token", body={})
        assert status == 401, (method, path)


def test_settings_get_reports_the_resolved_defaults(api):
    status, payload = call(api, "GET", "/internal/settings")
    assert status == 200
    settings = payload["settings"]
    # The sample workspace's delivery.briefing_time is the morning
    # fallback (08:00); every other rule is the WP27 default.
    assert settings["morning_time"] == "08:00"
    assert settings["quiet_start"] == "21:00"
    assert settings["quiet_end"] == "07:00"
    assert settings["urgent_limit"] == 3
    assert settings["followup_gap_hours"] == 2
    assert settings["followup_cap"] == 2
    assert settings["assistant_name"] == "Pal"
    assert settings["voice"] is None


def test_settings_post_updates_company_yaml_and_the_live_config(api, bridge):
    path = bridge.root / "company.yaml"
    before = path.read_text(encoding="utf-8")
    status, payload = call(
        api,
        "POST",
        "/internal/settings",
        body={
            "morning_time": "06:30",
            "quiet_start": "22:00",
            "urgent_limit": 5,
            "followup_gap_hours": 1.5,
            "assistant_name": "Wanda",
            "voice": "alistair",
        },
    )
    assert status == 200
    assert payload["changed"] == [
        "assistant_name",
        "followup_gap_hours",
        "morning_time",
        "quiet_start",
        "urgent_limit",
        "voice",
    ]
    text = path.read_text(encoding="utf-8")
    assert 'morning_time: "06:30"' in text
    assert 'quiet_start: "22:00"' in text
    assert "urgent_limit: 5" in text
    assert "followup_gap_hours: 1.5" in text
    assert 'name: "Wanda"' in text
    # WP85: stored as the bare voice id, which an older worker also speaks.
    assert 'voice: "c8f7835e-28a3-4f0c-80d7-c1302ac62aae"' in text
    # The owner's other lines are preserved.
    assert "Sample Co (DEMO)" in text
    assert "briefing_time" in text and "08:00" in text
    # The bridge's live config carries the same values, so resolution
    # everywhere (driver, calls, this API) sees the write at once.
    assert bridge.config["call_rules"]["morning_time"] == "06:30"
    assert bridge.config["assistant"] == {"name": "Wanda", "voice": ALISTAIR}
    # And the GET now reports the new truth.
    status, payload = call(api, "GET", "/internal/settings")
    settings = payload["settings"]
    assert settings["morning_time"] == "06:30"
    assert settings["quiet_start"] == "22:00"
    assert settings["urgent_limit"] == 5
    assert settings["followup_gap_hours"] == 1.5
    assert settings["assistant_name"] == "Wanda"
    assert settings["voice"] == "alistair"


def test_settings_post_with_an_invalid_field_writes_nothing(api, bridge):
    path = bridge.root / "company.yaml"
    before = path.read_bytes()
    config_before = json.dumps(bridge.config, default=str, sort_keys=True)
    for body in (
        {"morning_time": "25:99"},
        {"morning_time": "06:30", "urgent_limit": -1},  # one bad field poisons all
        {"assistant_name": ""},
        {"assistant_name": 42},
        {"voice": ""},
    ):
        status, payload = call(api, "POST", "/internal/settings", body=body)
        assert status == 400, body
        assert payload["error"] == "invalid_settings"
        assert payload["fields"], body
    assert path.read_bytes() == before
    assert json.dumps(bridge.config, default=str, sort_keys=True) == config_before


def test_settings_post_names_the_bad_field(api):
    status, payload = call(
        api, "POST", "/internal/settings", body={"quiet_end": "9pm"}
    )
    assert status == 400
    assert set(payload["fields"]) == {"quiet_end"}
    assert "call_rules.quiet_end" in payload["fields"]["quiet_end"]


def test_settings_post_empty_body_is_a_noop(api, bridge):
    path = bridge.root / "company.yaml"
    before = path.read_bytes()
    status, payload = call(api, "POST", "/internal/settings", body={})
    assert status == 200
    assert payload["changed"] == []
    assert payload["settings"]["morning_time"] == "08:00"
    assert path.read_bytes() == before


def test_settings_post_merges_into_an_existing_section(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    (root / "company.yaml").write_text(
        "# hand-kept comment\n"
        "company:\n"
        '  name: "Alpha Bakery"\n'
        "call_rules:\n"
        '  morning_time: "08:00"\n'
        "delivery:\n"
        '  briefing_time: "08:00"\n',
        encoding="utf-8",
    )
    config = {
        "company": {"name": "Alpha Bakery"},
        "call_rules": {"morning_time": "08:00"},
        "delivery": {"briefing_time": "08:00"},
    }
    fake_bridge = SimpleNamespace(config=config, root=root)
    service = WorkspaceApiService(fake_bridge, pin_configured=False, env={})
    server, port = serve(service)
    try:
        status, payload = call(
            port, "POST", "/internal/settings", body={"quiet_start": "22:00"}
        )
        assert status == 200
        text = (root / "company.yaml").read_text(encoding="utf-8")
        assert "# hand-kept comment" in text
        assert '  morning_time: "08:00"' in text  # the existing key survives
        assert '  quiet_start: "22:00"' in text  # the new key joins the section
        assert text.index('quiet_start: "22:00"') < text.index("delivery:")
        # The morning time still resolves from the section (08:00),
        # and the merged live config agrees.
        assert payload["settings"]["morning_time"] == "08:00"
        assert payload["settings"]["quiet_start"] == "22:00"
        assert config["call_rules"] == {
            "morning_time": "08:00",
            "quiet_start": "22:00",
        }
    finally:
        server.shutdown()
        server.server_close()


# -- the driver's next planning cycle ---------------------------------------------------


class FakeDial:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def __call__(self, to: str, *, reason: str = "") -> dict[str, str]:
        self.calls.append({"to": to, "reason": reason})
        return {"room": "room-1", "to": to}


def _driver(tmp_path, *, refresher=None, **settings_kw):
    planner = OutboundPlanner(
        CallSettings(owner_name="Demo Owner", business_name="Sample Co", **settings_kw),
        CallLog(tmp_path / "calls.jsonl"),
    )
    return SchedulerDriver(
        planner,
        owner_phone=PHONE,
        dial=FakeDial(),
        outbound_config=PROVISIONED,
        rules_refresher=refresher,
    )


def test_driver_uses_an_updated_morning_time_without_restart(tmp_path):
    section: dict = {}
    driver = _driver(
        tmp_path, refresher=lambda: resolve_call_rules(section)
    )
    # 07:15 is before the default 08:00 morning call: nothing due.
    asyncio.run(driver.tick(_at(7, 15)))
    assert driver._dial.calls == []
    # The owner moves the morning call to 07:10 in the app; the same
    # running driver plans by the new rule on its next cycle.
    section.update({"morning_time": "07:10"})
    asyncio.run(driver.tick(_at(7, 20)))
    assert len(driver._dial.calls) == 1
    assert driver.settings.morning_call_time == time(7, 10)


def test_driver_uses_updated_quiet_hours_without_restart(tmp_path):
    section: dict = {}
    driver = _driver(
        tmp_path, refresher=lambda: resolve_call_rules(section)
    )
    # 19:00 is outside the default quiet hours and past the morning
    # time — but the owner has moved quiet hours to start at 18:00,
    # so the morning call holds instead of ringing.
    section.update({"quiet_start": "18:00"})
    summary = asyncio.run(driver.tick(_at(19, 0)))
    assert driver._dial.calls == []
    assert summary["morning"] == "hold"
    assert driver.settings.quiet_start == time(18, 0)


def test_driver_without_a_refresher_keeps_its_build_time_rules(tmp_path):
    driver = _driver(tmp_path)
    asyncio.run(driver.tick(_at(6, 45)))
    assert driver._dial.calls == []
    assert driver.settings.morning_call_time == time(8, 0)


def test_built_driver_re_resolves_from_the_bridge_config(tmp_path):
    config: dict = {"delivery": {"briefing_time": "08:00"}}
    env = {
        "MWP_OWNER_PHONE": PHONE,
        "MWP_OUTBOUND_TRUNK_ID": "ST_test",
        "MWP_CALL_LOG_PATH": str(tmp_path / "call-log.jsonl"),
    }
    driver = build_driver_from_env(
        bridge=SimpleNamespace(config=config), env=env
    )
    assert driver is not None
    driver._dial = FakeDial()
    asyncio.run(driver.tick(_at(7, 15)))
    assert driver._dial.calls == []  # morning is 08:00: not due
    # The workspace API's mirror lands the owner's new morning time
    # in this same config mapping; the running driver picks it up.
    config["call_rules"] = {"morning_time": "07:10"}
    asyncio.run(driver.tick(_at(7, 20)))
    assert len(driver._dial.calls) == 1
    assert driver.settings.morning_call_time == time(7, 10)


def test_refresher_failure_keeps_the_current_rules(tmp_path):
    def boom():
        raise RuntimeError("config unreadable")

    driver = _driver(tmp_path, refresher=boom)
    summary = asyncio.run(driver.tick(_at(12, 0)))
    assert summary["status"] == "ran"  # the tick survived
    assert driver.settings.morning_call_time == time(8, 0)
    assert timedelta(hours=2) == driver.settings.followup_gap
