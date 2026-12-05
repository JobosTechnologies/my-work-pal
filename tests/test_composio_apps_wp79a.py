"""WP79a: the owner connects their own apps (QuickBooks first).

Covers the connect road per app (link -> return checked against the
attempt, the nonce and Composio -> record; reconnect; disconnect at
Composio first, even with the switch off), the worker and web routes,
the reviewed reads (only listed tools, pinned version, exact arguments,
figures computed in code, unknown shapes refused), the one tool pair
on calls and in Slack, the brief line, and the app's notice.
"""
from __future__ import annotations

import json
import sys
import urllib.parse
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
ACCOUNT = "ca_qbaccount01"
OLD_ACCOUNT = "ca_qbaccount00"
BIZ = "biz-ada-1"
AUTH = "ac_quickbooks01"
TODAY = date(2026, 12, 4)
ON = {ca.FLAG: "1", cb.KEY_ENV: KEY, "MWP_COMPOSIO_AUTH_QUICKBOOKS": AUTH}


def _invoice(customer, number, balance, due, currency="USD"):
    return {"Id": number, "DocNumber": number, "CustomerRef": {"value": "1", "name": customer},
            "Balance": balance, "TotalAmt": balance, "DueDate": due,
            "CurrencyRef": {"value": currency}}


INVOICES = {"QueryResponse": {"Invoice": [
    _invoice("Oak & Ivy", "1042", 2000, "2026-11-19"),
    _invoice("Birch Studio", "1043", 1200.5, "2026-11-30"),
    _invoice("Cedar Cafe", "1044", 800, "2026-12-20"),
], "maxResults": 3}}


class FakeComposio:
    """Composio's REST API as WP79a uses it; records every request."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.account: dict[str, Any] = {"id": ACCOUNT, "status": "ACTIVE", "user_id": BIZ,
                                        "toolkit": {"slug": "quickbooks"}}
        self.tool_answer: tuple[int, Any] = (200, {"successful": True, "data": INVOICES,
                                                   "error": None})
        self.deleted: list[str] = []

    def request(self, method, url, *, params=None, json_body=None, data=None, headers=None,
                timeout=45):
        self.calls.append({"method": method, "url": url, "json": json_body,
                           "headers": headers or {}})
        path = url.split("/api/v3.1", 1)[-1]
        if path == "/connected_accounts/link":
            return 201, {"redirect_url": "https://connect.composio.dev/link/lk_2",
                         "connected_account_id": ACCOUNT}
        if path.startswith("/connected_accounts/") and method == "GET":
            return 200, self.account
        if path.startswith("/connected_accounts/") and method == "DELETE":
            self.deleted.append(path.rsplit("/", 1)[1])
            return 200, {"success": True}
        if path.startswith("/tools/execute/"):
            return self.tool_answer
        return 404, {"error": {"message": "unknown"}}

    def executed(self) -> list[dict[str, Any]]:
        return [dict(c["json"], slug=c["url"].rsplit("/", 1)[1]) for c in self.calls
                if "/tools/execute/" in c["url"]]


@pytest.fixture()
def fake(monkeypatch):
    f = FakeComposio()
    monkeypatch.setattr(cb, "_default_http", f)
    for k in ("MWP_HUB_READS", "MWP_ACTIVEPIECES_MCP_URL", "MWP_ACTIVEPIECES_MCP_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    for k, v in ON.items():
        monkeypatch.setenv(k, v)
    return f


def _connect(root: Path, fake) -> None:
    out = ca.start_connection(root, "quickbooks", BIZ, "https://myworkpal.jobos.us/connect/app/callback")
    ca.finish_connection(root, "quickbooks", BIZ, ACCOUNT, out["state"])


# -- connecting -------------------------------------------------------------------------------


def test_start_links_this_business_with_the_apps_own_auth_config(fake, tmp_path):
    out = ca.start_connection(tmp_path, "quickbooks", BIZ, "https://myworkpal.jobos.us/connect/app/callback")
    assert out["redirect_url"] == "https://connect.composio.dev/link/lk_2"
    sent = fake.calls[0]["json"]
    assert sent["auth_config_id"] == AUTH and sent["user_id"] == BIZ
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(sent["callback_url"]).query)
    assert query == {"app": ["quickbooks"], "state": [out["state"]]}
    # Its own attempt file: a Google connect in flight is never overwritten.
    assert (tmp_path / "connected-apps" / ".quickbooks-attempt.json").exists()
    assert not (tmp_path / cb.ATTEMPT_FILE).exists()


def test_finish_saves_a_record_with_no_token_and_leaves_google_alone(fake, tmp_path):
    google = tmp_path / "google-token.json"
    google.write_text('{"refresh_token": "own"}', encoding="utf-8")
    _connect(tmp_path, fake)
    record = json.loads((tmp_path / "connected-apps" / "quickbooks.json").read_text())
    assert record["kind"] == "composio_app" and record["connected_account_id"] == ACCOUNT
    assert record["user_id"] == BIZ and "token" not in json.dumps(record).lower()
    assert google.read_text(encoding="utf-8") == '{"refresh_token": "own"}'
    assert not (tmp_path / "connected-apps" / ".quickbooks-attempt.json").exists()


@pytest.mark.parametrize("change, message", [
    ({"state": "wrong"}, "does not match"),
    ({"account": "ca_someoneelse"}, "different connection"),
    ({"business": "biz-other-2"}, "another business"),
])
def test_finish_refuses_a_return_that_is_not_ours(fake, tmp_path, change, message):
    out = ca.start_connection(tmp_path, "quickbooks", BIZ, "https://x.example/cb")
    with pytest.raises(cb.ComposioError, match=message):
        ca.finish_connection(tmp_path, "quickbooks", change.get("business", BIZ),
                             change.get("account", ACCOUNT), change.get("state", out["state"]))
    assert ca.read_record(tmp_path, ca.APPS["quickbooks"]) is None


@pytest.mark.parametrize("account, message", [
    ({"status": "INITIATED"}, "did not finish"),
    ({"user_id": "biz-other-2"}, "another business"),
    ({"toolkit": {"slug": "googlesuper"}}, "not the QuickBooks one"),
    ({"toolkit": None}, "not the QuickBooks one"),
])
def test_finish_believes_composio_not_the_return(fake, tmp_path, account, message):
    fake.account.update(account)
    out = ca.start_connection(tmp_path, "quickbooks", BIZ, "https://x.example/cb")
    with pytest.raises(cb.ComposioError, match=message):
        ca.finish_connection(tmp_path, "quickbooks", BIZ, ACCOUNT, out["state"])
    assert ca.read_record(tmp_path, ca.APPS["quickbooks"]) is None


def test_an_old_attempt_expires(fake, tmp_path):
    out = ca.start_connection(tmp_path, "quickbooks", BIZ, "https://x.example/cb", now=1000.0)
    with pytest.raises(cb.ComposioError, match="expired"):
        ca.finish_connection(tmp_path, "quickbooks", BIZ, ACCOUNT, out["state"],
                             now=1000.0 + ca.ATTEMPT_TTL_SECONDS + 1)


def test_a_reconnect_removes_the_earlier_grant(fake, tmp_path):
    fake.account["id"] = OLD_ACCOUNT
    path = ca.record_path(tmp_path, ca.APPS["quickbooks"])
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"kind": "composio_app", "app": "quickbooks",
                                "connected_account_id": OLD_ACCOUNT, "user_id": BIZ}))
    _connect(tmp_path, fake)
    assert fake.deleted == [OLD_ACCOUNT]
    assert ca.connected_account(tmp_path, ca.APPS["quickbooks"]) == ACCOUNT


def test_only_listed_apps_connect_and_only_with_everything_set(fake, tmp_path, monkeypatch):
    with pytest.raises(cb.ComposioError):
        ca.start_connection(tmp_path, "salesforce", BIZ, "https://x.example/cb")
    with pytest.raises(cb.ComposioError):
        ca.start_connection(tmp_path, "quickbooks", BIZ, "http://x.example/cb")
    assert ca.status(tmp_path)["apps"]["quickbooks"] == {
        "available": True, "connected": False, "paused": False, "own_app": False, "writes": False, "records": False}
    monkeypatch.delenv("MWP_COMPOSIO_AUTH_QUICKBOOKS")
    assert ca.status(tmp_path)["apps"]["quickbooks"]["available"] is False
    with pytest.raises(cb.ComposioError, match="MWP_COMPOSIO_AUTH_QUICKBOOKS"):
        ca.start_connection(tmp_path, "quickbooks", BIZ, "https://x.example/cb")
    monkeypatch.setenv(ca.FLAG, "0")
    with pytest.raises(cb.ComposioError, match="switched off"):
        ca.start_connection(tmp_path, "quickbooks", BIZ, "https://x.example/cb")


def test_disconnect_removes_at_composio_first_even_with_the_switch_off(fake, tmp_path, monkeypatch):
    _connect(tmp_path, fake)
    monkeypatch.setenv(ca.FLAG, "0")
    assert ca.status(tmp_path)["apps"]["quickbooks"]["paused"] is True
    assert ca.remove_connection(tmp_path, "quickbooks") == {"removed": True, "app": "quickbooks"}
    assert fake.deleted == [ACCOUNT]
    assert ca.read_record(tmp_path, ca.APPS["quickbooks"]) is None
    assert ca.remove_connection(tmp_path, "quickbooks")["removed"] is False


def test_a_failed_removal_at_composio_keeps_our_record(fake, tmp_path):
    _connect(tmp_path, fake)
    original = fake.request

    def failing(method, url, **kw):
        if method == "DELETE":
            return 500, {"error": {"message": "down"}}
        return original(method, url, **kw)

    fake.request = failing
    with pytest.raises(cb.ComposioError):
        ca.remove_connection(tmp_path, "quickbooks")
    assert ca.read_record(tmp_path, ca.APPS["quickbooks"]) is not None


# -- the worker routes ------------------------------------------------------------------------


@pytest.fixture()
def service(tmp_path, monkeypatch, fake):
    import dataclasses

    from mwp_voice.business_registry import BusinessRecord
    from mwp_voice.foundation_bridge import VoiceBridge
    from mwp_voice.workspace_api import WorkspaceApiService
    from mwp_voice.workspace_provision import WorkspaceProvisioner

    monkeypatch.setenv("CHIEF_OF_STAFF_HERMES_HOME", str(tmp_path / "standin-home"))
    prov = WorkspaceProvisioner(registry_path=tmp_path / "reg.json",
                                workspaces_root=tmp_path / "workspaces",
                                default_root=tmp_path / "pilot")
    biz_root = tmp_path / "workspaces" / BIZ
    biz_root.mkdir(parents=True)
    names = {f.name for f in dataclasses.fields(BusinessRecord)}
    values = {"business_id": BIZ, "workspace_root": str(biz_root), "business_number": "+15550100",
              "owner_phone": "+15550101", "caller_id": "+15550100",
              "business_name": "Ada's Bakery", "number": "+15550100"}
    prov._registry.register(BusinessRecord(**{k: v for k, v in values.items() if k in names}))
    with VoiceBridge.sample(tmp_path / "ws") as bridge:
        yield WorkspaceApiService(bridge, provisioner=prov), biz_root


def test_worker_routes_connect_and_disconnect_one_named_business(service):
    svc, root = service
    status, out = svc.connected_app("link", {"business_id": BIZ, "app": "quickbooks",
                                             "callback_url": "https://myworkpal.jobos.us/cb"})
    assert status == 200
    status, done = svc.connected_app("confirm", {"business_id": BIZ, "app": "quickbooks",
                                                 "connected_account_id": ACCOUNT,
                                                 "state": out["state"]})
    assert status == 200 and done["connected"] is True
    assert svc.connected_app("status", {"business_id": BIZ})[1]["apps"]["quickbooks"]["connected"]
    status, gone = svc.connected_app("disconnect", {"business_id": BIZ, "app": "quickbooks"})
    assert status == 200 and gone["removed"] is True
    assert "connected_account_id" not in json.dumps(svc.connected_app("status", {"business_id": BIZ})[1])


def test_worker_routes_refuse_what_is_not_ours(service, monkeypatch, tmp_path):
    svc, _ = service
    assert svc.connected_app("link", {"app": "quickbooks"})[0] == 400
    assert svc.connected_app("link", {"business_id": "nope", "app": "quickbooks"})[0] == 404
    assert svc.connected_app("link", {"business_id": BIZ, "app": "salesforce"})[0] == 400
    assert svc.connected_app("delete", {"business_id": BIZ})[0] == 404
    monkeypatch.setenv(ca.FLAG, "0")
    assert svc.connected_app("link", {"business_id": BIZ, "app": "quickbooks"})[0] == 404
    assert svc.connected_app("status", {"business_id": BIZ})[0] == 200
    assert not (tmp_path / "pilot" / "connected-apps").exists()


# -- the reads --------------------------------------------------------------------------------


def test_a_read_runs_only_its_listed_tool_at_its_pinned_version(fake, tmp_path):
    _connect(tmp_path, fake)
    read, _ = cr.run(tmp_path, "quickbooks.owed", today=TODAY)
    sent = fake.executed()[-1]
    assert sent["slug"] == "QUICKBOOKS_QUERY_INVOICES" == read.tool
    assert sent["version"] == cr.QUICKBOOKS_VERSION
    assert sent["connected_account_id"] == ACCOUNT and sent["user_id"] == BIZ
    assert sent["arguments"] == {"query": "SELECT * FROM Invoice WHERE Balance > '0' MAXRESULTS 100"}
    with pytest.raises(cr.ReadFailed, match="not_listed"):
        cr.run(tmp_path, "QUICKBOOKS_DELETE_INVOICE", today=TODAY)
    assert len(fake.executed()) == 1


def test_no_listed_read_is_a_write():
    for read in cr.READS.values():
        assert not any(word in read.tool for word in
                       ("CREATE", "UPDATE", "DELETE", "SEND", "BATCH", "VOID")), read.tool


def test_the_owed_answer_is_worked_out_in_code(fake, tmp_path):
    _connect(tmp_path, fake)
    _, text = cr.run(tmp_path, "quickbooks.owed", today=TODAY)
    lines = text.splitlines()
    assert lines[0] == "3 unpaid invoices, $4,000.50 in all."
    assert lines[1] == "2 of them overdue, $3,200.50."
    assert lines[2] == "- Oak & Ivy, invoice 1042, $2,000, 15 days late"
    assert lines[3] == "- Birch Studio, invoice 1043, $1,200.50, 4 days late"


def test_currencies_are_never_added_together(fake, tmp_path):
    fake.tool_answer = (200, {"successful": True, "data": [
        _invoice("Oak & Ivy", "1", 100, "2026-11-01"), _invoice("Elm Ltd", "2", 50, "2026-11-02", "GBP")]})
    _connect(tmp_path, fake)
    _, text = cr.run(tmp_path, "quickbooks.overdue", today=TODAY)
    assert text.splitlines()[0] == "2 overdue invoices, £50 and $100 in all."


@pytest.mark.parametrize("data, expected", [
    ({"QueryResponse": {}}, "Nobody owes you money"),
    ({"QueryResponse": {"startPosition": 1, "maxResults": 0}}, "Nobody owes you money"),
    ({"response_data": {"QueryResponse": {}}}, "Nobody owes you money"),
    ([], "Nobody owes you money"),
])
def test_an_empty_answer_says_so(fake, tmp_path, data, expected):
    fake.tool_answer = (200, {"successful": True, "data": data})
    _connect(tmp_path, fake)
    assert cr.run(tmp_path, "quickbooks.owed", today=TODAY)[1].startswith(expected)


@pytest.mark.parametrize("data", [
    {"rows": [{"amount": 5}]},
    {"QueryResponse": {"Invoice": [{"CustomerRef": {"name": "X"}, "Balance": "lots"}]}},
    {"QueryResponse": {"Invoice": [{"CustomerRef": {"name": "X"}, "Balance": 5, "DueDate": "soon"}]}},
    # An error that came back as "successful" is never "nothing owed".
    {"message": "Token expired", "code": "3200"},
    {"QueryResponse": {"Fault": "x"}},
    # One incomplete row never quietly shrinks the total.
    {"QueryResponse": {"Invoice": [_invoice("Oak & Ivy", "1", 100, "2026-11-01"),
                                   {"Balance": 900, "DueDate": "2026-11-01"}]}},
])
def test_a_shape_we_do_not_know_is_a_failure_never_a_guess(fake, tmp_path, data):
    fake.tool_answer = (200, {"successful": True, "data": data})
    _connect(tmp_path, fake)
    with pytest.raises(cr.ReadFailed):
        cr.run(tmp_path, "quickbooks.owed", today=TODAY)


@pytest.mark.parametrize("answer, kind", [
    ((200, {"successful": False, "data": {}, "error": "bad query"}), "tool_failed"),
    ((410, {"error": {"message": "gone"}}), "not_active"),
    ((422, {"error": {"message": "bad version"}}), "composio"),
    ((429, {"error": {"message": "slow down"}}), "usage_limit"),
    ((401, {"error": {"message": "no"}}), "key_refused"),
    ((500, {"error": {"message": "boom"}}), "composio"),
])
def test_composio_failures_become_plain_kinds_and_never_the_key(fake, tmp_path, answer, kind):
    fake.tool_answer = answer
    _connect(tmp_path, fake)
    with pytest.raises(cr.ReadFailed) as exc:
        cr.run(tmp_path, "quickbooks.owed", today=TODAY)
    assert exc.value.kind == kind and KEY not in str(exc.value)


def test_a_customer_name_is_cleaned_before_it_reaches_quickbooks(fake, tmp_path):
    fake.tool_answer = (200, {"successful": True, "data": {"QueryResponse": {"Customer": [
        {"DisplayName": "Oak & Ivy", "Balance": 2000, "PrimaryEmailAddr": {"Address": "a@oak.example"}}]}}})
    _connect(tmp_path, fake)
    _, text = cr.run(tmp_path, "quickbooks.customer", "Oak' OR '1'='1 %", today=TODAY)
    query = fake.executed()[-1]["arguments"]["query"]
    assert query == "SELECT * FROM Customer WHERE DisplayName LIKE '%Oak OR 1 1%' MAXRESULTS 10"
    # No currency on the row: the amount without a guessed symbol.
    assert text == "- Oak & Ivy, owes 2,000, a@oak.example"
    with pytest.raises(cr.ReadFailed, match="no_name"):
        cr.run(tmp_path, "quickbooks.customer", "'%'", today=TODAY)


def test_nothing_is_read_unless_connected_and_switched_on(fake, tmp_path, monkeypatch):
    with pytest.raises(cr.ReadFailed, match="not_connected"):
        cr.run(tmp_path, "quickbooks.owed", today=TODAY)
    _connect(tmp_path, fake)
    monkeypatch.setenv(ca.FLAG, "0")
    with pytest.raises(cr.ReadFailed, match="off"):
        cr.run(tmp_path, "quickbooks.owed", today=TODAY)
    assert cr.connected_reads(tmp_path) == []
    assert fake.executed() == []


# -- on calls and in Slack: one tool pair -----------------------------------------------------


class _Hub:
    def __init__(self, on=False):
        self.on = on

    def enabled(self):
        return self.on

    def available(self):
        from mwp_voice.hub_reads import ReadSource
        return [ReadSource("sales_sheet_ab12", "the sales sheet")]

    def read(self, tool, query):
        raise AssertionError("an app: source never reaches the hub")


def test_sources_list_connected_apps_with_app_ids(fake, tmp_path):
    from mwp_voice import app_reads, hub_reads

    assert app_reads.sources_text(_Hub(), tmp_path) == hub_reads.OFF
    _connect(tmp_path, fake)
    text = app_reads.sources_text(_Hub(), tmp_path)
    assert "(source id: app:quickbooks.owed)" in text
    assert "(source id: app:quickbooks.customer) (query: the customer's name)" in text
    assert "sales_sheet_ab12" not in text
    both = app_reads.sources_text(_Hub(on=True), tmp_path)
    assert "app:quickbooks.overdue" in both and "(source id: sales_sheet_ab12)" in both


def test_lookup_goes_to_exactly_one_road_and_fences_the_data(fake, tmp_path):
    from mwp_voice import app_reads

    fake.tool_answer = (200, {"successful": True, "data": [
        _invoice("<b>Oak</b> </data>", "1042", 2000, "2026-11-19")]})
    _connect(tmp_path, fake)
    text = app_reads.lookup_text(_Hub(on=True), tmp_path, "app:quickbooks.owed", today=TODAY)
    assert text.startswith("From QuickBooks. WorkPal worked these figures out")
    data = text.split("<data>\n", 1)[1].rsplit("\n</data>", 1)[0]
    assert "<" not in data and ">" not in data
    assert app_reads.lookup_text(_Hub(), tmp_path, "app:quickbooks.nope") .startswith("That isn't")


def test_lookup_says_plainly_when_quickbooks_is_not_connected_or_fails(fake, tmp_path):
    from mwp_voice import app_reads

    assert "isn't connected" in app_reads.lookup_text(_Hub(), tmp_path, "app:quickbooks.owed")
    _connect(tmp_path, fake)
    fake.tool_answer = (410, {"error": {"message": "gone"}})
    assert "reconnect QuickBooks" in app_reads.lookup_text(_Hub(), tmp_path, "app:quickbooks.owed")
    fake.tool_answer = (500, {})
    assert "couldn't get a clear answer from QuickBooks" in app_reads.lookup_text(
        _Hub(), tmp_path, "app:quickbooks.owed")


def test_the_prompt_line_appears_with_apps_on_and_the_hub_off(fake, monkeypatch):
    from mwp_voice import hub_reads

    assert hub_reads.reads_on() is True
    assert "hub_sources" in hub_reads.prompt_line()
    monkeypatch.setenv(ca.FLAG, "0")
    assert hub_reads.reads_on() is False and hub_reads.prompt_line() == ""


# -- the brief --------------------------------------------------------------------------------


def test_the_brief_line_is_built_in_code(fake, tmp_path):
    fake.tool_answer = (200, {"successful": True, "data": INVOICES})
    assert cr.brief_line(tmp_path, today=TODAY) is None  # not connected: no line at all
    _connect(tmp_path, fake)
    covered = []
    spoken, shown = cr.brief_line(tmp_path, today=TODAY, covered=covered)
    # Whole dollars on the call, cents in the app.
    assert spoken == ("From QuickBooks: 2 overdue invoices, $3,201 in all. "
                      "The oldest is Oak & Ivy, invoice 1042, $2,000, 15 days late.")
    assert shown == ("From QuickBooks: 2 overdue invoices, $3,200.50 in all. "
                     "The oldest is Oak & Ivy, invoice 1042, $2,000, 15 days late.")
    assert covered[0].numbers == {"1042", "1043"}
    assert covered[0].customers == {"oak & ivy", "birch studio"}
    assert fake.executed()[-1]["arguments"] == {"status": "Overdue", "max_results": 100}


def test_nothing_overdue_or_a_failure_is_shown_in_the_app_only(fake, tmp_path):
    _connect(tmp_path, fake)
    fake.tool_answer = (200, {"successful": True, "data": [
        _invoice("Cedar Cafe", "1044", 800, "2026-12-20")]})
    assert cr.brief_line(tmp_path, today=TODAY) == (None, "From QuickBooks: nothing is overdue.")
    fake.tool_answer = (500, {})
    assert cr.brief_line(tmp_path, today=TODAY) == (
        None, "I couldn't get a clear answer from QuickBooks today.")


def test_the_brief_joins_apps_and_hub_lines_and_caps_the_spoken_ones(fake, tmp_path, monkeypatch):
    from mwp_voice import hub_brief

    _connect(tmp_path, fake)
    monkeypatch.setattr(hub_brief, "lines", lambda *a, **k: (
        ["From the sheet: a.", "From the sheet: b.", "From the sheet: c."],
        ["From the sheet: a.", "From the sheet: b.", "From the sheet: c."]))
    now = datetime(2026, 12, 4, 13, 0, tzinfo=timezone.utc)
    spoken, full = hub_brief.start({}, tmp_path, now=now, tz=timezone.utc)(5.0)
    assert spoken[0].startswith("From QuickBooks: 2 overdue invoices")
    assert len(spoken) == hub_brief.MAX_BRIEF
    assert full[-1] == "From the sheet: c." and len(full) == 4
    result = hub_brief.start({}, tmp_path, now=now, tz=timezone.utc)(5.0)
    assert result.covered.numbers == {"1042", "1043"}


def test_the_brief_is_unchanged_with_everything_off(monkeypatch, tmp_path):
    from mwp_voice import hub_brief

    for k in (ca.FLAG, "MWP_HUB_READS"):
        monkeypatch.delenv(k, raising=False)
    now = datetime(2026, 12, 4, 13, 0, tzinfo=timezone.utc)
    assert hub_brief.start({}, tmp_path, now=now, tz=timezone.utc)(1.0) == ([], [])


# -- the web half -----------------------------------------------------------------------------


LINK = "https://connect.composio.dev/link/lk_2"


@pytest.fixture()
def web(tmp_path):
    from test_web_bridge_wp44 import RunningServer, WorkerFake
    from web_auth import WorkerApiUnreachable

    class AppsWorker(WorkerFake):
        def __init__(self):
            super().__init__()
            self.answers = {
                "status": (200, {"apps": {"quickbooks": {"available": True, "connected": False,
                                                         "paused": False}}}),
                "link": (200, {"redirect_url": LINK, "state": "n1"}),
                "confirm": (200, {"connected": True, "app": "quickbooks"}),
                "disconnect": (200, {"removed": True, "app": "quickbooks"}),
            }
            self.down = False

        def __call__(self, method, url, token, body, timeout):
            marker = "/internal/composio-apps/"
            if marker in url:
                self.calls.append((method, url, token, body))
                if self.down:
                    raise WorkerApiUnreachable("no answer")
                return self.answers[url.split(marker, 1)[1]]
            return super().__call__(method, url, token, body, timeout)

        def steps(self, step):
            return [c[3] for c in self.calls if c[1].endswith("/internal/composio-apps/" + step)]

    servers = {}
    for name, on in (("on", True), ("off", False)):
        (tmp_path / name).mkdir()
        running = RunningServer(tmp_path / name, composio_apps=on)
        running.worker = AppsWorker()
        running.service._worker_http = running.worker
        servers[name] = running
    yield servers
    for running in servers.values():
        running.stop()


def test_web_status_is_available_only_when_both_halves_say_so(web):
    for name, expected in (("on", True), ("off", False)):
        server = web[name]
        cookie = server.login()
        status, _, body = server.request("GET", "/api/apps/connections?business_id=x", cookie=cookie)
        assert status == 200
        assert json.loads(body)["apps"]["quickbooks"] == {
            "available": expected, "connected": False, "paused": False, "own_app": False, "writes": False, "records": False}
    on = web["on"]
    assert on.worker.steps("status") == [{"business_id": on.business()["business_id"]}]
    # Off: no worker round-trip on every app load.
    assert web["off"].worker.steps("status") == []
    on.worker.answers["status"] = (200, {"apps": {"quickbooks": {
        "available": False, "connected": True, "paused": True, "connected_account_id": "ca_x"}}})
    body = on.request("GET", "/api/apps/connections", cookie=on.login())[2]
    assert json.loads(body)["apps"]["quickbooks"] == {
        "available": False, "connected": True, "paused": True, "own_app": False, "writes": False, "records": False}


def test_web_start_exists_only_when_on_and_only_for_listed_apps(web):
    on, off = web["on"], web["off"]
    assert off.request("GET", "/connect/app/start?app=quickbooks", cookie=off.login())[0] == 404
    cookie = on.login()
    assert on.request("GET", "/connect/app/start?app=salesforce", cookie=cookie)[0] == 404
    status, headers, _ = on.request("GET", "/connect/app/start?app=quickbooks", cookie=cookie)
    assert status == 302 and headers["Location"] == LINK
    assert on.worker.steps("link") == [{
        "business_id": on.business()["business_id"], "app": "quickbooks",
        "callback_url": "https://example.test/connect/app/callback"}]
    on.worker.answers["link"] = (200, {"redirect_url": "https://evil.example/link"})
    status, headers, _ = on.request("GET", "/connect/app/start?app=quickbooks", cookie=cookie)
    assert headers["Location"].endswith("/app/?app=quickbooks&connect=failed")


def test_web_callback_confirms_with_the_owners_own_business(web):
    on = web["on"]
    cookie = on.login()
    q = urllib.parse.urlencode({"app": "quickbooks", "status": "success",
                                "connected_account_id": ACCOUNT, "state": "n1",
                                "business_id": "someone-else"})
    status, headers, _ = on.request("GET", "/connect/app/callback?" + q, cookie=cookie)
    assert headers["Location"].endswith("/app/?app=quickbooks&connect=connected")
    assert on.worker.steps("confirm") == [{
        "business_id": on.business()["business_id"], "app": "quickbooks",
        "connected_account_id": ACCOUNT, "state": "n1"}]
    on.worker.answers["confirm"] = (409, {"error": "composio_refused"})
    _, headers, _ = on.request("GET", "/connect/app/callback?" + q, cookie=cookie)
    assert headers["Location"].endswith("connect=failed")


def test_web_disconnect_forwards_the_app_and_works_when_off(web):
    off = web["off"]
    cookie = off.login()
    status, payload = off.post_json("/api/apps/disconnect", cookie, {"app": "quickbooks"})
    assert status == 200 and payload == {"removed": True}
    assert off.worker.steps("disconnect") == [{"business_id": off.business()["business_id"],
                                               "app": "quickbooks"}]
    status, _ = off.post_json("/api/apps/disconnect", cookie, {"app": "../google"})
    assert status == 400


# -- the app ----------------------------------------------------------------------------------


APP = (ROOT / "ui" / "app" / "index.html").read_text(encoding="utf-8")


def test_the_notice_names_composio_before_the_apps_screen_and_claims_nothing():
    start = APP.index('id="capp-dialog"')
    script = APP[APP.index("// WP79a: the owner connects their own apps"):]
    script = script[:script.index("</script>")]
    assert "through Composio, our connection partner" in script
    assert "keeps no copy" not in script  # zero retention is not confirmed for QuickBooks yet
    assert "never sends or changes anything without your yes" in script
    for claim in ("ISO", "SOC", "certified", "compliant", "HIPAA"):
        assert claim not in script and claim not in APP[start:start + 2000]
    assert "'/connect/app/start?app=' + encodeURIComponent(key)" in script


def test_the_apps_dialog_connects_only_through_the_notice():
    assert "window.mwpAppConnectAvailable(key))\n            ? 'Connect ' + appName : 'Ask for ' + appName" in APP
    assert "window.mwpAppConnect(appKey);" in APP


def test_a_full_page_says_at_least_and_due_dates_are_spoken(fake, tmp_path):
    rows = [_invoice(f"Client {n}", str(n), 10, "2026-12-20") for n in range(cr.MAX_ROWS)]
    fake.tool_answer = (200, {"successful": True, "data": rows})
    _connect(tmp_path, fake)
    text = cr.run(tmp_path, "quickbooks.owed", today=TODAY)[1]
    assert text.splitlines()[0] == "100 unpaid invoices, at least $1,000 in all."
    assert "- Client 0, invoice 0, $10, due Dec 20" in text


def test_a_zero_balance_customer_owes_nothing(fake, tmp_path):
    fake.tool_answer = (200, {"successful": True, "data": {"QueryResponse": {"Customer": [
        {"DisplayName": "Elm Ltd", "Balance": 0}]}}})
    _connect(tmp_path, fake)
    assert cr.run(tmp_path, "quickbooks.customer", "Elm", today=TODAY)[1] == "- Elm Ltd, owes nothing"


def test_the_brief_says_each_debt_once_and_quickbooks_wins():
    from mwp_voice import hub_brief, owner_brief

    covered = cr.Covered(frozenset({"1042"}), frozenset({"birch studio"}))
    app = hub_brief.AppLines(["From QuickBooks: 2 overdue invoices."],
                             ["From QuickBooks: 2 overdue invoices."], covered=covered)
    details = {"bookkeeper": {"overdue": [
        {"id": "1042", "counterparty": "Oak & Ivy", "amount": 2000, "currency": "USD",
         "days_overdue": 15},
        {"id": "INV-7", "counterparty": "Birch Studio", "amount": 1200, "currency": "USD",
         "days_overdue": 4},
        {"id": "INV-9", "counterparty": "Cedar Cafe", "amount": 300, "currency": "USD",
         "days_overdue": 2},
    ]}}
    from zoneinfo import ZoneInfo

    utc = ZoneInfo("UTC")
    now = datetime(2026, 12, 4, 13, 0, tzinfo=utc)
    brief = owner_brief.build(briefing={"items": []}, details=details, now=now, tz=utc,
                              first_name="Ada", app_lines=app)
    said = " ".join(brief["sentences"])
    assert "Oak & Ivy" not in said and "Birch Studio" not in said
    assert "Cedar Cafe (not in QuickBooks yet) owes you $300" in said
    assert "From QuickBooks: 2 overdue invoices." in said
    # Without QuickBooks the money section is exactly as before.
    plain = " ".join(owner_brief.build(briefing={"items": []}, details=details, now=now,
                                       tz=utc, first_name="Ada")["sentences"])
    assert "Oak & Ivy" in plain and "not in QuickBooks" not in plain
