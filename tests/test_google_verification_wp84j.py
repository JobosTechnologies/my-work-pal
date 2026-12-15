"""WP84j: what Google's app verification checks on our public pages.

Google needs a plain address for the privacy policy and terms (the pages
are hash routes), and the privacy policy must carry the Limited Use
statement for data received from Google APIs.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_web_settings_wp31 import RunningServer  # noqa: E402

LANDING = (ROOT / "ui" / "landing" / "index.html").read_text(encoding="utf-8")


@pytest.fixture()
def server(tmp_path):
    running = RunningServer(tmp_path)
    yield running
    running.stop()


@pytest.mark.parametrize("path,target", [
    ("/privacy", "/#/privacy"), ("/privacy/", "/#/privacy"),
    ("/terms", "/#/terms"), ("/terms/", "/#/terms"),
])
def test_the_legal_pages_have_plain_addresses(server, path, target):
    status, headers, _ = server.request("GET", path)
    assert status == 302
    assert headers["Location"] == target


def test_signed_out_visitors_reach_them_and_the_query_is_dropped(server):
    status, headers, _ = server.request("GET", "/privacy?utm=x")
    assert status == 302 and headers["Location"] == "/#/privacy"


def test_the_privacy_page_carries_the_limited_use_statement():
    page = re.search(r'id="page-privacy".*?</section>', LANDING, re.S).group(0)
    assert "Google API Services User Data Policy" in page
    assert "Limited Use requirements" in page
    assert "https://developers.google.com/terms/api-services-user-data-policy" in page


def test_the_hash_routes_the_addresses_point_to_exist():
    assert 'id="page-privacy"' in LANDING and 'id="page-terms"' in LANDING


def test_a_head_request_gets_the_address_and_no_body(server):
    status, headers, body = server.request("HEAD", "/privacy")
    assert status == 302 and headers["Location"] == "/#/privacy" and body == ""


def test_the_privacy_page_names_who_else_sees_google_data():
    page = re.search(r'id="page-privacy".*?</section>', LANDING, re.S).group(0)
    for name in ("Anthropic", "LiveKit", "Cartesia"):
        assert name in page
    assert "never used to train AI models" in page
