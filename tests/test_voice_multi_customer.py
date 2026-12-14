"""WP23: one number per business — registry, routing, provisioning, isolation.

Two fake businesses with separate workspaces and numbers prove the
point of the pack: a call to business A's number opens only A's
workspace, the caller check uses A's owner phone, provisioning B never
touches A, an unknown number reaches nothing (and is logged
centrally), and an approval executed on A's line writes only A's
audit log and state.db. The carrier is faked throughout: no live
purchase, no real carrier call.
"""
from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "shared" / "scripts", ROOT / "skills" / "daily-briefing" / "scripts", ROOT / "voice"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from mwp_voice import livekit_worker  # noqa: E402
from mwp_voice.business_registry import (  # noqa: E402
    BusinessRecord,
    FileBusinessRegistry,
    routing_log_for,
)
from mwp_voice.provisioning import (  # noqa: E402
    ClaimedNumber,
    LiveKitNumberCarrier,
    provision_business_number,
)
from mwp_voice.scheduler_driver import build_drivers_from_registry  # noqa: E402
from mwp_voice.voice_config import OutboundConfig, resolve_business_registry  # noqa: E402

ET = ZoneInfo("America/New_York")
A_NUMBER, A_OWNER = "+15550101101", "+15550101102"
B_NUMBER, B_OWNER = "+15550101201", "+15550101202"
PROVISIONED = OutboundConfig(trunk_id="ST_test")
HAS_LIVEKIT = importlib.util.find_spec("livekit") is not None


def _at(hour: int, minute: int = 0, *, day: int = 1) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=ET)


def write_demo_workspace(root: Path, company_name: str) -> Path:
    """A real workspace on the demo provider (stand-in mailbox, real files)."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "company.yaml").write_text(
        f"""
company:
  name: "{company_name}"
  jurisdiction: US
  currency: USD
  incorporation_date: "2026-07-01"
  financial_year_end: "31 Dec"
  business_type: technology
paths:
  project_root: "{root}"
  wiki_path: "./wiki"
  templates: "./templates"
"""
    )
    return root


def _record(business_id: str, number: str, owner: str, root: Path, name: str):
    return BusinessRecord(
        business_id=business_id,
        business_name=name,
        workspace_root=str(root),
        owner_phone=owner,
        assistant_name="Pal",
        owner_name=f"{name} Owner",
        number=number,
        caller_id=number,
    )


@pytest.fixture()
def two_businesses(tmp_path):
    """A registry holding businesses A and B, each with a real workspace."""
    root_a = write_demo_workspace(tmp_path / "a-ws", "Alpha Bakery")
    root_b = write_demo_workspace(tmp_path / "b-ws", "Beta Plumbing")
    registry = FileBusinessRegistry(tmp_path / "central" / "businesses.json")
    rec_a = _record("biz-a", A_NUMBER, A_OWNER, root_a, "Alpha Bakery")
    rec_b = _record("biz-b", B_NUMBER, B_OWNER, root_b, "Beta Plumbing")
    registry.register(rec_a)
    registry.register(rec_b)
    return SimpleNamespace(
        registry=registry, rec_a=rec_a, rec_b=rec_b, root_a=root_a, root_b=root_b
    )


# -- the registry ------------------------------------------------------------


def test_registry_maps_numbers_to_businesses(two_businesses):
    registry = two_businesses.registry
    assert registry.by_number(A_NUMBER).business_id == "biz-a"
    assert registry.by_number(B_NUMBER).business_id == "biz-b"
    # A dialed number presented without its country code still routes.
    assert registry.by_number("5550101101").business_id == "biz-a"
    assert registry.by_id("biz-b").number == B_NUMBER
    assert registry.by_owner_phone(B_OWNER).business_id == "biz-b"
    assert [r.business_id for r in registry.all()] == ["biz-a", "biz-b"]
    assert registry.by_number("+15559999999") is None
    assert registry.by_number(None) is None
    assert registry.by_id("nope") is None


def test_registry_persists_and_removes(tmp_path):
    path = tmp_path / "central" / "businesses.json"
    registry = FileBusinessRegistry(path)
    registry.register(_record("biz-a", A_NUMBER, A_OWNER, tmp_path / "a", "Alpha"))
    # A fresh instance over the same file sees the same map.
    again = FileBusinessRegistry(path)
    assert again.by_number(A_NUMBER).business_id == "biz-a"
    # Re-registering the same id replaces, never duplicates.
    again.register(_record("biz-a", B_NUMBER, A_OWNER, tmp_path / "a", "Alpha"))
    assert len(again.all()) == 1
    assert again.by_number(B_NUMBER).business_id == "biz-a"
    assert again.remove("biz-a") is True
    assert again.remove("biz-a") is False
    assert again.all() == []


def test_registry_malformed_file_fails_loudly(tmp_path):
    path = tmp_path / "businesses.json"
    path.write_text('{"not_businesses": []}')
    with pytest.raises(ValueError, match="malformed"):
        FileBusinessRegistry(path).all()


def test_registry_unset_keeps_single_business_mode():
    assert resolve_business_registry({}) is None
    assert resolve_business_registry({"MWP_BUSINESS_REGISTRY": "  "}) is None
    assert resolve_business_registry({"MWP_BUSINESS_REGISTRY": "/x/y.json"}) == "/x/y.json"


# -- routing by dialed number ---------------------------------------------------


def _sip_participant(dialed: str, caller: str):
    return SimpleNamespace(
        attributes={"sip.trunkPhoneNumber": dialed, "sip.phoneNumber": caller},
        identity=caller,
    )


def test_dialed_number_comes_from_the_trunk_attribute():
    participant = _sip_participant(A_NUMBER, A_OWNER)
    assert livekit_worker.inbound_dialed_number([participant]) == A_NUMBER
    # The dispatch metadata is the fallback; nothing at all yields None.
    meta = json.dumps({"dialed_number": B_NUMBER})
    assert livekit_worker.inbound_dialed_number([], meta) == B_NUMBER
    assert livekit_worker.inbound_dialed_number([], None) is None
    assert livekit_worker.inbound_dialed_number([SimpleNamespace(attributes={})]) is None


def test_route_resolves_the_dialed_business(two_businesses):
    registry = two_businesses.registry
    record = livekit_worker.resolve_inbound_route(
        registry, dialed_number=A_NUMBER, caller_number=A_OWNER
    )
    assert record.business_id == "biz-a"
    # A routed call leaves no trace in the central log.
    assert routing_log_for(registry.path).entries() == []


def test_unknown_number_reaches_nothing_and_is_logged_centrally(two_businesses):
    registry = two_businesses.registry
    record = livekit_worker.resolve_inbound_route(
        registry, dialed_number="+15559999999", caller_number="+15550109999"
    )
    assert record is None
    entries = routing_log_for(registry.path).entries()
    assert len(entries) == 1
    assert entries[0]["action"] == "unknown_number"
    # WP82b: the routing log holds no phone numbers, only the last two digits.
    assert entries[0]["dialed"] == "\u202699"
    assert entries[0]["caller"] == "\u202699"
    # A call whose dialed number cannot even be read is logged the same way.
    assert livekit_worker.resolve_inbound_route(registry, dialed_number=None) is None
    assert len(routing_log_for(registry.path).entries()) == 2


def test_outbound_business_resolves_from_metadata(two_businesses):
    registry = two_businesses.registry
    by_id = json.dumps({"direction": "outbound", "business_id": "biz-b", "to": A_OWNER})
    assert livekit_worker._business_for_outbound(registry, by_id).business_id == "biz-b"
    by_phone = json.dumps({"direction": "outbound", "to": B_OWNER})
    assert livekit_worker._business_for_outbound(registry, by_phone).business_id == "biz-b"
    assert livekit_worker._business_for_outbound(registry, json.dumps({"to": "+15550000000"})) is None
    assert livekit_worker._business_for_outbound(registry, None) is None


# -- provisioning ---------------------------------------------------------------


class FakeCarrier:
    """Records claims; hands back the number it was given (or a default)."""

    def __init__(self):
        self.claims = []
        self.releases = []

    async def claim_number(self, *, business_id, number=None, area_code=None):
        self.claims.append(
            {"business_id": business_id, "number": number, "area_code": area_code}
        )
        return ClaimedNumber(
            number=number or "+15550101399",
            inbound_trunk_id="ST_fake",
            dispatch_rule_id="SDR_fake",
        )

    async def release_number(self, *, business_id, number):
        self.releases.append({"business_id": business_id, "number": number})


def test_provisioning_registers_the_number_and_caller_id(tmp_path):
    registry = FileBusinessRegistry(tmp_path / "central" / "businesses.json")
    carrier = FakeCarrier()
    record = asyncio.run(
        provision_business_number(
            registry,
            carrier,
            business_id="biz-c",
            business_name="Gamma Cuts",
            workspace_root=str(tmp_path / "c-ws"),
            owner_phone="+15550101302",
            number="+15550101301",
        )
    )
    assert record.number == "+15550101301"
    assert record.caller_id == "+15550101301"  # its calls come from its own number
    assert registry.by_number("+15550101301").business_id == "biz-c"
    assert carrier.claims == [
        {"business_id": "biz-c", "number": "+15550101301", "area_code": None}
    ]


def test_provisioning_one_business_never_touches_another(two_businesses):
    registry = two_businesses.registry
    before_a = registry.by_id("biz-a").to_dict()
    a_files_before = sorted(
        str(p.relative_to(two_businesses.root_a))
        for p in two_businesses.root_a.rglob("*")
    )
    carrier = FakeCarrier()
    asyncio.run(
        provision_business_number(
            registry,
            carrier,
            business_id="biz-b",
            business_name="Beta Plumbing",
            workspace_root=str(two_businesses.root_b),
            owner_phone=B_OWNER,
            number=B_NUMBER,
        )
    )
    assert registry.by_id("biz-a").to_dict() == before_a
    a_files_after = sorted(
        str(p.relative_to(two_businesses.root_a))
        for p in two_businesses.root_a.rglob("*")
    )
    assert a_files_after == a_files_before  # no workspace of A's was even opened


class _FakeSipAdmin:
    """The LiveKit SIP admin surface the carrier uses, played in memory."""

    def __init__(self):
        self.trunks = []  # SimpleNamespace(name, sip_trunk_id, numbers)
        self.rules = []  # SimpleNamespace(name, sip_dispatch_rule_id, trunk_ids)
        self.updated_trunks = []
        self.deleted_trunks = []
        self.deleted_rules = []

    async def list_sip_inbound_trunk(self, _request):
        return SimpleNamespace(items=list(self.trunks))

    async def create_sip_inbound_trunk(self, request):
        trunk = SimpleNamespace(
            name=request.trunk.name,
            sip_trunk_id=f"ST_{len(self.trunks) + 1}",
            numbers=list(request.trunk.numbers),
        )
        self.trunks.append(trunk)
        return trunk

    async def update_sip_inbound_trunk(self, request):
        self.updated_trunks.append(request)
        for trunk in self.trunks:
            if trunk.sip_trunk_id == request.sip_trunk_id:
                trunk.numbers = list(request.update.numbers.set)
        return SimpleNamespace()

    async def delete_sip_trunk(self, request):
        self.deleted_trunks.append(request.sip_trunk_id)
        self.trunks = [
            t for t in self.trunks if t.sip_trunk_id != request.sip_trunk_id
        ]
        return SimpleNamespace()

    async def list_sip_dispatch_rule(self, _request):
        return SimpleNamespace(items=list(self.rules))

    async def create_sip_dispatch_rule(self, request):
        rule = SimpleNamespace(
            name=request.dispatch_rule.name,
            sip_dispatch_rule_id=f"SDR_{len(self.rules) + 1}",
            trunk_ids=list(request.dispatch_rule.trunk_ids),
        )
        self.rules.append(rule)
        return rule

    async def delete_sip_dispatch_rule(self, request):
        self.deleted_rules.append(request.sip_dispatch_rule_id)
        self.rules = [
            r for r in self.rules if r.sip_dispatch_rule_id != request.sip_dispatch_rule_id
        ]
        return SimpleNamespace()


@pytest.mark.skipif(not HAS_LIVEKIT, reason="livekit API is not installed")
def test_livekit_carrier_wires_a_trunk_and_a_rule_per_business():
    sip = _FakeSipAdmin()
    carrier = LiveKitNumberCarrier(SimpleNamespace(sip=sip))
    claimed = asyncio.run(carrier.claim_number(business_id="biz-a", number=A_NUMBER))
    assert claimed.number == A_NUMBER
    assert [t.name for t in sip.trunks] == ["mwp-inbound-biz-a"]
    assert sip.trunks[0].numbers == [A_NUMBER]
    assert [r.name for r in sip.rules] == ["mwp-route-biz-a"]
    assert sip.rules[0].trunk_ids == [claimed.inbound_trunk_id]
    # Claiming again reuses the wiring instead of duplicating it.
    again = asyncio.run(carrier.claim_number(business_id="biz-a", number=A_NUMBER))
    assert again.inbound_trunk_id == claimed.inbound_trunk_id
    assert len(sip.trunks) == 1 and len(sip.rules) == 1
    # Release unwires the business completely.
    asyncio.run(carrier.release_number(business_id="biz-a", number=A_NUMBER))
    assert sip.trunks == [] and sip.rules == []


@pytest.mark.skipif(not HAS_LIVEKIT, reason="livekit API is not installed")
def test_livekit_carrier_refuses_to_invent_a_number():
    carrier = LiveKitNumberCarrier(SimpleNamespace(sip=_FakeSipAdmin()))
    with pytest.raises(RuntimeError, match="cannot choose a number"):
        asyncio.run(carrier.claim_number(business_id="biz-a", area_code="555"))


# -- isolation: two businesses, one process -------------------------------------


@pytest.fixture()
def bridges(two_businesses, monkeypatch):
    monkeypatch.setattr(livekit_worker, "_BUSINESS_BRIDGES", {})
    a = livekit_worker._bridge_for_business(two_businesses.rec_a)
    b = livekit_worker._bridge_for_business(two_businesses.rec_b)
    return SimpleNamespace(a=a, b=b)


def test_an_approval_on_as_line_writes_only_as_workspace(two_businesses, bridges):
    action = bridges.a.propose_email("client@example.com", "Your quote", "Body text")
    approved = bridges.a.gateway.confirm(action["id"], "clear_yes", "Alpha Owner")
    assert approved["state"] == "approved"
    outcome = bridges.a.execute(action["id"])
    assert outcome.ok
    # A's record holds the whole story.
    statuses = [e.get("status") for e in bridges.a.audit_trail(action["id"])]
    assert "approved" in statuses
    assert bridges.a.action_state(action["id"]) not in (None, "requested")
    # B never saw the action: not in its queue, not in its state, and
    # its audit log carries no trace of A's action id.
    assert bridges.b.queue_items() == []
    assert bridges.b.action_state(action["id"]) is None
    b_log = two_businesses.root_b / ".audit" / "workspace.log"
    if b_log.exists():
        assert action["id"] not in b_log.read_text(encoding="utf-8")


def test_caller_check_uses_the_routed_businesss_owner(two_businesses):
    rec_a, rec_b = two_businesses.rec_a, two_businesses.rec_b
    # A's owner calling A's number is verified against A's record.
    assert livekit_worker.caller_is_verified(
        outbound=False, caller_number=A_OWNER, owner_phone=rec_a.owner_phone
    )
    # B's owner is a stranger on A's line, and vice versa.
    assert not livekit_worker.caller_is_verified(
        outbound=False, caller_number=B_OWNER, owner_phone=rec_a.owner_phone
    )
    assert not livekit_worker.caller_is_verified(
        outbound=False, caller_number=A_OWNER, owner_phone=rec_b.owner_phone
    )


def test_each_business_opens_only_its_own_workspace(two_businesses, bridges):
    action = bridges.a.propose_email("client@example.com", "Alpha only", "Body")
    assert [i.action_id for i in bridges.a.queue_items()] == [action["id"]]
    assert bridges.b.queue_items() == []
    assert bridges.a.root == two_businesses.root_a
    assert bridges.b.root == two_businesses.root_b


# -- outbound per business --------------------------------------------------------


class RecordingDial:
    """The WP23 dial seam: records destination, caller ID and business."""

    def __init__(self):
        self.calls = []

    async def __call__(self, to, *, reason="", caller_id=None, business_id=None):
        self.calls.append(
            {"to": to, "reason": reason, "caller_id": caller_id, "business_id": business_id}
        )
        return {"room": "r1", "to": to, "participant_id": "p1", "sip_call_id": "s1"}


def test_drivers_ring_each_owner_from_the_businesss_own_number(
    two_businesses, bridges
):
    dial = RecordingDial()
    drivers = build_drivers_from_registry(
        two_businesses.registry,
        bridge_for=livekit_worker._bridge_for_business,
        dial=dial,
        outbound_config=PROVISIONED,
        env={},
    )
    assert {d.business_id for d in drivers} == {"biz-a", "biz-b"}
    by_id = {d.business_id: d for d in drivers}
    assert by_id["biz-a"].owner_phone == A_OWNER
    assert by_id["biz-b"].owner_phone == B_OWNER
    # A waiting item on A's queue: A's driver ticks, and every call it
    # places rings A's owner, from A's number, stamped with A's id.
    bridges.a.propose_email("client@example.com", "Waiting", "Body")
    asyncio.run(by_id["biz-a"].tick(_at(12)))
    assert dial.calls, "A's driver placed no calls"
    assert all(c["to"] == A_OWNER for c in dial.calls)
    assert all(c["caller_id"] == A_NUMBER for c in dial.calls)
    assert all(c["business_id"] == "biz-a" for c in dial.calls)
    # Nothing was written into B's workspace by A's driver.
    assert not (two_businesses.root_b / "call-log.jsonl").exists()


def test_registry_drivers_stay_off_when_unprovisioned_or_disabled(two_businesses):
    assert (
        build_drivers_from_registry(
            two_businesses.registry, outbound_config=OutboundConfig(), env={}
        )
        == []
    )
    assert (
        build_drivers_from_registry(
            two_businesses.registry,
            outbound_config=PROVISIONED,
            env={"MWP_SCHEDULER_DRIVER": "off"},
        )
        == []
    )


class _FakeSipDial:
    def __init__(self):
        self.participants = []

    async def list_sip_outbound_trunk(self, _request):
        return SimpleNamespace(items=[])

    async def create_sip_participant(self, request):
        self.participants.append(request)
        return SimpleNamespace(participant_id="PA_1", sip_call_id="call-1")


class _FakeDispatchOnly:
    def __init__(self):
        self.dispatches = []

    async def create_dispatch(self, request):
        self.dispatches.append(request)


@pytest.mark.skipif(not HAS_LIVEKIT, reason="livekit API is not installed")
def test_outbound_call_presents_the_businesss_number_and_id():
    sip = _FakeSipDial()
    dispatch = _FakeDispatchOnly()
    lk = SimpleNamespace(sip=sip, agent_dispatch=dispatch)
    result = asyncio.run(
        livekit_worker.place_outbound_call_async(
            A_OWNER,
            reason="morning brief",
            config=PROVISIONED,
            lk=lk,
            caller_id=A_NUMBER,
            business_id="biz-a",
        )
    )
    assert result["to"] == A_OWNER
    # The from-number on the wire is the business's own number, not the
    # configured global caller ID.
    assert sip.participants[0].sip_number == A_NUMBER
    metadata = json.loads(dispatch.dispatches[0].metadata)
    assert metadata["business_id"] == "biz-a"
    assert metadata["direction"] == "outbound"
