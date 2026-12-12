"""WP80: the Connected apps detail dialog, fixed and completed.

Two owner-visible faults from the 2026-12-12 QuickBooks sitting:

1. "Connect QuickBooks" looked dead. The click chain was always
   sound (card -> detail dialog -> window.mwpAppConnect -> the
   disclosure's Continue anchor), but the disclosure dialogs
   (#capp-dialog, #gdata-dialog) lived inside .homeview, and
   body[data-view="apps"] .homeview is display:none -- so on
   Connected apps the disclosure opened invisibly and no request
   ever reached the server (the web logs showed no
   GET /connect/app/start). The dialogs now sit as direct children
   of <body>, before the scripts that look them up by id.
2. A connected app's detail dialog had no Disconnect. It does now,
   behind an in-dialog confirm that names what stops, wired to the
   endpoints that already existed (POST /api/apps/disconnect for
   the owner's apps, POST /api/google-data/disconnect for a
   Composio-held Google connection). The server sides are covered
   by test_composio_apps_wp79a.py and test_composio_connect_wp78b.py;
   these tests pin the page.
"""

from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = (ROOT / "ui" / "app" / "index.html").read_text(encoding="utf-8")


class _Ancestors(HTMLParser):
    """Map each id to the class names of its ancestors."""

    VOID = {"meta", "link", "br", "hr", "img", "input", "source"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = []
        self.found = {}

    def handle_starttag(self, tag, attrs):
        d = dict(attrs)
        if d.get("id") in ("capp-dialog", "gdata-dialog"):
            self.found[d["id"]] = [c for _, c in self.stack]
        if tag not in self.VOID:
            self.stack.append((tag, d.get("class") or ""))

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                break


def test_the_disclosures_live_outside_every_view():
    parser = _Ancestors()
    parser.feed(APP)
    assert set(parser.found) == {"capp-dialog", "gdata-dialog"}
    for dialog_id, ancestors in parser.found.items():
        assert not any("homeview" in c for c in ancestors), dialog_id
        assert not any("subview" in c or "appsview" in c for c in ancestors), dialog_id


def test_the_disclosures_stay_before_the_scripts_that_use_them():
    # The WP78b/WP79a scripts look the dialogs up by id the moment
    # they run; the elements must come first in the document.
    assert APP.index('id="gdata-dialog"') < APP.index("// WP78b: Google data")
    assert APP.index('id="capp-dialog"') < APP.index("// WP79a: the owner connects")


def test_the_detail_dialog_has_a_disconnect_with_an_in_dialog_confirm():
    for anchor in ("data-dialog-disconnect", "data-dialog-disconnect-confirm",
                   "data-dialog-disconnect-text", "data-dialog-disconnect-yes",
                   "data-dialog-disconnect-no"):
        assert anchor in APP, anchor
    # The confirm names what stops and that nothing is deleted there.
    assert "disconnectStops(dlgKey, route)" in APP
    assert "You can connect again any time." in APP
    assert "Nothing in Google is deleted or changed." in APP


def test_the_dialog_disconnects_only_where_a_road_exists():
    # One route picker, both roads, and no road means no button.
    assert "function disconnectRoute(key)" in APP
    assert "window.mwpAppDisconnectAvailable(key)" in APP
    assert "window.mwpGoogleDisconnectAvailable()) return 'google'" in APP
    assert "dlgDisconnect.hidden = !route;" in APP
    # The roads themselves: the endpoints that already existed.
    assert "window.mwpAppDisconnect = function(key)" in APP
    assert "window.mwpGoogleDisconnect = function()" in APP
    assert "'/api/apps/disconnect'" in APP
    assert "'/api/google-data/disconnect'" in APP
    # The Google road opens only while Composio holds the connection;
    # the bridge never touches the owner's own Google token.
    assert "state.via === 'composio'" in APP


def test_a_dialog_disconnect_refreshes_the_card_and_dialog_in_place():
    # The capp render moves the card back to Available; the dialog
    # then re-reads the card and says what happened, no reload.
    assert "if (removed){ applyDisconnected(key); render(); }" in APP
    assert "openAppDialog(card);" in APP
    assert "is disconnected. ' + stops" in APP
    # The Google cards are unmarked by the same success path.
    assert "function unmarkGoogleCards()" in APP
    assert "card.removeAttribute('data-app-connected');" in APP
