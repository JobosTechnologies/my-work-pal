"""WP29: the setup wizard writes into the account (audit item 9).

Runs against the real HTTP server (serve_web) with WP28's faked
provider seams. Proven here: the wizard endpoints refuse anonymous
callers; a signed-in PUT persists and a GET returns it; validation is
all-or-nothing; the step 6 PIN is stored only as a hash in the exact
format the worker's pin_gate verifies (replicated below from
voice/mwp_voice/pin_gate.py on the railway-worker branch, and checked
against the real module when its worktree is present); wizard_complete
flips only when steps 2, 5 and 6 have all landed; the workspace
company.yaml is rewritten from the record; and one owner's wizard
never leaks into another's.
"""
from __future__ import annotations

import hashlib
import hmac
import http.client
import importlib.util
import json
import re
import sys
import threading
import urllib.parse
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import serve_web  # noqa: E402
import web_auth  # noqa: E402
from web_auth import AuthService, WebAuthConfig  # noqa: E402
from _pin_assertions import pin_appears  # noqa: E402

GOOGLE_PROFILE = {"sub": "google-sub-1", "email": "ada@example.com", "name": "Ada Lovelace"}
MS_PROFILE = {"id": "ms-id-1", "mail": "grace@example.com", "displayName": "Grace Hopper"}
PIN = "481516"
PIN_HASH_RE = re.compile(r"^pbkdf2_sha256\$200000\$[0-9a-f]{32}\$[0-9a-f]{64}$")
WORKER_PIN_GATE = (
    Path.home() / "workspace" / "my-work-pal-railway" / "voice" / "mwp_voice" / "pin_gate.py"
)


def worker_verify_pin_hash(stored: str | None, pin: str) -> bool:
    """pin_gate.verify_pin_hash, replicated from the worker's source.

    The worker branch is not importable from this checkout, so the
    test carries the worker's exact algorithm — scheme check, PBKDF2
    recompute with the stored salt and iteration count, constant-time
    compare — and judges the web service's hashes with it.
    """
    if not stored or not pin:
        return False
    try:
        scheme, iterations, salt_hex, digest_hex = stored.split("$")
        if scheme != "pbkdf2_sha256":
            return False
        candidate = hashlib.pbkdf2_hmac(
            "sha256", pin.encode("utf-8"), bytes.fromhex(salt_hex), int(iterations)
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(candidate.hex(), digest_hex)


def fake_post_form(url: str, form: dict) -> dict:
    return {"access_token": "tok-abc", "token_type": "Bearer"}


def fake_get_json(url: str, access_token: str) -> dict:
    if "openidconnect.googleapis.com" in url:
        return dict(GOOGLE_PROFILE)
    if "graph.microsoft.com" in url:
        return dict(MS_PROFILE)
    raise AssertionError(f"unexpected profile URL: {url}")


def make_config(tmp_path: Path) -> WebAuthConfig:
    return WebAuthConfig(
        public_base_url="https://example.test",
        google_client_id=web_auth.GOOGLE_CLIENT_ID,
        google_client_secret="test-google-secret",
        ms_client_id=web_auth.MS_CLIENT_ID,
        ms_client_secret="test-ms-secret",
        ms_tenant=web_auth.MS_TENANT,
        session_secret="test-session-secret",
        accounts_db=tmp_path / "accounts.db",
        workspaces_dir=tmp_path / "workspaces",
        company_template=ROOT / "examples" / "company.yaml",
    )


class RunningServer:
    def __init__(self, tmp_path: Path):
        self.config = make_config(tmp_path)
        self.service = AuthService(
            self.config, http_post=fake_post_form, http_get=fake_get_json
        )
        self.httpd = serve_web.make_server(0, self.service)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def request(self, method: str, path: str, cookie: str | None = None,
                body: bytes | None = None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {}
        if cookie:
            headers["Cookie"] = cookie
        if body is not None:
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        text = resp.read().decode("utf-8")
        result = (resp.status, dict(resp.getheaders()), text)
        conn.close()
        return result

    def login(self, provider: str) -> str:
        status, headers, _ = self.request("GET", f"/auth/{provider}/start")
        assert status == 302
        state = urllib.parse.parse_qs(
            urllib.parse.urlsplit(headers["Location"]).query
        )["state"][0]
        status, headers, _ = self.request(
            "GET", f"/auth/{provider}/callback?code=code-1&state={state}"
        )
        assert status == 302
        return headers["Set-Cookie"].split(";", 1)[0]

    def put_wizard(self, cookie: str, payload) -> tuple[int, dict]:
        raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        status, _, body = self.request("PUT", "/api/wizard", cookie=cookie, body=raw)
        return status, json.loads(body) if body else {}

    def get_wizard(self, cookie: str) -> tuple[int, dict]:
        status, _, body = self.request("GET", "/api/wizard", cookie=cookie)
        return status, json.loads(body)


@pytest.fixture()
def server(tmp_path):
    running = RunningServer(tmp_path)
    yield running
    running.stop()


# ---------------------------------------------------------------------------
# Sign-in is required


def test_wizard_endpoints_require_signin(server):
    status, _, _ = server.request("GET", "/api/wizard")
    assert status == 401
    status, _, _ = server.request(
        "PUT", "/api/wizard", body=b'{"plan": "workpal"}'
    )
    assert status == 401
    status, _, _ = server.request("GET", "/api/wizard", cookie="mwp_session=own_x.1.zzz")
    assert status == 401


# ---------------------------------------------------------------------------
# Persistence


def test_put_persists_and_get_returns_it(server):
    cookie = server.login("google")
    status, state = server.put_wizard(cookie, {
        "kind_of_work": "small-business-owner",
        "jobs": ["Manage quotes, jobs and unpaid invoices"],
    })
    assert status == 200
    assert state["wizard"]["kind_of_work"] == "small-business-owner"
    assert state["wizard"]["jobs"] == ["Manage quotes, jobs and unpaid invoices"]
    assert state["pin_set"] is False
    assert state["wizard_complete"] is False

    status, state = server.put_wizard(cookie, {
        "business_name": "Ada's Bakery",
        "business_does": "Sourdough and wedding cakes.",
        "business_based": "Princeton",
    })
    assert status == 200

    status, state = server.get_wizard(cookie)
    assert status == 200
    wizard = state["wizard"]
    assert wizard["business_name"] == "Ada's Bakery"
    assert wizard["business_does"] == "Sourdough and wedding cakes."
    assert wizard["business_based"] == "Princeton"
    assert wizard["kind_of_work"] == "small-business-owner"  # earlier PUT kept

    # The record itself carries the real name now, and /api/me agrees.
    owner = server.service.store.get_owner("google", "google-sub-1")
    business = server.service.store.get_business(owner["id"])
    assert business["business_name"] == "Ada's Bakery"
    _, _, body = server.request("GET", "/api/me", cookie=cookie)
    assert json.loads(body)["business_name"] == "Ada's Bakery"


def test_unknown_fields_are_ignored_not_stored(server):
    cookie = server.login("google")
    status, state = server.put_wizard(cookie, {"surprise": "boo", "plan": "team"})
    assert status == 200
    assert "surprise" not in state["wizard"]
    # WP44: the wizard's plan lands as plan_interest, never as plan.
    assert state["wizard"]["plan_interest"] == "team"
    assert "plan" not in state["wizard"]


def test_malformed_bodies_are_400(server):
    cookie = server.login("google")
    status, _ = server.put_wizard(cookie, b"this is not json")
    assert status == 400
    status, _ = server.put_wizard(cookie, b"[1, 2, 3]")
    assert status == 400


# ---------------------------------------------------------------------------
# Validation is all-or-nothing


def test_invalid_plan_rejected_and_nothing_stored(server):
    cookie = server.login("google")
    status, body = server.put_wizard(
        cookie, {"plan": "gold", "business_does": "Sourdough."}
    )
    assert status == 400
    assert "plan" in body["error"]
    _, state = server.get_wizard(cookie)
    assert "plan" not in state["wizard"]
    assert "business_does" not in state["wizard"]  # the valid field went too


@pytest.mark.parametrize("bad_pin", ["12345", "1234567", "12a456", "", 123456])
def test_invalid_pin_rejected(server, bad_pin):
    cookie = server.login("google")
    status, body = server.put_wizard(cookie, {"pin": bad_pin})
    assert status == 400
    assert "PIN" in body["error"]
    _, state = server.get_wizard(cookie)
    assert state["pin_set"] is False


def test_call_permission_needs_a_real_mobile(server):
    cookie = server.login("google")
    # Permission with no mobile anywhere: refused.
    status, _ = server.put_wizard(cookie, {"call_permission": True})
    assert status == 400
    # Permission with a too-short mobile in the same PUT: refused.
    status, _ = server.put_wizard(
        cookie, {"owner_mobile": "555-123", "call_permission": True}
    )
    assert status == 400
    _, state = server.get_wizard(cookie)
    assert "call_permission" not in state["wizard"]
    # Mobile first, permission second: the merged state satisfies it.
    status, _ = server.put_wizard(cookie, {"owner_mobile": "+1 555 123 4567"})
    assert status == 200
    status, state = server.put_wizard(cookie, {"call_permission": True})
    assert status == 200
    assert state["wizard"]["call_permission"] is True
    assert state["wizard"]["owner_mobile"] == "+1 555 123 4567"


# ---------------------------------------------------------------------------
# The PIN: hashed on arrival, in the worker's format


def test_pin_is_stored_only_as_a_worker_verifiable_hash(server):
    cookie = server.login("google")
    status, state = server.put_wizard(cookie, {"pin": PIN})
    assert status == 200
    assert state["pin_set"] is True

    # Neither the PUT response nor a later GET shows the PIN or a hash.
    _, _, raw_put = server.request(
        "PUT", "/api/wizard", cookie=cookie,
        body='{"voice": "Male · British"}'.encode("utf-8"),
    )
    assert not pin_appears(PIN, raw_put)
    _, _, raw_get = server.request("GET", "/api/wizard", cookie=cookie)
    assert not pin_appears(PIN, raw_get)
    assert "pin_hash" not in raw_get

    owner = server.service.store.get_owner("google", "google-sub-1")
    business = server.service.store.get_business(owner["id"])
    stored = business["pin_hash"]
    assert stored != PIN
    assert PIN_HASH_RE.match(stored), stored
    # The worker's algorithm judges it, both ways.
    assert worker_verify_pin_hash(stored, PIN)
    assert not worker_verify_pin_hash(stored, "000000")
    # And web_auth's own copy agrees.
    assert web_auth.verify_pin_hash(stored, PIN)
    # The record mirrors the mobile and number the worker will dial.
    assert business["owner_phone"] == ""  # untouched until the wizard sends it


def test_pin_hash_verifies_with_the_real_worker_pin_gate(server):
    gate_path = WORKER_PIN_GATE
    if not gate_path.exists():
        pytest.skip("the railway-worker worktree is not present on this machine")
    spec = importlib.util.spec_from_file_location("worker_pin_gate_wp29", gate_path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["worker_pin_gate_wp29"] = module
    spec.loader.exec_module(module)

    cookie = server.login("google")
    server.put_wizard(cookie, {"pin": PIN})
    owner = server.service.store.get_owner("google", "google-sub-1")
    stored = server.service.store.get_business(owner["id"])["pin_hash"]
    assert module.verify_pin_hash(stored, PIN)
    assert not module.verify_pin_hash(stored, "654321")
    # The other direction too: a worker-made hash verifies here.
    assert web_auth.verify_pin_hash(module.hash_pin(PIN), PIN)


# ---------------------------------------------------------------------------
# Completion: steps 2, 5 and 6, all three


def test_wizard_complete_flips_only_when_steps_2_5_6_exist(server):
    cookie = server.login("google")
    # Step 6 first: mobile + PIN, nothing else.
    status, state = server.put_wizard(
        cookie, {"owner_mobile": "+1 555 123 4567", "call_permission": True, "pin": PIN}
    )
    assert status == 200
    assert state["wizard_complete"] is False
    # Step 5: still missing the business details.
    _, state = server.put_wizard(
        cookie, {"plan": "workpal", "number_choice": "+1 609 555 0148", "voice": "Female · American"}
    )
    assert state["wizard_complete"] is False
    # Step 2 lands: complete.
    _, state = server.put_wizard(cookie, {"business_does": "Sourdough and wedding cakes."})
    assert state["wizard_complete"] is True
    _, state = server.get_wizard(cookie)
    assert state["wizard_complete"] is True
    # The mirrors the worker reads are all in place.
    owner = server.service.store.get_owner("google", "google-sub-1")
    business = server.service.store.get_business(owner["id"])
    # WP44: the record's plan is billing's and the wizard no longer
    # writes it — the choice is plan_interest in the wizard dict.
    assert business["plan"] == "free"
    assert business["wizard"]["plan_interest"] == "workpal"
    assert business["number"] == "+1 609 555 0148"
    assert business["owner_phone"] == "+1 555 123 4567"


# ---------------------------------------------------------------------------
# The workspace company.yaml follows the record


def test_company_yaml_rewritten_with_the_business_name(server):
    cookie = server.login("google")
    owner = server.service.store.get_owner("google", "google-sub-1")
    business = server.service.store.get_business(owner["id"])
    workspace = Path(business["workspace_root"])

    server.put_wizard(cookie, {"business_name": "Ada's Bakery"})
    text = (workspace / "company.yaml").read_text(encoding="utf-8")
    assert 'name: "Ada\'s Bakery"' in text
    assert "Example Consulting" not in text
    assert "Ada Lovelace's business" not in text
    # Everything the wizard does not own is preserved.
    assert "sales_stages" in text
    assert "integrations:" in text


def test_company_yaml_assistant_section_follows_when_present(server):
    cookie = server.login("google")
    owner = server.service.store.get_owner("google", "google-sub-1")
    business = server.service.store.get_business(owner["id"])
    workspace = Path(business["workspace_root"])
    company_yaml = workspace / "company.yaml"
    company_yaml.write_text(
        company_yaml.read_text(encoding="utf-8")
        + '\nassistant:\n  name: "Pal"\n  voice: "default"\n',
        encoding="utf-8",
    )
    server.put_wizard(cookie, {"assistant_name": "Ada Jr", "voice": "Female · Nigerian"})
    text = company_yaml.read_text(encoding="utf-8")
    assert 'name: "Ada Jr"' in text
    assert 'voice: "Female · Nigerian"' in text
    assert "sales_stages" in text


# ---------------------------------------------------------------------------
# Owners are isolated


def test_second_owner_sees_none_of_the_firsts_wizard(server):
    ada = server.login("google")
    server.put_wizard(ada, {
        "business_does": "Sourdough and wedding cakes.",
        "plan": "team",
        "owner_mobile": "+1 555 123 4567",
        "pin": PIN,
    })
    grace = server.login("microsoft")
    status, state = server.get_wizard(grace)
    assert status == 200
    assert state["wizard"] == {}
    assert state["pin_set"] is False
    assert state["wizard_complete"] is False

    server.put_wizard(grace, {"plan": "free"})
    _, ada_state = server.get_wizard(ada)
    assert ada_state["wizard"]["plan_interest"] == "team"
    assert ada_state["pin_set"] is True


# ---------------------------------------------------------------------------
# The landing page carries the wiring


def test_landing_wizard_posts_to_the_api(server):
    status, _, body = server.request("GET", "/")
    assert status == 200
    assert "/api/wizard" in body
    assert 'data-wz-save="1"' in body
    assert 'id="wz-save-note"' in body
