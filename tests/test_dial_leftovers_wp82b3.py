"""WP82b-3: two small call leftovers (owner rule 2026-12-14: one number per
business; keep it simple).

1. ``dial.py --business-id``: a manual call can name its business, so an
   owner whose mobile serves two businesses can still be rung by hand.
2. A scheduled call refused before dialling (nothing rang) is logged once a
   day per call kind as ``dial_refused``, never as ``dial_failed`` every
   window.

Fictional numbers only (555-01xx).
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "shared" / "scripts", ROOT / "voice", ROOT / "tests"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from mwp_voice import dial  # noqa: E402
from mwp_voice.business_registry import OutboundRefused  # noqa: E402
from test_voice_driver import FakeBridge, _at, _driver  # noqa: E402

PHONE = "+16095550142"
BIZ = "biz_" + "b" * 32


def test_dial_names_the_business_when_asked(monkeypatch, capsys):
    seen = {}

    def fake(to, *, reason="", business_id="(not passed)"):
        seen.update(to=to, reason=reason, business_id=business_id)
        return {"to": to, "room": "r1", "participant_id": "p1", "sip_call_id": "s1"}

    monkeypatch.setattr(dial, "place_outbound_call", fake)
    assert dial.main([PHONE, "--business-id", BIZ, "--reason", "test"]) == 0
    assert seen == {"to": PHONE, "reason": "test", "business_id": BIZ}
    assert dial.main([PHONE]) == 0
    assert seen["business_id"] == "(not passed)"  # exactly as before without it
    assert dial.main([PHONE, "--business-id", "  "]) == 0
    assert seen["business_id"] == "(not passed)"  # a blank id is no id


def test_a_refused_manual_dial_says_why_without_a_trace(monkeypatch, capsys):
    def refused(to, *, reason="", business_id=None):
        raise OutboundRefused("outbound call refused before dialling: this phone belongs "
                              "to more than one business; name the business")

    monkeypatch.setattr(dial, "place_outbound_call", refused)
    assert dial.main([PHONE]) == 2
    err = capsys.readouterr().err
    assert "name the business" in err and "Traceback" not in err


class RefusingDial:
    def __init__(self):
        self.calls = 0

    async def __call__(self, to, *, reason="", **_kw):
        self.calls += 1
        raise OutboundRefused("outbound call refused before dialling: "
                              "the business id names no business")


def _entries(planner, action):
    return [e for e in planner.log.entries()
            if e.get("kind") == "driver" and e.get("action") == action]


def test_a_refused_scheduled_call_is_logged_once_a_day_as_refused(tmp_path):
    dial_fn = RefusingDial()
    driver, planner = _driver(tmp_path, dial=dial_fn, bridge=FakeBridge())
    for minute in (0, 15, 30):
        assert asyncio.run(driver._place(_at(9, minute), kind="morning_brief",
                                         reason="r")) is None
    assert dial_fn.calls == 3
    refused = _entries(planner, "dial_refused")
    assert len(refused) == 1 and refused[0]["call_kind"] == "morning_brief"
    assert "names no business" in refused[0]["reason"]
    assert "555" not in refused[0]["reason"]
    assert _entries(planner, "dial_failed") == []
    # Another kind is its own line; the next day logs again.
    asyncio.run(driver._place(_at(9, 45), kind="urgent", reason="r"))
    asyncio.run(driver._place(_at(9, 0, day=2), kind="morning_brief", reason="r"))
    assert [(e["call_kind"], e["ts"][:10]) for e in _entries(planner, "dial_refused")] == [
        ("morning_brief", "2026-12-01"), ("urgent", "2026-12-01"),
        ("morning_brief", "2026-12-02")]


def test_a_real_dial_failure_is_still_dial_failed(tmp_path):
    from test_voice_driver import FakeDial

    driver, planner = _driver(tmp_path, dial=FakeDial(fail=True), bridge=FakeBridge())
    asyncio.run(driver._place(_at(9), kind="morning_brief", reason="r"))
    assert len(_entries(planner, "dial_failed")) == 1
    assert _entries(planner, "dial_refused") == []


def test_the_worker_and_the_scheduler_share_one_refusal_type():
    from mwp_voice import livekit_worker

    assert livekit_worker.OutboundRefused is OutboundRefused
    assert issubclass(OutboundRefused, RuntimeError)  # dial.py's refusal path


def _reg(tmp_path):
    from mwp_voice.business_registry import BusinessRecord, FileBusinessRegistry

    reg = FileBusinessRegistry(tmp_path / "registry.json")
    reg.register(BusinessRecord(business_id=BIZ, business_name="Tony's Plumbing",
                                workspace_root=str(tmp_path / "tony"), owner_phone=PHONE,
                                number="+16095550101"))
    return reg


def test_a_named_business_only_rings_its_own_owner_phone(tmp_path):
    """Code review blocker: a wrong id or a wrong number never opens one
    business for another's phone, switch on or off."""
    from mwp_voice.livekit_worker import outbound_refusal

    reg = _reg(tmp_path)
    for strict in (True, False):
        assert outbound_refusal(PHONE, BIZ, registry=reg, strict=strict) is None
        assert outbound_refusal("(609) 555-0142", BIZ, registry=reg, strict=strict) is None
        assert outbound_refusal("+16095550199", BIZ, registry=reg,
                                strict=strict) == "business_mismatch"
        assert outbound_refusal(PHONE, "biz_nope", registry=reg,
                                strict=strict) == "unknown_business"
    # No registry (single-business mode): exactly as before.
    assert outbound_refusal("+16095550199", BIZ, registry=None, strict=False) is None


def test_a_mismatched_manual_dial_rings_nothing(tmp_path, monkeypatch):
    from mwp_voice import livekit_worker as lw
    from mwp_voice.voice_config import OutboundConfig

    reg = _reg(tmp_path)
    monkeypatch.setattr(lw, "_business_registry", lambda: reg)
    rang = []

    class NoLiveKit:
        def __getattr__(self, name):
            rang.append(name)
            raise AssertionError("must not reach LiveKit")

    try:
        lw.place_outbound_call("+16095550199", reason="t", business_id=BIZ,
                               config=OutboundConfig(trunk_id="ST_test"), lk=NoLiveKit())
    except OutboundRefused as exc:
        assert "isn't this business's owner phone" in str(exc)
        assert "555" not in str(exc)
    else:
        raise AssertionError("expected a refusal")
    assert rang == []
