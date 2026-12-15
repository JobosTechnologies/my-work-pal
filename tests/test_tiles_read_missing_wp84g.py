"""WP84g: a Google grant that can't read mail is marked on the Gmail and
Calendar tiles, in their dialog and in Settings' Google section, so
nothing still says plain "Connected" beside Home's "Let WorkPal read
your email" row."""
from __future__ import annotations

import re
from pathlib import Path

APP = (Path(__file__).resolve().parents[1] / "ui" / "app" / "index.html").read_text(encoding="utf-8")


def _signal_block() -> str:
    start = APP.index("// WP84g: a grant that can't read mail")
    return APP[start:APP.index("if (window.mwpApplyGoogleProblem) window.mwpApplyGoogleProblem();", start)]


def test_the_shared_signal_carries_no_access_and_the_settings_flag():
    block = _signal_block()
    assert "p === 'reconnect' || p === 'no_access'" in block
    assert "var s = (got[1] && got[1].settings) || {};" in block
    assert "s.email_read_missing === true) return 'no_access'" in block
    assert "Promise.all([scanOnce(), settingsOnce()])" in block


def test_the_signal_stays_off_when_nothing_is_wrong():
    # No problem and no flag: no state is published, so no tile changes.
    assert "if (!state.email && !state.calendar) return;" in _signal_block()


def test_the_tile_pill_names_the_reason():
    block = _signal_block()
    assert "'Can\\u2019t read inbox'" in block and "'Can\\u2019t read calendar'" in block
    assert "'Reconnect needed'" in block
    assert "tile.setAttribute('data-app-problem', state[kind]);" in block


def test_the_tile_dialog_explains_a_grant_that_cannot_read():
    assert "card.getAttribute('data-app-problem') === 'no_access'" in APP
    assert ("'Google is connected, but WorkPal can\\u2019t read ' + naWhat\n"
            "            + ', so your brief leaves it out. Tap Reconnect and tick every box Google shows.'") in APP


def test_settings_google_section_says_cannot_read_not_stopped_working():
    start = APP.index("// WP84g: connected, but the grant never let WorkPal read these.")
    block = APP[start - 700:start + 1800]
    assert "return !p[k] || p[k] === 'no_access';" in block
    assert "Tap Reconnect Google and tick every box Google shows." in block
    assert "Our support team has been told and will fix ' + them" in block
    assert "Email support@jobos.us and we\\u2019ll reconnect ' + them + ' within one business day." in block
    assert "stopped working" not in block[block.index("WP84g"):block.index("} else if (sectionNote)")]


def test_a_dead_connection_keeps_the_reconnect_wording():
    # A revoked or expired sign-in ("reconnect") is unchanged.
    assert APP.count("'The connection to Google stopped working, so WorkPal couldn\\u2019t read '") >= 2


def test_existing_problem_checks_still_read_truthy():
    # Older readers test p.email / p.calendar for truth; both words are truthy.
    assert re.search(r"var bad = !!\(p && \(p\.email \|\| p\.calendar\)", APP)


# --- The script itself, run in Node against the real response shapes ---

import json
import shutil
import subprocess

import pytest

NODE = shutil.which("node")


def _wp81_script() -> str:
    start = APP.index("    window.mwpSupportReconnect = function(what){")
    start = APP.rindex("(function(){", 0, start)
    end = APP.index("  })();\n</script>", start) + len("  })();")
    return APP[start:end]


HARNESS = r"""
const replies = JSON.parse(process.argv[process.argv.length - 1]);
const tiles = {};
function makeTile(key){
  const t = { attrs: {}, pill: { className: '', innerHTML: '' } };
  t.setAttribute = (k, v) => { t.attrs[k] = v; };
  t.querySelector = () => t.pill;
  tiles[key] = t;
  return t;
}
['gmail', 'gcal'].forEach(makeTile);
global.window = {};
global.document = { querySelector: (sel) => {
  const m = /data-app-key="([^"]+)"/.exec(sel);
  return m ? tiles[m[1]] || null : null;
}};
global.fetch = (url) => Promise.resolve({
  ok: url in replies,
  json: () => Promise.resolve(replies[url]),
});
SCRIPT
setTimeout(() => {
  const out = {};
  for (const k of Object.keys(tiles)) out[k] = { attrs: tiles[k].attrs, pill: tiles[k].pill.innerHTML };
  out.state = window.mwpGoogleProblemState || null;
  console.log(JSON.stringify(out));
}, 50);
"""


def _run(replies: dict) -> dict:
    code = HARNESS.replace("SCRIPT", _wp81_script())
    done = subprocess.run([NODE, "-e", code, json.dumps(replies)],
                          capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert done.returncode == 0, done.stderr[-800:]
    return json.loads(done.stdout)


ME = {"email": "owner@example.com"}


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_settings_flag_marks_gmail_before_any_run():
    # The real /api/settings shape wraps the fields in "settings".
    out = _run({"/api/me": ME, "/api/scan": {"connections": {"problems": {}}},
                "/api/settings": {"settings": {"email_read_missing": True}}})
    assert out["state"]["email"] == "no_access"
    assert out["gmail"]["attrs"]["data-app-problem"] == "no_access"
    assert "Can’t read inbox" in out["gmail"]["pill"]
    assert out["gcal"]["attrs"] == {}


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_a_flag_at_the_wrong_level_marks_nothing():
    out = _run({"/api/me": ME, "/api/scan": {"connections": {"problems": {}}},
                "/api/settings": {"email_read_missing": True}})
    assert out["state"] is None
    assert out["gmail"]["attrs"] == {}


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_record_words_and_told_kinds_are_published():
    out = _run({"/api/me": ME,
                "/api/scan": {"connections": {"problems": {"email": "no_access", "calendar": "reconnect"},
                                              "support_alerted": ["email"]}},
                "/api/settings": {"settings": {}}})
    assert out["state"]["email"] == "no_access"
    assert out["state"]["calendar"] == "reconnect"
    assert out["state"]["told"] == ["email"]
    assert out["gmail"]["attrs"]["data-app-told"] == "email"
    assert "Reconnect needed" in out["gcal"]["pill"]


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_passing_failures_and_signed_out_mark_nothing():
    out = _run({"/api/me": ME,
                "/api/scan": {"connections": {"problems": {"email": "retry", "calendar": "partial"}}},
                "/api/settings": {"settings": {}}})
    assert out["state"] is None
    out = _run({"/api/scan": {"connections": {"problems": {"email": "no_access"}}}})
    assert out["state"] is None and out["gmail"]["attrs"] == {}
