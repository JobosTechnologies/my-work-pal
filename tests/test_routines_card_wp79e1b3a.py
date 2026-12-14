"""WP79e-1b-3a: change a routine in place on the app card, and the Home
line for drafts a run left waiting.

The worker writes every read-back and result line; the page only shows
them. A change needs the owner's yes to its read-back, keeps the same
routine (id, pause state, last run), and uses the same words as a call.
Home only points at the card's waiting list; nothing approves from Home.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "tests", ROOT / "shared" / "scripts", ROOT / "voice"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from test_routines_wp79e1 import NOW, NY, ON, make, ran_once, service, web  # noqa: E402,F401

from mwp_voice import routines as rt  # noqa: E402

PAGE = (ROOT / "ui" / "app" / "index.html").read_text(encoding="utf-8")


def _script():
    start = PAGE.index("// WP79e-1: routines. The owner's scheduled jobs")
    return PAGE[start:PAGE.index("</script>", start)]


# -- the worker API --------------------------------------------------------------------


def test_preview_change_reads_back_in_the_calls_words(tmp_path):
    svc, _b = service(tmp_path)
    r = make(tmp_path)
    status, body = svc.change_routines({"action": "preview_change", "id": r["id"],
                                        "cadence": "weekly", "time": "10:00", "days": [1]})
    assert status == 200
    assert body["readback"] == ("Move your invoice chase from Mondays at 9 to Tuesdays at 10 in "
                                "the morning?")
    assert rt.RoutinesStore(tmp_path).get(r["id"])["days"] == [0]        # nothing moved yet


def test_reschedule_needs_the_yes_and_keeps_the_same_routine(tmp_path):
    svc, bridge = service(tmp_path)
    r, run_id = ran_once(tmp_path, bridge)
    store = rt.RoutinesStore(tmp_path)
    store.set_paused(r["id"], True)
    before = store.get(r["id"])
    ask = {"action": "reschedule", "id": r["id"], "cadence": "weekly", "time": "10:00",
           "days": [1]}
    assert svc.change_routines(ask) == (409, {"error": "readback_required"})
    status, body = svc.change_routines({**ask, "readback_confirmed": True})
    assert status == 200
    assert body["message"] == "Done. It's still paused, so it won't run until you resume it."
    after = store.get(r["id"])
    assert (after["id"], after["paused"], after["last_run"], after["last_period"]) == (
        before["id"], True, before["last_run"], before["last_period"])
    assert (after["days"], after["time"]) == ([1], "10:00")
    assert body["routine"]["id"] == r["id"] and body["routine"]["when"].startswith("Tuesdays")


def test_reschedule_says_the_next_run_when_running(tmp_path):
    svc, _b = service(tmp_path)
    r = make(tmp_path)
    status, body = svc.change_routines({"action": "reschedule", "id": r["id"], "cadence": "daily",
                                        "time": "08:00", "readback_confirmed": True})
    assert status == 200 and body["message"].startswith("Done. Next run ")


def test_unchanged_duplicate_gone_and_bad_schedules(tmp_path):
    svc, _b = service(tmp_path)
    r = make(tmp_path)
    make(tmp_path, days=[1], time="10:00")
    same = {"action": "preview_change", "id": r["id"], "cadence": "weekly", "time": "09:00",
            "days": [0]}
    assert svc.change_routines(same) == (409, {"error": "unchanged",
                                               "message": "It already runs Mondays at 9."})
    taken = {**same, "time": "10:00", "days": [1]}
    assert svc.change_routines(taken) == (409, {
        "error": "same_schedule",
        "message": "Another routine already chases your invoices on Tuesdays at 10."})
    assert svc.change_routines({**taken, "action": "reschedule", "readback_confirmed": True})[0] \
        == 409
    gone = svc.change_routines({**same, "id": "r-nope"})
    assert gone == (404, {"error": "not_found", "message": "That routine's gone."})
    assert svc.change_routines({**same, "time": "9am"})[0] == 400


def test_the_call_and_the_card_say_the_same_after_a_move(tmp_path):
    from datetime import datetime, timezone

    from mwp_voice import routine_voice as rv

    store = rt.RoutinesStore(tmp_path)
    r = make(tmp_path)
    moved = store.reschedule(r["id"], {"cadence": "weekly", "time": "10:00", "days": [1]},
                             now=datetime.now(timezone.utc))
    assert rv.apply(store, {"action": "change", "routine_id": r["id"],
                            "schedule": {"cadence": "weekly", "time": "11:00", "days": [1]}},
                    datetime.now(timezone.utc), NY).startswith("Done. Next run ")
    assert rv.moved_line(moved, datetime.now(timezone.utc), NY).startswith("Done. Next run ")


# -- the web tier --------------------------------------------------------------------------


def test_web_forwards_only_clean_change_fields(web):
    server = web(routines=True)
    cookie = server.login("google")
    status, _ = server.post_json("/api/routines", cookie, {
        "action": "reschedule", "id": "r-1", "cadence": "weekly", "time": "10:00", "days": [1],
        "readback_confirmed": True, "paused": True, "kind": "chase_invoices", "extra": "x"})
    assert status == 200
    assert server.worker.calls_to("/internal/routines")[-1][3] == {
        "action": "reschedule", "id": "r-1", "cadence": "weekly", "time": "10:00", "days": [1],
        "readback_confirmed": True}
    server.post_json("/api/routines", cookie, {"action": "preview_change", "id": "r-1",
                                               "cadence": "daily", "time": "08:00"})
    assert server.worker.calls_to("/internal/routines")[-1][3] == {
        "action": "preview_change", "id": "r-1", "cadence": "daily", "time": "08:00"}
    assert server.post_json("/api/routines", cookie, {"action": "reschedule", "id": "r-1",
                                                      "cadence": 3, "time": "08:00"})[0] == 400


# -- the page ------------------------------------------------------------------------------


def test_card_change_reuses_the_picker_inside_the_row_and_needs_the_yes():
    js = _script()
    assert "button('Change')" in js and "data-rt-act', 'change'" in js
    assert "rowEl.appendChild(form)" in js                       # opens in the row, not below
    assert "if (list.contains(form)) closeChange();" in js       # never cleared with a row
    assert "'Change when it runs'" in js and "'Yes, move it'" in js
    assert "action: 'preview_change'" in js
    move_at = js.index("action: 'reschedule', id: id, readback_confirmed: true")
    assert js.index("rbText.textContent = res.body.readback") < move_at
    assert "say('Nothing changed.')" in js
    assert "button('Remove', 'mwp-btn mwp-btn--ghost')" in js
    assert 'id="rt-form-title" tabindex="-1"' in PAGE and 'aria-labelledby="rt-form-title"' in PAGE


def test_a_late_read_back_never_lands_on_another_action():
    js = _script()
    sub = js[js.index("form.addEventListener('submit'"):js.index("rbNo.addEventListener('click'")]
    assert "var asked = mode ? mode.id : null;" in sub
    assert sub.index("if ((mode ? mode.id : null) !== asked) return;") < sub.index("pending = s;")
    oc = js[js.index("function openChange("):js.index("function post(")]
    assert oc.index("if (busy) return;") < oc.index("closeChange();")
    assert "if (busy) return;\n      closeReadback();" in js.replace("\r\n", "\n")   # openForm
    offer = js[js.index("window.mwpRoutineOffer = function(){"):]
    assert offer.index("if (busy) return;") < offer.index("closeChange();")


def test_change_can_be_backed_out_before_review_and_focus_is_kept():
    assert 'id="rt-change-cancel" hidden>Cancel</button>' in PAGE
    js = _script()
    assert "changeCancel.addEventListener('click', cancelChange);" in js
    assert "e.key === 'Escape' && mode" in js
    assert js.count("refocus = 'heading';\n          load();".replace("\n", "\r\n" if "\r\n" in js else "\n")) >= 3
    assert "extraOpt.parentNode.removeChild(extraOpt);" in js
    assert "box.setAttribute('aria-labelledby', head.id);" in js


def test_home_recounts_after_any_approval_or_coming_back():
    js = _script()
    assert "document.addEventListener('mwp:queue-changed', recount);" in js
    assert "document.visibilityState === 'visible'" in js
    rc = js[js.index("function recount()"):js.index("document.addEventListener('mwp:queue-changed'")]
    assert "approve" not in rc                                   # it only counts
    assert PAGE.count("document.dispatchEvent(new Event('mwp:queue-changed'));") == 2  # approve, reject
    assert 'aria-label="Review invoice reminders waiting for your yes"' in PAGE


def test_home_line_points_at_the_card_and_never_approves():
    assert re.search(r'<section class="home-section rt-offer rt-home" id="rt-home"[^>]*hidden>',
                     PAGE)
    home_at = PAGE.index('id="rt-home"')
    assert PAGE.index('id="needs-you-section"') < home_at          # outside Needs you
    js = _script()
    start = js.index("function renderHome(rows)")
    home_js = js[start:js.index("function load()", start)]
    assert "' invoice reminders waiting for your yes'" in home_js
    assert "'1 invoice reminder waiting for your yes'" in home_js
    assert "r.waiting.length" in home_js                         # what waits now, not drafted
    assert "approve" not in home_js and "/api/" not in home_js
    assert "'rt-wait-' + r.run_id" in js and "box.focus()" in home_js
