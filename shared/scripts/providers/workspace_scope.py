"""Which business a Google helper acts for (WP84b/WP84d).

One worker can serve several businesses (MWP_MULTI_BUSINESS=1). The
worker's own settings (MWP_GOOGLE_TOKEN_PATH, MWP_CONNECTIONS_CONFIG, the
service-account key in GOOGLE_SERVICE_ACCOUNT_JSON / _PATH) belong to the
business it serves (MWP_WORKSPACE_DIR). These helpers tell a client
whether its own config is that business, so another business never acts
with the served business's Google access.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Mapping


def workspace_root(config: Any) -> Path | None:
    """paths.project_root of this config, as the app reads it."""
    paths = config.get("paths") if isinstance(config, Mapping) else None
    raw = paths.get("project_root") if isinstance(paths, Mapping) else None
    if not isinstance(raw, str) or not raw.strip():
        return None
    path = Path(raw.strip()).expanduser()
    if not path.is_absolute():
        source = getattr(config, "source_path", None)
        if not isinstance(source, Path):
            return None
        path = source.parent / path
    return path


def is_served_workspace(root: Path | None) -> bool:
    """False only for a workspace that is plainly not the one this worker
    serves. Only with several businesses on the worker
    (MWP_MULTI_BUSINESS=1): a single-business worker, or no root, or no
    served workspace named, keeps the old rule, so the pilot can never
    lose its own access over how its path is written."""
    if (os.environ.get("MWP_MULTI_BUSINESS") or "").strip() != "1":
        return True
    served = (os.environ.get("MWP_WORKSPACE_DIR") or "").strip()
    if root is None or not served:
        return True
    try:
        root_r = Path(root).resolve()
        if root_r == Path(served).expanduser().resolve():
            return True
        # The worker's own sign-in file lives inside this workspace: it is
        # this business's, whatever its config calls the root.
        token = (os.environ.get("MWP_GOOGLE_TOKEN_PATH") or "").strip()
        if token and "{root}" not in token:
            return Path(token).expanduser().resolve().is_relative_to(root_r)
        return False
    except Exception:  # noqa: BLE001 - unsure: treat as not served
        return False


def multi_business_on() -> bool:
    return (os.environ.get("MWP_MULTI_BUSINESS") or "").strip() == "1"


def served_dir() -> Path | None:
    raw = (os.environ.get("MWP_WORKSPACE_DIR") or "").strip()
    return Path(raw).expanduser() if raw else None


def inside(root: Path, path: str) -> bool:
    """Whether ``path`` resolves inside ``root``."""
    try:
        return Path(path).expanduser().resolve().is_relative_to(Path(root).resolve())
    except Exception:  # noqa: BLE001 - unsure: not inside
        return False


# --- WP84f: a business's own service-account key -------------------------

KEY_FILE_NAME = "google-service-account.json"
CONSUMER_DOMAINS = frozenset({"gmail.com", "googlemail.com"})
MAX_KEY_BYTES = 16 * 1024


def own_key_path(root: Path) -> Path:
    """Where a business's own key lives: one fixed file in its workspace."""
    return Path(root) / "secrets" / KEY_FILE_NAME


def email_domain(value: Any) -> str:
    text = str(value or "").strip().lower()
    if text.count("@") != 1:
        return ""
    local, domain = text.split("@")
    return domain if local and "." in domain else ""


def key_client_email(path: Path | str) -> str | None:
    """The client_email of a key file, or None when it can't be read."""
    try:
        p = Path(path).expanduser()
        if p.is_symlink() or p.stat().st_size > MAX_KEY_BYTES:
            return None
        import json

        data = json.loads(p.read_text(encoding="utf-8"))
        email = str(data.get("client_email") or "").strip().lower()
        return email or None
    except Exception:  # noqa: BLE001 - unreadable
        return None


def _served_config() -> Mapping[str, Any]:
    served = served_dir()
    if served is None:
        return {}
    try:
        import yaml

        data = yaml.safe_load((served / "company.yaml").read_text(encoding="utf-8"))
        return data if isinstance(data, Mapping) else {}
    except Exception:  # noqa: BLE001 - no config: nothing to read
        return {}


def served_key_email() -> tuple[str, str]:
    """("none" | "ok" | "unreadable", client_email) of the served business's
    key: the GOOGLE_SERVICE_ACCOUNT_JSON secret, GOOGLE_SERVICE_ACCOUNT_PATH,
    or google.service_account_path in its company.yaml. A key that is named
    but can't be read is "unreadable", so callers can fail closed."""
    import json

    try:
        import plugin_secrets

        secret = plugin_secrets.get(plugin_secrets.SA_JSON_ENV)
    except Exception:  # noqa: BLE001 - no secrets module: env only
        secret = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON")
    emails, named = served_key_emails(secret)
    if named and len(emails) < named:
        return "unreadable", ""
    if not emails:
        return "none", ""
    return "ok", sorted(emails)[0]


def served_key_emails(secret: str | None = None) -> tuple[set[str], int]:
    """(client emails, how many sources are named) over every source the
    served business may use: the secret, GOOGLE_SERVICE_ACCOUNT_PATH and its
    company.yaml google.service_account_path. Every one must be compared."""
    import json

    if secret is None:
        try:
            import plugin_secrets

            secret = plugin_secrets.get(plugin_secrets.SA_JSON_ENV)
        except Exception:  # noqa: BLE001
            secret = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON")
    emails: set[str] = set()
    named = 0
    if secret:
        named += 1
        try:
            email = str(json.loads(secret).get("client_email") or "").strip().lower()
        except Exception:  # noqa: BLE001
            email = ""
        if email:
            emails.add(email)
    google = _served_config().get("google")
    cfg_path = google.get("service_account_path") if isinstance(google, Mapping) else None
    for raw in {str(r or "").strip() for r in (os.getenv("GOOGLE_SERVICE_ACCOUNT_PATH"), cfg_path)} - {""}:
        named += 1
        email = key_client_email(raw)
        if email:
            emails.add(email)
    return emails, named


def is_served_key(email: str) -> bool | None:
    """True if ``email`` is any served key, None if a named one can't be read."""
    emails, named = served_key_emails()
    if email in emails:
        return True
    return None if named and len(emails) < named else False


def served_domains() -> set[str]:
    """Email domains the served business acts as: its delegate, account and
    owner. Another business's key must never be delegated into these."""
    cfg = _served_config()
    out: set[str] = set()
    for section, key in (("google", "delegate_email"), ("google", "account_email"),
                         ("user", "email"), ("business", "email_address")):
        sec = cfg.get(section)
        if isinstance(sec, Mapping):
            d = email_domain(sec.get(key))
            if d and d not in CONSUMER_DOMAINS:
                out.add(d)
    return out


def own_key_usable(root: Path | None, path: str, delegate: str) -> bool:
    """Use-time guard for another business's own key (WP84f): checked on
    every use, not only at install, so a later key rotation or a hand edit
    can't reopen a path into the served business's domain."""
    if root is None or not path:
        return False
    fixed = own_key_path(root)
    try:
        if Path(path).expanduser().resolve() != fixed.resolve():
            return False
        if fixed.is_symlink() or fixed.parent.is_symlink():
            return False
    except Exception:  # noqa: BLE001
        return False
    served = served_dir()
    if served is not None and (inside(served, str(fixed)) or inside(Path(root), str(served))):
        return False
    email = key_client_email(fixed)
    if not email:
        return False
    if is_served_key(email) is not False:  # a served key, or one that can't be read
        return False
    d = email_domain(delegate)
    return bool(d) and d not in CONSUMER_DOMAINS and d not in served_domains()


def other_business(config: Any) -> bool:
    """True for a business this worker does not serve (several on the worker)."""
    return multi_business_on() and not is_served_workspace(workspace_root(config))


NO_OWN_KEY = ("no service-account key for this business: support installs one "
              "with python -m mwp_voice.business_sa_key install")


def fresh_google(root: Path | None, fallback: Mapping[str, Any]) -> Mapping[str, Any]:
    """The google section of ``root``/company.yaml as it is on disk now, or
    ``fallback`` when there is none to read."""
    if root is None:
        return fallback
    try:
        import yaml

        data = yaml.safe_load((Path(root) / "company.yaml").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return fallback
    except Exception:  # noqa: BLE001 - unreadable config: no key
        return {}
    google = data.get("google") if isinstance(data, Mapping) else None
    return google if isinstance(google, Mapping) else {}
