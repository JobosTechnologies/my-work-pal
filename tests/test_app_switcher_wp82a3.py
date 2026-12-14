"""WP82a-3: one account, several businesses, in the app.

The owner's release test (draft in A, switch to B, approving from B fails,
back in A it uses A's connection only) runs end to end over real HTTP in
its own file, beside the other QuickBooks tests. Proven here: each request acts for one business, pinned once; a page
loaded for another business is refused before anything is read or
written; the safety checks (JSON only, the app's own address, no
framing); adding a business copies nothing it must not; the trial is
once per account; and with the switch off nothing changes.
"""
from __future__ import annotations

import http.client
import json
import sys
import threading
import urllib.parse
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "tests", ROOT / "shared" / "scripts",
           ROOT / "skills" / "daily-briefing" / "scripts", ROOT / "voice"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import serve_web  # noqa: E402
import web_auth  # noqa: E402
import web_billing  # noqa: E402
from web_auth import AuthService, WebAuthConfig  # noqa: E402

TOKEN = "test-token"
PIN = "135790"
A_ID = "biz_" + "a" * 32
B_ID = "biz_" + "b" * 32
BASE = "https://example.test"
GOOGLE_PROFILE = {"sub": "google-sub-1", "email": "ada@example.com", "name": "Ada Lovelace"}
OTHER_PROFILE = {"sub": "google-sub-2", "email": "eve@example.com", "name": "Eve"}


# -- helpers -----------------------------------------------------------------------------


def make_config(tmp_path: Path, **overrides) -> WebAuthConfig:
    values = dict(
        public_base_url=BASE,
        google_client_id=web_auth.GOOGLE_CLIENT_ID,
        google_client_secret="test-google-secret",
        ms_client_id=web_auth.MS_CLIENT_ID,
        ms_client_secret="test-ms-secret",
        ms_tenant=web_auth.MS_TENANT,
        session_secret="test-session-secret",
        accounts_db=tmp_path / "accounts.db",
        workspaces_dir=tmp_path / "workspaces",
        company_template=ROOT / "examples" / "company.yaml",
        worker_api_base="http://worker.test:8765",
        worker_api_token=TOKEN,
        pilot_business_id=A_ID,
        multi_business=True,
    )
    values.update(overrides)
    return WebAuthConfig(**values)


class Web:
    """The real web service on a real port."""

    def __init__(self, tmp_path: Path, worker_http=None, profile=GOOGLE_PROFILE, **overrides):
        self.config = make_config(tmp_path, **overrides)
        self.profile = profile
        self.service = AuthService(
            self.config,
            http_post=lambda url, form: {"access_token": "tok", "token_type": "Bearer"},
            http_get=lambda url, token: dict(self.profile),
            worker_http=worker_http,
        )
        self.httpd = serve_web.make_server(0, self.service)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def request(self, method, path, cookie=None, body=None, business=None,
                origin=None, content_type="application/json"):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        headers = {}
        if cookie:
            headers["Cookie"] = cookie
        if business:
            headers[serve_web.BUSINESS_HEADER] = business
        if origin:
            headers["Origin"] = origin
        raw = None
        if body is not None:
            raw = body if isinstance(body, bytes) else json.dumps(body).encode()
            if content_type:
                headers["Content-Type"] = content_type
        conn.request(method, path, body=raw, headers=headers)
        resp = conn.getresponse()
        text = resp.read().decode("utf-8")
        out = (resp.status, dict(resp.getheaders()), text)
        conn.close()
        return out

    def json(self, method, path, cookie, body=None, **kw):
        status, _headers, text = self.request(method, path, cookie, body, **kw)
        return status, (json.loads(text) if text else {})

    def login(self) -> str:
        status, headers, _ = self.request("GET", "/auth/google/start")
        state = urllib.parse.parse_qs(urllib.parse.urlsplit(headers["Location"]).query)["state"][0]
        status, headers, _ = self.request("GET", f"/auth/google/callback?code=c&state={state}")
        assert status == 302
        return headers["Set-Cookie"].split(";", 1)[0]

    def owner_id(self, cookie: str) -> str:
        found = self.service.owner_for_session(cookie.split("=", 1)[1])
        return found[0]["id"]

    def make_first(self, owner_id: str, business_id: str, root: str = "", done=True) -> None:
        """Give the first business a known id (and workspace) for the test."""
        with self.service.store._connect() as conn:
            row = conn.execute("SELECT record FROM businesses WHERE owner_id = ?",
                               (owner_id,)).fetchone()
            record = json.loads(row["record"])
            record["business_id"] = business_id
            record["business_name"] = "Bella Salon"
            if root:
                record["workspace_root"] = root
            if done:
                record["wizard"] = {"wizard_complete": True}
            conn.execute("UPDATE businesses SET record = ? WHERE owner_id = ?",
                         (json.dumps(record), owner_id))

    def add_second(self, owner_id: str, business_id: str, root: str = "", done=True,
                   name="Tony's Plumbing") -> dict:
        record = web_auth.new_business_record(
            business_id=business_id, business_name=name,
            workspace_root=root or str(self.config.workspaces_dir / business_id),
            owner_name="Ada")
        record["provisioning"] = {"status": "done"}
        if done:
            record["wizard"] = {"wizard_complete": True}
        assert self.service.store.add_business(owner_id, record, created_at="2026-12-13T00:00:00")
        return record


class Recorder:
    """A worker seam that records each call and the business it named."""

    def __init__(self):
        self.calls: list[tuple] = []
        self.answers: dict[str, tuple[int, dict]] = {}

    def __call__(self, method, url, token, body, timeout, *, business_id=None):
        self.calls.append((method, url.split("8765", 1)[-1], business_id))
        for suffix, answer in self.answers.items():
            if url.endswith(suffix):
                return answer
        return 200, {"items": [], "counts": {}}


# -- one business per request ---------------------------------------------------------------


@pytest.fixture()
def web(tmp_path):
    rec = Recorder()
    running = Web(tmp_path, worker_http=rec)
    running.rec = rec
    yield running
    running.stop()


def _two(web):
    cookie = web.login()
    owner = web.owner_id(cookie)
    web.make_first(owner, A_ID)
    web.add_second(owner, B_ID)
    return cookie, owner


def test_the_pin_answers_only_for_its_own_account(tmp_path):
    store = web_auth.AccountStore(tmp_path / "a.db")
    store.pin_business("own_1", B_ID)
    assert store.pinned_business_id("own_1") == B_ID
    assert store.pinned_business_id("own_2") is None
    store.clear_pin()
    assert store.pinned_business_id("own_1") is None
    # Another thread never sees this thread's pin.
    store.pin_business("own_1", B_ID)
    seen = []
    t = threading.Thread(target=lambda: seen.append(store.pinned_business_id("own_1")))
    t.start()
    t.join()
    assert seen == [None]


def test_one_request_per_connection_so_a_pin_never_carries_over():
    assert serve_web.Handler.protocol_version == "HTTP/1.0"


def test_every_worker_call_names_the_business_it_was_built_for():
    rec = Recorder()
    mapping = web_auth.WorkerApiMapping(base_url="http://w:8765", token="t")
    client = web_auth.WorkerApiClient(mapping, http_json=rec, business_id=B_ID)
    sample = {"action_id": "act-1", "readback_confirmed": True, "pin": None, "payload": {},
              "record": {}, "fields": {}, "pin_hash": "h", "current_pin": None, "kind": "x",
              "business_id": B_ID, "key": "k", "event": {}, "chat": {}, "app": "quickbooks"}
    import inspect
    called = 0
    for name, fn in inspect.getmembers(web_auth.WorkerApiClient, inspect.isfunction):
        if name.startswith("_"):
            continue
        params = [p for p in inspect.signature(fn).parameters.values() if p.name != "self"]
        args = {}
        for p in params:
            if p.default is not inspect.Parameter.empty:
                continue
            args[p.name] = sample.get(p.name, "x")
        rec.calls.clear()
        try:
            getattr(client, name)(**args)
        except Exception:  # noqa: BLE001 - a method that wants other args still called out
            pass
        for call in rec.calls:
            assert call[2] == B_ID, (name, call)
        called += bool(rec.calls)
    assert called >= 15
    # Without a business, today's call: no id at all.
    plain = web_auth.WorkerApiClient(mapping, http_json=rec)
    rec.calls.clear()
    plain.queue()
    assert rec.calls[-1][2] is None


def test_a_stale_page_is_refused_before_the_worker_is_called(web):
    cookie, owner = _two(web)
    web.rec.calls.clear()
    status, body = web.json("GET", "/api/queue", cookie, business=B_ID)
    assert status == 409 and body["error"] == "business_changed"
    assert body["active_business_id"] == A_ID and body["active_business_name"] == "Bella Salon"
    assert web.rec.calls == []


def test_the_active_business_is_what_each_request_reads(web):
    cookie, owner = _two(web)
    status, body = web.json("GET", "/api/me", cookie)
    assert body["business_id"] == A_ID
    assert [b["id"] for b in body["businesses"]] == [A_ID, B_ID]
    web.json("POST", "/api/businesses/active", cookie, {"business_id": B_ID}, business=A_ID)
    status, body = web.json("GET", "/api/me", cookie)
    assert (body["business_id"], body["business_name"]) == (B_ID, "Tony's Plumbing")
    web.rec.calls.clear()
    status, _ = web.json("GET", "/api/queue", cookie, business=B_ID)
    assert status == 200
    named = {c[2] for c in web.rec.calls}
    assert named == {B_ID}


def test_switching_to_a_business_not_on_the_account_is_refused(web):
    cookie, owner = _two(web)
    status, body = web.json("POST", "/api/businesses/active", cookie,
                            {"business_id": "biz_" + "c" * 32}, business=A_ID)
    assert (status, body) == (404, {"error": "unknown_business"})
    assert web.service.store.active_business_id(owner) == A_ID


def test_a_page_load_is_judged_for_the_active_business(web):
    cookie, owner = _two(web)
    with web.service.store._connect() as conn:
        row = conn.execute("SELECT record FROM extra_businesses").fetchone()
        record = json.loads(row["record"])
        record["wizard"] = {"wizard_complete": False}
        conn.execute("UPDATE extra_businesses SET record = ?", (json.dumps(record),))
    status, headers, _ = web.request("GET", "/app/", cookie)
    assert status == 200  # A is set up
    web.json("POST", "/api/businesses/active", cookie, {"business_id": B_ID}, business=A_ID)
    status, headers, _ = web.request("GET", "/app/", cookie)
    assert status == 302 and headers["Location"].startswith(serve_web.WIZARD_URL)


def test_a_business_the_worker_does_not_serve_shows_not_connected(web):
    cookie, owner = _two(web)
    web.json("POST", "/api/businesses/active", cookie, {"business_id": B_ID}, business=A_ID)
    web.rec.answers["/internal/queue"] = (404, {"error": "unknown_business"})
    status, body = web.json("GET", "/api/queue", cookie, business=B_ID)
    assert status == 200 and body["wired"] is False


def test_the_pilot_falls_back_to_todays_call_when_the_worker_is_not_switched_on(web):
    cookie, owner = _two(web)
    web.rec.answers["/internal/queue"] = (404, {"error": "unknown_business"})
    client = web.service._worker_for(web.service.store.business_by_id(owner, A_ID))
    assert client is not None and client.business_id is None


def test_in_app_voice_waits_for_a_worker_that_serves_the_business(web):
    # WP82b: B gets in-app voice once its worker serves it; until then, not ready.
    cookie, owner = _two(web)
    web.json("POST", "/api/businesses/active", cookie, {"business_id": B_ID}, business=A_ID)
    web.rec.answers["/internal/queue"] = (404, {"error": "unknown_business"})
    status, body = web.json("POST", "/api/voice/session", cookie, {}, business=B_ID)
    assert (status, body) == (503, {"error": "voice_not_ready"})


def test_a_pin_reset_grant_is_for_one_business():
    grants = web_auth.PinResetGrants()
    g = grants.issue("own_1", business_id=A_ID)
    assert grants.consume(g, "own_1", business_id=B_ID) is False
    g = grants.issue("own_1", business_id=A_ID)
    assert grants.consume(g, "own_1", business_id=A_ID) is True
    g = grants.issue("own_1")
    assert grants.consume(g, "own_1") is True


def test_sign_in_retries_setup_for_every_business(web):
    cookie, owner = _two(web)
    with web.service.store._connect() as conn:
        row = conn.execute("SELECT record FROM extra_businesses").fetchone()
        record = json.loads(row["record"])
        record["provisioning"] = {"status": "pending", "attempts": 1}
        conn.execute("UPDATE extra_businesses SET record = ?", (json.dumps(record),))
    web.rec.answers["/internal/provision"] = (200, {"ok": True})
    web.rec.calls.clear()
    web.login()
    provisioned = [c for c in web.rec.calls if c[1] == "/internal/provision"]
    assert (provisioned[-1][2] if provisioned else None) == B_ID
    assert web.service.store.business_by_id(owner, B_ID)["provisioning"]["status"] == "done"


# -- the safety checks ----------------------------------------------------------------------


def test_a_change_from_another_site_or_not_json_is_refused(web):
    cookie, owner = _two(web)
    path = "/api/businesses/active"
    body = {"business_id": B_ID}
    assert web.json("POST", path, cookie, body, origin="https://evil.test")[0] == 403
    assert web.json("POST", path, cookie, body, content_type="text/plain")[1] == {
        "error": "json_required"}
    assert web.service.store.active_business_id(owner) == A_ID
    # No Origin header (some browsers, same-origin) is fine; the app's own address is fine.
    assert web.json("POST", path, cookie, body)[0] == 200
    assert web.json("POST", path, cookie, {"business_id": A_ID}, origin=BASE)[0] == 200


def test_stripe_and_the_operator_relay_skip_the_page_checks(web):
    status, _h, text = web.request("POST", "/api/billing/webhook", body=b"{}",
                                   content_type="text/plain", origin="https://stripe.test")
    assert "json_required" not in text and "bad_origin" not in text


def test_no_page_may_be_framed(web):
    status, headers, _ = web.request("GET", "/")
    assert headers.get("X-Frame-Options") == "DENY"
    assert "frame-ancestors 'none'" in headers.get("Content-Security-Policy", "")


# -- adding a business ----------------------------------------------------------------------


def test_adding_a_business_copies_nothing_it_must_not(web):
    cookie, owner = _two(web)
    store = web.service.store
    first = store.business_by_id(owner, A_ID)
    first.update({"billing": dict(first["billing"], stripe_customer_id="cus_123"),
                  "pin_hash": "secret-hash", "number": "+15550000000",
                  "provisioning": {"status": "done"}, "timezone": "America/Chicago"})
    store.save_business(owner, first)
    status, body = web.json("POST", "/api/businesses", cookie, {}, business=A_ID,
                            origin=BASE)
    assert status == 200 and body["name"] == "New business"
    new_id = body["business_id"]
    assert web_auth.BUSINESS_ID_RE.fullmatch(new_id) and new_id not in (A_ID, B_ID)
    record = store.business_by_id(owner, new_id)
    assert record["billing"]["stripe_customer_id"] is None
    assert "pin_hash" not in record and record["number"] == ""
    assert "provisioning" not in record and "wizard" not in record
    assert record["plan"] == "free" and record["timezone"] == "America/Chicago"
    assert record["workspace_root"] != first["workspace_root"]
    assert Path(record["workspace_root"], "company.yaml").exists()
    assert store.active_business_id(owner) == new_id


def test_the_browser_never_chooses_the_new_id(web):
    cookie, owner = _two(web)
    status, body = web.json("POST", "/api/businesses", cookie,
                            {"business_id": "biz_" + "d" * 32}, business=A_ID)
    assert status == 200 and body["business_id"] != "biz_" + "d" * 32


def test_adds_are_limited_per_hour_and_capped_at_five(web):
    cookie, owner = _two(web)
    codes = []
    for _ in range(4):
        active = web.service.store.active_business_id(owner)
        codes.append(web.json("POST", "/api/businesses", cookie, {}, business=active)[0])
    assert codes == [200, 200, 200, 409]  # 2 + 3 = 5, the cap
    web.service._adds.clear()
    active = web.service.store.active_business_id(owner)
    assert web.json("POST", "/api/businesses", cookie, {}, business=active)[1] == {
        "error": "business_cap", "cap": 5}


def test_three_adds_an_hour(tmp_path):
    running = Web(tmp_path, worker_http=Recorder())
    try:
        cookie = running.login()
        owner = running.owner_id(cookie)
        running.make_first(owner, A_ID)
        running.service._adds[owner] = [__import__("time").time()] * 3
        assert running.json("POST", "/api/businesses", cookie, {}, business=A_ID) == (
            429, {"error": "rate_limited"})
    finally:
        running.stop()


# -- billing: the trial once per account ----------------------------------------------------


def test_a_second_business_subscribes_without_a_second_trial(tmp_path):
    forms = []

    def stripe(method, path, key, form):
        forms.append((path, dict(form or {})))
        if path == "/v1/customers":
            return 200, {"id": "cus_new"}
        return 200, {"id": "cs_1", "url": "https://checkout.stripe.test/cs_1"}

    store = web_auth.AccountStore(tmp_path / "a.db")
    store.create_owner_with_business(
        {"id": "own_1", "provider": "google", "provider_subject": "s", "email": "e@x",
         "name": "Ada", "created_at": "t"},
        dict(web_auth.new_business_record(business_id=A_ID, business_name="Bella Salon",
                                          workspace_root="w", owner_name="Ada")))
    first = store.business_by_id("own_1", A_ID)
    first["billing"]["trial_end"] = "2026-12-27T00:00:00Z"
    store.save_business("own_1", first)
    store.add_business("own_1", web_auth.new_business_record(
        business_id=B_ID, business_name="Tony's Plumbing", workspace_root="w2",
        owner_name="Ada"), created_at="t2")
    billing = web_billing.BillingService(
        store=store, secret_key="sk_test", webhook_secret="whsec",
        prices={"workpal": "price_1"}, public_base_url=BASE, http=stripe)
    store.pin_business("own_1", B_ID)
    try:
        status, body = billing.start_trial("own_1", {"plan": "workpal"})
    finally:
        store.clear_pin()
    assert status == 200
    checkout = dict(next(f for p, f in forms if p == "/v1/checkout/sessions"))
    assert "subscription_data[trial_period_days]" not in checkout
    assert billing.summary(store.business_by_id("own_1", B_ID), "own_1")[
        "trial_used_on"] == "Bella Salon"
    # The first business itself still gets its trial offer (its own trial is its own).
    assert "trial_used_on" not in billing.summary(store.business_by_id("own_1", A_ID), "own_1")


# -- switched off: exactly as today ---------------------------------------------------------


def test_off_nothing_changes(tmp_path):
    rec = Recorder()
    running = Web(tmp_path, worker_http=rec, multi_business=False, pilot_business_id="")
    try:
        cookie = running.login()
        owner = running.owner_id(cookie)
        first = running.service.store.get_business(owner)
        running.service.config = __import__("dataclasses").replace(
            running.service.config, pilot_business_id=first["business_id"])
        assert running.request("GET", "/api/businesses", cookie)[0] == 404
        status, body = running.json("GET", "/api/me", cookie)
        assert "businesses" not in body
        # A header naming anything is ignored; worker calls carry no business id.
        status, body = running.json("GET", "/api/queue", cookie, business="biz_" + "e" * 32)
        assert status == 200
        assert rec.calls and all(c[2] is None for c in rec.calls)
        # No JSON or Origin rule while off.
        assert running.request("POST", "/api/billing/portal", cookie, b"", content_type=None,
                               origin="https://evil.test")[0] != 403
    finally:
        running.stop()


# -- the pages ------------------------------------------------------------------------------

APP = (ROOT / "ui" / "app" / "index.html").read_text(encoding="utf-8")
LANDING = (ROOT / "ui" / "landing" / "index.html").read_text(encoding="utf-8")


def test_both_pages_name_their_business_on_every_api_call_before_any_other_script():
    for page in (APP, LANDING):
        shim = page.index("X-MWP-Business")
        assert shim < page.index("</head>")
        assert "business_changed" in page and "'Content-Type', 'application/json'" in page


def test_the_stale_page_notice_blocks_the_page_with_one_way_on():
    assert 'id="biz-stale"' in APP and 'role="alertdialog"' in APP
    assert "shell.setAttribute('inert', '')" in APP
    assert "' in another tab, so nothing happened here.'" in APP


def test_the_owner_hears_the_agreed_words():
    for line in (
        "You have 5 businesses, the most an account can hold for now. Write to us if you need more.",
        "You\\u2019ve just added 3 businesses. Try again in about an hour.",
        "Couldn\\u2019t add the business just now. Try again in a moment.",
        "That business isn\\u2019t on your account. Reload to see your list.",
        " works for approvals in the app. Calls, the daily brief, Slack and the meeting bot still cover ",
        "Add another business? You\\u2019ll set it up next. ",
        "Your free trial was used on ",
        "Setup not finished",
    ):
        assert line in APP, line
    assert "'\\u2190 Back to ' + back.name" in LANDING
    assert "Finish setting up ' + (here.name" in LANDING


# -- review fixes ---------------------------------------------------------------------------


def test_a_link_from_a_stale_tab_never_starts_for_another_business(web):
    cookie, owner = _two(web)
    web.json("POST", "/api/businesses/active", cookie, {"business_id": B_ID}, business=A_ID)
    for path in ("/auth/pin-reset/start", "/connect/google-data/start"):
        status, _h, text = web.request("GET", f"{path}?b={A_ID}", cookie)
        assert status == 409 and "Tony's Plumbing" in text and "nothing happened here" in text
        status, _h, text = web.request("GET", path, cookie)  # an old page with no ?b=
        assert status == 409
    status, _h, text = web.request("GET", f"/auth/pin-reset/start?b={B_ID}", cookie)
    assert status != 409


def test_a_used_trial_stays_used_after_a_cancellation(tmp_path):
    store = web_auth.AccountStore(tmp_path / "a.db")
    store.create_owner_with_business(
        {"id": "own_1", "provider": "google", "provider_subject": "s", "email": "e@x",
         "name": "Ada", "created_at": "t"},
        web_auth.new_business_record(business_id=A_ID, business_name="Bella Salon",
                                     workspace_root="w", owner_name="Ada"))
    store.add_business("own_1", web_auth.new_business_record(
        business_id=B_ID, business_name="Tony's Plumbing", workspace_root="w2",
        owner_name="Ada"), created_at="t2")
    billing = web_billing.BillingService(
        store=store, secret_key="sk_test", webhook_secret="whsec",
        prices={"workpal": "price_1"}, public_base_url=BASE, http=lambda *a: (200, {}))
    first = store.business_by_id("own_1", A_ID)
    billing._apply_subscription_to("own_1", first, {"id": "sub_1", "customer": "cus_1",
                                                    "status": "trialing",
                                                    "trial_end": 1800000000}, deleted=False)
    store.save_business("own_1", first)
    first = store.business_by_id("own_1", A_ID)
    assert first["billing"]["trial_used"] is True
    # Cancelled: Stripe clears the trial and subscription fields.
    first["billing"].update({"trial_end": None, "stripe_subscription_id": None})
    store.save_business("own_1", first)
    assert billing.trial_used_on("own_1", store.business_by_id("own_1", B_ID)) == "Bella Salon"


def test_boot_warns_when_the_address_check_would_refuse_every_change(tmp_path):
    service = AuthService(make_config(tmp_path, public_base_url="http://localhost:8080",
                                      pilot_business_id=""))
    lines = " ".join(service.mapping_warnings())
    assert "MWP_PUBLIC_BASE_URL" in lines and "MWP_PILOT_BUSINESS_ID is unset" in lines
    quiet = AuthService(make_config(tmp_path / "q"))
    assert not [l for l in quiet.mapping_warnings() if "MWP_MULTI_BUSINESS" in l]


def test_the_wizard_has_its_own_stale_notice_and_checks_only_on_setup_pages():
    assert 'id="biz-stale"' in LANDING and 'role="alertdialog"' in LANDING
    assert "window.location.hash.indexOf('#/welcome') !== 0" in LANDING
    assert "any time from Your businesses." in LANDING
