"""WP79e-1b-2b: the PIN attempt record fails closed.

A store file that can't be read, or holds anything but the exact shape,
pauses every PIN approval (call, app, batch, PIN change) until the owner
resets the PIN after signing in again. So does a missing file once the
record is sealed. Nothing is written over a bad record. Real file stores
and the real gate throughout; the app door through the real service.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "shared" / "scripts", ROOT / "skills" / "daily-briefing" / "scripts",
           ROOT / "voice"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from mwp_voice import batch_call as bc  # noqa: E402
from mwp_voice import core_five  # noqa: E402
from mwp_voice import pin_gate as pg  # noqa: E402
from mwp_voice.foundation_bridge import VoiceBridge  # noqa: E402
from mwp_voice.pin_gate import (  # noqa: E402
    JsonFilePinAccountStore,
    JsonFilePinAttemptStore,
    PinGate,
    hash_pin,
)
from mwp_voice.workspace_api import WorkspaceApiService  # noqa: E402

PIN = "135790"
PIN_HASH = hash_pin(PIN)
WRONG = "000000"
OK = {"readback_confirmed": True}


class Clock:
    def __init__(self):
        self.t = 1_700_000_000.0

    def __call__(self):
        return self.t


def _gate(root, audits=None, clock=None):
    return PinGate(
        PIN_HASH,
        audit=(lambda a, s, d: audits.append((a, s))) if audits is not None else None,
        store=JsonFilePinAttemptStore(root / pg.ATTEMPTS_NAME),
        account_store=JsonFilePinAccountStore(root / pg.ACCOUNT_NAME),
        now_fn=clock or Clock(),
    )


def _held_unreadable(check):
    return (check.verified, check.held, check.account_locked, check.store_unreadable) == (
        False, True, True, True)


# -- what counts as unreadable ------------------------------------------------------


@pytest.mark.parametrize("name,text", [
    (pg.ATTEMPTS_NAME, "{not json"),
    (pg.ATTEMPTS_NAME, "[1, 2]"),
    (pg.ATTEMPTS_NAME, '{"a": -100}'),               # 103 guesses before
    (pg.ATTEMPTS_NAME, '{"a": true}'),
    (pg.ATTEMPTS_NAME, '{"a": 1.5}'),
    (pg.ATTEMPTS_NAME, '{"a": "2"}'),
    (pg.ACCOUNT_NAME, '{"failures": [NaN], "locked_until": null}'),
    (pg.ACCOUNT_NAME, '{"failures": [], "locked_until": NaN}'),   # lifted the lock before
    (pg.ACCOUNT_NAME, '{"failures": [], "locked_until": Infinity}'),
    (pg.ACCOUNT_NAME, '{"failures": [], "locked_until": 1e999}'),
    (pg.ACCOUNT_NAME, '{"locked_until": null}'),                  # failures missing
    (pg.ACCOUNT_NAME, '{"failures": "x", "locked_until": null}'),
    (pg.ACCOUNT_NAME, '{"failures": [], "locked_until": "soon"}'),
    (pg.ACCOUNT_NAME, ""),
])
def test_bad_files_are_unreadable_and_nothing_is_judged(tmp_path, name, text):
    (tmp_path / name).write_text(text, encoding="utf-8")
    audits = []
    gate = _gate(tmp_path, audits)                     # never raises at setup
    assert gate.store_unreadable and gate.account_locked()
    assert _held_unreadable(gate.check_digits("act-1", PIN))     # even the right PIN
    assert _held_unreadable(gate.check_batch(["act-1", "act-2"], PIN))
    assert _held_unreadable(gate.check_for_change(PIN))
    assert gate.batch_held(["act-1"]) == "act-1"
    assert [s for _a, s in audits].count("pin_store_unreadable") == 1
    assert (tmp_path / name).read_text(encoding="utf-8") == text      # never written over
    assert not (tmp_path / pg.SEAL_NAME).exists()


def test_a_valid_record_still_works(tmp_path):
    (tmp_path / pg.ACCOUNT_NAME).write_text(
        '{"failures": [], "locked_until": null, "extra": 1}', encoding="utf-8")
    (tmp_path / pg.ATTEMPTS_NAME).write_text('{"act-1": 2}', encoding="utf-8")
    gate = _gate(tmp_path)
    assert not gate.store_unreadable
    assert gate.check_digits("act-1", PIN).verified


def test_missing_files_are_clean_until_sealed_then_unreadable(tmp_path):
    # Today's workspaces: no seal, often only one file. Clean.
    (tmp_path / pg.ACCOUNT_NAME).write_text('{"failures": [], "locked_until": null}',
                                            encoding="utf-8")
    gate = _gate(tmp_path)
    assert not gate.store_unreadable
    # The first save writes both files and the seal.
    assert gate.check_digits("act-1", WRONG).attempts_left == 2
    for name in (pg.ATTEMPTS_NAME, pg.ACCOUNT_NAME, pg.SEAL_NAME):
        assert (tmp_path / name).exists(), name
    # Sealed: a missing file is unreadable, whichever it is.
    for name in (pg.ATTEMPTS_NAME, pg.ACCOUNT_NAME):
        saved = (tmp_path / name).read_text(encoding="utf-8")
        (tmp_path / name).unlink()
        assert _held_unreadable(_gate(tmp_path).check_digits("act-1", PIN)), name
        (tmp_path / name).write_text(saved, encoding="utf-8")
    assert not _gate(tmp_path).store_unreadable
    # A seal that isn't a seal is unreadable too.
    (tmp_path / pg.SEAL_NAME).write_text("{}", encoding="utf-8")
    assert _gate(tmp_path).store_unreadable


def test_a_new_workspace_starts_clean(tmp_path):
    gate = _gate(tmp_path)
    assert not gate.store_unreadable and not gate.account_locked()
    assert gate.check_digits("act-1", PIN).verified


# -- a gate built before the damage never heals it ----------------------------------


def test_a_stale_gate_never_writes_over_a_bad_record(tmp_path):
    gate = _gate(tmp_path)
    gate.check_digits("act-1", WRONG)                  # files + seal exist
    (tmp_path / pg.ATTEMPTS_NAME).write_text("{torn", encoding="utf-8")
    gate.clear("act-1")                                # handled in the queue
    assert (tmp_path / pg.ATTEMPTS_NAME).read_text(encoding="utf-8") == "{torn"
    assert _held_unreadable(gate.check_digits("act-2", PIN))
    assert (tmp_path / pg.ATTEMPTS_NAME).read_text(encoding="utf-8") == "{torn"


def test_an_expired_lock_never_clears_over_a_bad_record(tmp_path):
    clock = Clock()
    gate = PinGate(PIN_HASH, store=JsonFilePinAttemptStore(tmp_path / pg.ATTEMPTS_NAME),
                   account_store=JsonFilePinAccountStore(tmp_path / pg.ACCOUNT_NAME),
                   account_limit=1, now_fn=clock)
    gate.check_digits("act-1", WRONG)
    assert gate.account_locked()
    (tmp_path / pg.ACCOUNT_NAME).write_text("garbage", encoding="utf-8")
    clock.t += 60 * 60                                 # the cooldown is over
    assert gate.account_locked() is True               # re-read: unreadable, still paused
    assert (tmp_path / pg.ACCOUNT_NAME).read_text(encoding="utf-8") == "garbage"


def test_clear_no_longer_undoes_failures_another_gate_recorded(tmp_path):
    first, second = _gate(tmp_path), _gate(tmp_path)
    first.check_digits("act-1", WRONG)
    second.check_digits("act-2", WRONG)
    second.check_digits("act-2", WRONG)
    first.clear("act-1")                               # first's memory never saw act-2
    assert _gate(tmp_path).attempts_for("act-2") == 2


# -- the way back: the owner's reset after signing in again --------------------------


def test_reset_replaces_only_the_unreadable_file_and_keeps_good_holds(tmp_path):
    audits = []
    gate = _gate(tmp_path, audits)
    for _ in range(3):
        gate.check_digits("held-1", WRONG)             # held-1 is held
    (tmp_path / pg.ACCOUNT_NAME).write_text("garbage", encoding="utf-8")
    gate = _gate(tmp_path, audits)
    assert gate.store_unreadable
    gate.reset_after_reauth()
    assert not gate.store_unreadable
    assert "pin_store_reset" in [s for _a, s in audits]
    assert gate.attempts_for("held-1") == 3            # the readable attempts file kept its hold
    assert gate.check_digits("held-1", PIN).held
    assert gate.check_digits("other", PIN).verified
    assert json.loads((tmp_path / pg.ACCOUNT_NAME).read_text())["failures"] == []


def test_reset_with_an_unreadable_attempts_file_starts_it_empty(tmp_path):
    gate = _gate(tmp_path)
    gate.check_digits("act-1", WRONG)
    (tmp_path / pg.ATTEMPTS_NAME).write_text("{torn", encoding="utf-8")
    (tmp_path / pg.SEAL_NAME).write_text("not a seal", encoding="utf-8")
    gate = _gate(tmp_path)
    gate.reset_after_reauth()
    assert json.loads((tmp_path / pg.ATTEMPTS_NAME).read_text()) == {}
    assert json.loads((tmp_path / pg.SEAL_NAME).read_text())["v"] == 1
    assert _gate(tmp_path).check_digits("act-1", PIN).verified


# -- the doors: app, PIN change, brief, call words ----------------------------------


@pytest.fixture()
def bridge(tmp_path, monkeypatch):
    monkeypatch.setenv("CHIEF_OF_STAFF_HERMES_HOME", str(tmp_path / "standin-home"))
    with VoiceBridge.sample(tmp_path / "ws") as br:
        def make(stored_hash):
            return PinGate(stored_hash, audit=br.note_pin_audit,
                           store=JsonFilePinAttemptStore(tmp_path / pg.ATTEMPTS_NAME),
                           account_store=JsonFilePinAccountStore(tmp_path / pg.ACCOUNT_NAME))

        monkeypatch.setattr(br, "make_pin_gate", make)
        yield br


def test_the_app_refuses_a_critical_approval_with_its_own_scope(bridge, tmp_path):
    service = WorkspaceApiService(bridge, pin_hash=PIN_HASH, env={})
    item = bridge.seed_follow_up()
    (tmp_path / pg.ATTEMPTS_NAME).write_text("{torn", encoding="utf-8")
    status, payload = service.approve(item["id"], {**OK, "pin": PIN})
    assert (status, payload["error"], payload["scope"]) == (409, "pin_locked", "store")
    assert bridge.sent == [] and bridge.action_state(item["id"]) == "requested"


def test_the_morning_brief_says_paused_and_never_healthy(tmp_path):
    from datetime import datetime, timezone

    now = datetime(2026, 12, 21, 14, 0, tzinfo=timezone.utc)
    assert core_five._pin_store_state(tmp_path, now) == "ok"
    (tmp_path / pg.ACCOUNT_NAME).write_text('{"failures": [], "locked_until": NaN}',
                                            encoding="utf-8")
    assert core_five._pin_store_state(tmp_path, now) == "unreadable"
    assert core_five._pin_lock_active(tmp_path, now) is True
    assert pg.account_lock_active(tmp_path / pg.ACCOUNT_NAME) is True


def test_paused_words_never_promise_it_clears_on_its_own():
    for line in (pg.STORE_PAUSED_CALL, pg.STORE_PAUSED_BATCH, pg.STORE_PAUSED_TOOL,
                 pg.STORE_PAUSED_BRIEF, pg.STORE_PAUSED_PANEL, bc.STORE_PAUSED):
        low = line.lower()
        assert "on its own" not in low and "30 minutes" not in low and "for a while" not in low
        assert "reset" in low or "forgot your pin" in low     # the way back is named
    page = (ROOT / "ui" / "app" / "index.html").read_text(encoding="utf-8")
    assert "pin_locked_store:" in page and "res.data.scope === 'store'" in page
    assert "b.scope === 'store'" in page
    src = (ROOT / "web_auth.py").read_text(encoding="utf-8")
    assert 'result.get("scope") == "store"' in src


def test_a_bad_seal_alone_never_wipes_good_holds(tmp_path):
    gate = _gate(tmp_path)
    for _ in range(3):
        gate.check_digits("held-1", WRONG)
    (tmp_path / pg.SEAL_NAME).write_text("{}", encoding="utf-8")
    gate = _gate(tmp_path)
    assert gate.store_unreadable
    assert gate.reset_after_reauth() is True
    assert gate.attempts_for("held-1") == 3 and gate.check_digits("held-1", PIN).held
    assert json.loads((tmp_path / pg.SEAL_NAME).read_text())["v"] == 1
    (tmp_path / pg.SEAL_NAME).write_text('{"v": true}', encoding="utf-8")
    assert _gate(tmp_path).store_unreadable                       # a bool is not a seal


def test_a_reset_that_cant_write_says_so_and_never_crashes(tmp_path, monkeypatch):
    audits = []
    (tmp_path / pg.ACCOUNT_NAME).write_text("garbage", encoding="utf-8")
    gate = _gate(tmp_path, audits)

    def boom(*_a, **_k):
        raise PermissionError("read-only volume")

    monkeypatch.setattr(pg, "_write_atomic", boom)
    assert gate.reset_after_reauth() is False
    assert gate.store_unreadable
    assert "pin_store_reset_failed" in [s for _a, s in audits]


def test_a_second_breakage_goes_on_the_record_again(tmp_path):
    audits = []
    gate = _gate(tmp_path, audits)
    gate.check_digits("act-1", WRONG)
    saved = (tmp_path / pg.ATTEMPTS_NAME).read_text(encoding="utf-8")
    (tmp_path / pg.ATTEMPTS_NAME).write_text("x", encoding="utf-8")
    gate.check_digits("act-1", PIN)
    (tmp_path / pg.ATTEMPTS_NAME).write_text(saved, encoding="utf-8")   # an operator repairs it
    assert not gate.check_digits("act-2", WRONG).store_unreadable
    (tmp_path / pg.ATTEMPTS_NAME).write_text("x", encoding="utf-8")
    gate.check_digits("act-1", PIN)
    assert [s for _a, s in audits].count("pin_store_unreadable") == 2


def test_the_spoken_brief_uses_the_paused_words(tmp_path):
    src = (ROOT / "voice" / "mwp_voice" / "owner_brief.py").read_text(encoding="utf-8")
    at = src.index("pin_state = _contained(lambda: core_five._pin_store_state(root, now)")
    block = src[at:at + 700]
    assert block.index("STORE_PAUSED_SPOKEN") < block.index("The lock clears on its own.")
    assert "on its own" not in pg.STORE_PAUSED_SPOKEN and "Forgot your PIN" in pg.STORE_PAUSED_SPOKEN


# -- a real call through an unreadable record ---------------------------------------------


def test_a_real_call_refuses_a_critical_item_with_the_paused_words(bridge, tmp_path):
    from mwp_voice.free_conversation import FreeCallState

    item = bridge.seed_follow_up()
    (tmp_path / pg.ATTEMPTS_NAME).write_text("{torn", encoding="utf-8")
    state = FreeCallState(bridge, owner_name="Demo Owner", pin_gate=bridge.make_pin_gate(PIN_HASH))
    out = state.read_back(item["id"])
    assert out == pg.STORE_PAUSED_TOOL.format(id=item["id"])
    assert "on its own" not in state.execute(item["id"])
    assert bridge.sent == [] and bridge.action_state(item["id"]) == "requested"


def test_a_call_whose_record_breaks_mid_pin_hears_the_paused_line(bridge, tmp_path):
    from mwp_voice.free_conversation import FreeCallState

    item = bridge.seed_follow_up()
    gate = bridge.make_pin_gate(PIN_HASH)
    gate.check_digits("warm-up", WRONG)                              # files + seal exist
    state = FreeCallState(bridge, owner_name="Demo Owner", pin_gate=gate)
    text = state.read_back(item["id"])
    assert text.startswith("Read this back")
    (tmp_path / pg.ACCOUNT_NAME).write_text("garbage", encoding="utf-8")
    check = gate.check_digits(item["id"], PIN)                       # the keypad entry
    assert _held_unreadable(check)
    assert bridge.sent == []


def test_every_call_door_picks_the_paused_words_first():
    conv = (ROOT / "voice" / "mwp_voice" / "conversation.py").read_text(encoding="utf-8")
    free = (ROOT / "voice" / "mwp_voice" / "free_conversation.py").read_text(encoding="utf-8")
    assert conv.count("STORE_PAUSED_CALL") >= 3              # import + both doors
    assert free.count("STORE_PAUSED_TOOL.format(id=action_id)") == 2
    assert free.count("bc.STORE_PAUSED") == 3
    assert free.count("gate.record_store_hold(action_id)") == 1
