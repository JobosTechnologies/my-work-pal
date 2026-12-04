"""WP1 gate: the removed provider must not creep back into code.

The scanner module is shared/scripts/no_composio_scan.py; this test runs it
against the real tree (blocking scope = code, config, skills, tests) and
unit-tests the scanner itself against planted fixtures.
"""
from __future__ import annotations

import sys
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = PLUGIN_ROOT / "shared" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import no_composio_scan  # noqa: E402


def test_no_blocking_references_in_the_tree():
    blocking, _historical = no_composio_scan.scan(PLUGIN_ROOT)
    assert blocking == [], "removed-provider references in code:\n" + "\n".join(blocking)


def test_scanner_catches_a_planted_reference(tmp_path):
    (tmp_path / "shared").mkdir()
    (tmp_path / "shared" / "x.py").write_text("provider = 'com' + 'posio'\n", encoding="utf-8")
    blocking, _ = no_composio_scan.scan(tmp_path)
    assert blocking == []  # split string is not a reference

    (tmp_path / "shared" / "x.py").write_text("from providers.composio_mcp_workspace import X\n", encoding="utf-8")
    blocking, _ = no_composio_scan.scan(tmp_path)
    assert len(blocking) == 1 and "x.py:1" in blocking[0]


def test_only_the_exact_bridge_files_may_name_it(tmp_path):
    # WP78: the bridge's files are allowed by exact path...
    bridge = tmp_path / "shared" / "scripts" / "composio_bridge.py"
    bridge.parent.mkdir(parents=True)
    bridge.write_text("BASE = 'composio'\n", encoding="utf-8")
    assert no_composio_scan.scan(tmp_path)[0] == []
    # ...a new file beside it is not, and neither is a look-alike path.
    (bridge.parent / "composio_tools.py").write_text("x = 'composio'\n", encoding="utf-8")
    (tmp_path / "voice").mkdir()
    (tmp_path / "voice" / "composio_bridge.py").write_text("x = 'composio'\n", encoding="utf-8")
    blocking, _ = no_composio_scan.scan(tmp_path)
    assert len(blocking) == 2
    assert all("composio_bridge.py" not in b or b.startswith("voice/") for b in blocking)


def test_scanner_treats_docs_as_historical(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "HISTORY.md").write_text("upstream used composio here\n", encoding="utf-8")
    blocking, historical = no_composio_scan.scan(tmp_path)
    assert blocking == [] and len(historical) == 1


def test_the_web_files_may_name_the_bridge_but_never_hold_its_key(tmp_path):
    """WP78b: web_auth.py and serve_web.py talk to the worker's bridge
    routes; the key and any SDK stay on the worker."""
    (tmp_path / "web_auth.py").write_text('STEP = "/internal/composio/link"', encoding="utf-8")
    assert no_composio_scan.scan(tmp_path)[0] == []
    web = tmp_path / "serve_web.py"
    web.write_text('KEY = os.environ["COMPOSIO_API_KEY"]', encoding="utf-8")
    assert [h.split(":")[0] for h in no_composio_scan.scan(tmp_path)[0]] == ["serve_web.py"]
    web.write_text("from composio import Composio", encoding="utf-8")
    assert len(no_composio_scan.scan(tmp_path)[0]) == 1
