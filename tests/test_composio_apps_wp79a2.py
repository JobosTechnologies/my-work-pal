"""WP79a-2: HubSpot and Outlook join the apps owners connect themselves.

Covers: both apps connect on the WP79a road (toolkit checked, any case);
their reads run only listed tools at pinned versions with arguments
built in code; HubSpot's and Microsoft Graph's own reply shapes are read
and anything else fails (logging key names only, never values); figures
are computed in code; the HubSpot quiet-deals brief line; and the
notice says whose name the app's screen shows only from the operator's
switch.
"""
from __future__ import annotations

import json
import logging
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "tests", ROOT / "shared" / "scripts", ROOT / "voice"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import composio_apps as ca  # noqa: E402
import composio_bridge as cb  # noqa: E402
import composio_reads as cr  # noqa: E402

KEY = "ck_" + "test-key-never-shown"
BIZ = "biz-ada-1"
TODAY = date(2026, 12, 4)
ON = {ca.FLAG: "1", cb.KEY_ENV: KEY, "MWP_COMPOSIO_AUTH_HUBSPOT": "ac_hubspot01",
      "MWP_COMPOSIO_AUTH_OUTLOOK": "ac_outlook01"}


def _deal(name, amount, contacted, stage="contractsent", currency="USD", edited=None):
    return {"id": name, "properties": {"dealname": name, "amount": amount, "dealstage": stage,
                                       "notes_last_contacted": contacted,
                                       "notes_last_updated": None,
                                       # Workflows touch this one; it never makes a deal "active".
                                       "hs_lastmodifieddate": edited or "2026-12-03T09:00:00Z",
                                       "deal_currency_code": currency, "closedate": None}}


DEALS = {"results": [
    _deal("Acme refit", "4000", "2026-11-13T09:00:00Z"),
    _deal("Birch fit-out", "2500.5", "2026-11-26T09:00:00Z", stage="appointmentscheduled"),
    _deal("Cedar signage", None, "2026-12-03T09:00:00Z", stage="12345"),
], "total": 3}

MAIL = {"value": [{"hitsContainers": [{"total": 1, "moreResultsAvailable": False, "hits": [
    {"hitId": "1", "rank": 1, "summary": "the body snippet is never read",
     "resource": {"subject": "Quote for the refit", "receivedDateTime": "2026-12-02T15:00:00Z",
                  "from": {"emailAddress": {"name": "Dana Ruiz", "address": "dana@acme.example"}}}}]}]}]}

EVENTS = {"value": [
    {"subject": "Site visit", "isAllDay": False,
     "start": {"dateTime": "2026-12-04T10:00:00.0000000", "timeZone": "America/New_York"},
     "end": {"dateTime": "2026-12-04T11:30:00.0000000", "timeZone": "America/New_York"}},
    {"subject": "Payroll day", "isAllDay": True,
     "start": {"dateTime": "2026-12-04T00:00:00.0000000"}, "end": {"dateTime": "2026-12-05T00:00:00.0000000"}},
]}


class FakeComposio:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.toolkit = "hubspot"
        self.answers: dict[str, tuple[int, Any]] = {}

    def request(self, method, url, *, params=None, json_body=None, data=None, headers=None,
                timeout=45):
        self.calls.append({"method": method, "url": url, "json": json_body})
        path = url.split("/api/v3.1", 1)[-1]
        if path == "/connected_accounts/link":
            return 201, {"redirect_url": "https://connect.composio.dev/link/lk_3",
                         "connected_account_id": f"ca_{self.toolkit}01"}
        if path.startswith("/connected_accounts/") and method == "GET":
            return 200, {"id": path.rsplit("/", 1)[1], "status": "ACTIVE", "user_id": BIZ,
                         "toolkit": {"slug": self.toolkit.upper()}}
        if path.startswith("/connected_accounts/") and method == "DELETE":
            return 200, {}
        if path.startswith("/tools/execute/"):
            slug = path.rsplit("/", 1)[1]
            return self.answers.get(slug, (500, {}))
        return 404, {}

    def executed(self) -> list[dict[str, Any]]:
        return [dict(c["json"], slug=c["url"].rsplit("/", 1)[1]) for c in self.calls
                if "/tools/execute/" in c["url"]]


@pytest.fixture()
def fake(monkeypatch):
    f = FakeComposio()
    monkeypatch.setattr(cb, "_default_http", f)
    for k in ("MWP_HUB_READS", "MWP_ACTIVEPIECES_MCP_URL", "MWP_ACTIVEPIECES_MCP_TOKEN",
              "MWP_COMPOSIO_AUTH_QUICKBOOKS"):
        monkeypatch.delenv(k, raising=False)
    for k, v in ON.items():
        monkeypatch.setenv(k, v)
    return f


def _ok(data):
    return 200, {"successful": True, "data": data, "error": None}


def _connect(root: Path, fake, app: str) -> None:
    fake.toolkit = app
    out = ca.start_connection(root, app, BIZ, "https://myworkpal.jobos.us/connect/app/callback")
    ca.finish_connection(root, app, BIZ, f"ca_{app}01", out["state"])


# -- connecting -------------------------------------------------------------------------------


@pytest.mark.parametrize("app", ["hubspot", "outlook"])
def test_hubspot_and_outlook_connect_on_the_same_checked_road(fake, tmp_path, app):
    _connect(tmp_path, fake, app)  # Composio's slug in capitals still matches
    assert ca.connected_account(tmp_path, ca.APPS[app]) == f"ca_{app}01"
    sent = fake.calls[0]["json"]
    assert sent["auth_config_id"] == ON[f"MWP_COMPOSIO_AUTH_{app.upper()}"]
    # Each app has its own record; nothing else is touched.
    assert sorted(p.name for p in (tmp_path / "connected-apps").iterdir()) == [f"{app}.json"]


def test_a_return_for_another_apps_toolkit_is_refused(fake, tmp_path):
    out = ca.start_connection(tmp_path, "hubspot", BIZ, "https://x.example/cb")
    fake.toolkit = "outlook"
    with pytest.raises(cb.ComposioError, match="not the HubSpot one"):
        ca.finish_connection(tmp_path, "hubspot", BIZ, "ca_hubspot01", out["state"])


def test_whose_name_the_screen_shows_comes_only_from_the_operators_switch(fake, tmp_path, monkeypatch):
    apps = ca.status(tmp_path)["apps"]
    assert {k: v["own_app"] for k, v in apps.items()} == {
        "quickbooks": False, "hubspot": False, "outlook": False,
        "calendly": False, "square": False}
    monkeypatch.setenv("MWP_COMPOSIO_OWN_APP_OUTLOOK", "1")
    assert ca.status(tmp_path)["apps"]["outlook"]["own_app"] is True
    assert ca.status(tmp_path)["apps"]["hubspot"]["own_app"] is False


# -- HubSpot ----------------------------------------------------------------------------------


def test_open_deals_run_only_the_listed_search_with_exact_arguments(fake, tmp_path):
    _connect(tmp_path, fake, "hubspot")
    fake.answers["HUBSPOT_SEARCH_DEALS"] = _ok(DEALS)
    _, text = cr.run(tmp_path, "hubspot.deals", today=TODAY)
    # WP79b-3: besides the search, only the owner's stage names are read (cached).
    assert {c["slug"] for c in fake.executed()} <= {
        "HUBSPOT_SEARCH_DEALS", "HUBSPOT_RETRIEVE_ALL_PIPELINES_FOR_SPECIFIED_OBJECT_TYPE"}
    sent = [c for c in fake.executed() if c["slug"] == "HUBSPOT_SEARCH_DEALS"][-1]
    assert sent["slug"] == "HUBSPOT_SEARCH_DEALS" and sent["version"] == cr.HUBSPOT_VERSION
    assert sent["arguments"]["filterGroups"] == [{"filters": [
        {"propertyName": "hs_is_closed", "operator": "EQ", "value": "false"}]}]
    assert sent["arguments"]["limit"] == 100
    assert sent["arguments"]["sorts"] == [{"propertyName": "notes_last_contacted",
                                           "direction": "ASCENDING"}]
    # "Quiet" is the business's own rule: more than 14 days since contact.
    assert text.splitlines() == [
        "3 open deals, $6,500.50 in all (1 with no amount).",
        "1 of them has gone quiet for more than 2 weeks.",
        "- Acme refit, $4,000, contract sent, quiet for 3 weeks",
        "- Birch fit-out, $2,500.50, appointment scheduled",
        "- Cedar signage",
    ]
    _, text = cr.run(tmp_path, "hubspot.deals", today=TODAY, quiet_after=7)
    assert text.splitlines()[1] == "2 of them have gone quiet for more than 7 days."


def test_no_open_deals_says_so_and_an_unknown_shape_fails(fake, tmp_path, caplog):
    _connect(tmp_path, fake, "hubspot")
    fake.answers["HUBSPOT_SEARCH_DEALS"] = _ok({"results": [], "total": 0})
    assert cr.run(tmp_path, "hubspot.deals", today=TODAY)[1] == "There are no open deals in HubSpot."
    fake.answers["HUBSPOT_SEARCH_DEALS"] = _ok({"message": "secret-ish detail", "status": "error"})
    with caplog.at_level(logging.WARNING), pytest.raises(cr.ReadFailed, match="unknown_shape"):
        cr.run(tmp_path, "hubspot.deals", today=TODAY)
    # The operator sees the shape, never the values.
    assert "'message': 'str'" in caplog.text and "secret-ish" not in caplog.text


def test_a_deal_row_missing_its_name_is_refused(fake, tmp_path):
    _connect(tmp_path, fake, "hubspot")
    fake.answers["HUBSPOT_SEARCH_DEALS"] = _ok({"results": [
        _deal("Acme refit", "4000", "2026-11-13"), {"id": "9", "properties": {"amount": "900"}}]})
    with pytest.raises(cr.ReadFailed, match="partial_rows"):
        cr.run(tmp_path, "hubspot.deals", today=TODAY)


def test_a_contact_search_cleans_the_owners_words(fake, tmp_path):
    _connect(tmp_path, fake, "hubspot")
    fake.answers["HUBSPOT_SEARCH_CONTACTS_BY_CRITERIA"] = _ok({"results": [
        {"id": "1", "properties": {"firstname": "Dana", "lastname": "Ruiz",
                                   "email": "dana@acme.example", "company": "Acme"}}]})
    _, text = cr.run(tmp_path, "hubspot.contact", 'Dana" OR (email:*)', today=TODAY)
    assert fake.executed()[-1]["arguments"]["query"] == "Dana OR email"
    assert text == "- Dana Ruiz, Acme, dana@acme.example"


def test_the_quiet_deals_brief_line_is_built_in_code(fake, tmp_path):
    assert cr.hubspot_brief_line(tmp_path, today=TODAY) is None
    _connect(tmp_path, fake, "hubspot")
    fake.answers["HUBSPOT_SEARCH_DEALS"] = _ok(DEALS)
    assert cr.hubspot_brief_line(tmp_path, today=TODAY) == (
        "From HubSpot: 1 open deal has gone quiet for more than 2 weeks. "
        "The quietest is Acme refit, $4,000, contract sent, quiet for 3 weeks.",) * 2
    fake.answers["HUBSPOT_SEARCH_DEALS"] = _ok({"results": [_deal("Fresh", "1", "2026-12-03")]})
    assert cr.hubspot_brief_line(tmp_path, today=TODAY) == (
        None, "From HubSpot: no open deal has gone quiet.")
    fake.answers["HUBSPOT_SEARCH_DEALS"] = (500, {})
    assert cr.hubspot_brief_line(tmp_path, today=TODAY) == (
        None, "I couldn't get a clear answer from HubSpot today.")


def test_the_brief_runs_hubspot_beside_the_rest(fake, tmp_path):
    from mwp_voice import hub_brief

    _connect(tmp_path, fake, "hubspot")
    fake.answers["HUBSPOT_SEARCH_DEALS"] = _ok(DEALS)
    now = datetime(2026, 12, 4, 13, 0, tzinfo=timezone.utc)
    spoken, full = hub_brief.start({}, tmp_path, now=now, tz=timezone.utc)(5.0)
    assert spoken == [full[0]] and full[0].startswith("From HubSpot: 1 open deal has")
    result = hub_brief.start({"stale_threshold_days": 7}, tmp_path, now=now, tz=timezone.utc)(5.0)
    assert result[0][0].startswith("From HubSpot: 2 open deals have gone quiet for more than 7 days")
    assert result.quiet_deals == {"acme refit", "birch fit-out"}


# -- Outlook ----------------------------------------------------------------------------------


def test_mail_search_reads_graph_hits_and_never_the_body(fake, tmp_path):
    _connect(tmp_path, fake, "outlook")
    fake.answers["OUTLOOK_SEARCH_MESSAGES"] = _ok(MAIL)
    _, text = cr.run(tmp_path, "outlook.mail", "from:Dana refit", today=TODAY)
    sent = fake.executed()[-1]
    assert sent["slug"] == "OUTLOOK_SEARCH_MESSAGES" and sent["version"] == cr.OUTLOOK_VERSION
    assert sent["arguments"] == {"query": "from Dana refit", "size": 10}
    assert text == "- Quote for the refit, from Dana Ruiz, Dec 2"
    assert "snippet" not in text


def test_an_empty_mail_search_says_so(fake, tmp_path):
    _connect(tmp_path, fake, "outlook")
    fake.answers["OUTLOOK_SEARCH_MESSAGES"] = _ok({"value": [{"hitsContainers": [
        {"total": 0, "moreResultsAvailable": False}]}]})
    assert cr.run(tmp_path, "outlook.mail", "refit", today=TODAY)[1] == \
        "No Outlook email matches “refit”."


def test_todays_calendar_asks_for_the_owners_own_day(fake, tmp_path):
    _connect(tmp_path, fake, "outlook")
    fake.answers["OUTLOOK_GET_CALENDAR_VIEW"] = _ok(EVENTS)
    _, text = cr.run(tmp_path, "outlook.today", today=TODAY, tz="America/New_York")
    args = fake.executed()[-1]["arguments"]
    assert args["start_datetime"] == "2026-12-04T00:00:00-05:00"
    assert args["end_datetime"] == "2026-12-05T00:00:00-05:00"
    assert args["timezone"] == "America/New_York"
    assert text.splitlines() == ["2 events on the Outlook calendar today.",
                                 "- 10 am to 11:30 am, Site visit", "- all day, Payroll day"]
    fake.answers["OUTLOOK_GET_CALENDAR_VIEW"] = _ok({"value": []})
    assert cr.run(tmp_path, "outlook.today", today=TODAY)[1] == "Nothing is on the Outlook calendar today."


@pytest.mark.parametrize("data", [
    {"value": [{"subject": "x", "start": {"dateTime": "soon"}, "end": {}}]},
    {"error": {"code": "ErrorAccessDenied"}},
])
def test_a_calendar_reply_we_cannot_read_fails(fake, tmp_path, data):
    _connect(tmp_path, fake, "outlook")
    fake.answers["OUTLOOK_GET_CALENDAR_VIEW"] = _ok(data)
    with pytest.raises(cr.ReadFailed):
        cr.run(tmp_path, "outlook.today", today=TODAY)


def test_no_listed_read_writes_and_every_one_is_pinned():
    for read in cr.READS.values():
        assert not any(w in read.tool for w in ("CREATE", "UPDATE", "DELETE", "SEND", "BATCH",
                                                "MOVE", "REPLY", "FORWARD", "ARCHIVE")), read.tool
        assert read.version and read.app in ca.APPS


def test_sources_name_each_query(fake, tmp_path):
    from mwp_voice import app_reads

    class Hub:
        def enabled(self):
            return False

    _connect(tmp_path, fake, "outlook")
    text = app_reads.sources_text(Hub(), tmp_path)
    assert "(source id: app:outlook.mail) (query: a name, a subject or words from the email)" in text
    assert "(source id: app:outlook.today)\n" in text + "\n"
    assert "hubspot" not in text  # not connected: not offered


# -- the app ----------------------------------------------------------------------------------


APP = (ROOT / "ui" / "app" / "index.html").read_text(encoding="utf-8")


def test_the_notice_says_whose_name_only_from_the_switch():
    script = APP[APP.index("// WP79a: the owner connects their own apps"):]
    script = script[:script.index("</script>")]
    assert "It will show WorkPal" not in script.split("var own =")[0]
    assert "var own = !!(state && state[key] && state[key].own_app);" in script
    assert "The sign-in screen will say “Composio”. That’s expected." in script
    for app in ("hubspot", "outlook"):
        assert f"      {app}: {{" in script
    for claim in ("keeps no copy", "ISO", "SOC", "certified", "train AI"):
        assert claim not in script


def test_the_cards_promise_reads_only():
    for key in ("hubspot", "outlook"):
        i = APP.index(f'data-app-key="{key}"')
        card = APP[i:APP.index("</article>", i)]
        assert "Reads only &middot; nothing changes without your yes" in card
        assert "drafts" not in card.lower()


def test_last_contact_not_last_edit_decides_quiet(fake, tmp_path):
    _connect(tmp_path, fake, "hubspot")
    # Edited yesterday by a workflow, but nobody has contacted them in a month.
    fake.answers["HUBSPOT_SEARCH_DEALS"] = _ok({"results": [
        _deal("Elm kitchen", "900", "2026-11-04T09:00:00Z", edited="2026-12-03T09:00:00Z")]})
    assert "Elm kitchen, $900, contract sent, quiet for 4 weeks" in cr.run(tmp_path, "hubspot.deals", today=TODAY)[1]


def test_hubspots_own_count_is_said_when_more_matched(fake, tmp_path):
    _connect(tmp_path, fake, "hubspot")
    fake.answers["HUBSPOT_SEARCH_DEALS"] = _ok(dict(DEALS, total=240))
    assert cr.run(tmp_path, "hubspot.deals", today=TODAY)[1].startswith(
        "240 open deals (the first 3 read), $6,500.50 in all")


def test_calendar_times_are_the_owners_or_converted_or_refused(fake, tmp_path):
    _connect(tmp_path, fake, "outlook")
    utc = {"value": [{"subject": "Call", "isAllDay": False,
                      "start": {"dateTime": "2026-12-04T15:00:00.0000000", "timeZone": "UTC"},
                      "end": {"dateTime": "2026-12-04T16:30:00.0000000", "timeZone": "UTC"}}]}
    fake.answers["OUTLOOK_GET_CALENDAR_VIEW"] = _ok(utc)
    text = cr.run(tmp_path, "outlook.today", today=TODAY, tz="America/New_York")[1]
    assert "- 10 am to 11:30 am, Call" in text
    other = {"value": [{"subject": "Call", "isAllDay": False,
                        "start": {"dateTime": "2026-12-04T15:00:00", "timeZone": "Pacific Standard Time"},
                        "end": {"dateTime": "2026-12-04T16:00:00", "timeZone": "Pacific Standard Time"}}]}
    fake.answers["OUTLOOK_GET_CALENDAR_VIEW"] = _ok(other)
    with pytest.raises(cr.ReadFailed, match="bad_timezone"):
        cr.run(tmp_path, "outlook.today", today=TODAY, tz="America/New_York")


def test_a_further_page_of_events_is_never_counted_as_all(fake, tmp_path):
    _connect(tmp_path, fake, "outlook")
    fake.answers["OUTLOOK_GET_CALENDAR_VIEW"] = _ok(dict(EVENTS, **{"@odata.nextLink": "https://x"}))
    text = cr.run(tmp_path, "outlook.today", today=TODAY, tz="America/New_York")[1]
    assert text.startswith("At least 2 events")
    fake.answers["OUTLOOK_GET_CALENDAR_VIEW"] = _ok({"value": [], "@odata.nextLink": "https://x"})
    with pytest.raises(cr.ReadFailed):
        cr.run(tmp_path, "outlook.today", today=TODAY)


def test_an_email_date_is_the_owners_day(fake, tmp_path):
    _connect(tmp_path, fake, "outlook")
    late = {"value": [{"subject": "Late note", "receivedDateTime": "2026-12-03T02:00:00Z",
                       "from": {"emailAddress": {"name": "Dana"}}}]}
    fake.answers["OUTLOOK_SEARCH_MESSAGES"] = _ok(late)
    text = cr.run(tmp_path, "outlook.mail", "note", today=TODAY, tz="America/New_York")[1]
    assert text == "- Late note, from Dana, Dec 2"


def test_a_local_quiet_lead_in_a_hubspot_quiet_deal_is_not_said_twice():
    from zoneinfo import ZoneInfo

    from mwp_voice import hub_brief, owner_brief

    app = hub_brief.AppLines(["From HubSpot: 1 open deal has gone quiet."],
                             ["From HubSpot: 1 open deal has gone quiet."],
                             quiet_deals=frozenset({"acme refit"}))
    details = {"pipeline": {"stale": [
        {"client_name": "Acme", "stale_days": 20, "id": "d1"},
        {"client_name": "Juniper", "stale_days": 18, "id": "d2"}]}}
    utc = ZoneInfo("UTC")
    now = datetime(2026, 12, 4, 13, 0, tzinfo=utc)
    said = " ".join(owner_brief.build(briefing={"items": []}, details=details, now=now, tz=utc,
                                      first_name="Ada", app_lines=app)["sentences"])
    assert "Acme hasn't heard" not in said and "Juniper hasn't heard from you" in said


def test_the_threshold_is_the_businesss_own():
    assert cr.quiet_after({}) == 14
    assert cr.quiet_after({"stale_threshold_days": 10}) == 10
    assert cr.quiet_after({"pipeline": {"stale_threshold_days": "21"}}) == 21
    assert cr.quiet_after({"stale_threshold_days": -1}) == 14


def test_both_calendars_are_checked_when_outlook_is_connected(fake, tmp_path):
    from mwp_voice import app_reads

    class Hub:
        def enabled(self):
            return False

    _connect(tmp_path, fake, "outlook")
    assert "check both and say which calendar" in app_reads.sources_text(Hub(), tmp_path)
