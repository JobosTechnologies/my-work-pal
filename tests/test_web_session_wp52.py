"""WP52: sign-out ends the session on the server; the log keeps no query.

Before WP52, sign-out only cleared the browser's cookie: a copied
cookie stayed valid for its full 30 days. Now each owner has a
server-side session version, signed into the cookie; signing out bumps
it, so every cookie that owner holds, on every device, is dead.
Cookies from before WP52 carry no version and count as v0, so the
upgrade signs nobody out.

The access log also stops leaking: it records errors only (the old
filter never matched, so every request was logged, OAuth callback
codes included), and no query string is ever written.
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "tests"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import serve_web  # noqa: E402
import web_auth  # noqa: E402
from test_web_signout_wp43 import RunningServer  # noqa: E402


@pytest.fixture()
def server(tmp_path):
    running = RunningServer(tmp_path)
    yield running
    running.stop()


def _owner_id(server, cookie):
    return web_auth.read_session_value(cookie.split("=", 1)[1], server.config.session_secret)


# -- sign-out is server-side -----------------------------------------------------------


def test_a_copied_cookie_is_dead_after_sign_out(server):
    cookie = server.login("google")
    copied = cookie  # what a thief or a second device holds
    assert server.request("GET", "/api/me", cookie=copied)[0] == 200
    assert server.request("POST", "/auth/logout", cookie=cookie)[0] == 200
    # Not just the cleared browser copy: the old value itself is refused.
    assert server.request("GET", "/api/me", cookie=copied)[0] == 401


def test_sign_out_ends_every_device(server):
    phone = server.login("google")
    laptop = server.login("google")
    assert server.request("POST", "/auth/logout", cookie=phone)[0] == 200
    assert server.request("GET", "/api/me", cookie=laptop)[0] == 401


def test_signing_in_again_works_after_sign_out(server):
    cookie = server.login("google")
    server.request("POST", "/auth/logout", cookie=cookie)
    fresh = server.login("google")
    assert server.request("GET", "/api/me", cookie=fresh)[0] == 200


def test_a_cookie_from_before_wp52_still_works_until_sign_out(server):
    cookie = server.login("google")
    owner_id = _owner_id(server, cookie)
    old_style = web_auth.SESSION_COOKIE + "=" + _legacy_value(owner_id, server.config.session_secret)
    assert server.request("GET", "/api/me", cookie=old_style)[0] == 200
    server.request("POST", "/auth/logout", cookie=old_style)
    assert server.request("GET", "/api/me", cookie=old_style)[0] == 401
    assert server.request("GET", "/api/me", cookie=cookie)[0] == 401


def _legacy_value(owner_id, secret, now=None):
    """The exact pre-WP52 cookie format: owner.exp.sig, no version."""
    import hashlib
    import hmac
    import time

    exp = int(now or time.time()) + web_auth.SESSION_TTL_SECONDS
    payload = f"{owner_id}.{exp}"
    sig = hmac.new(secret.encode(), payload.encode(), hashlib.sha256).digest()
    return f"{payload}.{web_auth._b64encode(sig)}"


def test_a_forged_or_stale_cookie_signs_nobody_out(server):
    cookie = server.login("google")
    owner_id = _owner_id(server, cookie)
    forged = f"{web_auth.SESSION_COOKIE}={owner_id}.9999999999.v0.AAAA"
    assert server.request("POST", "/auth/logout", cookie=forged)[0] == 200
    assert server.request("GET", "/api/me", cookie=cookie)[0] == 200


def test_a_stale_version_cookie_signs_nobody_out(server):
    # Validly signed but from before a sign-out: it must not end the
    # owner's newer sessions.
    old = server.login("google")
    server.request("POST", "/auth/logout", cookie=old)
    fresh = server.login("google")
    assert server.request("POST", "/auth/logout", cookie=old)[0] == 200
    assert server.request("GET", "/api/me", cookie=fresh)[0] == 200


def test_the_version_is_signed_and_cannot_be_edited(server):
    cookie = server.login("google")
    server.request("POST", "/auth/logout", cookie=cookie)
    value = cookie.split("=", 1)[1]
    owner_id, exp, version, sig = value.split(".")
    bumped = f"{web_auth.SESSION_COOKIE}={owner_id}.{exp}.v1.{sig}"
    assert server.request("GET", "/api/me", cookie=bumped)[0] == 401


def test_read_session_formats():
    secret = "s"
    new = web_auth.make_session_value("own_a", secret, now=1000, version=3)
    assert web_auth.read_session(new, secret, now=1001) == ("own_a", 3)
    old = _legacy_value("own_a", secret, now=1000)
    assert web_auth.read_session(old, secret, now=1001) == ("own_a", 0)
    for bad in ("", "a.b", "own_a.1.x3.sig", "own_a.1.v3.sig.extra"):
        assert web_auth.read_session(bad, secret) is None


def test_an_existing_database_gains_the_column_at_zero(tmp_path):
    db = tmp_path / "accounts.db"
    conn = sqlite3.connect(db)
    conn.executescript(
        """
        CREATE TABLE owners (
            id TEXT PRIMARY KEY, provider TEXT NOT NULL,
            provider_subject TEXT NOT NULL, email TEXT NOT NULL,
            name TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL,
            UNIQUE (provider, provider_subject)
        );
        CREATE TABLE businesses (owner_id TEXT PRIMARY KEY, record TEXT NOT NULL);
        INSERT INTO owners VALUES ('own_a','google','sub','a@example.com','A','2026-01-01');
        """
    )
    conn.commit()
    conn.close()
    store = web_auth.AccountStore(db)
    assert store.session_version("own_a") == 0
    web_auth.AccountStore(db)  # opening twice is harmless
    store.bump_session_version("own_a")
    assert store.session_version("own_a") == 1


# -- the access log -------------------------------------------------------------------


def test_success_and_redirects_are_not_logged(server, capsys):
    server.request("GET", "/auth/google/start")
    server.request("GET", "/auth/google/callback?code=SECRETCODE&state=SECRETSTATE")
    server.request("GET", "/")
    text = capsys.readouterr().err
    assert "SECRETCODE" not in text
    assert "/auth/google/start" not in text
    assert '"GET / ' not in text


def test_errors_are_logged_without_their_query(server, capsys):
    status, _, _ = server.request("GET", "/api/me?token=SECRETTOKEN&x=1")
    assert status == 401
    server.request("GET", "/auth/google/callback?code=SECRETCODE&state=bogus")
    text = capsys.readouterr().err
    assert "/api/me?[redacted]" in text
    assert "SECRET" not in text


def test_redaction_covers_every_argument():
    assert serve_web._redact_query('"GET /a?b=c HTTP/1.1"') == '"GET /a?[redacted] HTTP/1.1"'
    assert serve_web._redact_query("no query here") == "no query here"
    # A raw quote in the query does not end the redaction early.
    line = 'GET /auth/google/callback?x"&code=SECRET HTTP/1.1'
    assert "SECRET" not in serve_web._redact_query(line)
    assert serve_web._redact_query(404) == 404
