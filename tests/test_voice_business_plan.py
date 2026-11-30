"""WP29: the business record carries the owner's plan.

The web service's account store has written a ``plan`` field (default
"free") into its BusinessRecord-shaped records since WP28, and the
setup wizard (WP29) is where the owner chooses it. The worker-side
record reads the field natively now: a record without one — every
registry file written before WP29 — loads as "free", and the field
round-trips through the file registry like every other.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "shared" / "scripts", ROOT / "voice"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from mwp_voice.business_registry import BusinessRecord, FileBusinessRegistry  # noqa: E402


def _record(**overrides) -> BusinessRecord:
    values = dict(
        business_id="biz-a",
        business_name="Alpha Bakery",
        workspace_root="/tmp/a-ws",
        owner_phone="+15550101102",
    )
    values.update(overrides)
    return BusinessRecord(**values)


def test_plan_defaults_to_free():
    assert _record().plan == "free"
    assert _record().to_dict()["plan"] == "free"


def test_plan_round_trips_through_the_file_registry(tmp_path):
    path = tmp_path / "central" / "businesses.json"
    registry = FileBusinessRegistry(path)
    registry.register(_record(plan="workpal"))
    loaded = registry.by_id("biz-a")
    assert loaded is not None
    assert loaded.plan == "workpal"
    on_disk = json.loads(path.read_text(encoding="utf-8"))
    assert on_disk["businesses"][0]["plan"] == "workpal"


def test_registry_file_without_plan_loads_as_free(tmp_path):
    path = tmp_path / "central" / "businesses.json"
    path.parent.mkdir(parents=True)
    row = _record().to_dict()
    del row["plan"]  # a registry file written before WP29
    path.write_text(json.dumps({"businesses": [row]}), encoding="utf-8")
    loaded = FileBusinessRegistry(path).by_id("biz-a")
    assert loaded is not None
    assert loaded.plan == "free"


def test_from_dict_keeps_ignoring_unknown_keys():
    row = _record(plan="team").to_dict()
    row["some_future_field"] = "ignored"
    record = BusinessRecord.from_dict(row)
    assert record.plan == "team"
    assert not hasattr(record, "some_future_field")
