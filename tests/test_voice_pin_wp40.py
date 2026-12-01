"""WP40: the PIN leftovers — keypad-only entry, the account-wide
failure limit, and "no PIN set" meaning "approve in the app only".

Three rules under test:

* a SPOKEN PIN never validates, on either conversation layer — the
  gate's spoken judge refuses without ever checking the digits, so
  it cannot confirm a guess either; keypad (DTMF) entry is the only
  entry that verifies. A call with no keypad (an in-app call)
  refuses critical approvals outright and points at the app;
* failed PIN attempts count workspace-wide: at the configured
  limit within the rolling window, PIN approvals lock for the
  cooldown, one ``pin_account_locked`` record is written through
  the gate's audit road (the record the morning brief surfaces),
  and a successful entry resets the counter;
* with no PIN configured, a call refuses a critical approval and
  the item stays queued — while the app (WP30's workspace API),
  where the owner is signed in, still approves it. The two doors,
  aligned.

The PIN used throughout is 4815.
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "shared" / "scripts", ROOT / "skills" / "daily-briefing" / "scripts", ROOT / "voice"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import config_loader  # noqa: E402
from mwp_voice import core_five  # noqa: E402
from mwp_voice.conversation import ConversationEngine  # noqa: E402
from mwp_voice.foundation_bridge import VoiceBridge  # noqa: E402
from mwp_voice.free_conversation import FreeCallState  # noqa: E402
from mwp_voice.pin_gate import (  # noqa: E402
    JsonFilePinAccountStore,
    PinGate,
    hash_pin,
)
from mwp_voice.workspace_api import WorkspaceApiService  # noqa: E402

PIN = "4815"
PIN_WORDS = "four eight one five"
NOW = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)


class Clock:
    """A fake wall clock for the gate's account window and cooldown."""

    def __init__(self, start: float = 1_700_000_000.0) -> None:
        self.t = start

    def __call__(self) -> float:
        return self.t

    def advance(self, **kwargs) -> None:
        self.t += timedelta(**kwargs).total_seconds()


def _account_gate(tmp_path, clock, audits, *, limit=3):
    return PinGate(
        hash_pin(PIN),
        audit=lambda action_id, status, detail: audits.append((action_id, status)),
        account_store=JsonFilePinAccountStore(tmp_path / "pin_account.json"),
        account_limit=limit,
        account_window=timedelta(minutes=60),
        account_cooldown=timedelta(minutes=30),
        now_fn=clock,
    )


def _statuses(bridge, action_id):
    return [entry.get("status") for entry in bridge.audit_trail(action_id)]


# -- the spoken judge -------------------------------------------------------------


def test_spoken_pin_never_verifies_even_when_correct():
    gate = PinGate(hash_pin(PIN))
    spoken = gate.check("act-1", PIN)
    assert spoken.verified is False and spoken.spoken_refused is True
    words = gate.check("act-1", PIN_WORDS)
    assert words.verified is False and words.spoken_refused is True
    # The refusal is the same for right and wrong digits: speech can
    # never confirm a guess. The keypad is the only verifying entry.
    assert gate.check_digits("act-2", PIN).verified is True


def test_spoken_attempts_still_count_as_failures():
    gate = PinGate(hash_pin(PIN))
    gate.check("act-1", PIN)  # correct digits, wrong channel
    assert gate.attempts_for("act-1") == 1


# -- the account-wide limit ---------------------------------------------------------


def test_account_limit_trips_across_actions_and_locks(tmp_path):
    clock, audits = Clock(), []
    gate = _account_gate(tmp_path, clock, audits)
    gate.check("act-1", "0000")  # spoken failure
    gate.check_digits("act-2", "0000")  # keypad failure, another item
    tripping = gate.check("act-3", "0000")
    assert tripping.held is True and tripping.account_locked is True
    assert gate.account_locked() is True
    # The owner alert is one audit record, written once per lock
    # episode through the gate's existing audit road.
    locks = [s for _a, s in audits if s == "pin_account_locked"]
    assert locks == ["pin_account_locked"]
    # During the cooldown even the correct keypad PIN is not judged.
    during = gate.check_digits("act-4", PIN)
    assert during.verified is False and during.account_locked is True
    gate.check("act-5", "0000")  # more failures while locked...
    locks = [s for _a, s in audits if s == "pin_account_locked"]
    assert locks == ["pin_account_locked"]  # ...still one alert


def test_account_lock_survives_a_fresh_gate_over_the_same_store(tmp_path):
    clock, audits = Clock(), []
    gate = _account_gate(tmp_path, clock, audits)
    for index in range(3):
        gate.check(f"act-{index}", "0000")
    fresh = _account_gate(tmp_path, clock, [])
    assert fresh.account_locked() is True
    # The state file holds timestamps only — no digits, no PIN.
    state = json.loads((tmp_path / "pin_account.json").read_text())
    assert set(state) == {"failures", "locked_until", "alert_recorded"}


def test_successful_entry_resets_the_account_counter(tmp_path):
    clock, audits = Clock(), []
    gate = _account_gate(tmp_path, clock, audits)
    gate.check("act-1", "0000")
    gate.check("act-2", "0000")
    assert gate.check_digits("act-3", PIN).verified is True
    gate.check("act-4", "0000")
    gate.check("act-5", "0000")
    assert gate.account_locked() is False  # the success reset the count
    gate.check("act-6", "0000")
    assert gate.account_locked() is True


def test_failures_outside_the_window_do_not_count(tmp_path):
    clock, audits = Clock(), []
    gate = _account_gate(tmp_path, clock, audits)
    gate.check("act-1", "0000")
    gate.check("act-2", "0000")
    clock.advance(minutes=61)  # both failures age out of the window
    gate.check("act-3", "0000")
    gate.check("act-4", "0000")
    assert gate.account_locked() is False
    gate.check("act-5", "0000")
    assert gate.account_locked() is True


def test_the_lock_expires_with_the_cooldown(tmp_path):
    clock, audits = Clock(), []
    gate = _account_gate(tmp_path, clock, audits)
    for index in range(3):
        gate.check(f"act-{index}", "0000")
    assert gate.account_locked() is True
    clock.advance(minutes=31)
    assert gate.account_locked() is False
    assert gate.check_digits("act-new", PIN).verified is True


def test_account_defaults_are_five_in_an_hour_with_a_half_hour_lock():
    # The shipped defaults (also resolve_call_rules' defaults):
    # 5 failures, a rolling hour, a 30-minute cooldown.
    from mwp_voice.pin_gate import (
        DEFAULT_PIN_FAILURE_LIMIT,
        DEFAULT_PIN_FAILURE_WINDOW,
        DEFAULT_PIN_LOCKOUT_COOLDOWN,
    )
    from mwp_voice.voice_config import resolve_call_rules

    assert DEFAULT_PIN_FAILURE_LIMIT == 5
    assert DEFAULT_PIN_FAILURE_WINDOW == timedelta(hours=1)
    assert DEFAULT_PIN_LOCKOUT_COOLDOWN == timedelta(minutes=30)
    rules = resolve_call_rules(None)
    assert rules.pin_failure_limit == 5
    assert rules.pin_failure_window == timedelta(hours=1)
    assert rules.pin_lockout_cooldown == timedelta(minutes=30)
    tuned = resolve_call_rules(
        {"pin_failure_limit": 2, "pin_failure_window_minutes": 15,
         "pin_lockout_minutes": 10}
    )
    assert tuned.pin_failure_limit == 2
    assert tuned.pin_failure_window == timedelta(minutes=15)
    assert tuned.pin_lockout_cooldown == timedelta(minutes=10)


# -- conversation layers: no keypad, account lock ----------------------------------


@pytest.fixture()
def workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("CHIEF_OF_STAFF_HERMES_HOME", str(tmp_path / "standin-home"))
    with VoiceBridge.sample(tmp_path / "ws") as bridge:
        yield bridge


def _free_state(bridge, gate, **kwargs):
    return FreeCallState(bridge, owner_name="Demo Owner", pin_gate=gate, **kwargs)


def _propose(state):
    state.propose_email("john@acme.example", "Following up", "Hi John.")
    state.note_readback_delivered()
    return state.pending_readback_id


def test_free_mode_no_keypad_refuses_critical_and_points_at_the_app(workspace):
    gate = PinGate(hash_pin(PIN), audit=workspace.note_pin_audit)
    state = _free_state(workspace, gate, keypad_available=False)
    action_id = _propose(state)
    assert "in the app" in state.read_back(action_id)
    assert state.note_owner_utterance("Yes, go ahead") is None
    assert state.pin_pending_id is None
    assert workspace.action_state(action_id) == "requested"
    assert "pin_no_keypad" in _statuses(workspace, action_id)
    assert "only be approved in the app" in state.execute(action_id)


def test_free_mode_account_lock_refuses_the_pin_step(workspace):
    gate = PinGate(
        hash_pin(PIN), audit=workspace.note_pin_audit, account_limit=2
    )
    gate.check("someone-elses-item", "0000")
    gate.check("another-item", "0000")
    assert gate.account_locked() is True
    state = _free_state(workspace, gate)
    action_id = _propose(state)
    assert state.note_owner_utterance("Yes, go ahead") is None
    assert state.pin_pending_id is None
    assert workspace.action_state(action_id) == "requested"
    assert "pin_account_hold" in _statuses(workspace, action_id)
    # ...and the trip itself is on the workspace's audit record.
    assert "pin_account_locked" in _statuses(workspace, "another-item")


def test_engine_no_keypad_refuses_critical_and_points_at_the_app(workspace):
    action = workspace.seed_follow_up()
    gate = PinGate(hash_pin(PIN), audit=workspace.note_pin_audit)
    engine = ConversationEngine(
        workspace,
        assistant_name="Pal",
        business_name="Sample Co",
        owner_name="Demo Owner",
        pin_gate=gate,
        keypad_available=False,
    )
    engine.start(owner_confirmed=True)
    engine.note_readback_delivered()
    result = engine.hear("Yes, go ahead")
    assert workspace.sent == []
    assert workspace.action_state(action["id"]) == "requested"
    held = [e for e in result.events if e.kind == "held_open"]
    assert held and held[0].data["reason"] == "pin_no_keypad"
    assert "approve it in the app" in " ".join(result.say)
    assert "pin_no_keypad" in _statuses(workspace, action["id"])


def test_engine_account_lock_refuses_the_pin_step(workspace):
    action = workspace.seed_follow_up()
    gate = PinGate(
        hash_pin(PIN), audit=workspace.note_pin_audit, account_limit=2
    )
    gate.check("other-1", "0000")
    gate.check("other-2", "0000")
    engine = ConversationEngine(
        workspace,
        assistant_name="Pal",
        business_name="Sample Co",
        owner_name="Demo Owner",
        pin_gate=gate,
    )
    engine.start(owner_confirmed=True)
    engine.note_readback_delivered()
    result = engine.hear("Yes, go ahead")
    assert workspace.sent == []
    assert workspace.action_state(action["id"]) == "requested"
    held = [e for e in result.events if e.kind == "held_open"]
    assert held and held[0].data["reason"] == "pin_account_locked"
    assert "pin_account_hold" in _statuses(workspace, action["id"])


def test_free_mode_non_critical_still_approves_without_a_keypad(workspace):
    # The keypad rule is about critical items only: a low-risk item
    # keeps the plain read-back + yes flow on any call.
    import state_db

    gate = PinGate(hash_pin(PIN), audit=workspace.note_pin_audit)
    state = _free_state(workspace, gate, keypad_available=False)
    action = state_db.create_pending_action(
        workspace._config,
        "gmail.label",
        "demo",
        "jane@beta.example",
        {"to": "jane@beta.example", "subject": "Hello", "body": "Hi Jane."},
        summary="A low-risk item",
    )
    state.read_back(action["id"])
    state.note_readback_delivered()
    assert state.note_owner_utterance("Yes, go ahead") == action["id"]


# -- the two doors, aligned ----------------------------------------------------------


def test_app_door_still_approves_critical_with_no_pin_set(workspace):
    # WP40's aligned rule: no PIN anywhere = critical approvals
    # happen in the app, where the owner is signed in. The call
    # refuses (test_voice_pin.py); the app proceeds, with the gap
    # on the record.
    service = WorkspaceApiService(workspace, pin_configured=False)
    follow_up = workspace.seed_follow_up()
    status, payload = service.approve(
        follow_up["id"], {"readback_confirmed": True}
    )
    assert status == 200
    assert payload["state"] == "executed"
    assert len(workspace.sent) == 1
    assert _statuses(workspace, follow_up["id"]) == [
        "requested",
        "pin_not_configured",
        "approved",
        "executing",
        "executed",
    ]


def test_app_door_with_a_pin_set_still_demands_the_call(workspace):
    # Unchanged by WP40: with a PIN configured, the app channel
    # collects no PIN, so a critical approval is 409 pin_required.
    service = WorkspaceApiService(workspace, pin_configured=True)
    follow_up = workspace.seed_follow_up()
    status, payload = service.approve(
        follow_up["id"], {"readback_confirmed": True}
    )
    assert status == 409
    assert payload["error"] == "pin_required"
    assert workspace.sent == []


# -- the morning brief surfaces the lock --------------------------------------------


def _brief_workspace(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    (root / "company.yaml").write_text(
        "company:\n"
        '  name: "Test Co"\n'
        "  jurisdiction: US\n"
        '  incorporation_date: "2026-07-01"\n'
        '  financial_year_end: "31 Dec"\n'
        "  currency: USD\n"
        "paths:\n"
        f'  project_root: "{root}"\n'
        '  wiki_path: "./wiki"\n'
    )
    config = config_loader.load_config(root / "company.yaml")
    assert config is not None
    return root, config


def test_brief_health_surfaces_an_active_pin_lock(tmp_path, monkeypatch):
    monkeypatch.setenv("CHIEF_OF_STAFF_HERMES_HOME", str(tmp_path / "standin-home"))
    root, config = _brief_workspace(tmp_path)
    (root / "pin_account.json").write_text(
        json.dumps(
            {
                "failures": [NOW.timestamp()],
                "locked_until": NOW.timestamp() + 900,
                "alert_recorded": True,
            }
        )
    )
    lines = core_five.build_section_lines(config, root, now=NOW)
    assert "PIN approvals are locked" in lines["health"]
    import chief_of_staff

    payload = {
        "sections": {
            "system_health": {"config_loaded": True, "status": "ok"},
            "briefing": {"live": {"available": False}},
            "review_queue": {"total": 0, "by_state": {}, "by_risk": {}},
            "pipeline": chief_of_staff.collect_pipeline_panel(config),
            "bookkeeper": chief_of_staff.collect_bookkeeper_panel(config),
            "knowledge": {},
            "state": {"status": "ok"},
            "recommended_commands": [],
        }
    }
    core_five.enrich_payload(payload, config, root, now=NOW)
    health = payload["sections"]["system_health"]
    assert health["status"] == "warn"
    assert any("PIN approvals are locked" in w for w in health["warnings"])
    text = chief_of_staff.render_daily_summary(payload)
    assert "PIN approvals are locked" in text


def test_brief_health_is_quiet_without_a_lock(tmp_path, monkeypatch):
    monkeypatch.setenv("CHIEF_OF_STAFF_HERMES_HOME", str(tmp_path / "standin-home"))
    root, config = _brief_workspace(tmp_path)
    lines = core_five.build_section_lines(config, root, now=NOW)
    assert "PIN approvals are locked" not in lines["health"]
    # An expired lock is quiet too.
    (root / "pin_account.json").write_text(
        json.dumps(
            {
                "failures": [],
                "locked_until": NOW.timestamp() - 60,
                "alert_recorded": True,
            }
        )
    )
    lines = core_five.build_section_lines(config, root, now=NOW)
    assert "PIN approvals are locked" not in lines["health"]
