"""WP79g-3c: the Settings Disconnect rows confirm inline, not with the browser.

One confirm for both rows (the owner's apps and Google): the question, what
stops, how to get it back, then "Keep connected" (first, focused) and
"Disconnect" (danger). Escape keeps it connected; one box per row; both buttons
are disabled while the request runs. Google has no self-serve way back yet, so
neither the row nor the app dialog says "any time" for it (product manager).
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAGE = (ROOT / "ui" / "app" / "index.html").read_text(encoding="utf-8")


def _between(start: str, end: str) -> str:
    a = PAGE.index(start)
    return PAGE[a:PAGE.index(end, a)]


HELPER = _between("window.mwpDisconnectConfirm = function(opts){", "  })();")
APPS_ROW = _between("    function disconnect(key, btn){", "    fetch('/api/me'")
GOOGLE_ROW = _between("    function googleDone(removed){", "    fetch('/api/me'")


def test_no_settings_row_uses_the_browser_confirm():
    assert "window.confirm" not in APPS_ROW
    assert "window.confirm" not in GOOGLE_ROW
    assert "window.confirm" not in PAGE
    assert "window.mwpDisconnectConfirm({" in APPS_ROW
    assert "window.mwpDisconnectConfirm({" in GOOGLE_ROW


def test_keep_connected_comes_first_has_the_focus_and_escape_keeps_it():
    assert HELPER.index("actions.appendChild(no);") < HELPER.index("actions.appendChild(yes);")
    assert "'mwp-btn mwp-btn--secondary', 'Keep connected'" in HELPER
    assert "'mwp-btn mwp-btn--danger', 'Disconnect'" in HELPER
    assert HELPER.rstrip().endswith("no.focus();\n    };") or "      no.focus();\n    };" in HELPER
    assert "ev.key === 'Escape') keepIt();" in HELPER
    assert "if (opts.back) opts.back.focus();" in HELPER


def test_one_box_per_row_and_one_request_per_tap():
    assert "var open = document.getElementById(opts.id);" in HELPER
    assert "if (yes.disabled) return;\n        yes.disabled = true;\n        no.disabled = true;" in HELPER
    assert "id: 'capp-disconnect-' + key," in APPS_ROW
    assert "id: 'gdata-disconnect-confirm'," in GOOGLE_ROW


def test_the_words_are_the_product_managers_and_have_one_source():
    assert ("window.mwpGoogleStops = 'WorkPal stops reading your mail, calendar and files, and "
            "your briefs won\\u2019t include them. Nothing in Google is deleted or changed.';") in PAGE
    assert ("window.mwpGoogleBack = 'To connect it again, email support@jobos.us. We reply "
            "within one business day.';") in PAGE
    assert "window.mwpAppBack = 'You can connect again any time.';" in PAGE
    assert "question: 'Disconnect ' + app.name + '?'," in APPS_ROW
    assert "stops: app.stops," in APPS_ROW
    assert "question: 'Disconnect Google?'," in GOOGLE_ROW
    assert "stops: window.mwpGoogleStops," in GOOGLE_ROW
    # The address is a link, as the other support notes are.
    assert "mail.href = 'mailto:support@jobos.us';" in HELPER


def test_the_app_dialog_never_promises_google_any_time():
    dialog = _between("    function disconnectStops(key, route){", "    function fillList(")
    assert "return window.mwpGoogleStops;" in dialog
    assert "return route === 'app' ? window.mwpAppBack : window.mwpGoogleBack;" in dialog
    assert "disconnectStops(dlgKey, route) + ' ' + disconnectBack(route);" in PAGE
    assert "' You can connect again any time.'" not in PAGE


def test_the_old_comments_no_longer_say_window_confirm():
    assert "confirms with window.confirm" not in PAGE
    assert PAGE.count("confirms inline (WP79g-3c)") == 2


def test_the_titles_and_words_are_set_as_text():
    assert "innerHTML" not in HELPER
