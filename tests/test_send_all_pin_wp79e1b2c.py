"""WP79e-1b-2c (1 of 2): the app's Send all charges a wrong PIN to every draft."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "voice", ROOT / "shared" / "scripts", Path(__file__).resolve().parent):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from mwp_voice import pin_gate as pg  # noqa: E402
from mwp_voice.pin_gate import (  # noqa: E402
    JsonFilePinAccountStore,
    JsonFilePinAttemptStore,
    PinGate,
    hash_pin,
)
from mwp_voice.workspace_api import WorkspaceApiService  # noqa: E402
from test_routines_wp79e1 import ON, FakeBridge, ran_once  # noqa: E402

PIN = "135790"
PIN_HASH = hash_pin(PIN)
WRONG = "000000"


# -- Part B: the app's Send all ---------------------------------------------------------


class RealGateBridge(FakeBridge):
    """The routines fake bridge, judging PINs with the real gate on real files."""

    def __init__(self, root):
        super().__init__(root)
        self.audits = []
        self.clock = 1_700_000_000.0

    def make_pin_gate(self, stored_hash):
        return PinGate(
            stored_hash,
            audit=lambda a, s, d: self.audits.append((a, s, d)),
            store=JsonFilePinAttemptStore(self.root / pg.ATTEMPTS_NAME),
            account_store=JsonFilePinAccountStore(self.root / pg.ACCOUNT_NAME),
            now_fn=lambda: self.clock,
        )


def _send_all(tmp_path):
    bridge = RealGateBridge(tmp_path)
    svc = WorkspaceApiService(bridge, pin_configured=True, pin_hash=PIN_HASH, env=ON)
    _r, run_id = ran_once(tmp_path, bridge, ids=("a1", "a2"))
    return svc, bridge, {"run_id": run_id, "ids": ["a1", "a2"], "readback_confirmed": True}


def _attempts(bridge):
    return JsonFilePinAttemptStore(bridge.root / pg.ATTEMPTS_NAME).load()


def test_a_wrong_pin_counts_against_every_draft_not_just_the_first(tmp_path):
    svc, bridge, ask = _send_all(tmp_path)
    status, body = svc.approve_run({**ask, "pin": WRONG})
    assert (status, body) == (409, {"error": "pin_incorrect", "attempts_left": 2, "count": 2})
    assert _attempts(bridge) == {"a1": 1, "a2": 1}
    # Approving the second one alone does not buy it fresh tries.
    check = bridge.make_pin_gate(PIN_HASH).check_digits("a2", WRONG)
    assert check.attempts_left == 1
    assert bridge.confirmed == []


def test_three_wrong_pins_hold_every_draft(tmp_path):
    svc, bridge, ask = _send_all(tmp_path)
    for _ in range(2):
        assert svc.approve_run({**ask, "pin": WRONG})[1]["error"] == "pin_incorrect"
    status, body = svc.approve_run({**ask, "pin": WRONG})
    assert (status, body) == (409, {"error": "pin_locked", "scope": "item", "count": 2})
    gate = bridge.make_pin_gate(PIN_HASH)
    assert gate.is_locked("a1") and gate.is_locked("a2")
    # The right PIN afterwards still sends nothing.
    assert svc.approve_run({**ask, "pin": PIN})[1] == {"error": "pin_locked", "scope": "item",
                                                       "count": 2}
    assert bridge.confirmed == []


def test_one_draft_near_its_limit_holds_the_batch(tmp_path):
    svc, bridge, ask = _send_all(tmp_path)
    gate = bridge.make_pin_gate(PIN_HASH)
    gate.check_digits("a2", WRONG)
    gate.check_digits("a2", WRONG)                      # a2 at 2, a1 at 0
    status, body = svc.approve_run({**ask, "pin": WRONG})
    assert (status, body["error"], body.get("scope")) == (409, "pin_locked", "item")
    assert _attempts(bridge) == {"a1": 1, "a2": 3}
    # The next try is refused before any judging, and nothing is charged.
    assert svc.approve_run({**ask, "pin": WRONG})[1] == {"error": "pin_locked", "scope": "item",
                                                         "count": 2}
    assert _attempts(bridge) == {"a1": 1, "a2": 3}
    assert bridge.confirmed == []


def test_the_right_pin_clears_every_draft_and_sends(tmp_path):
    svc, bridge, ask = _send_all(tmp_path)
    svc.approve_run({**ask, "pin": WRONG})
    status, body = svc.approve_run({**ask, "pin": PIN})
    assert status == 200 and body["sent"] == 2
    assert sorted(bridge.confirmed) == ["a1", "a2"]
    assert _attempts(bridge) == {}


def test_no_pin_yet_asks_for_it_on_every_draft(tmp_path):
    svc, bridge, ask = _send_all(tmp_path)
    assert svc.approve_run(ask)[1] == {"error": "pin_required"}
    asked = sorted(a for a, s, _d in bridge.audits if s == "pin_requested")
    assert asked == ["a1", "a2"] and _attempts(bridge) == {}


def test_a_held_draft_is_refused_before_judging(tmp_path):
    svc, bridge, ask = _send_all(tmp_path)
    gate = bridge.make_pin_gate(PIN_HASH)
    for _ in range(3):
        gate.check_digits("a2", WRONG)
    assert svc.approve_run({**ask, "pin": PIN})[1] == {"error": "pin_locked", "scope": "item",
                                                       "count": 2}
    assert _attempts(bridge) == {"a2": 3}               # a1 never charged
    assert ("a2", "pin_hold") in [(a, s) for a, s, _d in bridge.audits]
    assert bridge.confirmed == []


def test_an_unreadable_record_refuses_with_the_store_scope(tmp_path):
    svc, bridge, ask = _send_all(tmp_path)
    (tmp_path / pg.ATTEMPTS_NAME).write_text("{not json", encoding="utf-8")
    assert svc.approve_run({**ask, "pin": PIN})[1] == {"error": "pin_locked", "scope": "store"}
    assert bridge.confirmed == []


@pytest.mark.parametrize("pin", ["", "12a4", 1357.9])
def test_a_non_digit_entry_is_one_charged_failure(tmp_path, pin):
    svc, bridge, ask = _send_all(tmp_path)
    assert svc.approve_run({**ask, "pin": pin})[1]["error"] == "pin_incorrect"
    assert _attempts(bridge) == {"a1": 1, "a2": 1}


def test_the_audit_says_in_the_app(tmp_path):
    svc, bridge, ask = _send_all(tmp_path)
    svc.approve_run({**ask, "pin": WRONG})
    svc.approve_run({**ask, "pin": PIN})
    details = [d for _a, s, d in bridge.audits if s in ("pin_failed", "pin_verified")]
    assert details and all("in the app" in d for d in details)
    assert not any("on the call" in d for d in details)


def test_the_call_batch_audit_still_says_on_the_call(tmp_path):
    bridge = RealGateBridge(tmp_path)
    bridge.make_pin_gate(PIN_HASH).check_batch(["a1"], PIN)
    assert [d for _a, s, d in bridge.audits if s == "pin_verified"] == [
        "PIN matched on the call, for a batch of 1"]


def test_the_batch_box_words_every_draft(tmp_path):
    html = (ROOT / "ui" / "app" / "index.html").read_text(encoding="utf-8")
    assert "these are on hold" not in html
    assert "' on hold. Nothing was sent. Reject '" in html
    assert "' tries left.'" in html and "One more wrong try puts '" in html
    assert "var held = typeof b.count === 'number'" in html


def test_the_count_is_the_pin_guarded_drafts_only(tmp_path):
    svc, bridge, ask = _send_all(tmp_path)
    bridge.risk = {"a1": "high", "a2": "low"}
    body = svc.approve_run({**ask, "pin": WRONG})[1]
    assert body["count"] == 1 and _attempts(bridge) == {"a1": 1}
