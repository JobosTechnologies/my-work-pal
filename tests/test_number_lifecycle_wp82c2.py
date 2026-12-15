"""WP82c-2: a business number's whole life.

Proven here on the real registry, pool, provisioner, worker API handler and
web services (LiveKit, Stripe and email faked at their seams; 555-01xx only):

* registry writes are serialised across writers; LiveKit lists are read to
  the end, and a list that never ends refuses rather than deciding on part;
* (later commits) release when a plan ends, the on-hold line and email, the
  waiting list filled by the worker, and the "number ready" email.
"""
from __future__ import annotations

import asyncio
import dataclasses
import json
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "voice", ROOT / "tests"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from mwp_voice.business_registry import BusinessRecord, FileBusinessRegistry, file_lock  # noqa: E402

try:
    from livekit import api as _lk_api  # noqa: F401
    HAS_LIVEKIT = True
except Exception:  # noqa: BLE001
    HAS_LIVEKIT = False

N1 = "+15550100101"
N2 = "+15550100102"
OWNER = "+15550100190"


def _rec(business_id, number=""):
    return BusinessRecord(business_id=business_id, business_name=business_id,
                          workspace_root=f"/ws/{business_id}", owner_phone=OWNER,
                          number=number, caller_id=number)


# ---------------------------------------------------------------------------
# Commit 1: one writer at a time; lists read to the end


def test_many_threads_registering_never_lose_a_business(tmp_path):
    registry = FileBusinessRegistry(tmp_path / "registry.json")
    threads = [threading.Thread(target=registry.register, args=(_rec(f"biz-{i}"),))
               for i in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(r.business_id for r in registry.all()) == sorted(f"biz-{i}" for i in range(20))


def test_another_process_waits_for_the_registry_lock(tmp_path):
    path = tmp_path / "registry.json"
    registry = FileBusinessRegistry(path)
    registry.register(_rec("biz-a"))
    script = (
        "import sys; sys.path.insert(0, sys.argv[1]);"
        "from mwp_voice.business_registry import FileBusinessRegistry, BusinessRecord;"
        "r = FileBusinessRegistry(sys.argv[2]);"
        "r.register(BusinessRecord(business_id='biz-b', business_name='b',"
        " workspace_root='/ws/b', owner_phone='+15550100190'))"
    )
    with file_lock(path):
        child = subprocess.Popen([sys.executable, "-c", script, str(ROOT / "voice"), str(path)])
        with pytest.raises(subprocess.TimeoutExpired):
            child.wait(timeout=1.5)  # blocked while we hold the lock
        assert [r.business_id for r in registry.all()] == ["biz-a"]
    assert child.wait(timeout=20) == 0
    assert sorted(r.business_id for r in registry.all()) == ["biz-a", "biz-b"]


def test_the_lock_is_reentrant_in_one_thread(tmp_path):
    registry = FileBusinessRegistry(tmp_path / "registry.json")
    with file_lock(registry.path):
        registry.register(_rec("biz-a"))  # takes the same lock again: no deadlock
    assert registry.by_id("biz-a") is not None


class _PagedSip:
    """Serves trunks a page at a time, honouring after_id and limit."""

    def __init__(self, count, ignore_paging=False):
        self.trunks = [SimpleNamespace(name=f"t{i}", sip_trunk_id=f"ST_{i:04d}",
                                       numbers=[f"+1555010{i:04d}"]) for i in range(count)]
        self.ignore_paging = ignore_paging
        self.calls = 0

    async def list_sip_inbound_trunk(self, request):
        self.calls += 1
        if self.ignore_paging:
            return SimpleNamespace(items=list(self.trunks))
        after = request.page.after_id
        start = 0
        if after:
            start = [t.sip_trunk_id for t in self.trunks].index(after) + 1
        return SimpleNamespace(items=self.trunks[start:start + request.page.limit])


@pytest.mark.skipif(not HAS_LIVEKIT, reason="livekit API is not installed")
def test_lists_are_read_past_the_first_page(monkeypatch):
    from mwp_voice import provisioning
    monkeypatch.setattr(provisioning, "PAGE_SIZE", 3)
    sip = _PagedSip(8)
    got = asyncio.run(provisioning._all_trunks(SimpleNamespace(sip=sip)))
    assert [t.sip_trunk_id for t in got.items] == [t.sip_trunk_id for t in sip.trunks]


@pytest.mark.skipif(not HAS_LIVEKIT, reason="livekit API is not installed")
def test_a_server_that_ignores_paging_is_read_once(monkeypatch):
    from mwp_voice import provisioning
    monkeypatch.setattr(provisioning, "PAGE_SIZE", 3)
    sip = _PagedSip(5, ignore_paging=True)
    got = asyncio.run(provisioning._all_trunks(SimpleNamespace(sip=sip)))
    assert len(got.items) == 5


@pytest.mark.skipif(not HAS_LIVEKIT, reason="livekit API is not installed")
def test_a_catch_all_past_the_first_page_still_refuses(monkeypatch):
    from mwp_voice import provisioning
    monkeypatch.setattr(provisioning, "PAGE_SIZE", 2)
    sip = _PagedSip(5)
    sip.trunks[4].numbers = []  # a catch-all on the last page
    sip.rules = []

    async def no_rules(_r):
        return SimpleNamespace(items=[])
    sip.list_sip_dispatch_rule = no_rules
    carrier = provisioning.LiveKitNumberCarrier(SimpleNamespace(sip=sip))
    with pytest.raises(provisioning.CarrierConflict):
        asyncio.run(carrier.claim_number(business_id="biz-a", number=N1))


@pytest.mark.skipif(not HAS_LIVEKIT, reason="livekit API is not installed")
def test_a_list_that_never_ends_refuses(monkeypatch):
    from mwp_voice import provisioning
    monkeypatch.setattr(provisioning, "PAGE_SIZE", 1)
    monkeypatch.setattr(provisioning, "MAX_PAGES", 3)
    sip = _PagedSip(10)
    with pytest.raises(RuntimeError, match="page cap"):
        asyncio.run(provisioning._all_trunks(SimpleNamespace(sip=sip)))
