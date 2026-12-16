"""WP79g-3c: the Settings Disconnect rows confirm inline, not with the browser.

One confirm for both rows (the owner's apps and Google): the question, what
stops, how to get it back, then "Keep connected" (first, focused) and
"Disconnect" (danger). Escape keeps it connected; one box per row; while the
request runs the buttons are aria-disabled (the focus stays), and a failure
keeps the box open with the reason inside it. The way back to Google depends on
the connect road: from Connected apps when it is open, by email to support when
it is off (product manager). The app dialog reads the same words.
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAGE = (ROOT / "ui" / "app" / "index.html").read_text(encoding="utf-8")


def _between(start: str, end: str) -> str:
    a = PAGE.index(start)
    return PAGE[a:PAGE.index(end, a)]


WORDS = _between("window.mwpGoogleStops = ", "window.mwpDisconnectConfirm = ")
HELPER = _between("window.mwpDisconnectConfirm = function(opts){", "  })();")
APPS_ROW = _between("    function disconnect(key, btn){", "    fetch('/api/me'")
GOOGLE_ROW = _between("    function googleDone(removed){", "    fetch('/api/me'")


def test_no_settings_row_uses_the_browser_confirm():
    assert "window.confirm" not in PAGE
    assert "window.mwpDisconnectConfirm({" in APPS_ROW
    assert "window.mwpDisconnectConfirm({" in GOOGLE_ROW


def test_keep_connected_comes_first_has_the_focus_and_escape_keeps_it():
    assert HELPER.index("actions.appendChild(no);") < HELPER.index("actions.appendChild(yes);")
    assert "'mwp-btn mwp-btn--secondary', 'Keep connected'" in HELPER
    assert "'mwp-btn mwp-btn--danger', 'Disconnect'" in HELPER
    assert "      no.focus();\n    };" in HELPER
    assert "ev.key === 'Escape') keepIt();" in HELPER
    assert "if (opts.back) opts.back.focus();" in HELPER
    assert "opts.back.setAttribute('aria-expanded', 'true')" in HELPER


def test_one_box_per_row_and_one_request_per_tap():
    assert "var open = document.getElementById(opts.id);" in HELPER
    assert "if (busy) return;\n        setBusy(true);" in HELPER
    # aria-disabled, not disabled: the focus never drops to the page.
    assert "b.setAttribute('aria-disabled', 'true')" in HELPER
    assert ".disabled = true" not in HELPER
    assert "id: 'capp-disconnect-' + key," in APPS_ROW
    # A re-render mid-request can't start a second one for the same app.
    assert "if (disconnecting[key]) return;" in PAGE
    assert "disconnecting[key] = true;" in APPS_ROW
    assert "id: 'gdata-disconnect-confirm'," in GOOGLE_ROW


def test_a_failure_keeps_the_box_open_and_never_sticks():
    assert "running.catch(function(){ return false; })" in HELPER
    assert "catch (err) { running = Promise.resolve(false); }" in HELPER
    assert "oops.setAttribute('role', 'alert');" in HELPER
    assert "oops.textContent = opts.fail;" in HELPER
    assert "setBusy(false);" in HELPER
    # A row rebuilt while the request ran: the error goes to the usual place.
    assert "if (!box.parentNode){" in HELPER and "opts.done(false);" in HELPER
    assert "fail: app.name + ' couldn\\u2019t be disconnected just now." in APPS_ROW
    assert "fail: 'Google couldn\\u2019t be disconnected just now." in GOOGLE_ROW


def test_the_way_back_to_google_depends_on_the_road():
    assert ("window.mwpGoogleBackOpen = 'You can connect it again any time from Connected "
            "apps.';") in WORDS
    assert ("window.mwpGoogleBack = 'To connect it again, email support@jobos.us. We reply "
            "within one business day.';") in WORDS
    assert ("return window.mwpGoogleRoadOpen() ? window.mwpGoogleBackOpen : "
            "window.mwpGoogleBack;") in WORDS
    assert "window.mwpGoogleConnectAvailable && window.mwpGoogleConnectAvailable()" in WORDS
    # The row and the dialog read the choice when the confirm opens.
    assert "window.mwpGoogleBackNow().split(address)" in HELPER
    dialog = _between("    function disconnectStops(key, route){", "    function fillList(")
    assert "return route === 'app' ? window.mwpAppBack : window.mwpGoogleBackNow();" in dialog
    # And the line after a disconnect says the same.
    for where in (GOOGLE_ROW, PAGE):
        assert "'You can connect it again from Connected apps.'" in where
        assert "'To connect it again, email support@jobos.us.'" in where


def test_the_words_are_the_product_managers():
    assert ("window.mwpGoogleStops = 'WorkPal stops reading your mail, calendar and files, and "
            "your briefs won\\u2019t include them. Nothing in Google is deleted or changed.';") in WORDS
    assert "window.mwpAppBack = 'You can connect again any time.';" in WORDS
    assert "question: 'Disconnect ' + app.name + '?'," in APPS_ROW
    assert "stops: app.stops," in APPS_ROW
    assert "question: 'Disconnect Google?'," in GOOGLE_ROW
    assert "stops: window.mwpGoogleStops," in GOOGLE_ROW
    assert "mail.href = 'mailto:' + address + '?subject='" in HELPER
    assert "We reply within one business day" not in HELPER


def test_the_app_dialog_matches_the_rows():
    assert "' You can connect again any time.'" not in PAGE
    assert "disconnectStops(dlgKey, route) + ' ' + disconnectBack(route);" in PAGE
    confirm = _between("<div data-dialog-disconnect-confirm", "</div>\n            </div>")
    assert 'role="group"' in confirm
    assert confirm.index("data-dialog-disconnect-no") < confirm.index("data-dialog-disconnect-yes")
    assert 'mwp-btn mwp-btn--danger" type="button" data-dialog-disconnect-yes' in confirm


def test_a_google_box_never_outlives_the_connection():
    disconnect = _between("    function disconnectGoogle(){", "    window.mwpGoogleDisconnectAvailable")
    assert "document.getElementById('gdata-disconnect-confirm')" in disconnect


def test_the_old_comments_no_longer_say_window_confirm():
    assert "confirms with window.confirm" not in PAGE
    assert PAGE.count("confirms inline (WP79g-3c)") == 2


def test_everything_is_set_as_text():
    assert "innerHTML" not in HELPER
