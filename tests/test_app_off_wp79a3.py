"""WP79a-3: one app switched off for everyone on a service, reads and changes alike.

Covers: an app is on only with the apps flag and its own auth config id
(a malformed id is off, logged by name only); while off, no Composio call
is made for it (reads, the brief, stage names, write planning, an approved
change), other apps carry on, the owner stays connected and can still
disconnect; the call, the brief, the refusal and Settings say WorkPal paused
it (the owner's own switch keeps its own words); setting the variable again
brings everything back with no reconnect; and the pre-deploy check lists
apps by name only.
"""
from __future__ import annotations

import json
import logging
import sys
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "tests", ROOT / "shared" / "scripts", ROOT / "voice"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import app_switches  # noqa: E402
import composio_apps as ca  # noqa: E402
import composio_reads as cr  # noqa: E402
import composio_writes as cw  # noqa: E402
from test_composio_writes_wp79b import (  # noqa: E402,F401 - shared fixtures
    _connect, _item, _yes, call, fake)

OFF = "HubSpot is paused by WorkPal while we fix a problem."
TODAY = date(2026, 12, 4)


def _off(monkeypatch, app="HUBSPOT"):
    monkeypatch.delenv(f"MWP_COMPOSIO_AUTH_{app}", raising=False)


# -- the switch -------------------------------------------------------------------------------


def test_an_app_is_on_only_with_the_flag_and_its_own_valid_id(caplog):
    hub = ca.APPS["hubspot"]
    assert ca.app_on(hub, {ca.FLAG: "1", hub.auth_env: "ac_hubspot01"})
    assert not ca.app_on(hub, {ca.FLAG: "1"})
    assert not ca.app_on(hub, {hub.auth_env: "ac_hubspot01"})          # the flag still rules all
    ca._BAD_ID_LOGGED.discard(hub.auth_env)
    with caplog.at_level(logging.WARNING):
        assert not ca.app_on(hub, {ca.FLAG: "1", hub.auth_env: "ac hub/secret!"})
        ca.app_on(hub, {ca.FLAG: "1", hub.auth_env: "ac hub/secret!"})
    said = [r.getMessage() for r in caplog.records if "not a valid id" in r.getMessage()]
    assert said == ["connected apps: MWP_COMPOSIO_AUTH_HUBSPOT is set but not a valid id, "
                    "so HubSpot is off"]                              # once, and never the value
    # The web holds no API key: the switch must not need it.
    assert ca.app_on(hub, {ca.FLAG: "1", hub.auth_env: "ac_hubspot01"}) and not ca.available(
        hub, {ca.FLAG: "1", hub.auth_env: "ac_hubspot01"})


# -- reads ------------------------------------------------------------------------------------


def test_a_paused_app_is_never_called_and_the_others_carry_on(call, monkeypatch):
    bridge, _state, fake = call
    _off(monkeypatch)
    fake.calls.clear()
    with pytest.raises(cr.ReadFailed, match="app_off"):
        cr.run(bridge.root, "hubspot.deals", today=TODAY)
    assert cr.stage_names(bridge.root) == {}
    assert cr.hubspot_brief_line(bridge.root, today=TODAY) == (
        None, OFF + " Nothing for you to do; it comes back on its own.")
    assert fake.executed() == []
    # QuickBooks is untouched.
    _read, answer = cr.run(bridge.root, "quickbooks.owed", today=TODAY)
    assert answer and [c["slug"] for c in fake.executed()] == ["QUICKBOOKS_QUERY_INVOICES"]


def test_the_call_is_told_it_is_paused_not_disconnected(call, monkeypatch):
    from mwp_voice import app_reads

    class Hub:
        def enabled(self):
            return False

    bridge, _state, _fake = call
    _off(monkeypatch)
    text = app_reads.lookup_text(Hub(), bridge.root, "app:hubspot.deals", today=TODAY)
    assert text.startswith("HubSpot is paused by WorkPal while we fix a problem on our side.")
    assert "Do not tell them to reconnect" in text and "support@jobos.us" in text
    assert "isn't connected" not in text


# -- changes ----------------------------------------------------------------------------------


def test_a_paused_app_offers_and_plans_no_change(call, monkeypatch):
    bridge, state, fake = call
    _off(monkeypatch)
    assert not cw.type_on(cw.DEAL_UPDATE, root=bridge.root)
    assert not any(t.startswith("hubspot.") for t in cw.offered(bridge.root))
    assert "outlook.draft" in cw.offered(bridge.root)                   # others carry on
    fake.calls.clear()
    with pytest.raises(cw.WriteRefused, match=OFF):
        cw.plan_deal_update(bridge.root, "acme refit", stage="Closed won", today=TODAY)
    # Switched off between the check and the call: refused before Composio, nothing sent.
    with pytest.raises(cw.WriteRefused, match=OFF):
        cw._client(bridge.root, "hubspot", None, None)
    assert fake.executed() == []


def test_the_quickbooks_brief_says_paused_in_the_app_only(call, monkeypatch):
    bridge, _state, fake = call
    _off(monkeypatch, "QUICKBOOKS")
    fake.calls.clear()
    assert cr.brief_line(bridge.root, today=TODAY) == (
        None, "QuickBooks is paused by WorkPal while we fix a problem. Nothing for you to do; "
        "it comes back on its own.")
    assert fake.executed() == []


def test_an_approved_change_is_refused_before_the_claim_and_runs_once_back_on(call, monkeypatch):
    bridge, state, fake = call
    state.propose_deal_update("acme refit", stage="Closed won")
    action_id = state.pending_readback_id
    _yes(bridge, state, action_id)
    _off(monkeypatch)
    outcome = bridge.execute(action_id)
    assert outcome.message.startswith(OFF)
    assert fake.executed("HUBSPOT_UPDATE_DEAL") == []
    assert bridge.action_state(action_id) == "approved"                 # nothing ran, not claimed
    # WorkPal's narrower writes switch keeps its own words, so the two differ.
    monkeypatch.setenv("MWP_COMPOSIO_AUTH_HUBSPOT", "ac_hubspot01")
    monkeypatch.setenv(cw.FLAG, "outlook")
    assert bridge.execute(action_id).message.startswith(
        "Changes in HubSpot are switched off right now.")
    # Back on: the same approval runs.
    monkeypatch.setenv(cw.FLAG, "outlook,hubspot,quickbooks")
    assert state.execute(action_id).endswith("Done. Acme refit is now Closed won in HubSpot.")
    assert len(fake.executed("HUBSPOT_UPDATE_DEAL")) == 1


def test_setting_it_again_brings_everything_back_with_no_reconnect(call, monkeypatch):
    bridge, state, fake = call
    record = ca.read_record(bridge.root, ca.APPS["hubspot"])
    _off(monkeypatch)
    assert ca.status(bridge.root)["apps"]["hubspot"]["paused"] is True
    monkeypatch.setenv("MWP_COMPOSIO_AUTH_HUBSPOT", "ac_hubspot01")
    assert ca.read_record(bridge.root, ca.APPS["hubspot"]) == record
    assert ca.status(bridge.root)["apps"]["hubspot"]["paused"] is False
    _read, text = cr.run(bridge.root, "hubspot.deals", today=TODAY)
    assert "Acme refit" in text


# -- Settings ---------------------------------------------------------------------------------


def test_settings_shows_paused_and_disconnect_still_works(call, monkeypatch):
    bridge, _state, _fake = call
    _off(monkeypatch)
    apps = ca.status(bridge.root)["apps"]
    assert apps["hubspot"]["connected"] and apps["hubspot"]["paused"]
    assert apps["hubspot"]["writes"] is False
    assert not apps["outlook"]["paused"]
    assert ca.remove_connection(bridge.root, "hubspot") == {"removed": True, "app": "hubspot"}


def test_the_settings_note_says_who_paused_it():
    app = (ROOT / "ui" / "app" / "index.html").read_text(encoding="utf-8")
    i = app.index("if (s.paused){")
    block = app[i:i + 900]
    assert ("' is paused by WorkPal while we fix a problem, so your brief skips it for now. "
            "Your connection is kept and comes back on by itself. Questions? Email '") in block
    assert "mail.href = 'mailto:support@jobos.us" in block
    assert "btn.setAttribute('aria-describedby', note.id)" in block
    assert "reads nothing from" not in app           # the Google note says the same now


# -- the check before a deploy ----------------------------------------------------------------


def test_the_check_lists_connected_apps_that_are_off_by_name_only(call, monkeypatch, capsys):
    bridge, _state, _fake = call
    assert app_switches.check_apps_on([("biz-1", bridge.root)])["variables_to_set"] == []
    _off(monkeypatch)
    monkeypatch.setenv("MWP_COMPOSIO_AUTH_QUICKBOOKS", "not an id!")
    assert app_switches.main(["check-apps-on", "--root", str(bridge.root)]) == 1
    text = capsys.readouterr().out
    out = json.loads(text)
    assert out["variables_to_set"] == ["MWP_COMPOSIO_AUTH_HUBSPOT", "MWP_COMPOSIO_AUTH_QUICKBOOKS"]
    assert out["businesses"] == [{"business_id": "default",
                                  "off_but_connected": ["quickbooks", "hubspot"]}]
    for secret in ("ca_hubspot01", "ac_", "not an id", "biz-1"):
        assert secret not in text
    # With the apps flag off, the flag is the one thing to set.
    monkeypatch.delenv(ca.FLAG)
    assert app_switches.check_apps_on([("biz-1", bridge.root)])["variables_to_set"] == [ca.FLAG]
