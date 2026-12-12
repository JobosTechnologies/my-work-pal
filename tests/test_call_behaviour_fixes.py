"""Call behaviour fixes (2026-12-12): the books lookup and the opening.

Two defects from the owner's live call of 2026-12-12:

* Asked "who owes me money?" with QuickBooks connected, WorkPal
  answered that it had no access to the owner's financial records and
  never ran the read. The prompt contradicted itself: the hub-reads
  bullet speaks generically of "the books", while a later bullet
  named QuickBooks (with HubSpot and Outlook) as an example of a
  tool the owner might ask for that WorkPal does not have. These
  tests pin the fix: the connected apps are no longer framed as
  unavailable, and money questions carry an explicit must-look-up
  instruction naming the books source.

* The call opening was one manner for everyone. The owner wants a
  greeting and a how-are-you before business; another owner may want
  it straight. The opening is now the owner's own setting
  (``assistant.opening_style``: ``check_in`` or ``business``),
  resolved, written and reported through the same settings machinery
  as the assistant's name and voice (WP31), and honoured by both
  conversation modes and by the morning call's spoken opening.
"""
from __future__ import annotations

import json
import sys
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for sub in ("voice", "shared/scripts", "tests"):
    if str(ROOT / sub) not in sys.path:
        sys.path.insert(0, str(ROOT / sub))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mwp_voice import hub_client as hc  # noqa: E402
from mwp_voice.conversation import ConversationEngine  # noqa: E402
from mwp_voice.foundation_bridge import VoiceBridge  # noqa: E402
from mwp_voice.free_conversation import build_instructions  # noqa: E402
from mwp_voice.slack_chat import slack_instructions  # noqa: E402
from mwp_voice.voice_config import resolve_opening_style  # noqa: E402
from mwp_voice.workspace_api import WorkspaceApiService, make_handler  # noqa: E402
from mwp_voice.workspace_provision import (  # noqa: E402
    _update_company_yaml,
    render_company_yaml,
)

TOKEN = "test-token"


@pytest.fixture()
def reads_off(monkeypatch):
    for key in (hc.FLAG, hc.URL_ENV, hc.TOKEN_ENV, "MWP_COMPOSIO_APPS"):
        monkeypatch.delenv(key, raising=False)


@pytest.fixture()
def apps_on(monkeypatch, reads_off):
    monkeypatch.setenv("MWP_COMPOSIO_APPS", "1")


def _call_prompt(**kwargs):
    return build_instructions(
        assistant_name="WorkPal", business_name="Acme", owner_name="Dana", **kwargs
    )


# -- Fix 1: money questions are lookups --------------------------------------


def test_money_questions_must_be_looked_up_when_apps_are_on(apps_on):
    text = _call_prompt()
    assert "app:quickbooks.owed" in text
    assert "Money questions are lookups, not memory" in text
    assert "Never say you have no access to the owner's financial records" in text
    assert "check it first" in text


def test_connected_apps_are_not_framed_as_unavailable_tools(apps_on):
    text = _call_prompt()
    # The old bullet's example list named the connected apps as tools
    # WorkPal does not have; none of that framing survives.
    assert "for example HubSpot" not in text
    assert "QuickBooks, Slack or Outlook" not in text
    assert "another tool you cannot already look up above" in text
    # The fallback for a genuinely unconnected tool is unchanged.
    assert "note_tool_request" in text
    assert "never just say no" in text


def test_no_books_instruction_while_reads_are_off(reads_off):
    text = _call_prompt()
    assert "app:quickbooks.owed" not in text
    assert "Money questions are lookups" not in text
    assert "note_tool_request" in text


def test_slack_prompt_carries_the_same_fix(apps_on):
    text = slack_instructions(
        assistant_name="WorkPal", business_name="Acme", owner_name="Dana"
    )
    assert "app:quickbooks.owed" in text
    assert "for example QuickBooks, HubSpot or Outlook" not in text
    assert "note_tool_request" in text


# -- Fix 2: the opening style resolves ---------------------------------------


def test_opening_style_resolution():
    assert resolve_opening_style(None) == "check_in"
    assert resolve_opening_style({}) == "check_in"
    assert resolve_opening_style({"assistant": {}}) == "check_in"
    assert (
        resolve_opening_style({"assistant": {"opening_style": "business"}})
        == "business"
    )
    assert (
        resolve_opening_style({"assistant": {"opening_style": "Business"}})
        == "business"
    )
    assert (
        resolve_opening_style({"assistant": {"opening_style": "check_in"}})
        == "check_in"
    )
    # A typo or a wrong shape is the default, never a surprise opening.
    assert (
        resolve_opening_style({"assistant": {"opening_style": "banana"}})
        == "check_in"
    )
    assert resolve_opening_style({"assistant": {"opening_style": 42}}) == "check_in"


# -- Fix 2: the free-mode prompt honours the style ----------------------------


def test_free_prompt_check_in_opening(reads_off):
    text = _call_prompt(opening_style="check_in")
    assert "The owner's opening preference is a personal check-in" in text
    assert "ask how they are doing" in text
    # The situation still rules: a rushed owner shortens the opening.
    assert "go straight to business" in text


def test_free_prompt_business_opening(reads_off):
    text = _call_prompt(opening_style="business")
    assert "The owner's opening preference is straight to business" in text
    assert "no how-are-you exchange" in text
    assert "personal check-in" not in text


def test_free_prompt_unrecognised_style_is_the_default(reads_off):
    text = _call_prompt(opening_style="banana")
    assert "The owner's opening preference is a personal check-in" in text


def test_free_morning_opening_follows_the_style(reads_off):
    checked = _call_prompt(morning_call=True, opening_style="check_in")
    assert 'You opened by saying "Good morning, Dana. How are you doing?"' in checked
    assert "Allow exactly one short exchange" in checked
    business = _call_prompt(morning_call=True, opening_style="business")
    assert 'You opened by saying "Good morning, Dana."' in business
    assert "The owner prefers no check-in at the top of the call" in business
    assert "Allow exactly one short exchange" not in business


# -- Fix 2: the scripted engine's morning opening ------------------------------


@pytest.fixture()
def workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("CHIEF_OF_STAFF_HERMES_HOME", str(tmp_path / "standin-home"))
    with VoiceBridge.sample(tmp_path / "ws") as bridge:
        yield bridge


def _morning_engine(bridge, style):
    return ConversationEngine(
        bridge,
        assistant_name="Pal",
        business_name="Sample Co",
        owner_name="Demo Owner",
        morning_call=True,
        opening_style=style,
    )


def test_scripted_morning_check_in_opening_is_unchanged(workspace):
    engine = _morning_engine(workspace, "check_in")
    opening = engine.start(owner_confirmed=True)
    assert opening.say == ["Good morning, Demo Owner. How are you doing?"]
    assert engine.state == "await_greeting"


def test_scripted_morning_business_opening_goes_straight_to_the_brief(workspace):
    engine = _morning_engine(workspace, "business")
    opening = engine.start(owner_confirmed=True)
    assert opening.say[0] == "Good morning, Demo Owner."
    assert engine.state != "await_greeting"
    # The brief itself follows in the same turn.
    assert len(opening.say) > 1


# -- Fix 2: the worker settings routes ----------------------------------------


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
def api(workspace):
    service = WorkspaceApiService(workspace, pin_configured=False, env={})
    server, port = serve(service)
    yield port, workspace
    server.shutdown()
    server.server_close()


def test_settings_report_the_default_opening_style(api):
    port, _bridge = api
    status, payload = call(port, "GET", "/internal/settings")
    assert status == 200
    assert payload["settings"]["opening_style"] == "check_in"


def test_settings_write_the_opening_style(api):
    port, bridge = api
    status, payload = call(
        port, "POST", "/internal/settings", body={"opening_style": "Business"}
    )
    assert status == 200
    assert payload["changed"] == ["opening_style"]
    assert payload["settings"]["opening_style"] == "business"
    text = (bridge.root / "company.yaml").read_text(encoding="utf-8")
    assert 'opening_style: "business"' in text
    # The live config carries it, so the next call resolves it.
    assert bridge.config["assistant"]["opening_style"] == "business"
    assert resolve_opening_style(bridge.config) == "business"


def test_settings_refuse_an_unknown_opening_style(api):
    port, bridge = api
    before = (bridge.root / "company.yaml").read_bytes()
    status, payload = call(
        port, "POST", "/internal/settings", body={"opening_style": "banana"}
    )
    assert status == 400
    assert payload["error"] == "invalid_settings"
    assert set(payload["fields"]) == {"opening_style"}
    assert (bridge.root / "company.yaml").read_bytes() == before


# -- Fix 2: the web tier carries the field ------------------------------------


def test_web_settings_validation_carries_opening_style():
    import web_auth

    assert web_auth._validate_settings_payload({"opening_style": "Business"}) == {
        "opening_style": "business"
    }
    assert web_auth._validate_settings_payload({}) == {}
    for bad in ("banana", 42, ""):
        with pytest.raises(web_auth.SettingsError):
            web_auth._validate_settings_payload({"opening_style": bad})


def test_web_record_settings_and_mirror_carry_opening_style():
    import web_auth

    assert web_auth._record_settings({})["opening_style"] == "check_in"
    business = {"opening_style": "business"}
    assert web_auth._record_settings(business)["opening_style"] == "business"
    record: dict = {}
    web_auth._mirror_settings_into_record(record, {"opening_style": "business"})
    assert record["opening_style"] == "business"


# -- Fix 2: provisioning carries a choice made before it -----------------------


def test_provisioning_writes_the_opening_style(tmp_path):
    text = render_company_yaml(
        {"business_name": "Acme", "opening_style": "business"},
        tmp_path,
        today="2026-12-12",
    )
    assert 'opening_style: "business"' in text
    plain = render_company_yaml(
        {"business_name": "Acme"}, tmp_path, today="2026-12-12"
    )
    assert "opening_style" not in plain
    updated = _update_company_yaml(plain, {"opening_style": "business"})
    assert 'opening_style: "business"' in updated
