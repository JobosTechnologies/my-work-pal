#!/usr/bin/env python3
"""Accounts and OAuth sign-in for the My Work Pal web service (WP28).

Until WP28 the web service (``serve_web.py``) only served files: the
landing page's "Start with Google" / "Continue with Microsoft" buttons
were front-end decoration that routed to the onboarding preview. This
module is the small backend behind them — audit item 8 in
docs/wiring-audit-2026-11-30.md. It adds:

* ``GET /auth/google/start`` and ``GET /auth/microsoft/start`` —
  redirect to the provider's authorize URL with a random, single-use,
  ten-minute ``state`` kept server-side.
* ``GET /auth/google/callback`` and ``GET /auth/microsoft/callback`` —
  verify the state, exchange the code, read the profile, find-or-create
  the owner, set a signed session cookie, and redirect to ``/app/``.
* ``GET /api/me`` — the signed-in owner's email, name, business name
  and plan as JSON, or 401.
* ``POST /auth/logout`` — clears the session cookie.

Accounts live in a SQLite database (``MWP_ACCOUNTS_DB``): an ``owners``
table keyed by (provider, provider_subject) and a ``businesses`` table
holding one BusinessRecord-shaped JSON document per owner (the same
field shape as the worker's ``voice/mwp_voice/business_registry.py``,
plus ``plan``, default ``"free"`` — the worker-side record gains the
same field as a follow-up; its ``from_dict`` already ignores unknown
keys, so records written here stay readable there). A first signup
also creates the business's workspace directory under
``MWP_WORKSPACES_DIR`` with a ``company.yaml`` seeded from
``examples/company.yaml``.

Configuration is environment only. Client *secrets* are never in code:
``MWP_GOOGLE_OAUTH_CLIENT_SECRET`` and ``MWP_MS_OAUTH_CLIENT_SECRET``
must be set or that provider's sign-in answers 503. Client *IDs* are
public identifiers (they appear in every authorize URL), so they
default to the registered apps and can be overridden by
``MWP_GOOGLE_CLIENT_ID`` / ``MWP_MS_CLIENT_ID`` / ``MWP_MS_TENANT``.
Sessions are stateless HMAC-signed cookies (``MWP_SESSION_SECRET``);
logout clears the browser's cookie, and a token itself expires within
thirty days. See docs/WEB_ACCOUNTS.md for the deployment checklist.

Standard library only, like the server it extends.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import threading
import time
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

# The registered apps (public identifiers, not secrets).
GOOGLE_CLIENT_ID = "405208189499-3q9gbpc4idggq2eq8bmupncvkk3hk6md.apps.googleusercontent.com"
MS_CLIENT_ID = "9808d71a-8438-4deb-b87e-9426f24ce5d9"
MS_TENANT = "fd7dcfd0-c758-4166-a1ae-b490b81e7542"

SESSION_COOKIE = "mwp_session"
SESSION_TTL_SECONDS = 30 * 24 * 60 * 60
STATE_TTL_SECONDS = 10 * 60
SCOPES = "openid email profile"

_REPO_ROOT = Path(__file__).resolve().parent


class AuthError(Exception):
    """A sign-in step failed in a way the user can be told about."""


class NotConfigured(AuthError):
    """The provider's OAuth client secret is not set on this server."""


@dataclass(frozen=True)
class Provider:
    name: str
    client_id: str
    client_secret: str
    authorize_url: str
    token_url: str
    userinfo_url: str


@dataclass(frozen=True)
class WebAuthConfig:
    public_base_url: str
    google_client_id: str
    google_client_secret: str
    ms_client_id: str
    ms_client_secret: str
    ms_tenant: str
    session_secret: str
    accounts_db: Path
    workspaces_dir: Path
    company_template: Path

    @classmethod
    def from_env(cls, env: dict | None = None) -> "WebAuthConfig":
        env = os.environ if env is None else env
        return cls(
            public_base_url=env.get("MWP_PUBLIC_BASE_URL", "http://localhost:8080").rstrip("/"),
            google_client_id=env.get("MWP_GOOGLE_CLIENT_ID", GOOGLE_CLIENT_ID),
            google_client_secret=env.get("MWP_GOOGLE_OAUTH_CLIENT_SECRET", ""),
            ms_client_id=env.get("MWP_MS_CLIENT_ID", MS_CLIENT_ID),
            ms_client_secret=env.get("MWP_MS_OAUTH_CLIENT_SECRET", ""),
            ms_tenant=env.get("MWP_MS_TENANT", MS_TENANT),
            # With no secret set (local dev), sessions use an ephemeral
            # key: sign-in works, but a server restart signs everyone
            # out. Production must set MWP_SESSION_SECRET.
            session_secret=env.get("MWP_SESSION_SECRET", "") or secrets.token_hex(32),
            accounts_db=Path(env.get("MWP_ACCOUNTS_DB", "accounts.db")),
            workspaces_dir=Path(env.get("MWP_WORKSPACES_DIR", "workspaces")),
            company_template=_REPO_ROOT / "examples" / "company.yaml",
        )

    def provider(self, name: str) -> Provider:
        if name == "google":
            return Provider(
                name="google",
                client_id=self.google_client_id,
                client_secret=self.google_client_secret,
                authorize_url="https://accounts.google.com/o/oauth2/v2/auth",
                token_url="https://oauth2.googleapis.com/token",
                userinfo_url="https://openidconnect.googleapis.com/v1/userinfo",
            )
        if name == "microsoft":
            base = f"https://login.microsoftonline.com/{self.ms_tenant}/oauth2/v2.0"
            return Provider(
                name="microsoft",
                client_id=self.ms_client_id,
                client_secret=self.ms_client_secret,
                authorize_url=f"{base}/authorize",
                token_url=f"{base}/token",
                userinfo_url="https://graph.microsoft.com/v1.0/me",
            )
        raise AuthError(f"unknown sign-in provider: {name}")

    def redirect_uri(self, provider_name: str) -> str:
        return f"{self.public_base_url}/auth/{provider_name}/callback"


# ---------------------------------------------------------------------------
# Provider HTTP (the two injectable seams the tests fake)


def http_post_form(url: str, form: dict[str, str]) -> dict:
    """POST a form, return the JSON body. Raises AuthError on failure."""
    body = urllib.parse.urlencode(form).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception as exc:  # HTTPError, URLError, bad JSON
        raise AuthError(f"token exchange with {url} failed: {exc.__class__.__name__}") from exc


def http_get_json(url: str, access_token: str) -> dict:
    """GET JSON with a bearer token. Raises AuthError on failure."""
    req = urllib.request.Request(
        url, headers={"Authorization": f"Bearer {access_token}"}, method="GET"
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        raise AuthError(f"profile read from {url} failed: {exc.__class__.__name__}") from exc


def normalize_profile(provider_name: str, raw: dict) -> dict:
    """A provider profile as {subject, email, name}."""
    if provider_name == "google":
        subject, email, name = raw.get("sub"), raw.get("email"), raw.get("name")
    elif provider_name == "microsoft":
        subject = raw.get("id")
        email = raw.get("mail") or raw.get("userPrincipalName")
        name = raw.get("displayName")
    else:
        raise AuthError(f"unknown sign-in provider: {provider_name}")
    if not subject or not email:
        raise AuthError(f"the {provider_name} profile came back without an id or email")
    return {"subject": str(subject), "email": str(email), "name": str(name or "")}


# ---------------------------------------------------------------------------
# The accounts store


def new_business_record(
    *, business_id: str, business_name: str, workspace_root: str, owner_name: str
) -> dict:
    """A BusinessRecord-shaped dict (worker registry shape) plus plan.

    Mirrors voice/mwp_voice/business_registry.py's BusinessRecord field
    for field; ``plan`` is the one addition (default "free"), to be
    added to the worker-side record as a follow-up.
    """
    return {
        "business_id": business_id,
        "business_name": business_name,
        "workspace_root": workspace_root,
        "owner_phone": "",
        "assistant_name": "Pal",
        "owner_name": owner_name,
        "number": "",
        "caller_id": "",
        "timezone": "America/New_York",
        "morning_time": "",
        "quiet_start": "",
        "quiet_end": "",
        "urgent_limit": None,
        "followup_gap_hours": None,
        "followup_cap": None,
        "plan": "free",
    }


class AccountStore:
    """Owners and their businesses in one SQLite database.

    A fresh database (or a fresh, empty Railway volume) is fine: the
    tables are created on open and the parent directory on demand.
    """

    def __init__(self, db_path: Path | str) -> None:
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS owners (
                    id TEXT PRIMARY KEY,
                    provider TEXT NOT NULL,
                    provider_subject TEXT NOT NULL,
                    email TEXT NOT NULL,
                    name TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    UNIQUE (provider, provider_subject)
                );
                CREATE TABLE IF NOT EXISTS businesses (
                    owner_id TEXT PRIMARY KEY REFERENCES owners (id),
                    record TEXT NOT NULL
                );
                """
            )

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    def get_owner(self, provider: str, subject: str) -> dict | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM owners WHERE provider = ? AND provider_subject = ?",
                (provider, subject),
            ).fetchone()
        return dict(row) if row else None

    def get_owner_by_id(self, owner_id: str) -> dict | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM owners WHERE id = ?", (owner_id,)
            ).fetchone()
        return dict(row) if row else None

    def get_business(self, owner_id: str) -> dict | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT record FROM businesses WHERE owner_id = ?", (owner_id,)
            ).fetchone()
        return json.loads(row["record"]) if row else None

    def create_owner_with_business(self, owner: dict, business: dict) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO owners (id, provider, provider_subject, email, name, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (
                    owner["id"],
                    owner["provider"],
                    owner["provider_subject"],
                    owner["email"],
                    owner["name"],
                    owner["created_at"],
                ),
            )
            conn.execute(
                "INSERT INTO businesses (owner_id, record) VALUES (?, ?)",
                (owner["id"], json.dumps(business)),
            )


# ---------------------------------------------------------------------------
# OAuth state and session cookies


class StateStore:
    """Single-use OAuth state tokens, ten-minute life, in memory."""

    def __init__(self) -> None:
        self._states: dict[str, tuple[str, float]] = {}
        self._lock = threading.Lock()

    def issue(self, provider_name: str) -> str:
        state = secrets.token_urlsafe(32)
        with self._lock:
            self._states[state] = (provider_name, time.time() + STATE_TTL_SECONDS)
        return state

    def consume(self, state: str | None, provider_name: str) -> bool:
        if not state:
            return False
        with self._lock:
            entry = self._states.pop(state, None)
        if entry is None:
            return False
        provider, expires = entry
        return provider == provider_name and time.time() <= expires


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def make_session_value(owner_id: str, secret: str, *, now: float | None = None) -> str:
    exp = int(now if now is not None else time.time()) + SESSION_TTL_SECONDS
    payload = f"{owner_id}.{exp}"
    sig = hmac.new(secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).digest()
    return f"{payload}.{_b64encode(sig)}"


def read_session_value(value: str | None, secret: str, *, now: float | None = None) -> str | None:
    """The owner id in a session cookie value, or None if not valid."""
    if not value:
        return None
    try:
        owner_id, exp_text, sig_text = value.rsplit(".", 2)
        payload = f"{owner_id}.{exp_text}"
        expected = hmac.new(
            secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256
        ).digest()
        if not hmac.compare_digest(expected, _b64decode(sig_text)):
            return None
        if int(exp_text) < int(now if now is not None else time.time()):
            return None
    except Exception:
        return None
    return owner_id


# ---------------------------------------------------------------------------
# The service the HTTP handler calls


_FALLBACK_COMPANY_YAML = """\
company:
  name: "{name}"

delivery:
  timezone: "America/New_York"
"""


class AuthService:
    """The WP28 sign-in flow, independent of the HTTP layer."""

    def __init__(
        self,
        config: WebAuthConfig,
        *,
        http_post: Callable[[str, dict], dict] | None = None,
        http_get: Callable[[str, str], dict] | None = None,
    ) -> None:
        self.config = config
        self.store = AccountStore(config.accounts_db)
        self.states = StateStore()
        self._http_post = http_post or http_post_form
        self._http_get = http_get or http_get_json
        # Boot on a fresh volume must just work: create the roots.
        self.config.workspaces_dir.mkdir(parents=True, exist_ok=True)

    # -- the flow ---------------------------------------------------------

    def authorize_url(self, provider_name: str) -> str:
        provider = self.config.provider(provider_name)
        if not provider.client_secret:
            raise NotConfigured(
                f"{provider_name} sign-in is not configured on this server yet"
            )
        state = self.states.issue(provider_name)
        params = {
            "client_id": provider.client_id,
            "redirect_uri": self.config.redirect_uri(provider_name),
            "response_type": "code",
            "scope": SCOPES,
            "state": state,
        }
        return f"{provider.authorize_url}?{urllib.parse.urlencode(params)}"

    def handle_callback(self, provider_name: str, code: str, state: str | None) -> dict:
        """Finish a sign-in; returns the owner row. Raises AuthError."""
        provider = self.config.provider(provider_name)
        if not provider.client_secret:
            raise NotConfigured(
                f"{provider_name} sign-in is not configured on this server yet"
            )
        if not code:
            raise AuthError("the sign-in callback arrived without a code")
        if not self.states.consume(state, provider_name):
            raise AuthError("this sign-in link has expired or was already used")
        token = self._http_post(
            provider.token_url,
            {
                "client_id": provider.client_id,
                "client_secret": provider.client_secret,
                "code": code,
                "redirect_uri": self.config.redirect_uri(provider_name),
                "grant_type": "authorization_code",
            },
        )
        access_token = token.get("access_token")
        if not access_token:
            raise AuthError(f"{provider_name} did not return an access token")
        profile = normalize_profile(
            provider_name, self._http_get(provider.userinfo_url, access_token)
        )
        return self._find_or_create(provider_name, profile)

    def _find_or_create(self, provider_name: str, profile: dict) -> dict:
        owner = self.store.get_owner(provider_name, profile["subject"])
        if owner is not None:
            return owner
        owner_id = f"own_{uuid.uuid4().hex}"
        business_id = f"biz_{uuid.uuid4().hex}"
        owner_name = profile["name"] or profile["email"]
        # The wizard (audit item 9) collects the real business name;
        # until then the record carries an honest placeholder.
        business_name = (
            f"{profile['name']}'s business" if profile["name"] else "My business"
        )
        workspace = self.config.workspaces_dir / business_id
        self._create_workspace(workspace, business_name)
        owner = {
            "id": owner_id,
            "provider": provider_name,
            "provider_subject": profile["subject"],
            "email": profile["email"],
            "name": profile["name"],
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        business = new_business_record(
            business_id=business_id,
            business_name=business_name,
            workspace_root=str(workspace),
            owner_name=owner_name,
        )
        try:
            self.store.create_owner_with_business(owner, business)
        except sqlite3.IntegrityError:
            # A concurrent first sign-in for the same person won the
            # race; their record is the one that counts.
            existing = self.store.get_owner(provider_name, profile["subject"])
            if existing is not None:
                return existing
            raise
        return owner

    def _create_workspace(self, workspace: Path, business_name: str) -> None:
        workspace.mkdir(parents=True, exist_ok=True)
        company_yaml = workspace / "company.yaml"
        if company_yaml.exists():
            return
        try:
            text = self.config.company_template.read_text(encoding="utf-8")
        except OSError:
            text = _FALLBACK_COMPANY_YAML
        safe_name = business_name.replace('"', "").replace("\n", " ")
        if "Example Consulting Pte Ltd" in text:
            text = text.replace("Example Consulting Pte Ltd", safe_name)
        elif "{name}" in text:
            text = text.replace("{name}", safe_name)
        company_yaml.write_text(text, encoding="utf-8")

    # -- sessions -----------------------------------------------------------

    def session_value_for(self, owner_id: str) -> str:
        return make_session_value(owner_id, self.config.session_secret)

    def owner_for_session(self, value: str | None) -> tuple[dict, dict] | None:
        """(owner, business) for a session cookie value, or None."""
        owner_id = read_session_value(value, self.config.session_secret)
        if owner_id is None:
            return None
        owner = self.store.get_owner_by_id(owner_id)
        if owner is None:
            return None
        business = self.store.get_business(owner_id)
        if business is None:
            return None
        return owner, business
