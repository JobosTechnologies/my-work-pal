"""WP62: the public page says only what is true today.

The claims audit (2026-12-03) checked every sentence on ui/landing
against docs/STATUS-AND-WIRING.md. These tests keep the false or
unlabelled claims from coming back, and keep the role list consistent
with the owner's decision: four live roles, eight marked Coming, and
Data Scientist and HR and Onboarding cut.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "ui" / "landing" / "index.html").read_text(encoding="utf-8")
LOWER = HTML.lower()

LIVE = ["chief-of-staff", "inbox-manager", "bookkeeper", "receptionist"]
COMING = [
    "account-manager", "reporting-analyst", "prospecting-lead", "executive-assistant",
    "customer-support", "social-media-manager", "seo-and-content-writer", "data-analyst",
]
CUT = ["data-scientist", "hr-and-onboarding", "project-manager", "operations-manager"]


@pytest.mark.parametrize("phrase", [
    # Outbound morning calls: the carrier blocks them today.
    "calls you.", "calls you in the morning", "that calls you", "briefed by phone",
    "morning brief by phone", "workpal calls your mobile", "will call you tomorrow",
    # A number of your own and billing are not wired.
    "your own workpal phone number", "14-day trial", "shared line",
    "you never visit a carrier", "included with both paid plans",
    # Integrations beyond Google are not wired.
    "778", "connector hub",
    # Capabilities that are not built.
    "sms.send", "self-hosted signing", "add your business branding",
    "tidied away", "the tidy is the one job", "flags every bounce",
    "a p&amp;l snapshot", "connects outlook mail and calendar in one step",
    "never a third party",
    # Counts that no longer hold.
    "sixteen roles", "all sixteen", "role 01 of 9",
    # Privacy claims the build does not back yet.
    "one business never sees another", "check them any time",
    # Never imply compliance we do not have, or a PIN on every path.
    "soc 2", "soc2", "gdpr", "hipaa", "bank-level", "end-to-end encrypt",
    "without your pin",
    # Wording that overstates what the wizard suggests.
    "grounded in what workpal can already do", "your workpal line answers",
])
def test_false_or_unlabelled_claim_is_gone(phrase):
    assert phrase not in LOWER, phrase


def test_no_real_phone_number_on_the_page():
    # Only the reserved fictional 555-01xx range may appear.
    for area, exchange, line in re.findall(r"\+1[ -]?(\d{3})[ -]?(\d{3})[ -]?(\d{4})", HTML):
        assert exchange == "555" and line.startswith("01"), (area, exchange, line)


def test_role_data_matches_the_decision():
    data = json.loads(re.search(r"^const roleData = (.*);$", HTML, re.M).group(1))
    slugs = json.loads(re.search(r"^const roleSlugs = (.*);$", HTML, re.M).group(1))
    assert slugs == LIVE + COMING
    assert len(data) == len(slugs) == 12
    for slug, (name, _copy, _tasks, note, _day) in zip(slugs, data):
        if slug in COMING:
            assert note and note.startswith("Not live yet."), name
        else:
            assert not (note or "").startswith("Not live yet"), name
    assert '<span id="role-count">Role 01 of 12</span>' in HTML
    assert "Four roles are live today, and eight more are coming." in HTML


def test_each_kept_role_has_one_page_and_cut_roles_have_none():
    for slug in LIVE + COMING:
        assert HTML.count('id="page-role-%s"' % slug) == 1, slug
    for slug in CUT:
        assert 'id="page-role-%s"' % slug not in HTML, slug
        assert 'href="#/hire/%s"' % slug not in HTML, slug


def test_coming_pages_say_so_and_live_pages_do_not():
    sections = dict(re.findall(r'<section class="page" id="page-role-([a-z-]+)"([\s\S]*?)</section>', HTML))
    for slug in COMING:
        assert "Status: coming, not live yet" in sections[slug], slug
        assert "Sample data" not in sections[slug], slug
    for slug in LIVE:
        assert "Status: live in pilot" in sections[slug], slug
        assert "Start date: today" not in sections[slug], slug


def test_moved_and_cut_roles_route_somewhere():
    assert "'project-manager': 'chief-of-staff'" in HTML
    assert "'operations-manager': 'chief-of-staff'" in HTML
    # Any other unknown role link lands on the roles list, not the home page.
    assert "if (!document.getElementById(id) && /^\\/?hire\\//.test(h)) id = 'page-hire';" in HTML


def test_paid_plans_cannot_be_started():
    pricing = HTML[HTML.index('<section class="section" id="pricing">'):]
    pricing = pricing[: pricing.index("</section>")]
    assert pricing.count("Opening soon") == 2
    assert pricing.count('<p class="price-cta-off">Opens after the pilot</p>') == 2
    assert "Start with WorkPal" not in pricing
    assert pricing.count('href="#/signup"') == 1  # Free only
    assert "per seat" not in pricing.lower() and "credits" not in pricing.lower()


def test_hero_leads_with_what_works_and_labels_the_pilot():
    assert "<h1>Your chief of staff, <em>a call away.</em></h1>" in HTML
    assert "Calling WorkPal from the app is in pilot. Morning calls to your phone are coming." in HTML


def test_only_google_is_shown_live():
    wall = re.search(r'<ul class="tools-static"[\s\S]*?</ul>', HTML).group(0)
    assert re.findall(r"([A-Za-z ]+)<small><span class=\"sr-only\">, </span>(Live|Coming)</small>", wall) == [
        ("Gmail", "Live"), ("Google Calendar", "Live"), ("Outlook", "Coming"), ("Slack", "Coming"),
    ]


def test_voice_label_matches_what_plays_and_the_stored_value_is_unchanged():
    # WP85: cards name the real voice; no Nigerian claim anywhere; an old
    # saved "Female · Nigerian" still lands on Anele.
    assert "<b>Anele &middot; female, South African</b>" in HTML
    assert "Nigerian</b>" not in HTML
    assert "'Female · Nigerian': '072d954b-8379-4b6b-816a-bb0cd38725f8'" in HTML


def test_training_claim_is_held_for_the_owner():
    # Owner decision 2026-12-03: kept while the provider terms are confirmed.
    assert "never used to train models" in LOWER


def test_the_wizard_defaults_to_the_plan_you_can_start():
    assert '<input type="radio" name="wz-plan" value="free" checked>' in HTML
    assert '<input type="radio" name="wz-plan" value="workpal" checked>' not in HTML
