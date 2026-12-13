"""WP79d-1c-3 probe: shapes only, and the sandbox note only when asked."""
from __future__ import annotations

import base64
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "shared" / "scripts"))

import composio_bridge  # noqa: E402
import probe_quickbooks_wp79d1c3 as probe  # noqa: E402

SECRET_NAME = "Juniper Private Client"
PDF_B64 = base64.b64encode(b"%PDF-1.7 secret invoice body").decode()
INVOICE = {"Id": "130", "SyncToken": "4", "DocNumber": "1050", "TotalAmt": 812.5,
           "CustomerRef": {"value": "9", "name": SECRET_NAME},
           "BillEmail": {"Address": "owner-secret@example.com"},
           "PrivateNote": "keep me", "EmailStatus": "NotSet",
           "InvoiceLink": "https://developer.intuit.com/comment/redacted?x=1"}


class FakeClient:
    def __init__(self):
        self.calls = []
        self.invoice = dict(INVOICE)

    def _call(self, method, path, **kw):
        if path == "/tools/execute/proxy":
            body = kw["json_body"]
            assert body["method"] == "GET"
            self.calls.append(("PROXY", body["endpoint"], None))
            return 200, {"status": 200, "data": {"Customer": {
                "Id": "9", "DisplayName": SECRET_NAME,
                "PrimaryEmailAddr": {"Address": "owner-secret@example.com"}}}}
        if path.startswith("/tools?"):
            extra = ["QUICKBOOKS_SPARSE_UPDATE_CUSTOMER"] if "latest" in path else []
            return 200, {"items": [{"slug": s} for s in
                                   ["QUICKBOOKS_CREATE_CUSTOMER", "QUICKBOOKS_READ_CUSTOMER",
                                    "QUICKBOOKS_UPDATE_SPARSE_INVOICE"] + extra]}
        props = {"invoice": {"type": "object"}} if "SPARSE" in path else \
            {"invoice_id": {"type": "string"}}
        return 200, {"slug": path.split("/")[2].split("?")[0], "version": probe.VERSION,
                     "input_parameters": {"properties": props},
                     "output_parameters": {"properties": {"data": {"type": "string"}}}}

    def execute_tool(self, slug, account, user, args, version, timeout=30):
        self.calls.append((slug, json.loads(json.dumps(args)), version))
        if slug == probe.READ:
            return {"Invoice": dict(self.invoice)}
        if slug == probe.READ_CUSTOMER:
            return {"Customer": {"Id": "9", "SyncToken": "2", "DisplayName": SECRET_NAME,
                                 "PrimaryEmailAddr": {"Address": "owner-secret@example.com"}}}
        if slug == probe.PDF:
            return {"data": PDF_B64}
        if slug == probe.SPARSE:
            self.invoice["CustomerMemo"] = args["invoice"]["CustomerMemo"]
            self.invoice["SyncToken"] = "5"
            return {"Invoice": dict(self.invoice)}
        raise AssertionError(slug)


@pytest.fixture()
def fake(monkeypatch):
    client = FakeClient()
    monkeypatch.setenv("COMPOSIO_API_KEY", "ak_test_never_printed")
    monkeypatch.setattr(composio_bridge.ComposioClient, "from_env",
                        classmethod(lambda cls, env=None, http=None: client))
    return client


def _out(capsys):
    text = capsys.readouterr().out
    for secret in (SECRET_NAME, "owner-secret", "keep me", PDF_B64[:20], "secret invoice",
                   "ak_test_never_printed", "1050", "812"):
        assert secret not in text
    return json.loads(text)


def test_a_read_only_run_shows_shapes_and_writes_nothing(fake, capsys):
    assert probe.main(["--account", "ca_sandbox01", "--invoice-id", "130"]) == 0
    out = _out(capsys)
    assert [c[0] for c in fake.calls] == [probe.READ, probe.PDF]
    assert {c[2] for c in fake.calls} == {"20261207_00"}
    pdf = out["get_invoice_pdf"]["data_shape"]["data"]
    assert pdf["looks"] == "base64 of a pdf" and pdf["decoded_starts_pdf"] is True
    assert out["read_invoice"]["note_fields_present"] == {"CustomerMemo": False,
                                                          "PrivateNote": True}
    assert out["update_sparse_invoice"] == {"skipped": "no --write-note (read-only run)"}
    assert out["schemas"][probe.SPARSE]["input_parameters"]["properties"] == {
        "invoice": {"type": "object"}}


def test_customer_checks_are_read_only_and_name_tools_only(fake, capsys):
    assert probe.main(["--account", "ca_sandbox01", "--invoice-id", "130",
                       "--customer-id", "9"]) == 0
    out = _out(capsys)
    assert [c[0] for c in fake.calls] == [probe.READ_CUSTOMER, "PROXY", "PROXY", probe.READ,
                                          probe.PDF]
    assert [p["endpoint_form"] for p in out["proxy_read_customer"]] == [
        "customer/<id>", "/customer/<id>"]
    assert out["proxy_read_customer"][0]["upstream_status"] == 200
    assert out["read_customer"]["email_fields_present"] == {
        "PrimaryEmailAddr": True, "SyncToken": True, "sparse": False}
    assert out["customer_tools"]["pinned"]["customer"] == [
        "QUICKBOOKS_CREATE_CUSTOMER", "QUICKBOOKS_READ_CUSTOMER"]
    assert "QUICKBOOKS_SPARSE_UPDATE_CUSTOMER" in out["customer_tools"]["latest"]["customer"]
    assert set(out["schemas"]) >= {probe.READ_CUSTOMER, probe.BATCH}


def test_the_note_needs_the_sandbox_said_out_loud(fake, capsys):
    assert probe.main(["--account", "ca_sandbox01", "--invoice-id", "130",
                       "--write-note"]) == 2
    assert fake.calls == []
    assert "sandbox only" in capsys.readouterr().out


def test_a_sandbox_note_is_one_sparse_update_then_a_read_back(fake, capsys):
    assert probe.main(["--account", "ca_sandbox01", "--invoice-id", "130",
                       "--write-note", "--sandbox-confirmed"]) == 0
    out = _out(capsys)
    slugs = [c[0] for c in fake.calls]
    assert slugs == [probe.READ, probe.PDF, probe.SPARSE, probe.READ]
    sent = fake.calls[2][1]["invoice"]
    assert set(sent) == {"Id", "SyncToken", "sparse", "CustomerMemo"}
    assert sent["Id"] == "130" and sent["SyncToken"] == "4" and sent["sparse"] is True
    assert sent["CustomerMemo"]["value"].startswith("WorkPal probe ")
    assert out["update_sparse_invoice"]["after"] == {
        "CustomerMemo_set": True, "PrivateNote_changed": False, "SyncToken_moved": True,
        "EmailStatus": "NotSet"}


def test_a_live_company_invoice_is_never_written(fake, capsys):
    fake.invoice["InvoiceLink"] = "https://connect.intuit.com/portal/app/x?y=1"
    assert probe.main(["--account", "ca_sandbox01", "--invoice-id", "130",
                       "--write-note", "--sandbox-confirmed"]) == 0
    out = _out(capsys)
    assert probe.SPARSE not in [c[0] for c in fake.calls]
    assert "isn't in a QuickBooks sandbox company" in out["update_sparse_invoice"]["skipped"]


@pytest.mark.parametrize("argv,why", [
    (["--invoice-id", "130"], "give --root or --account"),
    (["--account", "ca_x", "--invoice-id", "1 OR 1=1"], "--invoice-id is not an id"),
])
def test_it_stops_before_any_call(fake, capsys, argv, why):
    assert probe.main(argv) == 2
    assert fake.calls == [] and why in capsys.readouterr().out


def test_no_key_no_run(monkeypatch, capsys):
    monkeypatch.delenv("COMPOSIO_API_KEY", raising=False)
    assert probe.main(["--account", "ca_x", "--invoice-id", "130"]) == 2
    assert "COMPOSIO_API_KEY is not set" in capsys.readouterr().out


@pytest.mark.parametrize("text,looks", [
    ("https://files.example.com/x.pdf?sig=abc", "link"),
    ("%PDF-1.4 ...", "pdf (raw text)"),
    ("hello there", "text"),
])
def test_strings_are_described_never_shown(text, looks):
    got = probe._looks(text)
    assert got["looks"] == looks and text not in json.dumps(got)
