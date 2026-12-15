"""WP82c-4b: WorkPal calls the owner from a number that can dial out.

Pool numbers are LiveKit numbers, which take calls in but can't dial
out. A business holding one calls its owner from the calling line
(MWP_CALLING_LINE_NUMBER), never from its pool number and never from
the pilot's own line. A business added after the worker started gets
its driver at the next rescan. Fictional 555-01xx numbers only.
"""
from __future__ import annotations

import sys
from pathlib import Path

for _p in (Path(__file__).resolve().parents[1] / "voice",):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from mwp_voice.business_registry import BusinessRecord, FileBusinessRegistry  # noqa: E402
from mwp_voice.number_pool import NumberPool, pool_number_status  # noqa: E402
from mwp_voice.scheduler_driver import (  # noqa: E402
    CALLING_LINE_ENV,
    build_drivers_from_registry,
    calling_line_number,
    outbound_caller_id,
    start_new_drivers,
)
from mwp_voice.voice_config import OutboundConfig  # noqa: E402

PILOT_LINE = "+16095550100"
CALLING_LINE = "+16095550190"
POOL_NUMBER = "+16095550111"
HAND_NUMBER = "+16095550122"
PROVISIONED = OutboundConfig(trunk_id="ST_test")


def _env(tmp_path, **extra):
    env = {"MWP_SCHEDULER_DRIVER": "on", "MWP_CALLER_ID": PILOT_LINE,
           "MWP_OUTBOUND_TRUNK_ID": "ST_test", "MWP_PILOT_BUSINESS_ID": "pilot",
           "MWP_NUMBER_POOL": str(tmp_path / "pool.json")}
    env.update(extra)
    return env


def _pool(tmp_path, *numbers):
    pool = NumberPool(tmp_path / "pool.json")
    pool.add(list(numbers))
    return pool


def _record(tmp_path, bid, **kw):
    values = dict(business_id=bid, business_name=bid.title(),
                  workspace_root=str(tmp_path / bid), owner_phone="+16095550142")
    values.update(kw)
    return BusinessRecord(**values)


def test_a_pool_business_calls_from_the_calling_line(tmp_path):
    _pool(tmp_path, POOL_NUMBER)
    env = _env(tmp_path, **{CALLING_LINE_ENV: CALLING_LINE})
    rec = _record(tmp_path, "tony", number=POOL_NUMBER)
    assert outbound_caller_id(rec, env) == (CALLING_LINE, "calling_line")


def test_a_pool_business_without_a_calling_line_gets_no_driver(tmp_path):
    """Never the pool number (Telnyx doesn't own it) and never the
    pilot's line (a callback would reach the pilot's business)."""
    _pool(tmp_path, POOL_NUMBER)
    env = _env(tmp_path)
    reg = FileBusinessRegistry(tmp_path / "registry.json")
    reg.register(_record(tmp_path, "tony", number=POOL_NUMBER))
    assert outbound_caller_id(reg.by_id("tony"), env) == (None, "skip")
    assert build_drivers_from_registry(reg, env=env, outbound_config=PROVISIONED) == []


def test_the_calling_line_may_not_be_the_pilot_line(tmp_path):
    _pool(tmp_path, POOL_NUMBER)
    env = _env(tmp_path, **{CALLING_LINE_ENV: "(609) 555-0100"})
    assert calling_line_number(env) == ""
    rec = _record(tmp_path, "tony", number=POOL_NUMBER)
    assert outbound_caller_id(rec, env) == (None, "skip")


def test_an_unreadable_pool_never_lends_the_pool_number(tmp_path):
    (tmp_path / "pool.json").write_text("{not json", encoding="utf-8")
    env = _env(tmp_path)
    assert pool_number_status(POOL_NUMBER, env) == "unknown"
    rec = _record(tmp_path, "tony", number=POOL_NUMBER)
    assert outbound_caller_id(rec, env) == (None, "skip")


def test_the_pilot_and_hand_made_lines_keep_their_caller_id(tmp_path):
    _pool(tmp_path, POOL_NUMBER)
    env = _env(tmp_path, **{CALLING_LINE_ENV: CALLING_LINE})
    assert outbound_caller_id(_record(tmp_path, "pilot"), env) == (None, "trunk")
    assert outbound_caller_id(_record(tmp_path, "bella", number=HAND_NUMBER), env) == (
        HAND_NUMBER, "own")
    assert outbound_caller_id(
        _record(tmp_path, "cole", number=POOL_NUMBER, caller_id=HAND_NUMBER), env) == (
        HAND_NUMBER, "own")


def test_the_driver_dials_from_the_chosen_number(tmp_path):
    _pool(tmp_path, POOL_NUMBER)
    env = _env(tmp_path, **{CALLING_LINE_ENV: CALLING_LINE})
    reg = FileBusinessRegistry(tmp_path / "registry.json")
    reg.register(_record(tmp_path, "tony", number=POOL_NUMBER))
    reg.register(_record(tmp_path, "bella", number=HAND_NUMBER, owner_phone="+16095550143"))
    drivers = {d.business_id: d for d in
               build_drivers_from_registry(reg, env=env, outbound_config=PROVISIONED)}
    assert drivers["tony"].caller_id == CALLING_LINE
    assert drivers["bella"].caller_id == HAND_NUMBER


def test_a_business_added_later_gets_its_driver_at_the_rescan(tmp_path):
    env = _env(tmp_path)
    reg = FileBusinessRegistry(tmp_path / "registry.json")
    reg.register(_record(tmp_path, "bella", number=HAND_NUMBER))
    started: set[str] = set()
    ran: list[str] = []

    def fake_start(driver):
        ran.append(driver.business_id)
        return object()

    start_new_drivers(reg, started, env=env, start=fake_start)
    assert ran == ["bella"]
    start_new_drivers(reg, started, env=env, start=fake_start)
    assert ran == ["bella"]  # never a second driver for the same business
    reg.register(_record(tmp_path, "tony", number="+16095550133",
                         owner_phone="+16095550144"))
    start_new_drivers(reg, started, env=env, start=fake_start)
    assert ran == ["bella", "tony"]


def test_a_skipped_business_is_retried_once_the_calling_line_is_set(tmp_path):
    _pool(tmp_path, POOL_NUMBER)
    reg = FileBusinessRegistry(tmp_path / "registry.json")
    reg.register(_record(tmp_path, "tony", number=POOL_NUMBER))
    started: set[str] = set()
    ran: list[str] = []
    start = lambda d: ran.append(d.business_id)  # noqa: E731
    start_new_drivers(reg, started, env=_env(tmp_path), start=start)
    assert ran == []
    start_new_drivers(reg, started, env=_env(tmp_path, **{CALLING_LINE_ENV: CALLING_LINE}),
                      start=start)
    assert ran == ["tony"]


def test_calling_the_calling_line_back_hears_the_calling_line_message(tmp_path):
    from mwp_voice.livekit_worker import _NotInServiceAgent, unrouted_line

    env = {"MWP_CALLER_ID": PILOT_LINE, CALLING_LINE_ENV: CALLING_LINE}
    said = unrouted_line("(609) 555-0190", env)
    assert said == _NotInServiceAgent.CALLING_LINE
    assert "business number" in said and "Tony" not in said
    assert unrouted_line("+16095550177", env) == _NotInServiceAgent.LINE
    assert unrouted_line(None, env) == _NotInServiceAgent.LINE
    assert unrouted_line(CALLING_LINE, {}) == _NotInServiceAgent.LINE


def _confirmed(tmp_path, pool, reg, bid):
    """A business given its pool number the real way (reserve + confirm),
    which writes caller_id = the pool number too."""
    rec = _record(tmp_path, bid)
    reg.register(rec)
    state, number = pool.reserve(rec, reg)
    assert state == "claiming"
    return pool.confirm(reg.by_id(bid), number, reg)


def test_a_really_confirmed_pool_business_never_calls_from_its_pool_number(tmp_path):
    """Code review blocker 1: confirm() writes caller_id = the pool number."""
    pool = _pool(tmp_path, POOL_NUMBER)
    reg = FileBusinessRegistry(tmp_path / "registry.json")
    rec = _confirmed(tmp_path, pool, reg, "tony")
    assert rec.caller_id == POOL_NUMBER and rec.number == POOL_NUMBER
    env = _env(tmp_path, **{CALLING_LINE_ENV: CALLING_LINE})
    assert outbound_caller_id(rec, env) == (CALLING_LINE, "calling_line")
    assert outbound_caller_id(rec, _env(tmp_path)) == (None, "skip")


def test_a_business_with_no_number_never_borrows_the_pilot_line(tmp_path):
    """Code review blocker 2: a signup still waiting for its number, or one
    that gave it back, is not the pilot."""
    env = _env(tmp_path)
    waiting = _record(tmp_path, "tony")
    assert outbound_caller_id(waiting, env) == (None, "skip")
    assert outbound_caller_id(waiting, _env(tmp_path, **{CALLING_LINE_ENV: CALLING_LINE})) == (
        CALLING_LINE, "calling_line")
    assert outbound_caller_id(_record(tmp_path, "pilot"), env) == (None, "trunk")
    # Matched on the workspace dir too, whatever the served id says.
    own = _env(tmp_path, MWP_WORKSPACE_DIR=str(tmp_path / "tony"))
    assert outbound_caller_id(waiting, own) == (None, "trunk")


def test_a_broken_workspace_never_stops_other_drivers(tmp_path):
    env = _env(tmp_path)
    reg = FileBusinessRegistry(tmp_path / "registry.json")
    reg.register(_record(tmp_path, "pilot"))
    reg.register(_record(tmp_path, "bella", number=HAND_NUMBER, owner_phone="+16095550143"))
    opened: list[str] = []

    def bridge_for(record):
        opened.append(record.business_id)
        if record.business_id == "pilot":
            raise RuntimeError("half set up")
        return None

    ran: list[str] = []
    started: set[str] = set()
    start_new_drivers(reg, started, env=env, bridge_for=bridge_for,
                      start=lambda d: ran.append(d.business_id))
    assert ran == ["bella"]
    opened.clear()
    start_new_drivers(reg, started, env=env, bridge_for=bridge_for,
                      start=lambda d: ran.append(d.business_id))
    assert "bella" not in opened  # a running driver's workspace isn't reopened


def test_the_calling_line_never_opens_a_business_whatever_its_rule_says(tmp_path, monkeypatch):
    import json
    from types import SimpleNamespace

    from mwp_voice import livekit_worker as lw

    reg = FileBusinessRegistry(tmp_path / "registry.json")
    reg.register(_record(tmp_path, "pilot"))
    monkeypatch.setenv("MWP_CALLER_ID", PILOT_LINE)
    monkeypatch.setenv(CALLING_LINE_ENV, CALLING_LINE)
    meta = json.dumps({"business_id": "pilot"})
    dialled = [SimpleNamespace(attributes={"sip.trunkPhoneNumber": CALLING_LINE})]
    for strict in (True, False):
        assert lw._route_inbound(reg, participants=dialled, metadata=meta,
                                 caller_number="+16095550142", strict=strict) is None
    log = (tmp_path / "routing-log.jsonl")
    text = "".join(p.read_text(encoding="utf-8") for p in tmp_path.glob("*.jsonl"))
    assert "calling_line" in text and "0190" not in text


def test_every_outbound_call_for_a_business_uses_its_honest_number(tmp_path, monkeypatch):
    """dial.py and the urgent path pass no caller ID; the business's own
    rule still applies, and a business with none is refused before dialling."""
    import asyncio

    from mwp_voice import livekit_worker as lw

    pool = _pool(tmp_path, POOL_NUMBER)
    reg = FileBusinessRegistry(tmp_path / "registry.json")
    _confirmed(tmp_path, pool, reg, "tony")
    for k, v in _env(tmp_path).items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv(CALLING_LINE_ENV, raising=False)
    monkeypatch.setattr(lw, "_business_registry", lambda: reg)
    with __import__("pytest").raises(lw.OutboundRefused):
        asyncio.run(lw.place_outbound_call_async(
            "+16095550142", config=PROVISIONED, business_id="tony"))


def test_missing_business_id_settings_never_make_a_signup_the_pilot(tmp_path):
    """Code review re-check: with multi-business or the pool on and neither
    MWP_PILOT_BUSINESS_ID nor MWP_WORKSPACE_DIR set, nobody is the pilot."""
    waiting = _record(tmp_path, "tony")
    bare = {"MWP_CALLER_ID": PILOT_LINE}
    assert outbound_caller_id(waiting, {**bare, "MWP_MULTI_BUSINESS": "1"}) == (None, "skip")
    assert outbound_caller_id(
        waiting, {**bare, "MWP_NUMBER_POOL": str(tmp_path / "pool.json")}) == (None, "skip")
    # A one-business deployment keeps its old behaviour.
    assert outbound_caller_id(waiting, bare) == (None, "trunk")
