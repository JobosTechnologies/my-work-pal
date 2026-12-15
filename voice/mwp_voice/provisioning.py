#!/usr/bin/env python3
"""Number provisioning: a business gets its own number (WP23).

The owner's flow, as designed (2026-11-27): at signup the owner picks
a number inside the app and pays through the platform; the system
provisions it under JobOS Labs and the owner never sees a carrier.
This module is the system half of that flow. It is split in two, the
same way the rest of the voice layer is split:

* The **carrier** (:class:`NumberCarrier`) is the only part that talks
  to a telephony provider. Claiming a number means: make the carrier
  ring the worker's agent when that number is dialled, and make the
  number usable as the business's caller ID.
* The **orchestration** (:func:`provision_business_number`) claims
  through the carrier, then writes the result into the business
  registry — number, workspace, owner phone, caller ID — which is
  what routing (business_registry.py) and the scheduler driver read.

The carrier shipped here is LiveKit's, because the pilot's inbound
number came through LiveKit: claiming wires the number into the
LiveKit project as a per-business inbound trunk
(``mwp-inbound-<business_id>``) plus a dispatch rule
(``mwp-route-<business_id>``) that sends its calls to the
``my-work-pal`` agent with the business id in the dispatch metadata.
Outbound needs no extra wiring at claim time: the worker's outbound
trunk presents the business's number as ``sip_number`` per call
(livekit_worker's ``caller_id`` override), and the registry record is
what tells it to.

The honest limit of this carrier, stated once here and in the README:
the LiveKit SDK in this repo exposes the SIP trunk and dispatch APIs
but **no number inventory or purchase API**. So a claim requires the
number itself — the one the owner picked, already in the project's
inventory (bought through LiveKit's own numbers surface). Searching
inventory and purchasing inside the claim is what a carrier with a
numbers API (Telnyx's, for the outbound side) adds behind this same
interface later; nothing above the carrier changes when it does.

No code in this module runs at import time, and the tests drive the
LiveKit carrier against a fake API client: no live purchase, no real
carrier call, ever, from a test.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Protocol

from .business_registry import BusinessRecord, BusinessRegistry, numbers_match

# The trunk and rule names a claim creates in the LiveKit project, one
# pair per business, so a claim is findable and re-runnable: claiming
# the same business twice reuses its wiring instead of piling up
# duplicates.
INBOUND_TRUNK_NAME_PREFIX = "mwp-inbound-"
DISPATCH_RULE_NAME_PREFIX = "mwp-route-"


PAGE_SIZE = 100
MAX_PAGES = 100


async def _all_pages(list_call: Any, request_type: Any, id_field: str) -> Any:
    """Every item of a LiveKit SIP list, page by page (WP82c-2): a project
    with many lines must not hide a trunk or rule past the first page."""
    from types import SimpleNamespace

    from livekit.protocol import models

    items: list = []
    seen: set = set()
    after = ""
    for _ in range(MAX_PAGES):
        page = models.Pagination(limit=PAGE_SIZE)
        if after:
            page.after_id = after
        batch = list((await list_call(request_type(page=page))).items)
        fresh = [i for i in batch if str(getattr(i, id_field, "")) not in seen]
        if not fresh:
            # An empty page, or a server that ignores paging and repeats
            # itself: we have everything.
            return SimpleNamespace(items=items)
        for item in fresh:
            seen.add(str(getattr(item, id_field, "")))
        items.extend(fresh)
        after = str(getattr(fresh[-1], id_field, "") or "")
        if not after:
            return SimpleNamespace(items=items)
    # Never decide on a partial list (the catch-all checks need all of it).
    raise RuntimeError("LiveKit list did not end within the page cap")


async def _all_trunks(lk: Any) -> Any:
    from livekit import api

    return await _all_pages(lk.sip.list_sip_inbound_trunk,
                            api.ListSIPInboundTrunkRequest, "sip_trunk_id")


async def _all_rules(lk: Any) -> Any:
    from livekit import api

    return await _all_pages(lk.sip.list_sip_dispatch_rule,
                            api.ListSIPDispatchRuleRequest, "sip_dispatch_rule_id")


class CarrierConflict(RuntimeError):
    """The number can't be wired without touching another line."""


@dataclass(frozen=True)
class ClaimedNumber:
    """What a successful claim produced: the number and its wiring."""

    number: str
    inbound_trunk_id: str
    dispatch_rule_id: str


class NumberCarrier(Protocol):
    """The carrier seam: claim and release numbers for a business."""

    async def claim_number(
        self,
        *,
        business_id: str,
        number: str | None = None,
        area_code: str | None = None,
    ) -> ClaimedNumber:
        """Claim ``number`` for a business and wire it to the agent.

        ``number`` is the owner's pick, in E.164 form. A carrier with
        a numbers API may instead choose by ``area_code`` when no
        number is given; a carrier without one must refuse clearly
        rather than invent a number.
        """
        ...

    async def release_number(self, *, business_id: str, number: str) -> None:
        """Undo a claim: unwire the number from the business."""
        ...


def _make_livekit_client() -> Any:
    """A LiveKit API client that survives this host's egress proxy.

    Plain SDK calls die on the proxy; an aiohttp session with
    ``trust_env=True`` is the documented pattern for this repo (the
    same one the trunk repoint used). Only built when no client was
    injected — tests always inject a fake.
    """
    import aiohttp
    from livekit import api

    return api.LiveKitAPI(session=aiohttp.ClientSession(trust_env=True))


class LiveKitNumberCarrier:
    """Claims numbers by wiring them into the LiveKit project.

    One inbound trunk per business (named ``mwp-inbound-<id>``,
    carrying the business's number) and one dispatch rule per business
    (``mwp-route-<id>``) that puts each call into its own room and
    dispatches the worker's agent, with the business id riding in the
    dispatch metadata as a second routing signal beside the dialed
    number. Claiming again for the same business reuses what exists
    and adds the number to the trunk if it is not there yet.
    """

    def __init__(self, lk: Any = None, *, agent_name: str = "my-work-pal") -> None:
        self._lk = lk
        self._agent_name = agent_name
        self._own_client = lk is None

    async def _client(self) -> Any:
        if self._lk is None:
            self._lk = _make_livekit_client()
        return self._lk

    async def aclose(self) -> None:
        if self._own_client and self._lk is not None:
            await self._lk.aclose()
            self._lk = None

    # -- trunk ---------------------------------------------------------

    async def _find_trunk(self, lk: Any, name: str) -> Any | None:
        from livekit import api

        existing = await _all_trunks(lk)
        for trunk in existing.items:
            if trunk.name == name:
                return trunk
        return None

    async def _ensure_trunk(self, lk: Any, business_id: str, number: str) -> str:
        from livekit import api
        from livekit.protocol import models

        name = INBOUND_TRUNK_NAME_PREFIX + business_id
        # WP82c-carrier: never take over a number another line already
        # carries (the pilot's hand-made trunk included), and never wire a
        # number while a catch-all trunk (no numbers) would also answer it.
        existing = await _all_trunks(lk)
        trunk = None
        for other in existing.items:
            if other.name == name:
                trunk = other
                continue
            carried = list(getattr(other, "numbers", []) or [])
            if not carried:
                raise CarrierConflict("a catch-all inbound trunk exists")
            if any(numbers_match(number, n) for n in carried):
                raise CarrierConflict("another inbound trunk carries this number")
        if trunk is not None:
            numbers = list(getattr(trunk, "numbers", []) or [])
            if numbers != [number]:
                # One business, one number: replace, never add a second.
                await lk.sip.update_sip_inbound_trunk(
                    api.UpdateSIPInboundTrunkRequest(
                        sip_trunk_id=trunk.sip_trunk_id,
                        update=api.SIPInboundTrunkUpdate(
                            numbers=models.ListUpdate(set=[number])
                        ),
                    )
                )
            return str(trunk.sip_trunk_id)
        created = await lk.sip.create_sip_inbound_trunk(
            api.CreateSIPInboundTrunkRequest(
                trunk=api.SIPInboundTrunkInfo(name=name, numbers=[number])
            )
        )
        return str(created.sip_trunk_id)

    # -- dispatch rule ---------------------------------------------------

    async def _ensure_dispatch_rule(
        self, lk: Any, business_id: str, trunk_id: str
    ) -> str:
        from livekit import api
        from livekit.protocol import agent_dispatch as agent_dispatch_proto
        from livekit.protocol import room as room_proto

        name = DISPATCH_RULE_NAME_PREFIX + business_id
        existing = await _all_rules(lk)
        for rule in existing.items:
            if rule.name != name and not list(getattr(rule, "trunk_ids", []) or []):
                # A rule with no trunks catches every line: wiring a number
                # beside it could route the call to the wrong business.
                raise CarrierConflict("a catch-all dispatch rule exists")
        for rule in existing.items:
            if rule.name == name:
                if list(getattr(rule, "trunk_ids", []) or []) == [trunk_id]:
                    return str(rule.sip_dispatch_rule_id)
                # A rule left pointing elsewhere: rebuild it for this trunk.
                await lk.sip.delete_sip_dispatch_rule(
                    api.DeleteSIPDispatchRuleRequest(
                        sip_dispatch_rule_id=rule.sip_dispatch_rule_id
                    )
                )
        created = await lk.sip.create_sip_dispatch_rule(
            api.CreateSIPDispatchRuleRequest(
                dispatch_rule=api.SIPDispatchRuleInfo(
                    name=name,
                    trunk_ids=[trunk_id],
                    rule=api.SIPDispatchRule(
                        dispatch_rule_individual=api.SIPDispatchRuleIndividual(
                            room_prefix=f"mwp-{business_id}-"
                        )
                    ),
                    room_config=room_proto.RoomConfiguration(
                        agents=[
                            agent_dispatch_proto.RoomAgentDispatch(
                                agent_name=self._agent_name,
                                metadata=json.dumps({"business_id": business_id}),
                            )
                        ]
                    ),
                )
            )
        )
        return str(created.sip_dispatch_rule_id)

    # -- the carrier interface --------------------------------------------

    async def claim_number(
        self,
        *,
        business_id: str,
        number: str | None = None,
        area_code: str | None = None,
    ) -> ClaimedNumber:
        if not number:
            raise RuntimeError(
                "the LiveKit carrier cannot choose a number: this SDK "
                "exposes no number inventory or purchase API, so a claim "
                "needs the owner's picked number (already in the LiveKit "
                "project's inventory). A carrier with a numbers API can "
                "pick by area_code behind this same interface."
            )
        lk = await self._client()
        trunk_id = await self._ensure_trunk(lk, business_id, number)
        rule_id = await self._ensure_dispatch_rule(lk, business_id, trunk_id)
        return ClaimedNumber(
            number=number, inbound_trunk_id=trunk_id, dispatch_rule_id=rule_id
        )

    async def release_number(self, *, business_id: str, number: str) -> None:
        from livekit import api
        from livekit.protocol import models

        lk = await self._client()
        rules = await _all_rules(lk)
        for rule in rules.items:
            if rule.name == DISPATCH_RULE_NAME_PREFIX + business_id:
                await lk.sip.delete_sip_dispatch_rule(
                    api.DeleteSIPDispatchRuleRequest(
                        sip_dispatch_rule_id=rule.sip_dispatch_rule_id
                    )
                )
        trunk = await self._find_trunk(lk, INBOUND_TRUNK_NAME_PREFIX + business_id)
        if trunk is None:
            return
        numbers = [n for n in (getattr(trunk, "numbers", []) or []) if n != number]
        if numbers:
            await lk.sip.update_sip_inbound_trunk(
                api.UpdateSIPInboundTrunkRequest(
                    sip_trunk_id=trunk.sip_trunk_id,
                    update=api.SIPInboundTrunkUpdate(
                        numbers=models.ListUpdate(set=numbers)
                    ),
                )
            )
        else:
            await lk.sip.delete_sip_trunk(
                api.DeleteSIPTrunkRequest(sip_trunk_id=trunk.sip_trunk_id)
            )


async def provision_business_number(
    registry: BusinessRegistry,
    carrier: NumberCarrier,
    *,
    business_id: str,
    business_name: str,
    workspace_root: str,
    owner_phone: str,
    assistant_name: str = "Pal",
    owner_name: str = "the owner",
    timezone: str = "America/New_York",
    number: str | None = None,
    area_code: str | None = None,
) -> BusinessRecord:
    """Claim a number for a business and record it in the registry.

    The order matters: the carrier claim happens first, and the
    registry is written only with a number that is actually wired —
    a failed claim leaves no record pointing at a number nobody owns.
    The business's outbound caller ID is set to its own number: its
    calls come from the number its owner saved as a contact.

    If the registry write itself fails after a successful claim, the
    exception propagates and the claim stands at the carrier; releasing
    it is one :meth:`NumberCarrier.release_number` call with the same
    business id and number, and the failure is loud rather than hidden.
    """
    claimed = await carrier.claim_number(
        business_id=business_id, number=number, area_code=area_code
    )
    record = BusinessRecord(
        business_id=business_id,
        business_name=business_name,
        workspace_root=workspace_root,
        owner_phone=owner_phone,
        assistant_name=assistant_name,
        owner_name=owner_name,
        number=claimed.number,
        caller_id=claimed.number,
        timezone=timezone,
    )
    return registry.register(record)
