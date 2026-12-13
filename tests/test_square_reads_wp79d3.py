"""WP79d-3: Square joins the apps owners connect themselves, read only.

Covers: Square connects on the WP79a road; every read lists the locations
first and then reads each active one, only listed tools at the pinned
version with exact arguments, following Square's cursor up to a cap and
saying "at least" past it; money comes in the smallest unit and is never
added across currencies; only completed payments count and only unpaid or
partly paid invoices are owed (never drafts or scheduled ones); empty
answers only from Square's own empty reply; the brief line (takings since
the last working day, overdue invoices) is built in code, with a debt
QuickBooks already said left out; the probe is read only and prints no
names or amounts; and the app's card and notice promise reads only.
"""
from __future__ import annotations

import json
import sys
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "tests", ROOT / "shared" / "scripts", ROOT / "voice"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import composio_apps as ca  # noqa: E402
import composio_bridge as cb  # noqa: E402
import composio_reads as cr  # noqa: E402
from test_composio_apps_wp79a2 import BIZ, KEY, FakeComposio, _ok  # noqa: E402

TZ = "America/New_York"
NOW = datetime(2026, 12, 9, 13, 0, tzinfo=timezone.utc)      # Wednesday, 8 AM in New York
TODAY = date(2026, 12, 9)
ON = {ca.FLAG: "1", cb.KEY_ENV: KEY, "MWP_COMPOSIO_AUTH_SQUARE": "ac_square01"}

LOCATIONS = {"locations": [
    {"id": "LOC1", "name": "Main St", "status": "ACTIVE", "currency": "USD"},
    {"id": "LOC2", "name": "Annex", "status": "ACTIVE", "currency": "USD"},
    {"id": "LOC3", "name": "Closed", "status": "INACTIVE", "currency": "USD"},
]}


def _money(cents, cur="USD"):
    return {"amount": cents, "currency": cur}


def _pay(pid, cents, status="COMPLETED", total=None, cur="USD"):
    row = {"id": pid, "status": status, "amount_money": _money(cents, cur),
           "created_at": "2026-12-08T18:00:00Z", "location_id": "LOC1",
           "buyer_email_address": "never-read@example.com", "note": "never read"}
    if total is not None:
        row["total_money"] = _money(total, cur)
    return row


def _inv(iid, status, who, cents, due, paid=None, number="0001", cur="USD"):
    req = {"request_type": "BALANCE", "due_date": due, "computed_amount_money": _money(cents, cur)}
    if paid is not None:
        req["total_completed_amount_money"] = _money(paid, cur)
    return {"id": iid, "status": status, "invoice_number": number, "location_id": "LOC1",
            "primary_recipient": who, "payment_requests": [req]}


JUNIPER = {"company_name": "Juniper Cafe", "email_address": "never-read@example.com"}
DANA = {"given_name": "Dana", "family_name": "Ruiz"}
BO = {"company_name": "Bo's Bakery"}

PAYMENTS = {
    "LOC1": [{"payments": [_pay("p1", 12000), _pay("p2", 50000), _pay("p3", 9900, "FAILED")]}],
    "LOC2": [{"payments": [_pay("p4", 2000, total=2500)]}],
}
INVOICES = {
    "LOC1": [{"invoices": [
        _inv("i1", "UNPAID", JUNIPER, 50000, "2026-11-17", number="0007"),
        _inv("i2", "PARTIALLY_PAID", DANA, 60000, "2026-12-01", paid=25000, number="0008"),
        _inv("i3", "DRAFT", BO, 99900, "2026-11-01"),
        _inv("i4", "PAID", BO, 10000, "2026-11-01", paid=10000),
        _inv("i6", "SCHEDULED", BO, 70000, "2026-11-02"),
    ]}],
    "LOC2": [{"invoices": [_inv("i5", "UNPAID", BO, 60000, "2026-12-20", number="0009")]}],
}


class FakeSquare(FakeComposio):
    """Composio with Square's tools: payments and invoices answer per
    location and per cursor ("p2" is the second page)."""

    def __init__(self) -> None:
        super().__init__()
        self.toolkit = "square"
        self.answers["SQUARE_LIST_LOCATIONS"] = _ok(LOCATIONS)
        self.payments = {k: list(v) for k, v in PAYMENTS.items()}
        self.invoices = {k: list(v) for k, v in INVOICES.items()}

    def request(self, method, url, *, params=None, json_body=None, data=None, headers=None,
                timeout=45):
        for slug, pages in (("SQUARE_LIST_PAYMENTS", self.payments),
                            ("SQUARE_LIST_INVOICES", self.invoices)):
            if url.endswith("/tools/execute/" + slug):
                self.calls.append({"method": method, "url": url, "json": json_body})
                args = json_body["arguments"]
                book = pages.get(args["location_id"], [{}])
                page = int(str(args.get("cursor") or "p1")[1:]) - 1
                return _ok(book[page])
        return super().request(method, url, params=params, json_body=json_body, data=data,
                               headers=headers, timeout=timeout)


@pytest.fixture()
def fake(monkeypatch):
    f = FakeSquare()
    monkeypatch.setattr(cb, "_default_http", f)
    for k in ("MWP_HUB_READS", "MWP_ACTIVEPIECES_MCP_URL", "MWP_ACTIVEPIECES_MCP_TOKEN",
              "MWP_COMPOSIO_AUTH_QUICKBOOKS", "MWP_COMPOSIO_AUTH_HUBSPOT",
              "MWP_COMPOSIO_AUTH_OUTLOOK", "MWP_COMPOSIO_AUTH_CALENDLY"):
        monkeypatch.delenv(k, raising=False)
    for k, v in ON.items():
        monkeypatch.setenv(k, v)
    return f


def _connect(root: Path, fake, app: str = "square") -> None:
    fake.toolkit = app
    out = ca.start_connection(root, app, BIZ, "https://myworkpal.jobos.us/connect/app/callback")
    ca.finish_connection(root, app, BIZ, f"ca_{app}01", out["state"])
    fake.toolkit = "square"


def _ran(fake, slug=None):
    return [c for c in fake.executed() if slug is None or c["slug"] == slug]


# -- connecting -------------------------------------------------------------------------------


def test_square_connects_on_the_same_checked_road(fake, tmp_path):
    _connect(tmp_path, fake)
    assert ca.connected_account(tmp_path, ca.APPS["square"]) == "ca_square01"
    assert fake.calls[0]["json"]["auth_config_id"] == "ac_square01"
    assert [r.id for r in cr.connected_reads(tmp_path)] == ["square.owed", "square.sales"]


def test_a_return_for_another_toolkit_is_refused(fake, tmp_path):
    out = ca.start_connection(tmp_path, "square", BIZ, "https://x.example/cb")
    fake.toolkit = "calendly"
    with pytest.raises(cb.ComposioError, match="not the Square one"):
        ca.finish_connection(tmp_path, "square", BIZ, "ca_square01", out["state"])


def test_the_web_side_offers_square():
    import web_auth

    assert "square" in web_auth.AuthService.CONNECTABLE_APPS


def test_the_reads_are_listed_pinned_and_never_write():
    for rid, tool in (("square.owed", "SQUARE_LIST_INVOICES"),
                      ("square.sales", "SQUARE_LIST_PAYMENTS")):
        read = cr.READS[rid]
        assert (read.app, read.tool, read.version) == ("square", tool, "20261203_00")
    assert cr.SQUARE_LOCATIONS_TOOL == "SQUARE_LIST_LOCATIONS"
    assert "square.locations" not in cr.READS     # an inner step, never offered on its own
    import composio_writes as cw

    assert "square" not in set(cw.APP_OF.values())


# -- who owes me ------------------------------------------------------------------------------


def test_owed_reads_every_active_location_with_exact_arguments(fake, tmp_path):
    _connect(tmp_path, fake)
    _read, answer = cr.run(tmp_path, "square.owed", today=TODAY, tz=TZ)
    assert answer.splitlines() == [
        "3 unpaid invoices on Square, $1,450 in all.",
        "2 are overdue, $850.",
        "The oldest is Juniper Cafe's, $500, 22 days late.",
        "Dana Ruiz also owes $350.",
    ]
    ran = _ran(fake)
    assert [c["slug"] for c in ran] == ["SQUARE_LIST_LOCATIONS"] + ["SQUARE_LIST_INVOICES"] * 3
    assert ran[0]["arguments"] == {}
    # Invoices at every location, the closed one included (its customers can still owe).
    assert [c["arguments"] for c in ran[1:]] == [{"limit": 200, "location_id": loc}
                                                 for loc in ("LOC1", "LOC2", "LOC3")]
    assert {c["version"] for c in ran} == {"20261203_00"}
    for word in ("never-read", "Bo's Bakery", "999"):           # drafts and scheduled never owed
        assert word not in answer


def test_nothing_overdue_names_the_biggest(fake, tmp_path):
    _connect(tmp_path, fake)
    fake.invoices = {"LOC1": [{"invoices": [
        _inv("i5", "UNPAID", BO, 60000, "2026-12-20")]}], "LOC2": [{}]}
    _read, answer = cr.run(tmp_path, "square.owed", today=TODAY, tz=TZ)
    assert answer.splitlines() == ["1 unpaid invoice on Square, $600 in all.",
                                   "The biggest is Bo's Bakery's, $600, due Dec 20."]


def test_nobody_owes_only_from_squares_own_empty_reply(fake, tmp_path):
    _connect(tmp_path, fake)
    fake.invoices = {"LOC1": [{}], "LOC2": [{"invoices": []}]}
    assert cr.run(tmp_path, "square.owed", today=TODAY, tz=TZ)[1] == (
        "Nobody owes you on Square right now.")


@pytest.mark.parametrize("reply", [{"errors": [{"code": "UNAUTHORIZED"}]}, {"invoices": "x"},
                                   [{"status": "UNPAID"}]])
def test_a_reply_we_cannot_read_fails(fake, tmp_path, reply):
    _connect(tmp_path, fake)
    fake.invoices = {"LOC1": [reply], "LOC2": [{}]}
    with pytest.raises(cr.ReadFailed):
        cr.run(tmp_path, "square.owed", today=TODAY, tz=TZ)


def test_a_further_page_is_followed_then_said_as_at_least(fake, tmp_path, monkeypatch):
    _connect(tmp_path, fake)
    page = lambda n, cursor: {"invoices": [  # noqa: E731
        _inv(f"i{n}", "UNPAID", JUNIPER, 10000, "2026-12-01")], **({"cursor": cursor} if cursor else {})}
    fake.invoices = {"LOC1": [page(1, "p2"), page(2, None)], "LOC2": [{}]}
    _read, answer = cr.run(tmp_path, "square.owed", today=TODAY, tz=TZ)
    assert answer.startswith("2 unpaid invoices on Square, $200 in all.")
    assert _ran(fake, "SQUARE_LIST_INVOICES")[1]["arguments"]["cursor"] == "p2"
    # Past the cap: never a quietly low total.
    monkeypatch.setattr(cr, "MAX_INVOICE_PAGES", 1)
    _read, answer = cr.run(tmp_path, "square.owed", today=TODAY, tz=TZ)
    assert answer.splitlines() == ["At least 1 unpaid invoice on Square, at least $100 in all.",
                                   "At least 1 is overdue, at least $100.",
                                   "The oldest I saw is Juniper Cafe's, $100, 8 days late."]


def test_part_of_the_list_is_never_said_as_nobody(fake, tmp_path, monkeypatch):
    _connect(tmp_path, fake)
    monkeypatch.setattr(cr, "MAX_INVOICE_PAGES", 1)
    fake.invoices = {"LOC1": [{"invoices": [_inv("i4", "PAID", BO, 100, "2026-11-01", paid=100)],
                               "cursor": "p2"}], "LOC2": [{}]}
    with pytest.raises(cr.ReadFailed, match="more_pages"):
        cr.run(tmp_path, "square.owed", today=TODAY, tz=TZ)


def test_more_locations_than_we_read_is_said_as_at_least(fake, tmp_path, monkeypatch):
    _connect(tmp_path, fake)
    monkeypatch.setattr(cr, "MAX_LOCATIONS", 1)
    _read, answer = cr.run(tmp_path, "square.owed", today=TODAY, tz=TZ)
    assert answer.startswith("At least 2 unpaid invoices on Square, at least $850 in all.")
    assert len(_ran(fake, "SQUARE_LIST_INVOICES")) == 1
    # A long QuickBooks name and its Square twin (cut to 40) are one debt.
    assert cr.NAME_CHARS == 40


def test_an_invoice_in_two_currencies_or_a_float_amount_fails():
    bad_cur = _inv("i1", "UNPAID", JUNIPER, 50000, "2026-11-17")
    bad_cur["payment_requests"][0]["total_completed_amount_money"] = _money(100, "GBP")
    for row in (bad_cur, _inv("i2", "UNPAID", JUNIPER, 500.5, "2026-11-17")):
        with pytest.raises(cr.ReadFailed, match="bad_amount"):
            cr.square_invoices([{"invoices": [row]}])


# -- what did I take --------------------------------------------------------------------------


def test_takings_count_completed_payments_with_the_owners_day(fake, tmp_path):
    _connect(tmp_path, fake)
    _read, answer = cr.run(tmp_path, "square.sales", today=TODAY, tz=TZ)
    assert answer == "Yesterday on Square: $645 from 3 payments."      # tip included, failed left out
    sent = [c["arguments"] for c in _ran(fake, "SQUARE_LIST_PAYMENTS")]
    assert sent == [{"begin_time": "2026-12-08T05:00:00Z", "end_time": "2026-12-09T05:00:00Z",
                     "limit": 100, "sort_order": "ASC", "location_id": loc} for loc in ("LOC1", "LOC2")]


@pytest.mark.parametrize("query,said,begin", [
    ("so far today", "So far today: $645 from 3 payments.", "2026-12-09T05:00:00Z"),
    ("this week", "This week so far: $645 from 3 payments.", "2026-12-07T05:00:00Z"),
    ("last week", "Last week on Square: $645 from 3 payments.", "2026-11-30T05:00:00Z"),
])
def test_today_this_week_and_last_week(fake, tmp_path, query, said, begin):
    _connect(tmp_path, fake)
    assert cr.run(tmp_path, "square.sales", query, today=TODAY, tz=TZ)[1] == said
    sent = _ran(fake, "SQUARE_LIST_PAYMENTS")[0]["arguments"]
    end = "2026-12-07T05:00:00Z" if query == "last week" else "2026-12-10T05:00:00Z"
    assert (sent["begin_time"], sent["end_time"]) == (begin, end)


def test_no_payments_only_from_squares_own_empty_reply(fake, tmp_path):
    _connect(tmp_path, fake)
    fake.payments = {"LOC1": [{}], "LOC2": [{"payments": [_pay("p9", 100, "FAILED")]}]}
    assert cr.run(tmp_path, "square.sales", today=TODAY, tz=TZ)[1] == (
        "No payments on Square yesterday.")
    fake.payments = {"LOC1": [{"result": "maybe"}], "LOC2": [{}]}
    with pytest.raises(cr.ReadFailed, match="unknown_shape"):
        cr.run(tmp_path, "square.sales", today=TODAY, tz=TZ)


def test_currencies_are_never_added_and_zero_decimal_ones_are_whole(fake, tmp_path):
    _connect(tmp_path, fake)
    fake.payments["LOC2"] = [{"payments": [_pay("p4", 2000, total=2500), _pay("p5", 1000, cur="GBP"),
                                           _pay("p6", 1500, cur="JPY")]}]
    assert cr.run(tmp_path, "square.sales", today=TODAY, tz=TZ)[1] == (
        "Yesterday on Square: $645, plus £10 and 1,500 JPY, from 5 payments.")


def test_a_refund_square_records_on_a_payment_is_taken_off_it(fake, tmp_path):
    _connect(tmp_path, fake)
    refunded = _pay("p1", 12000)
    refunded["refunded_money"] = _money(2000)
    fake.payments["LOC1"] = [{"payments": [refunded, _pay("p2", 50000)]}]
    assert cr.run(tmp_path, "square.sales", today=TODAY, tz=TZ)[1] == (
        "Yesterday on Square: $625 from 3 payments.")
    refunded["refunded_money"] = _money(12000)           # fully refunded: not a payment taken
    assert cr.run(tmp_path, "square.sales", today=TODAY, tz=TZ)[1] == (
        "Yesterday on Square: $525 from 2 payments.")
    for bad in (_money(20000), _money(100, "GBP")):     # more than paid, or another currency
        refunded["refunded_money"] = bad
        with pytest.raises(cr.ReadFailed, match="bad_amount"):
            cr.square_takings([{"payments": [refunded]}], False)


def test_two_more_customers_are_named_plainly(fake, tmp_path):
    _connect(tmp_path, fake)
    sam = {"given_name": "Sam", "family_name": "Lee"}
    fake.invoices["LOC2"] = [{"invoices": [_inv("i7", "UNPAID", sam, 20000, "2026-12-05")]}]
    _read, answer = cr.run(tmp_path, "square.owed", today=TODAY, tz=TZ)
    assert answer.splitlines()[-1] == "Dana Ruiz also owes $350, and Sam Lee $200."


def test_a_busy_day_past_the_page_cap_is_at_least(fake, tmp_path, monkeypatch):
    _connect(tmp_path, fake)
    monkeypatch.setattr(cr, "MAX_PAYMENT_PAGES", 1)
    fake.payments["LOC1"] = [{"payments": [_pay("p1", 12000)], "cursor": "p2"},
                             {"payments": [_pay("p2", 50000)]}]
    assert cr.run(tmp_path, "square.sales", today=TODAY, tz=TZ)[1] == (
        "Yesterday on Square: at least $145 from at least 2 payments.")


# -- the brief --------------------------------------------------------------------------------


LINE = ("From Square: yesterday you took $645 from 3 payments. 2 invoices are overdue, "
        "$850 in all. The oldest is Juniper Cafe's, $500, 22 days late.")


def _brief(root, now=NOW, covered=None):
    return cr.square_brief_line(root, now=now, tz=TZ, covered=covered)


def test_the_brief_line_says_takings_and_overdue(fake, tmp_path):
    _connect(tmp_path, fake)
    assert _brief(tmp_path) == (LINE, LINE)


def test_square_not_connected_gives_nothing(fake, tmp_path):
    assert _brief(tmp_path) is None


def test_on_monday_it_covers_friday_to_sunday(fake, tmp_path):
    _connect(tmp_path, fake)
    monday = datetime(2026, 12, 7, 13, 0, tzinfo=timezone.utc)
    spoken, _shown = _brief(tmp_path, now=monday)
    assert spoken.startswith("From Square: from Friday to Sunday you took $645 from 3 payments.")
    sent = _ran(fake, "SQUARE_LIST_PAYMENTS")[0]["arguments"]
    assert (sent["begin_time"], sent["end_time"]) == ("2026-12-04T05:00:00Z", "2026-12-07T05:00:00Z")


def test_nothing_overdue_speaks_only_the_takings(fake, tmp_path):
    _connect(tmp_path, fake)
    fake.invoices = {"LOC1": [{}], "LOC2": [{}]}
    assert _brief(tmp_path) == ("From Square: yesterday you took $645 from 3 payments.",
                                "From Square: yesterday you took $645 from 3 payments. "
                                "Nothing is overdue.")


def test_a_quiet_day_is_shown_in_the_app_only(fake, tmp_path):
    _connect(tmp_path, fake)
    fake.payments = {"LOC1": [{}], "LOC2": [{}]}
    fake.invoices = {"LOC1": [{}], "LOC2": [{}]}
    assert _brief(tmp_path) == (None, "From Square: no payments yesterday. Nothing is overdue.")


def test_no_payments_but_overdue_speaks_the_overdue(fake, tmp_path):
    _connect(tmp_path, fake)
    fake.payments = {"LOC1": [{}], "LOC2": [{}]}
    spoken, shown = _brief(tmp_path)
    assert spoken == ("From Square: 2 invoices are overdue, $850 in all. "
                      "The oldest is Juniper Cafe's, $500, 22 days late.")
    assert shown.startswith("From Square: no payments yesterday. 2 invoices are overdue")


def test_a_failed_read_is_shown_in_the_app_only(fake, tmp_path):
    _connect(tmp_path, fake)
    fake.answers["SQUARE_LIST_LOCATIONS"] = (500, {})
    assert _brief(tmp_path) == (None, "I couldn't get a clear answer from Square today.")


def test_one_failed_read_keeps_the_other(fake, tmp_path):
    _connect(tmp_path, fake)
    fake.invoices = {"LOC1": [{"nonsense": 1}], "LOC2": [{}]}
    spoken, shown = _brief(tmp_path)
    assert spoken == "From Square: yesterday you took $645 from 3 payments."
    assert shown.endswith("I couldn't read your Square invoices today.")


def test_a_debt_quickbooks_said_is_not_said_again(fake, tmp_path):
    covered = cr.Covered(frozenset({"1001"}), frozenset({"juniper cafe"}),
                         frozenset({("juniper cafe", cr.Decimal("500"), date(2026, 11, 17), "USD")}))
    _connect(tmp_path, fake)
    spoken, _shown = _brief(tmp_path, covered=covered)
    assert spoken == ("From Square: yesterday you took $645 from 3 payments. "
                      "Also on Square: 1 overdue invoice, $350, from Dana Ruiz.")
    # A different amount is a different debt: both stay.
    for key in (("juniper cafe", cr.Decimal("499"), date(2026, 11, 17), "USD"),
                ("juniper cafe", cr.Decimal("500"), date(2026, 11, 17), "CAD")):
        other = cr.Covered(frozenset(), frozenset({"juniper cafe"}), frozenset({key}))
        assert "2 overdue invoices, $850 in all" in _brief(tmp_path, covered=other)[0]
    # QuickBooks without a currency still matches on customer, amount and day.
    bare = cr.Covered(frozenset(), frozenset(),
                      frozenset({("juniper cafe", cr.Decimal("500"), date(2026, 11, 17), "")}))
    assert "1 overdue invoice, $350, from Dana Ruiz" in _brief(tmp_path, covered=bare)[0]


def test_the_brief_lists_locations_once(fake, tmp_path):
    _connect(tmp_path, fake)
    _brief(tmp_path)
    assert len(_ran(fake, "SQUARE_LIST_LOCATIONS")) == 1


def test_the_brief_says_quickbooks_then_square_once(fake, tmp_path, monkeypatch):
    from zoneinfo import ZoneInfo

    from mwp_voice import hub_brief

    monkeypatch.setenv("MWP_COMPOSIO_AUTH_QUICKBOOKS", "ac_quickbooks01")
    _connect(tmp_path, fake)
    _connect(tmp_path, fake, "quickbooks")
    fake.answers["QUICKBOOKS_QUERY_INVOICES"] = _ok({"QueryResponse": {"Invoice": [
        {"Balance": 500, "CustomerRef": {"name": "Juniper Cafe"}, "DueDate": "2026-11-17",
         "DocNumber": "1001", "CurrencyRef": {"value": "USD"}}]}})
    spoken, full = hub_brief.start({}, tmp_path, now=NOW, tz=ZoneInfo(TZ))(5.0)
    assert spoken[0].startswith("From QuickBooks: 1 overdue invoice")
    assert spoken[1] == ("From Square: yesterday you took $645 from 3 payments. "
                         "Also on Square: 1 overdue invoice, $350, from Dana Ruiz.")
    assert full[:2] == spoken[:2]


def test_calls_and_slack_are_told_not_to_add_square_to_quickbooks(fake, tmp_path, monkeypatch):
    from mwp_voice import app_reads

    class Hub:
        def enabled(self):
            return False

    _connect(tmp_path, fake)
    text = app_reads.sources_text(Hub(), tmp_path)
    assert "(source id: app:square.sales) (query: yesterday, today or this week)" in text
    assert "never add their totals" not in text            # only when both are connected
    monkeypatch.setenv("MWP_COMPOSIO_AUTH_QUICKBOOKS", "ac_quickbooks01")
    _connect(tmp_path, fake, "quickbooks")
    assert "never add their totals together" in app_reads.sources_text(Hub(), tmp_path)
    answer = app_reads.lookup_text(Hub(), tmp_path, "app:square.sales", today=TODAY, tz=TZ)
    assert answer.startswith("From Square.") and "$645 from 3 payments" in answer


# -- the probe --------------------------------------------------------------------------------


class ProbeClient:
    def __init__(self):
        self.calls = []

    def _call(self, method, path, **kw):
        assert method == "GET"
        self.calls.append(("GET", path))
        if path.startswith("/tools?"):
            return 200, {"items": [{"slug": s} for s in (
                "SQUARE_LIST_LOCATIONS", "SQUARE_LIST_PAYMENTS", "SQUARE_LIST_INVOICES",
                "SQUARE_CREATE_REFUND", "SQUARE_RETRIEVE_TOKEN_STATUS")]}
        return 200, {"slug": path.split("/")[2].split("?")[0], "version": cr.SQUARE_VERSION}

    def execute_tool(self, slug, account, user, args, version, timeout=30):
        self.calls.append((slug, json.loads(json.dumps(args)), version))
        if slug == "SQUARE_LIST_LOCATIONS":
            return LOCATIONS
        if slug == "SQUARE_LIST_PAYMENTS":
            return PAYMENTS["LOC1"][0]
        if slug == "SQUARE_LIST_INVOICES":
            return INVOICES["LOC1"][0]
        if slug == "SQUARE_RETRIEVE_TOKEN_STATUS":
            return {"scopes": ["PAYMENTS_READ", "INVOICES_READ", "MERCHANT_PROFILE_READ"],
                    "merchant_id": "MERCH-never-printed", "expires_at": "2027-01-01T00:00:00Z"}
        raise AssertionError(slug)


def test_the_probe_is_read_only_and_prints_no_names_or_amounts(monkeypatch, capsys):
    import probe_square_wp79d3 as probe

    client = ProbeClient()
    monkeypatch.setenv("COMPOSIO_API_KEY", "ak_test_never_printed")
    monkeypatch.setattr(cb.ComposioClient, "from_env",
                        classmethod(lambda cls, env=None, http=None: client))
    assert probe.main(["--account", "ca_square01", "--user", "biz-test-1"]) == 0
    text = capsys.readouterr().out
    for secret in ("Juniper", "Dana", "never-read", "ak_test_never_printed", "MERCH-never",
                   "50000", "Main St", "LOC1"):
        assert secret not in text
    out = json.loads(text)
    ran = [c[0] for c in client.calls if c[0] != "GET"]
    assert ran == ["SQUARE_LIST_LOCATIONS", "SQUARE_LIST_PAYMENTS", "SQUARE_LIST_INVOICES",
                   "SQUARE_RETRIEVE_TOKEN_STATUS"]
    assert {c[2] for c in client.calls if c[0] != "GET"} == {cr.SQUARE_VERSION}
    assert out["list_locations"]["active_locations_read"] == 2
    assert out["list_payments"]["completed_payments_read"] == 2
    assert out["list_payments"]["refunded_money_field_seen"] is False
    assert isinstance(out["list_payments"]["seconds"], float)
    assert out["list_invoices"]["unpaid_invoices_read"] == 2
    assert out["tools"]["pinned"]["refunds_list_tool"] == []
    assert out["token_status"]["scopes"] == ["INVOICES_READ", "MERCHANT_PROFILE_READ",
                                             "PAYMENTS_READ"]


def test_the_probe_needs_an_account():
    import probe_square_wp79d3 as probe

    assert probe.main([]) == 2
    assert probe.main(["--account", "ca_square01"]) == 2


# -- the app ----------------------------------------------------------------------------------


APP = (ROOT / "ui" / "app" / "index.html").read_text(encoding="utf-8")


def test_the_notice_and_card_promise_reads_only_and_warn_about_the_speaker():
    script = APP[APP.index("// WP79a: the owner connects their own apps"):]
    script = script[:script.index("</script>")]
    entry = script[script.index("      square: {"):]
    entry = entry[:entry.index("\n      }")]
    assert "Next, Square asks you to sign in." in entry
    assert "WorkPal only reads your payments and invoices. It can’t charge, refund or change anything." in entry
    assert "says yesterday’s takings out loud" in entry
    for claim in ("PCI", "keeps no copy", "ISO", "SOC", "certified", "train AI", "refunds and"):
        assert claim not in entry
    i = APP.index('data-app-key="square"')
    card = APP[i:APP.index("</article>", i)]
    assert "Reads only &middot; nothing changes without your yes" in card
    assert "WorkPal tells you what you took and who owes you on Square." in card
    # Under Finance, right after QuickBooks.
    finance = APP[APP.index('id="apps-cat-finance"'):]
    keys = [k.split('"')[0] for k in finance.split('data-app-key="')[1:3]]
    assert keys == ["quickbooks", "square"]
