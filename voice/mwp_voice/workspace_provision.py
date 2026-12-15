#!/usr/bin/env python3
"""WP44: provisioning — the bridge from a finished signup to a business
the worker actually serves.

The onboarding audit (docs/onboarding-audit-2026-11-30.md) found the
wizard's answers stopped at the web service's account record: no
worker registry entry, no workspace, no PIN the approval doors judge
against. This module is the worker half of the fix. The web service
calls it over the workspace API (workspace_api.py) when a wizard
completes:

* :meth:`WorkspaceProvisioner.provision` registers the business in
  the worker-side registry (business_registry.py) and creates its
  workspace from the templates: a ``company.yaml`` populated from the
  wizard record — business name and description, the assistant
  section the voice config resolves (name, voice), the owner mobile
  where the scheduler reads it (the registry record's
  ``owner_phone``, mirrored into ``user.phone``), and the wizard
  PIN's hash under ``owner.pin_hash`` (voice_config's WP44
  resolution reads it there) — plus a ``connections.yaml`` rendered
  from the WP33-widened shared template with the workspace's own
  token path. Provisioning is idempotent: re-provisioning the same
  business updates the fields the wizard owns in place and never
  wipes ``state.db``, the queue, an existing ``connections.yaml``,
  or an existing ``google-token.json``.
* :meth:`WorkspaceProvisioner.import_google_token` writes a Google
  token record (from the owner's re-consent, relayed by the web
  service) into a workspace's ``google-token.json`` — atomically,
  owner-only permissions — and answers with the granted scope names
  only. Token values are never echoed, logged, or returned.

Both methods are transport-free: (status, JSON payload) out, like
the workspace API service they plug into. Nothing here runs at
import time, and no secret a body carries is ever placed in a
response or a log line.
"""
from __future__ import annotations

import dataclasses
import json
import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from .business_registry import BusinessRecord, FileBusinessRegistry, file_lock
from .voice_config import OPENING_STYLES

logger = logging.getLogger("mwp_voice.workspace_provision")

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_TEMPLATES_DIR = _REPO_ROOT / "shared" / "config"

_BUSINESS_ID_SHAPE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,80}$")
_PIN_HASH_PREFIX = "pbkdf2_sha256$"

# The wizard record's string fields provisioning carries, with caps.
_STRING_FIELDS = {
    "business_name": 120,
    "business_does": 500,
    "business_based": 120,
    "kind_of_work": 60,
    "email_provider": 40,
    "email_address": 254,
    "assistant_name": 80,
    "voice": 200,
    "owner_name": 120,
    "owner_email": 254,
    "owner_mobile": 40,
    "number_choice": 40,
    "plan_interest": 20,
    "timezone": 60,
    # WP82b-2b: the opaque account tag (a hash); _register checks its shape.
    "account": 64,
}

# The WP33 scope set, in the widened template's order. The generated
# company.yaml's google.auth.oauth block names the same scopes the
# connections template asks for at consent.
_GOOGLE_SCOPES = (
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.compose",
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/calendar.readonly",
    "https://www.googleapis.com/auth/calendar.events",
    "https://www.googleapis.com/auth/drive.readonly",
    "https://www.googleapis.com/auth/drive",
    "https://www.googleapis.com/auth/contacts.readonly",
    "https://www.googleapis.com/auth/spreadsheets.readonly",
    "https://www.googleapis.com/auth/spreadsheets",
)


def _scalar(value: Any) -> str:
    """A value as a YAML scalar (JSON shapes are valid YAML)."""
    return json.dumps(value, ensure_ascii=False)


def _clean_body(body: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    """The provisioning body's usable fields, and per-field errors.

    Unknown keys are ignored, so a newer web service can send fields
    an older worker does not know yet. A bad known field is an error
    the caller names — provisioning never half-applies a record.
    """
    cleaned: dict[str, Any] = {}
    errors: dict[str, str] = {}
    business_id = body.get("business_id")
    if not isinstance(business_id, str) or not _BUSINESS_ID_SHAPE.match(
        business_id.strip()
    ):
        errors["business_id"] = "business_id must be a plain identifier"
    else:
        cleaned["business_id"] = business_id.strip()
    for key, cap in _STRING_FIELDS.items():
        if key not in body or body[key] is None:
            continue
        value = body[key]
        if not isinstance(value, str):
            errors[key] = f"{key} must be text"
            continue
        value = value.strip()
        if len(value) > cap:
            errors[key] = f"{key} is too long"
            continue
        cleaned[key] = value
    if "business_name" not in cleaned and "business_name" not in errors:
        errors["business_name"] = "business_name is required"
    if "jobs" in body and body["jobs"] is not None:
        jobs = body["jobs"]
        if not isinstance(jobs, list) or any(
            not isinstance(j, str) for j in jobs
        ):
            errors["jobs"] = "jobs must be a list of job names"
        else:
            cleaned["jobs"] = [j.strip() for j in jobs if j.strip()][:50]
    if "number_wanted" in body and body["number_wanted"] is not None:
        if not isinstance(body["number_wanted"], bool):
            errors["number_wanted"] = "number_wanted must be true or false"
        else:
            cleaned["number_wanted"] = body["number_wanted"]
    if "call_permission" in body and body["call_permission"] is not None:
        if not isinstance(body["call_permission"], bool):
            errors["call_permission"] = "call_permission must be true or false"
        else:
            cleaned["call_permission"] = body["call_permission"]
    if "opening_style" in body and body["opening_style"] is not None:
        style = body["opening_style"]
        if not isinstance(style, str):
            errors["opening_style"] = "opening_style must be check_in or business"
        elif style.strip():
            if style.strip().lower() not in OPENING_STYLES:
                errors["opening_style"] = (
                    "opening_style must be check_in or business"
                )
            else:
                cleaned["opening_style"] = style.strip().lower()
    if "pin_hash" in body and body["pin_hash"] is not None:
        pin_hash = body["pin_hash"]
        if not isinstance(pin_hash, str):
            errors["pin_hash"] = "pin_hash must be text"
        elif pin_hash.strip():
            cleaned["pin_hash"] = pin_hash.strip()
    return cleaned, errors


def _provider_for(fields: Mapping[str, Any]) -> str:
    """The workspace provider a wizard email choice implies."""
    provider = str(fields.get("email_provider") or "").strip().lower()
    return "m365" if provider in ("microsoft", "m365", "outlook") else "google_api"


def render_company_yaml(
    fields: Mapping[str, Any], root: Path, *, today: str
) -> str:
    """A fresh workspace's company.yaml, populated from the record.

    Modelled on the pilot workspace's proven shape (the layout
    VoiceBridge.open loads), with the sections the wizard feeds.
    ``company.incorporation_date`` and ``financial_year_end`` are
    setup defaults — the provisioning date and 31 Dec — because the
    config loader requires them and the wizard does not collect
    them; the header comment in the file says so plainly.
    """
    name = str(fields.get("business_name") or "My business")
    email = str(fields.get("email_address") or fields.get("owner_email") or "")
    lines = [
        f"# My Work Pal — owner workspace config for {name}",
        "# Created by provisioning (WP44) from the owner's setup wizard",
        "# answers. No secrets live here: OAuth credentials are named by",
        "# environment variable only, the owner's Google token sits at",
        "# google.auth.oauth.token_path (0600), and the call PIN only as",
        "# its salted hash under owner.pin_hash.",
        "# company.incorporation_date and financial_year_end are setup",
        "# defaults (the provisioning date / 31 Dec) — correct them here",
        "# when the real dates matter for statutory deadlines.",
        "",
        "company:",
        f"  name: {_scalar(name)}",
        "  jurisdiction: US",
        f"  incorporation_date: {_scalar(today)}",
        '  financial_year_end: "31 Dec"',
        "  currency: USD",
    ]
    if fields.get("business_does"):
        lines.append(f"  description: {_scalar(fields['business_does'])}")
    business: dict[str, Any] = {}
    for key in ("kind_of_work", "jobs", "business_based", "email_provider",
                "email_address", "call_permission", "number_choice"):
        if key in fields and fields[key] not in ("", None):
            business["based" if key == "business_based" else key] = fields[key]
    if business:
        lines += ["", "business:"]
        lines += [f"  {k}: {_scalar(v)}" for k, v in business.items()]
    lines += [
        "",
        "paths:",
        f"  project_root: {_scalar(str(root))}",
        '  wiki_path: "./wiki"',
        '  templates: "./templates"',
    ]
    if _provider_for(fields) == "google_api":
        lines += [
            "",
            "google:",
            f"  account_email: {_scalar(email)}",
            "  auth:",
            "    mode: oauth_user",
            "    oauth:",
            '      client_id_env: "MWP_GOOGLE_OAUTH_CLIENT_ID"',
            '      client_secret_env: "MWP_GOOGLE_OAUTH_CLIENT_SECRET"',
            '      redirect_uri: "https://labs.jobos.us/oauth/google/callback"',
            f"      token_path: {_scalar(str(root / 'google-token.json'))}",
            "      scopes:",
        ]
        lines += [f"        - {_scalar(s)}" for s in _GOOGLE_SCOPES]
    user: dict[str, Any] = {}
    if fields.get("owner_name"):
        user["name"] = fields["owner_name"]
    if fields.get("owner_email"):
        user["email"] = fields["owner_email"]
    if fields.get("owner_mobile"):
        user["phone"] = fields["owner_mobile"]
    if user:
        lines += ["", "user:"]
        lines += [f"  {k}: {_scalar(v)}" for k, v in user.items()]
    assistant: dict[str, Any] = {"name": fields.get("assistant_name") or "Pal"}
    if fields.get("voice"):
        assistant["voice"] = fields["voice"]
    if fields.get("opening_style"):
        assistant["opening_style"] = fields["opening_style"]
    lines += ["", "assistant:"]
    lines += [f"  {k}: {_scalar(v)}" for k, v in assistant.items()]
    if fields.get("pin_hash"):
        lines += ["", "owner:", f"  pin_hash: {_scalar(fields['pin_hash'])}"]
    lines += [
        "",
        "integrations:",
        "  workspace:",
        f"    provider: {_provider_for(fields)}",
        "    mode: direct",
        "",
        "delivery:",
        "  channel: local",
        '  briefing_time: "08:00"',
        f"  timezone: {_scalar(fields.get('timezone') or 'America/New_York')}",
        "",
        "meetings:",
        "  auto_join: false",
        "",
    ]
    return "\n".join(lines)


def _update_company_yaml(text: str, fields: Mapping[str, Any]) -> str:
    """An existing company.yaml with the wizard-owned fields updated.

    Line-based, like the WP31 settings writer: only the keys
    provisioning owns change, and everything else in the owner's
    file is preserved byte for byte.
    """
    from .workspace_api import _set_section_keys

    lines = text.split("\n")
    company: dict[str, Any] = {}
    if fields.get("business_name"):
        company["name"] = fields["business_name"]
    if fields.get("business_does"):
        company["description"] = fields["business_does"]
    if company:
        lines = _set_section_keys(lines, "company", company)
    business: dict[str, Any] = {}
    for key in ("kind_of_work", "jobs", "email_provider", "email_address",
                "call_permission", "number_choice"):
        if key in fields and fields[key] not in ("", None):
            business[key] = fields[key]
    if fields.get("business_based"):
        business["based"] = fields["business_based"]
    if business:
        lines = _set_section_keys(lines, "business", business)
    user: dict[str, Any] = {}
    if fields.get("owner_name"):
        user["name"] = fields["owner_name"]
    if fields.get("owner_email"):
        user["email"] = fields["owner_email"]
    if fields.get("owner_mobile"):
        user["phone"] = fields["owner_mobile"]
    if user:
        lines = _set_section_keys(lines, "user", user)
    assistant: dict[str, Any] = {}
    if fields.get("assistant_name"):
        assistant["name"] = fields["assistant_name"]
    if fields.get("voice"):
        assistant["voice"] = fields["voice"]
    if fields.get("opening_style"):
        assistant["opening_style"] = fields["opening_style"]
    if assistant:
        lines = _set_section_keys(lines, "assistant", assistant)
    if fields.get("pin_hash"):
        lines = _set_section_keys(
            lines, "owner", {"pin_hash": fields["pin_hash"]}
        )
    result = "\n".join(lines)
    return result if result.endswith("\n") else result + "\n"


class WorkspaceProvisioner:
    """Provisioning + token import over the worker's own stores.

    Stands beside the workspace API's bridge: the registry it writes
    is the file the worker routes by, the workspaces it creates are
    directories the worker opens, and the default token target is
    the API's own workspace (the pilot's).
    """

    def __init__(
        self,
        *,
        registry_path: Path | str,
        workspaces_root: Path | str,
        default_root: Path | str,
        templates_dir: Path | str | None = None,
        number_pool: Any = None,
        carrier_factory: Any = None,
        low_pool_alert: Any = None,
        served_business_id: str = "",
    ) -> None:
        self._registry = FileBusinessRegistry(registry_path)
        # WP82c-carrier: set only when multi-business is on and a pool is
        # configured (see workspace_api._build_provisioner).
        self._number_pool = number_pool
        self._carrier_factory = carrier_factory
        self._low_pool_alert = low_pool_alert
        # The worker's own business (the pilot) keeps its hand-made line:
        # the pool never claims for it.
        self._served_business_id = served_business_id
        self._workspaces_root = Path(workspaces_root)
        self._default_root = Path(default_root)
        self._templates_dir = Path(templates_dir or _DEFAULT_TEMPLATES_DIR)

    # -- provisioning ---------------------------------------------------

    def provision(
        self, body: Mapping[str, Any]
    ) -> tuple[int, dict[str, Any]]:
        fields, errors = _clean_body(body)
        if errors:
            return 400, {"error": "invalid_provision", "fields": errors}
        business_id = fields["business_id"]
        warnings: list[str] = []
        pin_hash = fields.get("pin_hash") or ""
        if pin_hash and not pin_hash.startswith(_PIN_HASH_PREFIX):
            # Not a hash this build can judge against: never store a
            # value the doors would treat as one. The wizard's own
            # hashes always carry the scheme; anything else is noise.
            warnings.append("pin_hash_ignored")
            fields = {k: v for k, v in fields.items() if k != "pin_hash"}
        existing = self._registry.by_id(business_id)
        if existing is not None:
            root = Path(existing.workspace_root)
        else:
            root = self._workspaces_root / business_id
        root.mkdir(parents=True, exist_ok=True)
        company_path = root / "company.yaml"
        # WP84f: one writer of company.yaml at a time (the service-account
        # key install edits the same file under the same lock).
        with file_lock(company_path):
            if company_path.exists():
                old_text = company_path.read_text(encoding="utf-8")
                new_text = _update_company_yaml(old_text, fields)
                if new_text != old_text:
                    _atomic_write(company_path, new_text)
                company_state = "updated"
            else:
                today = datetime.now(timezone.utc).date().isoformat()
                _atomic_write(
                    company_path, render_company_yaml(fields, root, today=today)
                )
                company_state = "created"
        connections_path = root / "connections.yaml"
        if connections_path.exists():
            connections_state = "exists"
        else:
            _atomic_write(
                connections_path, self._render_connections(fields, root)
            )
            connections_state = "created"
        record = self._register(fields, existing, root)
        phone_line = self._phone_line(record, bool(fields.get("number_wanted")),
                                      owner_email=str(fields.get("owner_email") or ""))
        logger.info(
            "provisioning: business %s %s (company.yaml %s, connections.yaml %s)",
            business_id,
            "updated" if existing is not None else "registered",
            company_state,
            connections_state,
        )
        return 200, {
            "ok": True,
            "business_id": business_id,
            "workspace": "updated" if existing is not None else "created",
            "registry": "updated" if existing is not None else "created",
            "files": {
                "company_yaml": company_state,
                "connections_yaml": connections_state,
            },
            "warnings": warnings,
            "phone_line": phone_line,
        }

    def release_phone_line(self, body: Mapping[str, Any], *, env: Any = None,
                           opener: Any = None) -> tuple[int, dict[str, Any]]:
        """WP82c-2: give a business's number back when its plan ended.

        200 with ``released`` False is a final answer (the web stops asking);
        409 and 503 are worth retrying. Never the worker's own business,
        never a line set up by hand, never another account's number.
        """
        business_id = str(body.get("business_id") or "").strip()
        if not business_id:
            return 400, {"error": "business_id_required"}
        ended_at = body.get("ended_at")
        if not isinstance(ended_at, (int, float)) or isinstance(ended_at, bool):
            return 400, {"error": "ended_at_required"}
        if self._number_pool is None or self._carrier_factory is None:
            return 503, {"error": "pool_off"}  # a config gap: the web retries
        if not self._served_business_id:
            return 503, {"error": "not_configured"}
        if business_id == self._served_business_id:
            return 200, {"released": False, "reason": "served_business"}
        if self._registry.by_id(business_id) is None:
            return 200, {"released": False, "reason": "unknown_business"}
        account = body.get("account")
        account = account if isinstance(account, str) and account.isalnum() else None
        from .number_pool import PoolUnreadable, release_with_carrier

        try:
            result = release_with_carrier(self._number_pool, self._registry,
                                          self._carrier_factory, business_id,
                                          account=account, ended_at=float(ended_at))
        except PoolUnreadable:
            return 503, {"error": "pool_unreadable"}
        except Exception as exc:  # noqa: BLE001 - unwire failed: held, retry later
            logger.warning("number pool: release for %s failed (%s)", business_id,
                           type(exc).__name__)
            return 503, {"error": "release_failed"}
        if not result.get("released"):
            return 200, result
        hold = datetime.fromtimestamp(result["hold_until"], timezone.utc)
        hold_text = f"{hold:%B} {hold.day}"
        to = body.get("owner_email")
        if isinstance(to, str) and to.strip():
            from .support_alert import send_owner_number_email

            try:
                send_owner_number_email(kind="on_hold", to=to, number=result["number"],
                                        hold_until=hold_text, env=env, opener=opener)
            except Exception:  # noqa: BLE001 - a failed email never undoes the release
                logger.warning("number pool: on-hold email for %s failed", business_id)
        return 200, {"released": True, "number": result["number"],
                     "hold_until": hold.replace(microsecond=0).isoformat()}

    def fill_waiting(self, *, env: Any = None, opener: Any = None) -> int:
        """WP82c-2: give newly added numbers to waiting businesses."""
        if self._number_pool is None or self._carrier_factory is None:
            return 0
        from .number_pool import fill_waiting

        return fill_waiting(self._number_pool, self._registry, self._carrier_factory,
                            env=env, opener=opener, low_pool_alert=self._low_pool_alert)

    def set_calls_gate(self, body: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
        """WP82c-4c: the web says a business's plan went live (calls on) or
        ended (calls off), stamped with when. Only a newer stamp counts,
        never for the worker's own business, never across accounts."""
        business_id = str(body.get("business_id") or "").strip()
        if not business_id:
            return 400, {"error": "business_id_required"}
        on = body.get("on")
        at = body.get("at")
        if not isinstance(on, bool):
            return 400, {"error": "on_required"}
        if not isinstance(at, (int, float)) or isinstance(at, bool) or at <= 0:
            return 400, {"error": "at_required"}
        if self._served_business_id and business_id == self._served_business_id:
            return 200, {"changed": False, "reason": "served_business"}
        account = body.get("account")
        account = account if isinstance(account, str) and account.isalnum() else ""
        from .business_registry import file_lock

        with file_lock(self._registry.path):
            record = self._registry.by_id(business_id)
            if record is None:
                return 200, {"changed": False, "reason": "unknown_business"}
            from .scheduler_driver import is_served_business

            if is_served_business(record):
                # The pilot (by MWP_PILOT_BUSINESS_ID, MWP_WORKSPACE_DIR or
                # single-business mode) never has its calls switched off.
                return 200, {"changed": False, "reason": "served_business"}
            if record.account and record.account != account:
                return 403, {"error": "account_mismatch"}
            field = "calls_on_at" if on else "calls_off_at"
            if float(at) <= float(getattr(record, field) or 0):
                return 200, {"changed": False, "reason": "older",
                             "allowed": record.calls_allowed}
            # register() takes the same lock again: file_lock is re-entrant
            # in-process. Don't swap it for a plain lock.
            updated = self._registry.register(
                dataclasses.replace(record, **{field: float(at)}))
        logger.info("calls gate: %s %s", business_id, "on" if on else "off")
        return 200, {"changed": True, "allowed": updated.calls_allowed}

    def _phone_line(self, record: BusinessRecord, wanted: bool,
                    owner_email: str = "") -> dict[str, Any]:
        """WP82c-carrier: the business's own number, claimed from the pool
        only when the web says it's on a trial or a paid plan. Never fails
        the provisioning: no number yet is ``pending``, never an error."""
        if record.number:
            if self._number_pool is None or self._number_pool.entry_for(
                    record.business_id) is None:
                return {"status": "held", "number": record.number}
        if self._number_pool is None or self._carrier_factory is None:
            return {"status": "off"}
        if self._served_business_id and record.business_id == self._served_business_id:
            return ({"status": "held", "number": record.number} if record.number
                    else {"status": "off"})
        if not wanted:
            return {"status": "not_eligible"}
        from .number_pool import assign

        result = assign(self._number_pool, self._registry, self._carrier_factory,
                        record, low_pool_alert=self._low_pool_alert,
                        owner_email=owner_email, plan_live=True)
        result.pop("retry", None)  # internal to the waiting-list fill
        return result

    def _register(
        self,
        fields: Mapping[str, Any],
        existing: BusinessRecord | None,
        root: Path,
    ) -> BusinessRecord:
        """The registry record for this business, merged and saved.

        A re-provision overrides only what the wizard record carries;
        carrier state (number, caller id) and call-rule fields a
        claim or a Settings save already set are preserved.
        """
        # WP82c-2: read-merge-write under the registry's lock, so two
        # provisions at once never drop the other's number.
        from .business_registry import file_lock

        with file_lock(self._registry.path):
            return self._register_locked(fields, root)

    def _register_locked(self, fields: Mapping[str, Any], root: Path) -> BusinessRecord:
        existing = self._registry.by_id(fields["business_id"])
        base = existing.to_dict() if existing is not None else {}
        base.update(
            business_id=fields["business_id"],
            business_name=fields.get("business_name")
            or base.get("business_name")
            or "My business",
            workspace_root=str(root),
        )
        if fields.get("owner_mobile"):
            base["owner_phone"] = fields["owner_mobile"]
        if fields.get("assistant_name"):
            base["assistant_name"] = fields["assistant_name"]
        if fields.get("owner_name"):
            base["owner_name"] = fields["owner_name"]
        if fields.get("timezone"):
            base["timezone"] = fields["timezone"]
        account = fields.get("account")
        if isinstance(account, str) and account.isalnum() and len(account) <= 64:
            base["account"] = account  # WP82b-2b: the opaque account tag
        # plan_interest is deliberately NOT mirrored into the
        # record's plan: a plan changes only through billing (WP32),
        # on the web side and here alike.
        return self._registry.register(BusinessRecord.from_dict(base))

    def _render_connections(
        self, fields: Mapping[str, Any], root: Path
    ) -> str:
        """The workspace's connections.yaml from the shared template.

        The WP33-widened Google template (or the M365 one, by the
        wizard's email choice) with the workspace's own token path
        and the owner's mailbox substituted for the template's
        placeholders.
        """
        provider = _provider_for(fields)
        template_name = (
            "connections.m365.yaml.example"
            if provider == "m365"
            else "connections.google.yaml.example"
        )
        try:
            text = (self._templates_dir / template_name).read_text(
                encoding="utf-8"
            )
        except OSError:
            logger.warning(
                "provisioning: connections template %s unreadable; "
                "writing the minimal shape",
                template_name,
            )
            text = (
                "integrations:\n  workspace:\n"
                f"    provider: {provider}\n    mode: direct\n"
            )
            return text
        email = str(
            fields.get("email_address") or fields.get("owner_email") or ""
        )
        text = text.replace("owner@yourbusiness.example", email)
        text = text.replace(
            "~/.myworkpal/yourbusiness/google-token.json",
            str(root / "google-token.json"),
        )
        return text

    # -- the Google token import -----------------------------------------

    # -- WP78: the Composio bridge for Google data -----------------------
    # Every call names a registered business: unlike the WP44 import,
    # there is no default-workspace fallback, so a connect can never
    # land on the pilot's workspace by omission.

    @property
    def registry(self) -> FileBusinessRegistry:
        """The worker-side registry (WP82a-2 reads it to serve each business)."""
        return self._registry

    def workspace_root_for(self, business_id: Any) -> Path | None:
        """A registered business's workspace, or None (WP82a-2)."""
        if not isinstance(business_id, str) or not business_id.strip():
            return None
        record = self._registry.by_id(business_id.strip())
        return Path(record.workspace_root) if record is not None else None

    def _composio_root(self, body: Any) -> tuple[Path | None, tuple[int, dict[str, Any]] | None]:
        business_id = body.get("business_id") if isinstance(body, Mapping) else None
        if not isinstance(business_id, str) or not business_id.strip():
            return None, (400, {"error": "business_id_required"})
        record = self._registry.by_id(business_id.strip())
        if record is None:
            return None, (404, {"error": "unknown_business"})
        return Path(record.workspace_root), None

    def _own_token_paths(self, root: Path) -> list[Path]:
        """Every place this business's own Google token may live, the
        way the voice reader resolves it: the workspace's connections.yaml
        token_path, and MWP_GOOGLE_TOKEN_PATH for the default (pilot)
        workspace only, since that variable serves one workspace."""
        from .voice_config import _connections_section, _oauth_token_path

        paths: list[Path] = []
        raw = _oauth_token_path(_connections_section(root, "google"))
        if raw:
            paths.append(Path(raw.replace("{root}", str(root))).expanduser())
        env_path = (os.environ.get("MWP_GOOGLE_TOKEN_PATH") or "").strip()
        try:
            is_default = Path(root).resolve() == self._default_root.resolve()
        except OSError:
            is_default = False
        if env_path and is_default:
            paths.append(Path(env_path).expanduser())
        return paths

    def composio_link(self, body: Any) -> tuple[int, dict[str, Any]]:
        """Start a Google connection through Composio: the redirect + state."""
        import composio_bridge

        root, refusal = self._composio_root(body)
        if refusal:
            return refusal
        try:
            out = composio_bridge.start_connection(
                root, str(body["business_id"]).strip(), str(body.get("callback_url") or ""),
                own_token_paths=self._own_token_paths(root),
            )
        except composio_bridge.ComposioError as exc:
            return 409, {"error": "composio_refused", "detail": str(exc)}
        logger.info("composio: connection started for %s", body["business_id"])
        return 200, out

    def composio_confirm(self, body: Any, lock: Any = None) -> tuple[int, dict[str, Any]]:
        """Finish it: checked against the attempt and Composio, then saved.

        ``lock`` is held only for the final own-token re-check and write."""
        import composio_bridge

        root, refusal = self._composio_root(body)
        if refusal:
            return refusal
        try:
            out = composio_bridge.finish_connection(
                root, root / "google-token.json", str(body["business_id"]).strip(),
                str(body.get("connected_account_id") or ""), str(body.get("state") or ""),
                commit_lock=lock, own_token_paths=self._own_token_paths(root),
            )
        except composio_bridge.ComposioError as exc:
            return 409, {"error": "composio_refused", "detail": str(exc)}
        logger.info("composio: google connected for %s", body["business_id"])
        return 200, {"connected": True, "business_id": str(body["business_id"]).strip(),
                     "scopes": out.get("scopes"), "workspace_root": str(root)}

    def composio_status(self, body: Any) -> tuple[int, dict[str, Any]]:
        """WP78b: is the bridge available, and how is this business connected?"""
        import composio_bridge

        root, refusal = self._composio_root(body)
        if refusal:
            return refusal
        return 200, composio_bridge.connection_status(
            root / "google-token.json", own_token_paths=self._own_token_paths(root))

    def composio_disconnect(self, body: Any) -> tuple[int, dict[str, Any]]:
        """Remove the account at Composio, then the record (never an own token)."""
        import composio_bridge

        root, refusal = self._composio_root(body)
        if refusal:
            return refusal
        try:
            out = composio_bridge.remove_connection(root / "google-token.json")
        except composio_bridge.ComposioError as exc:
            return 409, {"error": "composio_refused", "detail": str(exc)}
        logger.info("composio: disconnect for %s: %s", body["business_id"], out)
        return 200, out

    # -- WP79a: the owner's own apps through Composio --------------------

    def connected_app(self, step: str, body: Any) -> tuple[int, dict[str, Any]]:
        """Link, confirm, status or disconnect one business's app."""
        import composio_apps
        from composio_bridge import ComposioError

        root, refusal = self._composio_root(body)
        if refusal:
            return refusal
        business_id = str(body["business_id"]).strip()
        if step == "status":
            return 200, self._with_waiting(root, composio_apps.status(root))
        if step == "switch":
            return self._app_switch(root, business_id, body)
        app_key = str(body.get("app") or "")
        if app_key not in composio_apps.APPS:
            return 400, {"error": "unknown_app"}
        try:
            if step == "link":
                out = composio_apps.start_connection(
                    root, app_key, business_id, str(body.get("callback_url") or ""))
            elif step == "confirm":
                out = composio_apps.finish_connection(
                    root, app_key, business_id,
                    str(body.get("connected_account_id") or ""), str(body.get("state") or ""))
            elif step == "disconnect":
                out = composio_apps.remove_connection(root, app_key)
            else:
                return 404, {"error": "not_found"}
        except ComposioError as exc:
            return 409, {"error": "composio_refused", "detail": str(exc)}
        logger.info("composio apps: %s %s for %s", step, app_key, business_id)
        return 200, out

    def _app_switch(self, root: Path, business_id: str,
                    body: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
        """WP79g: the owner's own on/off for one kind of change.

        "On" only means WorkPal may propose it: every change still waits
        for the owner's yes. Turning on a kind WorkPal hasn't checked here
        is refused (a stored "on" would otherwise switch it on later
        without the owner choosing again). Turning off always saves, and
        cancels this business's waiting items of that kind; anything
        already approved is refused by the check before the claim."""
        import app_switches
        import composio_writes

        if not app_switches.enabled():
            return 404, {"error": "not_found"}
        kind = str(body.get("kind") or "")
        on = body.get("on")
        listed = self._waiting(root)
        try:
            out = composio_writes.switch_kind(root, listed[0] if listed else None, kind, on,
                                              str(body.get("owner_id") or ""))
        except composio_writes.SwitchBlocked as exc:
            if exc.code in ("not_ready", "paused"):
                return 409, {"error": exc.code}
            if exc.code == "refused":
                return 400, {"error": "refused", "detail": str(exc)}
            return 400, {"error": exc.code}
        logger.info("composio apps: %s switched %s for %s", kind, "on" if on else "off",
                    business_id)
        return 200, out

    @staticmethod
    def _waiting(root: Path) -> tuple[Any, list[dict[str, Any]]] | None:
        """(config, this business's items still waiting for a decision), or
        None when they can't be listed."""
        import config_loader
        import state_db

        try:
            config = config_loader.load_config(Path(root) / "company.yaml")
            if config is None:
                return None
            return config, state_db.list_pending_actions(config, state="requested")
        except Exception:  # noqa: BLE001
            logger.exception("composio apps: waiting items not listed")
            return None

    def _with_waiting(self, root: Path, status: dict[str, Any]) -> dict[str, Any]:
        """WP79g-2: each kind's count of waiting items, so the card can say
        what turning it off cancels. Left out when they can't be counted."""
        import composio_writes

        if not any("switches" in one for one in status.get("apps", {}).values()):
            return status
        listed = self._waiting(root)
        if listed is None:
            return status
        types = [str(a.get("type") or "") for a in listed[1]]
        for one in status["apps"].values():
            for entry in one.get("switches", []):
                kinds = composio_writes.types_of(entry["kind"])
                entry["waiting"] = sum(1 for t in types if t in kinds)
        return status

    def import_google_token(
        self, body: Mapping[str, Any]
    ) -> tuple[int, dict[str, Any]]:
        """Write a consented Google token record into its workspace.

        The body IS the token record (the shape google_oauth.py
        stores), plus an optional ``business_id`` naming a
        provisioned business; without one the token lands in the
        default workspace — the pilot's, the one this API serves.
        The answer names the granted scopes and nothing else about
        the record.
        """
        if not isinstance(body, Mapping):
            return 400, {"error": "invalid_token"}
        if "kind" in body:
            # WP78: a Composio record is written only by the confirm
            # road, which checks it against Composio for this business.
            return 400, {"error": "invalid_token", "fields": {
                "kind": "a token record carries no kind"}}
        refresh_token = body.get("refresh_token")
        scope = body.get("scope")
        if not isinstance(refresh_token, str) or not refresh_token.strip():
            return 400, {"error": "invalid_token", "fields": {
                "refresh_token": "a refresh_token is required"}}
        if not isinstance(scope, str) or not scope.strip():
            return 400, {"error": "invalid_token", "fields": {
                "scope": "a scope string is required"}}
        business_id = body.get("business_id")
        if business_id:
            record = self._registry.by_id(str(business_id))
            if record is None:
                return 404, {
                    "error": "unknown_business",
                    "business_id": str(business_id),
                }
            root = Path(record.workspace_root)
        else:
            root = self._default_root
        record_body = {
            k: v for k, v in body.items() if k != "business_id"
        }
        root.mkdir(parents=True, exist_ok=True)
        path = root / "google-token.json"
        _retire_composio_record(path)
        _atomic_write(
            path,
            json.dumps(record_body, indent=2) + "\n",
            mode=0o600,
        )
        scopes = scope.split()
        logger.info(
            "provisioning: google token written for %s (%d scopes)",
            business_id or "the default workspace",
            len(scopes),
        )
        return 200, {
            "written": True,
            "business_id": str(business_id) if business_id else None,
            "scopes": scopes,
        }


def _retire_composio_record(path: Path) -> None:
    """WP78's exit: an own token replacing a Composio record removes the
    account at Composio first, so no Google grant is left live there."""
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return
    if not (isinstance(record, Mapping) and record.get("kind") == "composio"):
        return
    try:
        import composio_bridge

        composio_bridge.remove_connection(path)
    except Exception:
        logger.warning("provisioning: composio account not removed on reconnect; "
                       "RoseDen removes it in Composio")


def _atomic_write(path: Path, text: str, *, mode: int = 0o644) -> None:
    """Write ``text`` to ``path`` atomically, with the given mode."""
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path)
        os.chmod(path, mode)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
