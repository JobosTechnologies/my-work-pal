"""Install, check or remove one business's own Google service-account key (WP84f).

On a worker that serves several businesses (MWP_MULTI_BUSINESS=1), only the
business the worker serves may use the worker's service-account key (WP84d).
Another business needs its own key, created by its own Google Workspace admin
with domain-wide delegation. Support runs this command with the key file the
admin hands over:

    python -m mwp_voice.business_sa_key install --business-id B --key-file key.json --delegate owner@b.example
    python -m mwp_voice.business_sa_key install --business-id B --key-file - --delegate ...   # key on stdin
    python -m mwp_voice.business_sa_key status  --business-id B
    python -m mwp_voice.business_sa_key remove  --business-id B

Guards (each refusal exits 2 with one plain line):
- the business must be in the registry and must not be the served business,
  and its workspace must not contain or sit inside the served workspace;
- the served business's key must be readable here (fail closed), and the new
  key must not be it, nor any other business's installed key;
- the delegate must be a real address, not a consumer Gmail domain, not in the
  served business's domains or another business's delegate domain, and (unless
  --allow-other-domain) on this business's own email domain;
- an install never silently replaces another key or delegate (--replace).

The key is written to <root>/secrets/google-service-account.json, 0600, via a
fresh temp file; the config edit holds the company.yaml lock. No key field is
ever printed or logged: output names only domains and a short hash of the key
id. Removing the file does not revoke the key: the business's Google admin
must delete the key or revoke its delegation.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from .business_registry import FileBusinessRegistry, file_lock

_SHARED = Path(__file__).resolve().parents[2] / "shared" / "scripts"
if str(_SHARED) not in sys.path:
    sys.path.insert(0, str(_SHARED))

from providers import workspace_scope as ws  # noqa: E402

logger = logging.getLogger("mwp_voice.business_sa_key")

REQUIRED = ("type", "client_email", "private_key", "private_key_id", "token_uri")


class Refused(Exception):
    """A plain reason the command will not act."""


def _registry(env: Mapping[str, str]) -> FileBusinessRegistry:
    path = (env.get("MWP_BUSINESS_REGISTRY") or "").strip()
    if not path:
        raise Refused("MWP_BUSINESS_REGISTRY is not set, so the business can't be looked up")
    return FileBusinessRegistry(path)


def _load_yaml(path: Path) -> dict[str, Any]:
    import yaml

    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    return data if isinstance(data, dict) else {}


def _business_root(business_id: str, env: Mapping[str, str]) -> tuple[Path, Any]:
    registry = _registry(env)
    record = registry.by_id(business_id)
    if record is None:
        raise Refused("no business with that id is registered on this worker")
    served_id = (env.get("MWP_PILOT_BUSINESS_ID") or "").strip()
    served = ws.served_dir()
    if served is None or not served_id:
        raise Refused("this worker's own business (MWP_WORKSPACE_DIR, MWP_PILOT_BUSINESS_ID) "
                      "is not set, so the served business can't be kept apart")
    root = Path(record.workspace_root).expanduser().resolve()
    served_r = served.resolve()
    if (business_id == served_id or root == served_r
            or root.is_relative_to(served_r) or served_r.is_relative_to(root)):
        raise Refused("this is the business the worker serves; its key stays in the worker's secret")
    return root, registry


def _key_info(raw: bytes) -> dict[str, Any]:
    if len(raw) > ws.MAX_KEY_BYTES:
        raise Refused("the key file is too large to be a service-account key")
    try:
        info = json.loads(raw.decode("utf-8"))
    except Exception:  # noqa: BLE001
        raise Refused("the key file is not valid JSON") from None
    if not isinstance(info, dict) or info.get("type") != "service_account":
        raise Refused("the key file is not a Google service-account key")
    missing = [k for k in REQUIRED if not str(info.get(k) or "").strip()]
    if missing:
        raise Refused("the key file is missing " + ", ".join(missing))
    try:
        from google.oauth2 import service_account

        service_account.Credentials.from_service_account_info(info)
    except Exception:  # noqa: BLE001 - never echo the parser's message (may quote key text)
        raise Refused("the key file's private key can't be loaded") from None
    return info


def _other_keys(registry: FileBusinessRegistry, root: Path) -> tuple[set[str], set[str]]:
    """(client emails, delegate domains) of every other registered business."""
    emails: set[str] = set()
    domains: set[str] = set()
    for rec in registry.all():
        other = Path(rec.workspace_root).expanduser()
        try:
            if other.resolve() == root:
                continue
        except Exception:  # noqa: BLE001
            continue
        email = ws.key_client_email(ws.own_key_path(other))
        if email:
            emails.add(email)
        google = _load_yaml(other / "company.yaml").get("google")
        if isinstance(google, Mapping):
            cfg_key = str(google.get("service_account_path") or "").strip()
            if cfg_key:
                e = ws.key_client_email(cfg_key)
                if e:
                    emails.add(e)
            d = ws.email_domain(google.get("delegate_email"))
            if d:
                domains.add(d)
    return emails, domains


def _own_domains(cfg: Mapping[str, Any]) -> set[str]:
    out: set[str] = set()
    for section, key in (("business", "email_address"), ("user", "email"),
                         ("google", "account_email")):
        sec = cfg.get(section)
        if isinstance(sec, Mapping):
            d = ws.email_domain(sec.get(key))
            if d:
                out.add(d)
    return out


def _safe_secrets_dir(root: Path) -> Path:
    secrets = root / "secrets"
    if secrets.is_symlink():
        raise Refused("the business's secrets folder is a link; refusing to write a key through it")
    secrets.mkdir(mode=0o700, exist_ok=True)
    if not secrets.resolve().is_relative_to(root):
        raise Refused("the business's secrets folder resolves outside its workspace")
    try:
        os.chmod(secrets, 0o700)
    except OSError:
        pass
    target = secrets / ws.KEY_FILE_NAME
    if target.is_symlink():
        raise Refused("the key's place in the workspace is a link; refusing to write through it")
    return secrets


def _write_key(secrets: Path, raw: bytes) -> Path:
    fd, tmp = tempfile.mkstemp(dir=secrets, prefix=".key-", suffix=".tmp")  # created 0600
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o600)
        target = secrets / ws.KEY_FILE_NAME
        os.replace(tmp, target)
        return target
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _google_lines(text: str, values: Mapping[str, Any]) -> str:
    """``text`` with each of ``values`` set as a direct key of the top-level
    ``google:`` section. Existing two-space keys are rewritten in place; new
    ones go right after the ``google:`` header, never inside a nested block
    (the provisioned section ends with an indented ``scopes`` list)."""
    from .workspace_api import _yaml_scalar

    lines = text.split("\n")
    remaining = dict(values)
    import re

    header = re.compile(r"^google:\s*(#.*)?$")
    head = next((i for i, line in enumerate(lines) if header.match(line.rstrip())), None)
    if head is None:
        if lines and lines[-1] != "":
            lines.append("")
        lines.append("google:")
        head = len(lines) - 1
    else:
        for i in range(head + 1, len(lines)):
            line = lines[i]
            if line.strip() and not line.startswith(" ") and not line.startswith("#"):
                break  # the next top-level section
            if line.startswith("  ") and not line.startswith("   "):
                key = line[2:].split(":", 1)[0].strip()
                if key in remaining and ":" in line:
                    lines[i] = f"  {key}: {_yaml_scalar(remaining.pop(key))}"
    adds = [f"  {k}: {_yaml_scalar(v)}" for k, v in remaining.items()]
    lines[head + 1:head + 1] = adds
    out = "\n".join(lines)
    return out if out.endswith("\n") else out + "\n"


def _set_google(root: Path, values: Mapping[str, Any]) -> None:
    import yaml

    from .workspace_provision import _atomic_write

    company = root / "company.yaml"
    before_text = company.read_text(encoding="utf-8")
    out = _google_lines(before_text, values)
    try:
        before = yaml.safe_load(before_text) or {}
        parsed = yaml.safe_load(out)
        google = parsed.get("google") if isinstance(parsed, dict) else None
        ok = isinstance(google, dict) and all(
            str(google.get(k) or "") == str(v or "") for k, v in values.items())
        # Nothing else may change: every other section, and every other
        # google key, must load exactly as before.
        if ok and isinstance(before, dict):
            old_google = before.get("google") if isinstance(before.get("google"), dict) else {}
            ok = ({k: v for k, v in parsed.items() if k != "google"}
                  == {k: v for k, v in before.items() if k != "google"}
                  and {k: v for k, v in google.items() if k not in values}
                  == {k: v for k, v in old_google.items() if k not in values})
    except Exception:  # noqa: BLE001
        ok = False
    if not ok:
        # Never leave a business with a config it can't load.
        raise Refused("the business's company.yaml couldn't be updated safely; nothing changed")
    _atomic_write(company, out)


def _audit(root: Path, action: str, business_id: str, key_id: str = "", **extra: Any) -> None:
    line = {"at": datetime.now(timezone.utc).isoformat(), "action": action,
            "business_id": business_id, **extra}
    if key_id:
        line["key_id_hash"] = hashlib.sha256(key_id.encode("utf-8")).hexdigest()[:12]
    try:
        with open(root / "service-account-audit.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps(line) + "\n")
    except OSError:
        logger.warning("business_sa_key: audit line not written for %s", business_id)
    logger.info("business_sa_key: %s for %s", action, business_id)


def install(business_id: str, raw: bytes, delegate: str, *, replace: bool = False,
            allow_other_domain: bool = False, env: Mapping[str, str] | None = None) -> dict[str, Any]:
    env = os.environ if env is None else env
    root, registry = _business_root(business_id, env)
    info = _key_info(raw)
    client = str(info["client_email"]).strip().lower()
    state, _ = ws.served_key_email()
    if state == "unreadable":
        raise Refused("the worker's own key can't be read here, so a copy of it can't be ruled out; "
                      "run this where the worker's key is set")
    if ws.is_served_key(client):
        raise Refused("this is the worker's own key; it carries the served business's access")
    warning = ("the worker's own key isn't visible here, so it couldn't be compared now; "
               "the check on every use still applies") if state == "none" else ""
    other_emails, other_domains = _other_keys(registry, root)
    if client in other_emails:
        raise Refused("this key is already installed for another business")
    d = ws.email_domain(delegate)
    if not d:
        raise Refused("the delegate is not a plain email address")
    if d in ws.CONSUMER_DOMAINS:
        raise Refused("a Gmail.com address can't be used: domain-wide delegation only works "
                      "for a Google Workspace domain")
    if d in ws.served_domains():
        raise Refused("the delegate is on the served business's domain")
    if d in other_domains:
        raise Refused("the delegate's domain is already used by another business")
    company_path = root / "company.yaml"
    with file_lock(company_path):
        cfg = _load_yaml(company_path)
        own = _own_domains(cfg)
        if not allow_other_domain and d not in own:
            raise Refused("the delegate isn't on this business's own email domain "
                          "(use --allow-other-domain after checking with the owner)")
        google = cfg.get("google") if isinstance(cfg.get("google"), Mapping) else {}
        cur_path = str(google.get("service_account_path") or "").strip()
        cur_delegate = str(google.get("delegate_email") or "").strip().lower()
        fixed = ws.own_key_path(root)
        if not replace and ((cur_path and cur_path != str(fixed))
                            or (cur_delegate and cur_delegate != delegate.strip().lower())
                            or ((fixed.exists() or fixed.is_symlink()) and ws.key_client_email(fixed) != client)):
            raise Refused("this business already has a different key or delegate; "
                          "use --replace to swap it")
        secrets = _safe_secrets_dir(root)
        target = _write_key(secrets, raw)
        _set_google(root, {"service_account_path": str(target),
                           "delegate_email": delegate.strip()})
    _audit(root, "install", business_id, str(info["private_key_id"]),
           client_domain=ws.email_domain(client), delegate_domain=d)
    out = {"ok": True, "business_id": business_id, "installed": True,
           "client_domain": ws.email_domain(client), "delegate_domain": d,
           "usable": ws.own_key_usable(root, str(ws.own_key_path(root)), delegate.strip())}
    if warning:
        out["warning"] = warning
    return out


def status(business_id: str, env: Mapping[str, str] | None = None) -> dict[str, Any]:
    env = os.environ if env is None else env
    root, _ = _business_root(business_id, env)
    fixed = ws.own_key_path(root)
    cfg = _load_yaml(root / "company.yaml")
    google = cfg.get("google") if isinstance(cfg.get("google"), Mapping) else {}
    client = ws.key_client_email(fixed) or ""
    return {
        "business_id": business_id,
        "installed": bool(client),
        "client_domain": ws.email_domain(client),
        "delegate_domain": ws.email_domain(google.get("delegate_email")),
        "config_points_at_key": str(google.get("service_account_path") or "").strip() == str(fixed),
        # Whether the check on every use accepts it now (it may not after a
        # worker key rotation or a delegate edit).
        "usable": ws.own_key_usable(root, str(google.get("service_account_path") or ""),
                                    str(google.get("delegate_email") or "")),
    }


def remove(business_id: str, env: Mapping[str, str] | None = None) -> dict[str, Any]:
    env = os.environ if env is None else env
    root, _ = _business_root(business_id, env)
    fixed = ws.own_key_path(root)
    company_path = root / "company.yaml"
    with file_lock(company_path):
        cfg = _load_yaml(company_path)
        google = cfg.get("google") if isinstance(cfg.get("google"), Mapping) else {}
        if google.get("service_account_path") or google.get("delegate_email"):
            # Config first: a failure after this leaves the key unused, never half-on.
            _set_google(root, {"service_account_path": "", "delegate_email": ""})
        removed = False
        secrets = root / "secrets"
        if not secrets.is_symlink() and secrets.is_dir():
            for leftover in secrets.glob(".key-*.tmp"):
                leftover.unlink(missing_ok=True)
            if fixed.exists() or fixed.is_symlink():
                fixed.unlink()
                removed = True
    _audit(root, "remove", business_id)
    return {"ok": True, "business_id": business_id, "removed": removed,
            "note": "This doesn't revoke the key. The business's Google admin must delete the "
                    "key or revoke its delegation in the Admin console."}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m mwp_voice.business_sa_key")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_install = sub.add_parser("install")
    p_install.add_argument("--business-id", required=True)
    p_install.add_argument("--key-file", required=True, help="path, or - to read stdin")
    p_install.add_argument("--delegate", required=True)
    p_install.add_argument("--replace", action="store_true")
    p_install.add_argument("--allow-other-domain", action="store_true")
    for name in ("status", "remove"):
        sub.add_parser(name).add_argument("--business-id", required=True)
    args = parser.parse_args(argv)
    try:
        if args.cmd == "install":
            if args.key_file == "-":
                raw = sys.stdin.buffer.read(ws.MAX_KEY_BYTES + 1)
            else:
                path = Path(args.key_file)
                if path.stat().st_size > ws.MAX_KEY_BYTES:
                    raise Refused("the key file is too large to be a service-account key")
                raw = path.read_bytes()
            out = install(args.business_id, raw, args.delegate, replace=args.replace,
                          allow_other_domain=args.allow_other_domain)
        elif args.cmd == "status":
            out = status(args.business_id)
        else:
            out = remove(args.business_id)
    except Refused as exc:
        print(json.dumps({"ok": False, "refused": str(exc)}))
        return 2
    except OSError as exc:
        print(json.dumps({"ok": False, "error": exc.__class__.__name__}))
        return 1
    print(json.dumps(out))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
