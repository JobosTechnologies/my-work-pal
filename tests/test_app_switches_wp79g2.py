"""WP79g-2: the owner's switch card, and a lock other processes honour.

The worker saves the owner's choice; the voice process, Slack and the one-off
migration may write the same file. Every read-change-write holds a lock file,
so two processes never lose each other's writes. The status step counts each
kind's waiting items, so the card can say what turning it off cancels.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "tests", ROOT / "shared" / "scripts", ROOT / "voice"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import app_switches as sw  # noqa: E402
from test_app_switches_wp79g1 import BIZ, OWNER, _switch, layer, worker  # noqa: E402,F401
from test_composio_writes_wp79b import call, fake  # noqa: E402,F401
from test_composio_writes_wp79d1c3a import _queue, qb  # noqa: E402,F401

_WRITER = """
import sys
sys.path.insert(0, {scripts!r})
import app_switches as sw
from pathlib import Path
root, kind, rounds = Path(sys.argv[1]), sys.argv[2], int(sys.argv[3])
for i in range(rounds):
    sw.set_choice(root, kind, i % 2 == 0, "own_" + kind.replace("_", ""))
"""


def test_two_processes_never_lose_each_others_writes(tmp_path):
    script = tmp_path / "writer.py"
    script.write_text(_WRITER.format(scripts=str(ROOT / "shared" / "scripts")), encoding="utf-8")
    kinds = list(sw.KINDS)
    rounds = 15   # odd: each writer's last choice is "on"
    procs = [subprocess.Popen([sys.executable, str(script), str(tmp_path), kind, str(rounds)])
             for kind in kinds]
    assert [p.wait(timeout=120) for p in procs] == [0] * len(kinds)
    stored = sw.read(tmp_path)
    assert stored is not None and set(stored) == set(kinds)
    assert all(stored[k]["on"] is True for k in kinds)
    lines = (tmp_path / sw.AUDIT).read_text(encoding="utf-8").splitlines()
    assert len(lines) == rounds * len(kinds)
    assert all(json.loads(line)["action"] == "switch" for line in lines)


def test_status_counts_each_kinds_waiting_items(worker, layer):
    svc, bridge, state, other = worker
    _queue(bridge)
    _queue(bridge, text="Second note for the same invoice, a different one.", number="1051")
    apps = svc.connected_app("status", {"business_id": BIZ})[1]["apps"]
    kinds = {e["kind"]: e for e in apps["quickbooks"]["switches"]}
    assert kinds["quickbooks_messages"]["waiting"] == 2
    assert kinds["quickbooks"]["waiting"] == 0
    assert all("waiting" in e for e in apps["hubspot"]["switches"])


def test_status_has_no_counts_while_the_layer_is_dark(worker, monkeypatch):
    svc, *_ = worker
    monkeypatch.delenv(sw.FLAG, raising=False)
    apps = svc.connected_app("status", {"business_id": BIZ})[1]["apps"]
    assert all("switches" not in one for one in apps.values())


# -- the card (static: the page carries every kind and the agreed words) ----------------------

PAGE = (ROOT / "ui" / "app" / "index.html").read_text(encoding="utf-8")


def test_the_card_names_every_kind_the_owner_can_switch():
    for kind in sw.KINDS:
        assert f"      {kind}: [" in PAGE, kind


@pytest.mark.parametrize("words", [
    "What WorkPal can change",
    "Each change still waits for your yes.",
    "Not ready yet. Coming the week of ",
    "Paused by WorkPal while we fix a problem. ",
    "It comes back on when we\\u2019re done.",
    "It stays off when we\\u2019re done.",
    "' will be cancelled.'",
    "? Anything waiting will be cancelled.'",
    "' waiting change' + (n === 1 ? '' : 's')",
    "'Turned on: ' + label + '. Each change still waits for your yes.'",
    "'Turned off: ' + label + '.'",
    "' cancelled.'",
    "Some still show as waiting. None of them will run while this is off.",
    "If anything of that kind is still waiting, it won\\u2019t run while this is off.",
    "Couldn\\u2019t save. Nothing changed. Try again.",
    "That may not have saved. The switch shows where it is now.",
    "' not ready yet'",
    "' paused'",
    "'What WorkPal can change: ' + kindsLine",
    "Change in Settings",
])
def test_the_card_uses_the_agreed_words(words):
    assert words in PAGE


def test_the_card_never_promises_anything_runs_on_its_own():
    start = PAGE.index("// WP79g-2: what WorkPal can change, per connected app.")
    end = PAGE.index("// WP80: one disconnect core, two surfaces. The Settings row")
    card = PAGE[start:end] if end > start else PAGE[start:start + 12000]
    assert "automatic" not in card.lower()
    assert "role', 'switch'" in card and "aria-disabled" in card
