"""WP79g-3b: the "New" tag on a kind WorkPal newly offers, and the waiting
items named in the turn-off confirm.

"New" is recorded lazily, per kind: the first status read writes the quiet
baseline (no tags), and a kind the ceiling allows later is tagged for a week or
until the owner touches its switch. The confirm names up to three waiting items
by the queue's own title (plain text, cut near 60 characters, never a body), and
the turn-off is refused when the list changed since the owner saw it.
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
import composio_writes as cw  # noqa: E402
import state_db  # noqa: E402
from test_app_switches_wp79g1 import BIZ, OWNER, layer, worker  # noqa: E402,F401
from test_composio_writes_wp79b import ALL, call, fake  # noqa: E402,F401
from test_composio_writes_wp79d1c3a import SWITCHED, _queue, qb  # noqa: E402,F401

DAY = 24 * 3600
T0 = 1_800_000_000.0



def test_the_first_read_is_a_quiet_baseline(tmp_path, layer):
    assert sw.new_kinds(tmp_path, ["quickbooks", "hubspot"], T0) == set()
    data = json.loads(sw.path(tmp_path).read_text(encoding="utf-8"))
    assert data["offered"] == {"quickbooks": 0.0, "hubspot": 0.0}
    assert data["kinds"] == {}                       # no choice made for the owner
    assert sw.choices(tmp_path)["quickbooks"] is True


def test_a_kind_offered_after_the_baseline_is_new_for_a_week(tmp_path, layer):
    sw.new_kinds(tmp_path, ["quickbooks"], T0)
    assert sw.new_kinds(tmp_path, ["quickbooks", "outlook"], T0 + 60) == {"outlook"}
    assert sw.new_kinds(tmp_path, ["quickbooks", "outlook"], T0 + 6 * DAY) == {"outlook"}
    assert sw.new_kinds(tmp_path, ["quickbooks", "outlook"], T0 + 60 + 7 * DAY) == set()


def test_touching_the_switch_clears_the_tag(tmp_path, layer):
    sw.new_kinds(tmp_path, ["quickbooks"], T0)
    sw.new_kinds(tmp_path, ["quickbooks", "outlook"], T0 + 60)
    sw.set_choice(tmp_path, "outlook", True, OWNER, clock=T0 + 120)
    assert sw.new_kinds(tmp_path, ["quickbooks", "outlook"], T0 + 180) == set()


def test_a_kind_that_leaves_and_comes_back_is_not_tagged_again(tmp_path, layer):
    sw.new_kinds(tmp_path, ["quickbooks"], T0)
    sw.new_kinds(tmp_path, ["quickbooks", "outlook"], T0 + 60)
    sw.new_kinds(tmp_path, ["quickbooks"], T0 + 8 * DAY)            # paused for a while
    assert sw.new_kinds(tmp_path, ["quickbooks", "outlook"], T0 + 9 * DAY) == set()


def test_every_write_keeps_the_record(tmp_path, layer):
    sw.new_kinds(tmp_path, ["quickbooks"], T0)
    sw.new_kinds(tmp_path, ["quickbooks", "outlook"], T0 + 60)
    sw.set_choice(tmp_path, "quickbooks", False, OWNER, clock=T0 + 90)
    sw.migrate(tmp_path, ["hubspot"], clock=T0 + 100)
    data = json.loads(sw.path(tmp_path).read_text(encoding="utf-8"))
    assert data["offered"] == {"quickbooks": 0.0, "outlook": T0 + 60}
    assert sw.new_kinds(tmp_path, ["quickbooks", "outlook"], T0 + 200) == {"outlook"}


def test_a_damaged_file_shows_no_tags(tmp_path, layer):
    sw.path(tmp_path).parent.mkdir(parents=True)
    sw.path(tmp_path).write_text("{not json", encoding="utf-8")
    assert sw.new_kinds(tmp_path, ["quickbooks"], T0) == set()
    assert sw.path(tmp_path).read_text(encoding="utf-8") == "{not json"   # never overwritten


def test_status_tags_only_a_kind_the_owner_can_switch(qb, layer, monkeypatch):
    bridge, *_ = qb
    monkeypatch.setenv(cw.FLAG, ALL)
    first = cw.switches(bridge.root)
    assert not any(e.get("new") for app in first.values() for e in app)
    monkeypatch.setenv(cw.FLAG, SWITCHED)                      # RoseDen adds one kind
    states = {e["kind"]: e for app in cw.switches(bridge.root).values() for e in app}
    assert [k for k, e in states.items() if e.get("new")] == ["quickbooks_messages"]
    # Not ready and paused kinds are never tagged.
    assert all(not e.get("new") for e in states.values()
               if e["state"] in ("not_ready", "paused"))


_WRITER = """
import sys
sys.path.insert(0, {scripts!r})
import app_switches as sw
from pathlib import Path
root, kind, i = Path(sys.argv[1]), sys.argv[2], int(sys.argv[3])
sw.note_offered(root, [kind], 1800000000.0 + i)
sw.set_choice(root, kind, True, "own_" + kind.replace("_", ""))
"""


def test_two_processes_never_lose_each_others_record(tmp_path):
    sw.note_offered(tmp_path, [], 0)                          # the baseline: nothing yet
    script = tmp_path / "writer.py"
    script.write_text(_WRITER.format(scripts=str(ROOT / "shared" / "scripts")), encoding="utf-8")
    kinds = list(sw.KINDS)
    procs = [subprocess.Popen([sys.executable, str(script), str(tmp_path), k, str(i)])
             for i, k in enumerate(kinds)]
    assert [p.wait(timeout=120) for p in procs] == [0] * len(kinds)
    data = json.loads(sw.path(tmp_path).read_text(encoding="utf-8"))
    assert set(data["offered"]) == set(kinds) and set(data["kinds"]) == set(kinds)


# -- the waiting items in the confirm ------------------------------------------------------

@pytest.mark.parametrize("summary, title", [
    ("Invoice 1042 to Oak & Ivy", "Invoice 1042 to Oak & Ivy"),
    ("  Re:\tlunch\n  plans ", "Re: lunch plans"),
    ("", "A waiting change"),
    ("<img src=x onerror=alert(1)> invoice", "<img src=x onerror=alert(1)> invoice"),
    ("Add a message to invoice 1050 for Juniper about the second payment and the late fee",
     "Add a message to invoice 1050 for Juniper about the second…"),
])
def test_titles_are_plain_short_text(summary, title):
    assert cw.short_title({"summary": summary, "payload": {"body": "SECRET"}}) == title


def test_status_names_the_first_three_waiting_items_and_never_a_body(worker, layer):
    svc, bridge, *_ = worker
    for n in range(4):
        _queue(bridge, text=f"Private note number {n} for the customer.", number="1050" if n % 2 else "1051")
    apps = svc.connected_app("status", {"business_id": BIZ})[1]["apps"]
    entry = {e["kind"]: e for e in apps["quickbooks"]["switches"]}["quickbooks_messages"]
    assert entry["waiting"] == 4 and len(entry["waiting_items"]) == 3
    assert not any("Private note" in t for t in entry["waiting_items"])
    assert "waiting_items" not in {e["kind"]: e for e in apps["quickbooks"]["switches"]}["quickbooks"]


def test_a_turn_off_is_refused_when_the_list_changed(worker, layer):
    svc, bridge, *_ = worker
    first, _ = _queue(bridge)
    body = {"business_id": BIZ, "kind": "quickbooks_messages", "on": False,
            "owner_id": OWNER, "expect_waiting": 0}
    status, out = svc.connected_app("switch", body)
    assert status == 409 and out["error"] == "waiting_changed"
    assert out["waiting"] == 1 and len(out["waiting_items"]) == 1
    assert sw.read(bridge.root) == {}                                   # nothing saved
    assert state_db.get_pending_action(bridge._config, first)["state"] == "requested"
    status, out = svc.connected_app("switch", {**body, "expect_waiting": 1})
    assert status == 200 and out["cancelled"] == 1
    assert state_db.get_pending_action(bridge._config, first)["state"] == "cancelled"


@pytest.mark.parametrize("bad", [-1, True, "1", 1.5])
def test_a_bad_count_is_refused(worker, layer, bad):
    svc, bridge, *_ = worker
    status, out = svc.connected_app("switch", {
        "business_id": BIZ, "kind": "quickbooks_messages", "on": False, "owner_id": OWNER,
        "expect_waiting": bad})
    assert status == 400 and out["error"] == "expect_waiting_must_be_a_count"
    assert sw.read(bridge.root) == {}


def test_the_web_passes_titles_and_the_tag_as_plain_fields():
    from web_auth import AuthService

    clean = AuthService._clean_switches([
        {"kind": "outlook", "state": "on", "new": True, "waiting": 2,
         "waiting_items": ["Draft to Ada", "x" * 200, 7, "\u0000bad\u0007"]},
        {"kind": "quickbooks_customers", "state": "not_ready", "new": True},
    ])
    assert clean[0] == {"kind": "outlook", "state": "on", "new": True, "waiting": 2,
                        "waiting_items": ["Draft to Ada", "x" * 80]}
    assert "new" not in clean[1]


# -- the card (static) -----------------------------------------------------------------------

PAGE = (ROOT / "ui" / "app" / "index.html").read_text(encoding="utf-8")


@pytest.mark.parametrize("words", [
    "'New: WorkPal can now suggest this.'",
    "'This cancels ' + changes(n) + (titles.length ? ':' : '.')",
    "This hasn\\u2019t gone out. A cancelled change can\\u2019t be brought back.",
    "e.new = false;",
    "payload.expect_key = expect.key",
    "'mwp-btn mwp-btn--danger', 'Turn off'",
    "'mwp-badge mwp-badge--new'",
    "'\\u2026and ' + (n - titles.length) + ' more'",
    "None of these have gone out. Cancelled changes can\\u2019t be brought back.",
    "The list changed while you were looking. Here it is now.",
    "\\u201d? Nothing is waiting now.'",
    "payload.expect_waiting = expect.n",
])
def test_the_card_uses_the_agreed_words(words):
    assert words in PAGE


def test_titles_are_shown_as_text_never_markup():
    start = PAGE.index("// WP79g-2: what WorkPal can change, per connected app.")
    end = PAGE.index("// WP80: one disconnect core, two surfaces. The Settings row")
    card = PAGE[start:end]
    assert "innerHTML" not in card and "insertAdjacentHTML" not in card
    assert "make('li', '', String(t))" in card
    assert "no.focus();   // the safe choice" in card
    assert card.index("actions.appendChild(no);") < card.index("actions.appendChild(yes);")
    assert "ul.setAttribute('role', 'list')" in card


def test_the_baseline_covers_a_paused_kind_so_it_is_never_new_later(qb, layer, monkeypatch):
    bridge, *_ = qb
    monkeypatch.setenv(cw.FLAG, "outlook,quickbooks")         # HubSpot paused on day one
    cw.switches(bridge.root)
    monkeypatch.setenv(cw.FLAG, ALL)                          # back on
    states = {e["kind"]: e for app in cw.switches(bridge.root).values() for e in app}
    assert not states["hubspot"].get("new")


def test_an_empty_ceiling_on_day_one_causes_no_burst_later(qb, layer, monkeypatch):
    bridge, *_ = qb
    monkeypatch.setenv(cw.FLAG, "")
    cw.switches(bridge.root)
    monkeypatch.setenv(cw.FLAG, ALL)
    assert not any(e.get("new") for app in cw.switches(bridge.root).values() for e in app)


def test_a_migration_run_does_not_clear_the_tag(tmp_path, layer):
    sw.new_kinds(tmp_path, ["quickbooks"], T0)
    sw.new_kinds(tmp_path, ["quickbooks", "outlook"], T0 + 60)
    sw.migrate(tmp_path, ["outlook"], clock=T0 + 120)
    assert sw.new_kinds(tmp_path, ["quickbooks", "outlook"], T0 + 180) == {"outlook"}


def test_the_same_count_but_different_items_is_refused(worker, layer):
    svc, bridge, *_ = worker
    first, _ = _queue(bridge)
    apps = svc.connected_app("status", {"business_id": BIZ})[1]["apps"]
    shown = {e["kind"]: e for e in apps["quickbooks"]["switches"]}["quickbooks_messages"]
    assert shown["waiting"] == 1 and len(shown["waiting_key"]) == 16
    # The owner looks at [first]; it is cancelled elsewhere and another arrives.
    state_db.cancel_waiting_action(bridge._config, first, reason="test")
    other, _ = _queue(bridge, text="A different note the owner never saw.", number="1051")
    body = {"business_id": BIZ, "kind": "quickbooks_messages", "on": False, "owner_id": OWNER,
            "expect_waiting": 1, "expect_key": shown["waiting_key"]}
    status, out = svc.connected_app("switch", body)
    assert status == 409 and out["waiting"] == 1 and out["waiting_key"] != shown["waiting_key"]
    assert state_db.get_pending_action(bridge._config, other)["state"] == "requested"
    status, out = svc.connected_app("switch", {**body, "expect_key": out["waiting_key"]})
    assert status == 200 and out["cancelled"] == 1


def test_only_the_items_shown_are_cancelled(qb, layer):
    bridge, *_ = qb
    shown, _ = _queue(bridge)
    later, _ = _queue(bridge, text="Queued after the owner looked.", number="1051")
    out = cw.switch_kind(bridge.root, bridge._config, "quickbooks_messages", False, OWNER,
                         only=[shown])
    assert out["cancelled"] == 1
    assert state_db.get_pending_action(bridge._config, shown)["state"] == "cancelled"
    # The later one stays waiting, and won't run while this is off.
    assert state_db.get_pending_action(bridge._config, later)["state"] == "requested"
    assert not cw.type_on(cw.INVOICE_MESSAGE, root=bridge.root)


def test_turning_on_skips_the_list_check(worker, layer):
    svc, bridge, *_ = worker
    _queue(bridge)
    sw.set_choice(bridge.root, "quickbooks_messages", False, OWNER)
    status, out = svc.connected_app("switch", {
        "business_id": BIZ, "kind": "quickbooks_messages", "on": True, "owner_id": OWNER,
        "expect_waiting": 0, "expect_key": "0" * 16})
    assert status == 200 and out["on"] is True


class _Worker:
    def __init__(self, answer):
        self.answer, self.sent = answer, []

    def connected_app(self, step, body):
        self.sent.append((step, dict(body)))
        return self.answer


def _web(answer):
    from web_auth import AuthService

    auth = object.__new__(AuthService)
    worker = _Worker(answer)
    auth._google_data_road = lambda owner_id: (worker, "biz-1")
    return auth, worker


def test_the_web_passes_the_409_through_with_plain_fields():
    auth, worker = _web((409, {"error": "waiting_changed", "waiting": 2,
                               "waiting_items": ["<b>x</b>", "y"], "waiting_key": "a" * 16,
                               "detail": "never passed"}))
    status, out = auth.app_switch_for(OWNER, "outlook", False, 1, "b" * 16)
    assert status == 409 and out == {"error": "waiting_changed", "waiting": 2,
                                     "waiting_items": ["<b>x</b>", "y"], "waiting_key": "a" * 16}
    assert worker.sent[0][1]["expect_waiting"] == 1 and worker.sent[0][1]["expect_key"] == "b" * 16


def test_the_web_drops_the_check_when_turning_on_and_refuses_bad_keys():
    auth, worker = _web((200, {"on": True}))
    assert auth.app_switch_for(OWNER, "outlook", True, 1, "b" * 16)[0] == 200
    assert "expect_waiting" not in worker.sent[0][1] and "expect_key" not in worker.sent[0][1]
    assert auth.app_switch_for(OWNER, "outlook", False, None, "../../x")[1] == {
        "error": "expect_key_must_be_a_key"}
