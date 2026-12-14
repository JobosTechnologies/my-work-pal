#!/usr/bin/env python3
"""The bridge between the voice layer and the Chief of Staff foundation.

Everything the voice layer is allowed to do with the foundation goes through
this module, and the permissions are deliberately uneven:

* Reading is free: the morning brief (the foundation's read-only daily loop),
  the Review Queue items, their previews, and the audit log.
* Cancelling a still-pending item is allowed: it can only stop work.
* Approving is NOT a bridge method the conversation layer can reach. A spoken
  decision becomes an approval only inside :class:`ApprovalGateway`, which
  holds the gateway signing key (the same separation the foundation enforces:
  the agent's own tools are read-only and cannot approve; only the human
  approves, and the approval is signed). The conversation engine never sees
  the signer. The call driver (in production, the part of the worker that
  owns the human channel; in tests, the mock driver) hands the gateway a
  decision record, and the gateway signs only a clear yes, only for an
  action still waiting in ``requested``.
* Executing runs only on an action the gateway has already approved, through
  the foundation's own guarded path (``action_execution.run_approved``:
  claim, account check, capability check, single-use grant, record).

Sample mode reuses the foundation demo's own workspace preparation
(``demo_flow``) so the voice layer is exercised against exactly the data and
code path the flagship demo proves, with a stand-in mailbox: no mail leaves
the machine and no credentials exist anywhere in this module.

Real mode (WP22, :meth:`VoiceBridge.open`) stands over the owner's actual
workspace directory instead: the same config, ``state.db`` and audit log
the local pilot uses, with the provider's real client as the mailbox, so
what a call approves and records is still there on the next call.
"""
from __future__ import annotations

import json
import logging
import sys
import threading
from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

_VOICE_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _VOICE_DIR.parents[1]
_SCRIPTS = _REPO_ROOT / "shared" / "scripts"
_BRIEFING_SCRIPTS = _REPO_ROOT / "skills" / "daily-briefing" / "scripts"
for _p in (_SCRIPTS, _BRIEFING_SCRIPTS):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


class ApprovalRefused(RuntimeError):
    """The gateway would not turn a decision record into a signed approval."""


@dataclass
class SpokenPreview:
    """One Review Queue item, shaped for speaking: what, why, risk, reversal."""

    action_id: str
    summary: str
    what: str
    why: str
    risk_level: str
    risk_text: str
    reversal: str
    to: str | None
    subject: str | None
    body: str
    # WP60: what kind of action this is ("email" or "calendar"), and
    # for a calendar invite its read-back (built once, in the owner's
    # timezone) and the fields the app card shows.
    kind: str = "email"
    calendar_readback: str = ""
    calendar: dict[str, Any] | None = None
    calendar_marks: tuple[str, ...] = ()
    # WP72: a sheet row or a new doc: its read-back, what a spoken turn
    # must carry, and the fields the app card shows.
    file_readback: str = ""
    file_marks: tuple[str, ...] = ()
    card: dict[str, Any] | None = None

    def readback_spoken_in(self, text: str) -> bool:
        """Whether one spoken turn carried this item's read-back.

        Email: the recipient and the subject (the WP22 signature).
        Calendar: the title, the time span and every guest address as
        spelled out. Paraphrased away means never delivered, so the
        approval cannot complete: the safe side.
        """
        if self.kind == "calendar":
            from .calendar_invite import marks_spoken

            return marks_spoken(self.calendar_marks, text)
        if self.kind in ("sheet", "doc", "app"):
            import re as _re

            said = _re.sub(r"\s+", " ", text or "")
            marks = [_re.sub(r"\s+", " ", m) for m in self.file_marks if m]
            return len(marks) == len(self.file_marks) and bool(marks) and all(
                m in said for m in marks
            )
        if not self.to or not self.subject:
            return False
        return self.to in text and self.subject in text

    def readback(self) -> str:
        """The hard read-back line, before any yes: for an email the
        recipient, subject and message; for an invite the title, the
        local time, the place and every guest address spelled out."""
        if self.kind == "calendar":
            return self.calendar_readback
        if self.kind in ("sheet", "doc", "app"):
            return self.file_readback
        return (
            f"To confirm: I will send an email to {self.to}, "
            f"with the subject '{self.subject}'. The message says: {self.body}"
        )


def _calendar_call(client: Any, action: Mapping[str, Any]) -> Any:
    """WP60: the one provider call an approved calendar.create makes."""
    p = action["payload"]
    kwargs: dict[str, Any] = {
        "attendees": list(p.get("attendees") or []),
        "description": p.get("description") or None,
    }
    if p.get("location"):
        kwargs["location"] = p["location"]
    if p.get("timezone"):
        kwargs["timezone"] = p["timezone"]
    return client.calendar_create(
        str(p.get("title") or p.get("summary")), str(p["start"]), str(p["end"]), **kwargs
    )


def _join_names(names: list[str]) -> str:
    if len(names) <= 1:
        return "".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]


@dataclass
class ExecutionOutcome:
    ok: bool
    stage: str
    message: str
    message_id: str | None = None
    # WP64: on a "reconnect" outcome, whether support was already told.
    support_told: bool | None = None


def reconnect_help(support_told: bool) -> str:
    """WP64: what the owner hears about a Google connection that needs
    reconnecting. There is no self-serve reconnect yet: support renews
    it, so the owner is never told to reconnect it themselves. Spoken,
    so no email address is read out; the app shows the Email support
    button."""
    if support_told:
        return (
            "Our support team has been told and will reconnect it within "
            "one business day. Then ask me to try again."
        )
    return (
        "Tap Email support in your app and we'll reconnect it within one "
        "business day. Then ask me to try again."
    )


def _files_problem(error: str) -> str:
    """WP72: a failed Drive, Sheets or Docs read, in plain words."""
    if "SCOPE_NOT_GRANTED" in error:
        return (
            "WorkPal's Google connection doesn't include that yet, so I "
            "can't open it."
        )
    if _needs_reconnect(error):
        return "Your Google connection needs reconnecting, so I can't open it right now."
    return "I couldn't open that just now."


def _needs_reconnect(error: str) -> bool:
    """Whether a provider error means the account must be reconnected."""
    try:
        import daily_briefing

        return daily_briefing.read_failure_status(error) == "unavailable"
    except Exception:  # noqa: BLE001 - unknown means "not this case"
        return "NOT_AUTHENTICATED" in error


def _workspace_provider(root: Path, config: Any) -> str:
    """The workspace provider a real root names, in the pilot's order.

    ``connections.yaml`` (``integrations.workspace.provider``) wins;
    otherwise a ``google:`` section in the company config means the
    ``google_api`` provider and an ``m365:`` section means the
    ``m365`` provider (WP36); otherwise the workspace is the demo
    provider over real files. This is the one place the worker
    resolves a workspace's provider: the bridge, the daily loop and
    the queue all stand over the client it selects.
    """
    connections = root / "connections.yaml"
    if connections.is_file():
        try:
            import yaml

            data = yaml.safe_load(connections.read_text(encoding="utf-8")) or {}
            provider = (
                (data.get("integrations") or {}).get("workspace") or {}
            ).get("provider")
            if provider:
                return str(provider)
        except Exception:
            pass  # a broken connections file falls through to the config
    try:
        if config.get("google"):
            return "google_api"
    except Exception:
        pass
    try:
        if config.get("m365"):
            return "m365"
    except Exception:
        pass
    return "demo"


def _workspace_mailbox(provider: str, config: Any, root: Path) -> Any:
    """The execution client for a real workspace's provider.

    ``google_api`` gets the provider's real client (it shells out to
    the shipped ``google_api.py`` with the owner's stored token, the
    pilot's own path). ``m365`` gets the Graph client over the same
    neutral WorkspaceClient surface (WP36) — the bridge only ever
    calls neutral methods (``mail_send``), so an Outlook workspace
    executes exactly like a Google one. ``demo`` keeps the stand-in
    mailbox over the real files. Anything else is not wired into the
    voice bridge yet and must say so loudly rather than fake a send:
    an unknown provider fails HERE, at bridge open (the worker's
    config load), never mid-loop.
    """
    if provider == "google_api":
        from providers.google_workspace import GoogleWorkspaceClient

        return GoogleWorkspaceClient(config)
    if provider == "m365":
        from providers.m365_graph import M365GraphClient

        return M365GraphClient(config)
    if provider == "demo":
        import demo_flow

        return demo_flow._demo_mailbox_class()(config)
    raise RuntimeError(
        f"workspace provider {provider!r} at {root} is not wired into "
        "the voice bridge yet; only google_api, m365 and demo are"
    )


class ApprovalGateway:
    """The human side of approval, and the only holder of the signing key.

    Constructed by the call's owner channel (the worker's gateway role, or
    the mock driver in tests), never by the conversation engine. ``confirm``
    is the single door from speech to a signed approval, and it is narrow on
    purpose: the decision must be a clear yes, and the action must still be
    waiting in ``requested``.
    """

    def __init__(self, config: Any, signer: Any) -> None:
        self._config = config
        self._signer = signer

    def confirm(self, action_id: str, decision: str, approver: str) -> dict[str, Any]:
        import state_db

        if decision != "clear_yes":
            raise ApprovalRefused(f"decision is {decision!r}, not a clear yes")
        action = state_db.get_pending_action(self._config, action_id)
        if action is None:
            raise ApprovalRefused(f"no such action: {action_id}")
        if action.get("state") != "requested":
            raise ApprovalRefused(
                f"action {action_id} is {action.get('state')!r}, not waiting for approval"
            )
        signature = self._signer.sign_decision(action, "approve", approver)
        approved = state_db.approve_pending_action(
            self._config,
            action_id,
            approver=approver,
            reason="voice call: read-back given, owner said yes",
            signature=signature,
        )
        if not approved:
            raise ApprovalRefused(f"foundation refused approval of {action_id}")
        return approved


_BILLING_LOCK = threading.Lock()   # WP79d-1d: one billing-email item per invoice email
_RELINK_LOCK = threading.Lock()    # WP79d-2b-2: one new-link item per cancelled booking


class VoiceBridge:
    """Read, cancel, execute-approved: the voice layer's foundation access."""

    def __init__(
        self,
        config: Any,
        root: Path,
        cfg_path: Path,
        stack: ExitStack,
        *,
        mailbox: Any = None,
        real: bool = False,
        provider: str = "demo",
    ) -> None:
        self._config = config
        self._root = root
        self._cfg_path = cfg_path
        self._stack = stack
        self._real = real
        self._provider = provider
        if mailbox is None:
            import demo_flow

            mailbox = demo_flow._demo_mailbox_class()(config)
        self._mailbox = mailbox

    # -- construction ------------------------------------------------------

    @classmethod
    def sample(cls, root: Path | str) -> "VoiceBridge":
        """A bridge over a throwaway sample workspace (the demo's own data)."""
        import config_loader
        import demo_flow
        from approval_signing import GatewaySigner

        root = Path(root)
        root.mkdir(parents=True, exist_ok=True)
        stack = ExitStack()
        stack.enter_context(demo_flow._isolated_env(root / ".hermes-demo"))
        try:
            cfg_path = demo_flow._prepare(root)
            config = config_loader.load_config(cfg_path)
            signer = GatewaySigner.generate()
            signer.enrol(config)
        except Exception:
            stack.close()
            raise
        bridge = cls(config, root, cfg_path, stack)
        bridge._gateway = ApprovalGateway(config, signer)
        return bridge

    @classmethod
    def open(cls, root: Path | str) -> "VoiceBridge":
        """A bridge over the owner's REAL workspace at ``root`` (WP22).

        The layout is the pilot's: ``company.yaml`` (whose
        ``paths.project_root`` names this same root), ``state.db`` and
        the ``.audit`` log under one directory, plus a
        ``connections.yaml`` naming the workspace provider when there is
        one. Nothing is prepared or seeded: the config is loaded as it
        stands, a gateway signer is generated and enrolled into the
        workspace's own store (the enrolment persists in ``state.db``,
        so approvals signed on this process verify against it), and the
        mailbox is the provider's real client — for the ``google_api``
        provider, :class:`providers.google_workspace.GoogleWorkspaceClient`,
        which drives the shipped ``shared/scripts/google_api.py`` with
        the owner's stored token, exactly as the local pilot does; for
        an ``m365`` provider (WP36),
        :class:`providers.m365_graph.M365GraphClient` over Microsoft
        Graph, selected the same way from the workspace's own config.

        State therefore persists across calls and across bridges opened
        over the same root. It persists across restarts only if the
        deploy mounts persistent storage at this path — that part is
        the host's job, not the code's.
        """
        import config_loader
        from approval_signing import GatewaySigner

        root = Path(root).expanduser()
        cfg_path = root / "company.yaml"
        if not cfg_path.is_file():
            raise RuntimeError(
                f"no company.yaml in the workspace at {root}: "
                "MWP_WORKSPACE_DIR must name a real owner workspace "
                "(company.yaml, state.db, .audit/)"
            )
        config = config_loader.load_config(cfg_path)
        if config is None:
            raise RuntimeError(
                f"the workspace config at {cfg_path} did not load; "
                "see the config error above"
            )
        provider = _workspace_provider(root, config)
        mailbox = _workspace_mailbox(provider, config, root)
        signer = GatewaySigner.generate()
        signer.enrol(config)
        bridge = cls(
            config, root, cfg_path, ExitStack(),
            mailbox=mailbox, real=True, provider=provider,
        )
        bridge._gateway = ApprovalGateway(config, signer)
        return bridge

    def close(self) -> None:
        self._stack.close()

    def __enter__(self) -> "VoiceBridge":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    @property
    def gateway(self) -> ApprovalGateway:
        """The approval door. Hand this to the call driver, not the engine."""
        return self._gateway

    @property
    def root(self) -> Path:
        """The workspace root this bridge stands over."""
        return self._root

    @property
    def config(self) -> Any:
        """The workspace's loaded company config (a plain mapping).

        Read by the scheduler driver for the workspace's own settings
        (WP27's call rules); the config is the foundation loader's
        dict, treated as read-only here.
        """
        return self._config

    @property
    def workspace_provider(self) -> str:
        """The provider this workspace executes through (``demo`` in sample mode)."""
        return self._provider

    @property
    def sent(self) -> list[dict[str, Any]]:
        """Messages the stand-in mailbox has 'sent' (nothing leaves the machine).

        A real provider's client keeps no such list — its sends are real
        and are read back from the provider — so this is empty there.
        """
        return list(getattr(self._mailbox, "sent", []))

    # -- reading -----------------------------------------------------------

    def morning_brief(self) -> str:
        """The foundation's daily-loop brief, rendered as text (read-only).

        Real mode speaks the template's 8-section daily report
        (WP38): the foundation's own payload, enriched with the
        core-five facts (deadlines by name, the one thing, the
        knowledge line) and rendered by the foundation's own summary
        renderer — the same sections, in the same order, that the app
        home shows. Any failure in that composition falls back to the
        per-source briefing render, so a brief always reaches the call.
        """
        if self._real:
            from . import owner_brief

            if owner_brief.enabled():
                brief = self._owner_brief()
                return owner_brief.text(brief) if brief else owner_brief.UNAVAILABLE
            try:
                import chief_of_staff

                from . import core_five

                payload = chief_of_staff.build_daily_payload(
                    self._config, str(self._cfg_path)
                )
                core_five.enrich_payload(payload, self._config, self._root)
                return chief_of_staff.render_daily_summary(payload)
            except Exception:
                import briefing_renderer
                import daily_briefing

                briefing = daily_briefing.build_briefing(str(self._cfg_path))
                return briefing_renderer.render(briefing, "text")
        import demo_flow

        return demo_flow._briefing(self._cfg_path)

    def morning_brief_for_model(self) -> str:
        """The brief for the free-mode call model (WP57a).

        The full sentences without the greeting: the model greets the
        owner itself and must also say what waits for their yes and
        the one thing, which the scripted call adds on its own.
        Anything else (sample mode, the switch off) is morning_brief.
        """
        if self._real:
            from . import owner_brief

            if owner_brief.enabled():
                brief = self._owner_brief()
                return owner_brief.model_text(brief) if brief else owner_brief.UNAVAILABLE
        return self.morning_brief()

    def _owner_brief(self) -> dict[str, Any] | None:
        """Build and store the owner brief; None when it cannot be built.

        A failure says one plain sentence on the call: the engine
        report carries paths and raw provider errors, so it is never
        the fallback for the owner. Logged by type only.
        """
        from . import owner_brief

        try:
            brief = owner_brief.build_for_workspace(
                self._config, self._cfg_path, self._root
            )
        except Exception as exc:
            logging.getLogger("mwp_voice.owner_brief").warning(
                "owner brief: build failed (%s)", type(exc).__name__
            )
            return None
        try:
            owner_brief.write_today(self._root, brief)
        except Exception as exc:
            logging.getLogger("mwp_voice.owner_brief").warning(
                "owner brief: store failed (%s)", type(exc).__name__
            )
        return brief

    def queue_items(self) -> list[SpokenPreview]:
        """Review Queue items still waiting for the owner, oldest first."""
        import review_queue
        import state_db
        from action_risk import get_action_risk, get_risk_explanation

        from datetime import datetime, timezone as _tz

        from . import app_writes

        from . import calendar_invite, google_files

        now = datetime.now(_tz.utc)
        items: list[SpokenPreview] = []
        actions = state_db.list_pending_actions(
            self._config, state="requested", include_expired=False
        )
        for action in actions:
            fresh = state_db.get_pending_action(self._config, action["id"]) or action
            payload = fresh.get("payload") or {}
            action_type = str(fresh.get("type") or fresh.get("action_type") or "")
            item = review_queue._pending_action_to_item(fresh)
            risk_level = get_action_risk(action_type)
            calendar_extra: dict[str, Any] = {}
            if action_type == calendar_invite.CALENDAR_CREATE:
                tz = self.owner_timezone()
                calendar_extra = {
                    "kind": "calendar",
                    "calendar_readback": calendar_invite.readback(
                        payload, now, tz, self.calendar_vendor()
                    ),
                    "calendar": calendar_invite.card_fields(payload, tz),
                    "calendar_marks": tuple(calendar_invite.readback_marks(payload, tz)),
                }
            elif google_files.owns(action_type, payload):
                card = google_files.card_fields(action_type, payload)
                calendar_extra = {
                    "kind": card["kind"],
                    "file_readback": google_files.readback(action_type, payload),
                    "file_marks": google_files.readback_marks(action_type, payload),
                    "card": card,
                }
            elif app_writes.owns(action_type, payload):
                # WP79b: a change in a connected app, in its own words.
                card = app_writes.card_fields(action_type, payload)
                calendar_extra = {
                    "kind": "app",
                    "file_readback": app_writes.readback(action_type, payload),
                    "file_marks": app_writes.readback_marks(action_type, payload),
                    "card": card,
                }
            items.append(
                SpokenPreview(
                    action_id=str(fresh["id"]),
                    summary=str(fresh.get("summary") or item["summary"]),
                    what=review_queue._expected_effect(
                        action_type, str(fresh.get("target") or ""), payload
                    ),
                    why=str(item["why"]),
                    risk_level=risk_level,
                    risk_text=(
                        f"{risk_level} — {get_risk_explanation(action_type, risk_level)}"
                    ),
                    reversal=(
                        app_writes.undo_line(action_type, payload)
                        if app_writes.owns(action_type, payload)
                        else review_queue._reversal_hint(action_type)
                    ),
                    to=payload.get("to"),
                    subject=payload.get("subject"),
                    body=str(payload.get("body") or ""),
                    **calendar_extra,
                )
            )
        return items

    def queue_summary(self) -> dict[str, Any]:
        import state_db

        return state_db.get_pending_summary(self._config)

    def note_tool_request(self, tool: str, task: str, *, brief: bool = False) -> str:
        """WP63: the owner asked for a tool WorkPal is not connected to.

        Recorded on the audit trail, so the request is kept, never a
        flat no, and (WP64) put in the app as a card. Best-effort: a
        failed write never breaks the call. Returns "google" when the
        tool named is the owner's Google mail or calendar, which ARE
        connected (nothing is noted), else "noted".
        """
        from . import connect_cards

        if not brief and connect_cards.is_google(tool):
            return "google"
        # WP79c: ``brief`` — a morning-brief question no app could answer.
        connect_cards.add_notice(self._root, "tool", tool=tool, brief=brief)
        try:
            from workspace_audit import audit_workspace_action

            audit_workspace_action(
                self._config,
                "voice",
                "tool.requested",
                "voice",
                target=str(tool)[:80],
                status="noted",
                extra={"tool": str(tool)[:80], "task": str(task)[:300],
                       **({"brief": True} if brief else {})},
            )
        except Exception:  # noqa: BLE001 - noting never blocks the call
            logging.getLogger("mwp_voice.foundation_bridge").warning(
                "tool request not recorded", exc_info=True
            )
        return "noted"

    def support_told(self, label: str) -> bool:
        """WP64: has support been alerted that this connection needs renewing?"""
        try:
            from . import core_five

            return label in core_five.recorded_support_alerts(self._root)
        except Exception:  # noqa: BLE001 - unknown means "not told"
            return False

    def action_status(self, action_id: str) -> dict[str, str] | None:
        """WP63: an item's state, type and last error, for the live call."""
        import state_db

        action = state_db.get_pending_action(self._config, action_id)
        if action is None:
            return None
        status = {
            "state": str(action.get("state") or ""),
            "type": str(action.get("type") or action.get("action_type") or ""),
            "error": str(action.get("last_error") or ""),
        }
        if _needs_reconnect(status["error"]):
            from . import calendar_invite

            label = "calendar" if status["type"] == calendar_invite.CALENDAR_CREATE else "email"
            status["support_told"] = "yes" if self.support_told(label) else ""
        return status

    def action_state(self, action_id: str) -> str | None:
        import state_db

        action = state_db.get_pending_action(self._config, action_id)
        return None if action is None else str(action.get("state"))

    def risk_level(self, action_id: str) -> str | None:
        """The foundation's risk level for one action, or None if unknown.

        The PIN gate (pin_gate.py) treats ``high`` as critical: those
        are the actions whose execution reaches outside the business.
        """
        import state_db
        from action_risk import get_action_risk

        action = state_db.get_pending_action(self._config, action_id)
        if action is None:
            return None
        action_type = str(action.get("type") or action.get("action_type") or "")
        return get_action_risk(action_type)

    def make_pin_gate(self, stored_hash: str | None) -> Any:
        """A PIN gate wired to this workspace (WP22, WP40).

        The audit road is the bridge's own, as before. On a real
        workspace the gate also gets the workspace's attempt store
        (``pin_attempts.json`` beside ``state.db``: counts only, never
        digits), so failed attempts and holds persist across calls,
        and the account-wide failure store (``pin_account.json``:
        failure timestamps and the lock, never digits), so the
        WP40 account lock persists too. The workspace's own
        call_rules set the account limit, window and cooldown.
        On the throwaway sample workspace the gate stays in-memory,
        like everything else there.
        """
        from .pin_gate import (
            JsonFilePinAccountStore,
            JsonFilePinAttemptStore,
            PinGate,
        )

        store = (
            JsonFilePinAttemptStore(self._root / "pin_attempts.json")
            if self._real
            else None
        )
        account_store = (
            JsonFilePinAccountStore(self._root / "pin_account.json")
            if self._real
            else None
        )
        rules = self._call_rules()
        return PinGate(
            stored_hash,
            audit=self.note_pin_audit,
            store=store,
            account_store=account_store,
            account_limit=rules.pin_failure_limit,
            account_window=rules.pin_failure_window,
            account_cooldown=rules.pin_lockout_cooldown,
        )

    def _call_rules(self) -> Any:
        """The workspace's resolved call rules (WP27's resolution).

        The same section the scheduler driver reads — the
        ``call_rules`` section of the workspace config, with the
        morning time's ``delivery.briefing_time`` fallback — resolved
        here for the PIN gate's account-limit fields (WP40).
        """
        from .voice_config import resolve_call_rules

        config = self._config if isinstance(self._config, Mapping) else {}
        section = config.get("call_rules")
        delivery = config.get("delivery")
        briefing = (
            delivery.get("briefing_time") if isinstance(delivery, Mapping) else None
        )
        return resolve_call_rules(
            section if isinstance(section, Mapping) else None,
            briefing_time=briefing,
        )

    def note_pin_audit(self, action_id: str, status: str, detail: str = "") -> None:
        """Append one PIN-gate record to the foundation audit log.

        Same log, same shape as the action records state_db writes, so
        a PIN request, verification, failure, hold, or the
        not-configured path shows up in :meth:`audit_trail` alongside
        requested/approved/executed. Best-effort, like the foundation's
        own audit writes: a logging failure must never break a call.
        The detail carries counts and outcomes only — never digits.
        """
        import state_db

        try:
            from workspace_audit import audit_workspace_action

            action = state_db.get_pending_action(self._config, action_id) or {}
            audit_workspace_action(
                self._config,
                str(action.get("provider", "")),
                str(action.get("type") or action.get("action_type") or ""),
                "voice",
                target=str(action.get("target", "")),
                status=status,
                extra={"action_id": action_id, "detail": detail},
            )
        except Exception:
            pass

    def note_call_event(self, channel: str, reason: str) -> None:
        """Record how a call ended when WorkPal ended it (WP61).

        The quiet-call wrap-up lands here: the workspace's audit log
        gets a ``call.ended`` entry with the channel (phone, outbound,
        app) as the target and the reason as its status. Best-effort,
        like the other audit writes: logging never breaks a call.
        """
        try:
            from workspace_audit import audit_workspace_action

            audit_workspace_action(
                self._config,
                "voice",
                "call.ended",
                "voice",
                target=str(channel),
                status=str(reason),
                extra={"reason": str(reason)},
            )
        except Exception:
            pass

    def record_caller_note(self, text: str, caller: str | None = None) -> str:
        """Record a message left by an unverified caller (WP22).

        The note lands in the workspace's audit log — the record the
        owner already reads — under a fresh note id, with the caller's
        number as the target. Nothing else about the business is read
        or written. Returns the note id. Best-effort like the other
        audit writes: a logging failure must never break a call, but
        the id is returned either way.
        """
        import uuid

        note_id = f"note-{uuid.uuid4().hex[:12]}"
        try:
            from workspace_audit import audit_workspace_action

            audit_workspace_action(
                self._config,
                "voice",
                "caller.message",
                "voice",
                target=caller or "",
                status="message_left",
                extra={"note_id": note_id, "caller": caller or "", "message": text},
            )
        except Exception:
            pass
        return note_id

    def caller_notes(self) -> list[dict[str, Any]]:
        """Messages left by unverified callers, oldest first (WP22)."""
        log = self._root / ".audit" / "workspace.log"
        if not log.exists():
            return []
        notes = []
        for line in log.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            entry = json.loads(line)
            extra = entry.get("extra") or {}
            note_id = entry.get("note_id") or extra.get("note_id")
            if note_id and entry.get("status") == "message_left":
                notes.append(
                    {
                        "note_id": note_id,
                        "caller": entry.get("target") or extra.get("caller") or "",
                        "message": extra.get("message", ""),
                        "timestamp": entry.get("timestamp"),
                    }
                )
        return notes

    def audit_trail(self, action_id: str) -> list[dict[str, Any]]:
        """This action's entries from the foundation audit log, in order."""
        log = self._root / ".audit" / "workspace.log"
        if not log.exists():
            return []
        entries = []
        for line in log.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            entry = json.loads(line)
            if entry.get("action_id") == action_id:
                entries.append(entry)
        return entries

    # -- proposing (the agent side; sends nothing) -------------------------

    def seed_follow_up(self) -> dict[str, Any]:
        """Queue the sample follow-up proposal, as the demo's step 2 does."""
        import demo_flow
        import state_db

        deal = demo_flow._follow_up(self._root)
        subject = f"Following up: {deal['client_name']} proposal"
        return state_db.create_pending_action(
            self._config,
            "gmail.send",
            "demo",
            deal["contact_email"],
            {
                "to": deal["contact_email"],
                "subject": subject,
                "body": (
                    f"Hi {deal.get('contact_name', '')}, checking in on the "
                    "proposal. Happy to answer questions."
                ),
            },
            summary=f"Follow up with {deal['contact_name']} ({deal['client_name']})",
        )

    def propose_email(
        self, to: str, subject: str, body: str, summary: str | None = None
    ) -> dict[str, Any]:
        """Queue an email as a pending action in ``requested`` (sends nothing).

        The general form of :meth:`seed_follow_up`: the action waits in the
        Review Queue until the gateway signs a clear yes and :meth:`execute`
        runs it through the guarded path.
        """
        import state_db

        # The action type is the provider-neutral ``mail.send`` except
        # on the Google-shaped providers, whose queue history is
        # written in the legacy ``gmail.send`` spelling (an alias in
        # the capability matrix — the two gate and execute identically).
        action_type = (
            "gmail.send" if self._provider in ("google_api", "demo") else "mail.send"
        )
        return state_db.create_pending_action(
            self._config,
            action_type,
            self._provider,
            to,
            {"to": to, "subject": subject, "body": body},
            summary=summary or f"Send email to {to}: {subject}",
        )

    def action_problem(self, action_id: str) -> str | None:
        """WP60: why a queued action could never run, or None.

        Asked before approval, so an item that cannot be booked (a
        meeting-notes calendar item with no time) is refused without
        being approved or claimed.
        """
        import state_db

        from . import calendar_invite

        action = state_db.get_pending_action(self._config, action_id)
        if action is None:
            return None
        if str(action.get("type") or "") == calendar_invite.CALENDAR_CREATE:
            return calendar_invite.payload_problem(action.get("payload") or {})
        from . import google_files

        if google_files.owns(str(action.get("type") or ""), action.get("payload")):
            return google_files.payload_problem(
                str(action.get("type")), action.get("payload") or {}
            )
        from . import app_writes

        if str(action.get("type") or "") in app_writes.WRITE_TYPES:
            return app_writes.payload_problem(
                str(action.get("type")), action.get("payload") or {}
            )
        return None

    def calendar_vendor(self) -> str:
        """Who emails the invitations: Google, or Outlook on Microsoft 365."""
        return "Outlook" if self._provider == "m365" else "Google"

    def owner_addresses(self) -> list[str]:
        """The owner's own addresses, never offered as a guest match."""
        found: list[str] = []
        cfg = self._config if isinstance(self._config, Mapping) else {}
        for section, key in (("user", "email"), ("delivery", "email"), ("google", "delegate_email")):
            block = cfg.get(section)
            if isinstance(block, Mapping) and block.get(key):
                found.append(str(block[key]))
        identity = getattr(self._mailbox, "acting_identity", None)
        if identity is not None:
            try:
                mine = identity("mail")
            except Exception:  # noqa: BLE001
                mine = None
            if mine:
                found.append(str(mine))
        return [a.strip().lower() for a in found if "@" in a]

    def owner_timezone(self) -> Any:
        from . import owner_brief

        return owner_brief.owner_timezone(self._config)

    # -- WP71: which meetings WorkPal takes notes in -----------------------

    def upcoming_meetings(self, now: Any = None) -> list[dict[str, Any]]:
        """Today's and tomorrow's meetings with a join link, each with
        whether the notes bot will join and why. A read; nothing changes."""
        from datetime import datetime, timedelta, timezone

        from meeting_links import detect_meetings
        from providers.meeting_bot import join_decision, load_join_choices, load_meeting_scope

        now = now or datetime.now(timezone.utc)
        lister = getattr(self._mailbox, "calendar_list", None)
        if lister is None:
            return []
        try:
            events = lister(now.date().isoformat(), (now + timedelta(days=2)).date().isoformat())
        except Exception:  # noqa: BLE001 - a failed read is "none found"
            return []
        choices = load_join_choices(self._root)
        scope = load_meeting_scope(self._root)
        out = []
        for meeting in detect_meetings(events if isinstance(events, list) else []):
            end = str(meeting.get("end") or meeting.get("start") or "")
            try:
                ended = datetime.fromisoformat(end.replace("Z", "+00:00"))
                if ended.tzinfo is None:
                    ended = ended.replace(tzinfo=timezone.utc)
                if ended < now:
                    continue
            except ValueError:
                pass
            decision = join_decision(self._config, meeting, choices=choices, scope=scope)
            out.append({**meeting, "bot": decision})
        return sorted(out, key=lambda m: str(m.get("start") or ""))

    def bot_in_meeting(self, meeting_id: str) -> bool:
        """Is a notes bot already out for this meeting (joining or in it)?"""
        try:
            state = json.loads((self._root / "meetings" / ".bot-state.json").read_text(encoding="utf-8"))
        except Exception:
            return False
        entry = (state.get("meetings") or {}).get(str(meeting_id)) if isinstance(state, dict) else None
        return isinstance(entry, dict) and entry.get("status") in ("dispatched", "joining", "in_call")

    def choose_meeting_notes(self, meeting_id: str, choice: str, title: str = "",
                             about: str = "") -> None:
        from providers.meeting_bot import set_join_choice

        set_join_choice(self._root, meeting_id, choice, title=title, about=about)

    def find_guests(self, name: str, limit: int = 3) -> list[Any]:
        """WP60: people the owner has exchanged mail with, matching a
        spoken name — a READ through the owner's own mail search.

        Nothing is queued or sent. The caller reads the match back with
        its address spelled out, and the invite still needs a yes and
        the PIN. Two or more matches are returned for the owner to pick
        from; WorkPal never picks between them.
        """
        from . import calendar_invite

        query = calendar_invite.safe_query_name(name)
        if not query:
            return []
        search = getattr(self._mailbox, "mail_search", None)
        if search is None:
            return []
        try:
            messages = search(query, max_results=25) or []
        except Exception:  # noqa: BLE001 - a failed read is "no match"
            return []
        return calendar_invite.find_guests(
            query, messages, exclude=self.owner_addresses()
        )[:limit]

    # -- WP72: Docs, Sheets and Drive (reads free, writes queued) ---------

    def find_files(self, words: str, kind: str = "") -> str:
        """Search the owner's Drive by name. A read; nothing changes."""
        from . import google_files

        query = google_files.drive_query(words, kind)
        if query is None:
            return "Say a word from the file's name, and I'll look for it."
        search = getattr(self._mailbox, "files_search", None)
        if search is None:
            return "Drive isn't connected to WorkPal for this business."
        files = search(query, max_results=google_files.MAX_FOUND) or []
        problem = getattr(self._mailbox, "last_files_error", None)
        if not files and problem:
            return _files_problem(str(problem))
        return google_files.found_text(words, files)

    def files_supported(self) -> bool:
        """WP72: Drive, Sheets and Docs exist only on a Google workspace."""
        from . import google_files

        if self._provider == "m365":
            return False
        supports = getattr(self._mailbox, "supports", None)
        if supports is None or getattr(self._mailbox, "files_search", None) is None:
            return False
        try:
            return all(supports(t) for t in google_files.WRITE_TYPES)
        except Exception:  # noqa: BLE001 - unknown means no
            return False

    def _file_meta(self, file_id: str) -> dict[str, Any]:
        get = getattr(self._mailbox, "files_get", None)
        return (get(file_id) or {}) if get is not None else {}

    def read_sheet(self, file_id: str) -> str:
        from . import google_files

        if not google_files.file_id_ok(file_id):
            return "I haven't found that sheet yet. Tell me a word from its name."
        meta = self._file_meta(file_id)
        if str(meta.get("mimeType") or "") != google_files.SHEET_MIME:
            return "That file isn't a Google Sheet, or I can't open it."
        try:
            data = self._mailbox.sheets_read(file_id)
        except Exception as exc:  # noqa: BLE001 - said plainly, never raw
            return _files_problem(str(exc))
        return google_files.sheet_text(str(meta.get("name") or "untitled"), data)

    def read_doc(self, file_id: str) -> str:
        from . import google_files

        if not google_files.file_id_ok(file_id):
            return "I haven't found that doc yet. Tell me a word from its name."
        try:
            data = self._mailbox.docs_read(file_id)
        except Exception as exc:  # noqa: BLE001
            return _files_problem(str(exc))
        return google_files.doc_text(data)

    def propose_sheet_row(self, file_id: str, values: Any) -> dict[str, Any]:
        """Queue one row for a sheet (adds nothing until the owner's yes).

        Raises google_files.FileRefused with a sentence to say."""
        import state_db

        from . import google_files

        meta = self._file_meta(file_id) if google_files.file_id_ok(file_id) else {}
        plan = google_files.plan_sheet_row(file_id, meta, list(values or []))
        return state_db.create_pending_action(
            self._config, google_files.SHEETS_APPEND, self._provider,
            plan.spreadsheet_id, plan.payload(), summary=plan.summary(),
        )

    def propose_doc(self, title: str, body: str) -> dict[str, Any]:
        """Queue a new doc (creates nothing until the owner's yes)."""
        import state_db

        from . import google_files

        plan = google_files.plan_doc(title, body)
        return state_db.create_pending_action(
            self._config, google_files.DOCS_CREATE, self._provider,
            plan.title, plan.payload(), summary=plan.summary(),
        )

    # -- WP79b: changes in the owner's connected apps ---------------------

    def app_writes(self) -> tuple[str, ...]:
        """The app writes this business may be offered now (flag and connection)."""
        from . import app_writes

        return app_writes.offered(self._root)

    def app_kinds(self) -> dict[str, dict[str, Any]]:
        """WP79g-3: each kind of change for this business, by kind: its app,
        state ("on", "off", "not_ready", "paused"), and the week it is due."""
        from . import app_writes

        out: dict[str, dict[str, Any]] = {}
        for app, entries in app_writes.switches(self._root).items():
            for entry in entries:
                out[entry["kind"]] = dict(entry, app=app)
        return out

    def app_kind_waiting(self, kind: str) -> int | None:
        """How many items of this kind wait for a decision (None: unknown)."""
        from . import app_writes

        waiting = app_writes.waiting_of(self._config, kind)
        return None if waiting is None else len(waiting)

    def switch_app_kind(self, kind: str, on: bool, actor: str) -> dict[str, Any]:
        """WP79g-3: the owner's on/off for one kind, said on a call or typed
        in Slack. Raises app_writes.SwitchBlocked."""
        from . import app_writes

        return app_writes.switch_kind(self._root, self._config, kind, on, actor, via=actor)

    def _offer_or_refuse(self, action_type: str, sentence: str) -> None:
        """Raise WriteRefused unless this write can be offered here now. When
        WorkPal allows it but the owner switched it off in Settings (WP79g),
        say that, not "not here yet"."""
        from . import app_writes

        if app_writes.available(self._root, action_type):
            return
        if app_writes.owner_off(self._root, action_type):
            raise app_writes.WriteRefused(app_writes.OWNER_OFF)
        raise app_writes.WriteRefused(sentence)

    def _queue_app_write(self, action_type: str, payload: dict[str, Any]) -> dict[str, Any]:
        from . import app_writes
        import state_db

        plan = app_writes.planned(action_type, payload)
        return state_db.create_pending_action(
            self._config, plan.action_type, "connected_app", plan.target, plan.payload,
            summary=plan.summary,
        )

    def propose_outlook_draft(self, to: str, subject: str, body: str) -> dict[str, Any]:
        """Queue an Outlook draft (saves nothing until the owner's yes).

        Raises app_writes.WriteRefused with a sentence to say."""
        from . import app_writes

        self._offer_or_refuse(app_writes.OUTLOOK_DRAFT, "I can't save Outlook drafts here yet.")
        payload = app_writes.plan_outlook_draft(self._root, to, subject, body)
        return self._queue_app_write(app_writes.OUTLOOK_DRAFT, payload)

    def propose_deal_update(self, deal: str, stage: str = "", amount: str = "",
                            close_date: str = "") -> dict[str, Any]:
        """Queue a change to one open HubSpot deal, found by name in code."""
        from datetime import datetime

        from . import app_writes

        self._offer_or_refuse(app_writes.DEAL_UPDATE, "I can't change HubSpot deals here yet.")
        payload = app_writes.plan_deal_update(
            self._root, deal, stage=stage, amount=amount, close_date=close_date,
            today=datetime.now(self.owner_timezone()).date(),
        )
        return self._queue_app_write(app_writes.DEAL_UPDATE, payload)

    def revise_app_write(self, action_id: str, fields: Any) -> dict[str, Any]:
        """WP79b-3b: change a waiting app item before the yes, from the app.

        Plans the new item in code first (same reads and checks as a new
        proposal; nothing stored). Then cancels the old one only if it is
        still waiting, checked and set in one step, so an item approved
        meanwhile (on a call) is never cancelled. Then queues the new one,
        which needs its own read-back and yes. Nothing ever runs here.

        Returns {"status": "revised", "id"} or {"status": "not_found" |
        "not_waiting" | "lost", ...}. Raises app_writes.WriteRefused with a
        sentence to show when the change can't be planned (old item kept)."""
        from datetime import datetime

        import state_db

        from . import app_writes

        action = state_db.get_pending_action(self._config, action_id)
        if action is None:
            return {"status": "not_found"}
        action_type = str(action.get("type") or "")
        payload = action.get("payload") or {}
        if (action_type not in app_writes.REVISABLE or str(action.get("provider") or "")
                != "connected_app" or app_writes.payload_problem(action_type, payload)):
            raise app_writes.WriteRefused("this one can't be changed here. Reject it and ask "
                                          "again.")
        if action.get("state") != "requested":
            return {"status": "not_waiting", "state": action.get("state")}
        if state_db.check_expired(self._config, action_id):
            # An edit never gives a lapsed item a fresh life.
            return {"status": "not_waiting", "state": "expired"}
        if not app_writes.available(self._root, action_type):
            raise app_writes.WriteRefused("changes in that app are switched off right now")
        zone = self.owner_timezone()
        new_payload = app_writes.revise(self._root, action_type, payload, fields,
                                        today=datetime.now(zone).date(), tz=zone)
        if state_db.cancel_waiting_action(self._config, action_id,
                                          reason="changed in the app; replaced by a new item"
                                          ) is None:
            return {"status": "not_waiting", "state": self.action_state(action_id)}
        try:
            new = self._queue_app_write(action_type, new_payload)
        except Exception:  # noqa: BLE001 - the old one is gone; say so plainly
            logging.getLogger("mwp_voice.foundation_bridge").exception(
                "revise: queueing the changed item failed")
            new = None
        if not new:
            return {"status": "lost"}
        state_db.audit_revision(self._config, new, action_id)
        return {"status": "revised", "id": str(new["id"])}

    def app_edit_options(self, action_id: str) -> dict[str, Any]:
        """WP79d-1b-2: the Edit form's pick lists for a waiting app item, read
        fresh from the app. Read only. {"status": "not_found" | "not_waiting"}
        or {"status": "ok", "options": {...}}; raises app_writes.WriteRefused."""
        import state_db

        from . import app_writes

        action = state_db.get_pending_action(self._config, action_id)
        if action is None:
            return {"status": "not_found"}
        action_type = str(action.get("type") or "")
        payload = action.get("payload") or {}
        if (action_type not in app_writes.REVISABLE or str(action.get("provider") or "")
                != "connected_app" or app_writes.payload_problem(action_type, payload)):
            raise app_writes.WriteRefused("this one can't be changed here")
        state = self.action_state(action_id)
        if state != "requested":
            return {"status": "not_waiting", "state": str(state or "")}
        if state_db.check_expired(self._config, action_id):
            return {"status": "not_waiting", "state": "expired"}
        if not app_writes.available(self._root, action_type):
            raise app_writes.WriteRefused("changes in that app are switched off right now")
        return {"status": "ok",
                "options": app_writes.edit_options(self._root, action_type, payload)}

    def _hubspot_record(self, action_type: str, plan: Any, *args: Any, **kwargs: Any
                        ) -> dict[str, Any]:
        from . import app_writes

        self._offer_or_refuse(action_type, "I can't add records to HubSpot here yet.")
        return self._queue_app_write(action_type, plan(self._root, *args, **kwargs))

    def propose_deal_note(self, deal: str, note: str) -> dict[str, Any]:
        """WP79b-2: queue a note on one open HubSpot deal, found by name in code."""
        from . import app_writes

        return self._hubspot_record(app_writes.NOTE, app_writes.plan_note, deal, note)

    def propose_deal_task(self, deal: str, task: str, due_date: str) -> dict[str, Any]:
        """WP79b-2: queue a follow-up task on one open HubSpot deal."""
        from datetime import datetime

        from . import app_writes

        zone = self.owner_timezone()
        return self._hubspot_record(app_writes.TASK, app_writes.plan_task, deal, task, due_date,
                                    today=datetime.now(zone).date(), tz=zone)

    def propose_new_contact(self, name: str, email: str, company: str = "",
                            phone: str = "") -> dict[str, Any]:
        """WP79b-2: queue a new HubSpot contact (refused if that email is there)."""
        from . import app_writes

        return self._hubspot_record(app_writes.NEW_CONTACT, app_writes.plan_contact, name, email,
                                    company, phone)

    def propose_new_deal(self, name: str, amount: str = "", close_date: str = "",
                         stage: str = "") -> dict[str, Any]:
        """WP79b-2: queue a new HubSpot deal, on a stage from the owner's own pipelines."""
        from datetime import datetime

        from . import app_writes

        return self._hubspot_record(app_writes.NEW_DEAL, app_writes.plan_new_deal, name,
                                    amount=amount, close_date=close_date, stage=stage,
                                    today=datetime.now(self.owner_timezone()).date())

    def propose_invoice_send(self, customer: str, number: str = "") -> dict[str, Any]:
        """Queue QuickBooks emailing one unpaid invoice to the customer again."""
        from . import app_writes

        self._offer_or_refuse(app_writes.SEND_INVOICE, "I can't send QuickBooks invoices here yet.")
        payload = app_writes.plan_invoice_send(self._root, customer, number)
        return self._queue_app_write(app_writes.SEND_INVOICE, payload)

    def _billing_saves(self, source_action_id: str) -> list[dict[str, Any]]:
        """Every billing-email item already made from this invoice email."""
        import state_db

        from . import app_writes

        return [a for a in state_db.list_pending_actions(self._config)
                if str(a.get("type") or "") == app_writes.BILLING_EMAIL
                and str((a.get("payload") or {}).get("source_action_id") or "")
                == source_action_id
                and str(a.get("state") or "") not in ("rejected", "dismissed", "cancelled",
                                                       "expired")]

    def billing_offer(self, action_id: str) -> bool:
        """WP79d-1d: should "save this as their billing email?" be offered
        after this action? Only for an invoice email that went to a typed
        address, once, and only where the change can run. Read only."""
        import state_db

        from . import app_writes

        try:
            if not app_writes.available(self._root, app_writes.BILLING_EMAIL):
                return False
            source = state_db.get_pending_action(self._config, action_id)
            if app_writes.billing_source_problem(source) is not None:
                return False
            return not self._billing_saves(action_id)
        except Exception:   # noqa: BLE001 - the invoice already went; never fail it here
            logging.getLogger("mwp_voice.foundation_bridge").warning(
                "billing offer check failed for %s", action_id)
            return False

    def propose_billing_email(self, action_id: str) -> dict[str, Any]:
        """WP79d-1d: queue saving the typed address an invoice email went to
        as that customer's email in QuickBooks. Its own read-back and yes
        (with the PIN); skipped, the record stays as it is."""
        import state_db

        from . import app_writes

        self._offer_or_refuse(app_writes.BILLING_EMAIL, "I can't change QuickBooks customers here yet.")
        source = state_db.get_pending_action(self._config, str(action_id or "").strip())
        problem = app_writes.billing_source_problem(source)
        if problem is not None:
            raise app_writes.WriteRefused(problem)
        payload = app_writes.plan_billing_email(self._root, source)
        with _BILLING_LOCK:
            # code review: the "already queued?" check and the queueing are
            # one step, so two taps can't queue two changes.
            if self._billing_saves(str(source["id"])):
                raise app_writes.WriteRefused("that change is already waiting for your approval, "
                                              "or done.")
            return self._queue_app_write(app_writes.BILLING_EMAIL, payload)

    def _quickbooks_record(self, action_type: str, plan: Any, *args: Any, **kwargs: Any
                           ) -> dict[str, Any]:
        from datetime import datetime

        from . import app_writes

        self._offer_or_refuse(action_type, "I can't add records to QuickBooks here yet.")
        today = datetime.now(self.owner_timezone()).date()
        return self._queue_app_write(action_type, plan(self._root, *args, today=today, **kwargs))

    def propose_invoice(self, customer: str, amount: str, due_date: str,
                        description: str = "", item: str = "", note: str = "",
                        more_lines: Any = None) -> dict[str, Any]:
        """WP79d-1a: queue a new QuickBooks invoice (sends nothing). WP79d-1c-2a:
        ``more_lines``, one "amount | item | what it's for" per extra line."""
        from . import app_writes

        return self._quickbooks_record(app_writes.NEW_INVOICE, app_writes.plan_invoice_create,
                                       customer, amount, due_date, description=description,
                                       item=item, memo=note, more_lines=more_lines)

    def propose_customer(self, name: str, email: str = "", company: str = "",
                         phone: str = "") -> dict[str, Any]:
        """WP79d-1b: queue a new QuickBooks customer (reaches nobody)."""
        from . import app_writes

        return self._quickbooks_record(app_writes.NEW_CUSTOMER, app_writes.plan_customer,
                                       name, email, company, phone)

    def propose_invoice_message(self, customer: str, message: str,
                                invoice_number: str = "") -> dict[str, Any]:
        """WP79d-1c-3a: queue the owner's message on one unpaid QuickBooks
        invoice, the one the customer sees on it. Emails nothing."""
        from . import app_writes

        self._offer_or_refuse(app_writes.INVOICE_MESSAGE,
                              "I can't put messages on QuickBooks invoices here yet.")
        payload = app_writes.plan_invoice_message(self._root, customer, invoice_number, message)
        return self._queue_app_write(app_writes.INVOICE_MESSAGE, payload)

    def propose_booking_cancel(self, guest: str = "", day: str = "", time: str = "",
                               reason: str = "") -> dict[str, Any]:
        """WP79d-2b-1: queue cancelling one upcoming Calendly booking, found in
        code. Cancels nothing until the owner's yes and PIN."""
        from datetime import datetime

        from . import app_writes

        self._offer_or_refuse(app_writes.CANCEL, "I can't cancel Calendly bookings here yet.")
        zone = self.owner_timezone()
        payload = app_writes.plan_booking_cancel(
            self._root, guest, day, time, reason, now=datetime.now(zone),
            tz=getattr(zone, "key", None) or str(zone))
        return self._queue_app_write(app_writes.CANCEL, payload)

    def gmail_sender(self) -> str | None:
        """WP79d-2b-2: the address a booking-link email goes from, "" when it
        can't be known, or None when the owner's main mailbox isn't Gmail
        (it is never sent from anywhere else)."""
        if not (self._provider == "google_api" or (not self._real and self._provider == "demo")):
            return None
        identity = getattr(self._mailbox, "acting_identity", None)
        try:
            mine = identity("mail") if callable(identity) else None
        except Exception:  # noqa: BLE001 - the config's address, and the claim checks it
            logging.getLogger("mwp_voice.foundation_bridge").warning(
                "gmail sender: acting identity unreadable")
            mine = None
        if not mine:
            cfg = self._config if isinstance(self._config, Mapping) else {}
            for section, key in (("accounts", "mail"), ("google", "delegate_email"),
                                 ("user", "email")):
                block = cfg.get(section)
                if isinstance(block, Mapping) and block.get(key):
                    mine = str(block[key])
                    break
        return str(mine or "").strip()

    def propose_booking_link(self, event_type: str = "", to: str = "", note: str = "",
                             name: str = "", *, source_action_id: str = "") -> dict[str, Any]:
        """WP79d-2b-2: queue emailing one person a one-time link to book one
        of the owner's Calendly events, from the owner's Gmail. Makes and
        sends nothing until the owner's yes and PIN."""
        from . import app_writes
        from .owner_brief import owner_first_name

        self._offer_or_refuse(app_writes.LINK_EMAIL, "I can't email Calendly links here yet.")
        sender = self.gmail_sender()
        if sender is None:
            raise app_writes.WriteRefused("I can only send booking links from Gmail for now, "
                                          "and your main email isn't Gmail.")
        payload = app_writes.plan_booking_link(
            self._root, event_type, to, note, name, sender=sender,
            owner=owner_first_name(self._config), source_action_id=source_action_id)
        return self._queue_app_write(app_writes.LINK_EMAIL, payload)

    def _relinks(self, source_action_id: str) -> list[dict[str, Any]]:
        """Every new-link item already made after this cancel."""
        import state_db

        from . import app_writes

        return [a for a in state_db.list_pending_actions(self._config)
                if str(a.get("type") or "") == app_writes.LINK_EMAIL
                and str((a.get("payload") or {}).get("source_action_id") or "")
                == source_action_id
                and str(a.get("state") or "") not in ("rejected", "dismissed", "cancelled",
                                                       "expired")]

    def relink_offer(self, action_id: str) -> bool:
        """WP79d-2b-2: should "email them a link to book a new time?" be
        offered after this action? Only after a cancel that went through,
        once, and only where a link can be sent. Read only."""
        import state_db

        from . import app_writes

        try:
            if (not app_writes.available(self._root, app_writes.LINK_EMAIL)
                    or self.gmail_sender() is None):
                return False
            source = state_db.get_pending_action(self._config, action_id)
            if app_writes.relink_source_problem(source) is not None:
                return False
            return not self._relinks(action_id)
        except Exception:   # noqa: BLE001 - the cancel already went; never fail it here
            logging.getLogger("mwp_voice.foundation_bridge").warning(
                "relink offer check failed for %s", action_id)
            return False

    def propose_new_booking_link(self, action_id: str, note: str = "") -> dict[str, Any]:
        """WP79d-2b-2: after a cancel, queue emailing that guest a link to book
        the same kind of booking again. Its own read-back, yes and PIN."""
        import state_db

        from . import app_writes

        self._offer_or_refuse(app_writes.LINK_EMAIL, "I can't email Calendly links here yet.")
        source_id = str(action_id or "").strip()
        source = state_db.get_pending_action(self._config, source_id)
        problem = app_writes.relink_source_problem(source)
        if problem is not None:
            raise app_writes.WriteRefused(problem)
        cancelled = source["payload"]
        with _RELINK_LOCK:
            if self._relinks(source_id):
                # Any earlier one counts, failed included: it may have gone.
                raise app_writes.WriteRefused(
                    f"I already set up a new link for {cancelled['guest'] or cancelled['guest_email']} "
                    "after that cancel. Check your queue and Sent in your Gmail.")
            return self.propose_booking_link(cancelled["kind"], cancelled["guest_email"], note,
                                             cancelled["guest"], source_action_id=source_id)

    def propose_payment(self, customer: str, amount: str, invoice_number: str = "",
                        paid_on: str = "", method: str = "") -> dict[str, Any]:
        """WP79d-1a: queue a payment on one unpaid QuickBooks invoice (no charge).
        WP79d-1c: or over several of one customer's ("1050 and 1051"), oldest due first."""
        from . import app_writes

        return self._quickbooks_record(app_writes.PAYMENT, app_writes.plan_payment, customer,
                                       amount, invoice_number, paid_on, method)

    def propose_calendar_invite(
        self,
        title: str,
        start: str,
        end: str | None = None,
        minutes: int | None = None,
        guests: Any = (),
        location: str = "",
        description: str = "",
        now: Any = None,
    ) -> dict[str, Any]:
        """WP60: queue a calendar invite in ``requested`` (books nothing).

        Raises :class:`calendar_invite.InviteRefused` with a sentence the
        call can speak when the proposal cannot be queued.
        """
        from datetime import datetime, timezone as _tz

        import state_db

        from . import calendar_invite

        plan = calendar_invite.plan_invite(
            title=title,
            start=start,
            end=end,
            minutes=minutes,
            guests=guests or (),
            location=location,
            description=description,
            tz=self.owner_timezone(),
            now=now or datetime.now(_tz.utc),
            vendor=self.calendar_vendor(),
            # Only the Google path can attach a Meet link.
            video=self.calendar_vendor() == "Google",
        )
        return state_db.create_pending_action(
            self._config,
            calendar_invite.CALENDAR_CREATE,
            self._provider,
            plan.title,
            plan.payload(),
            summary=plan.summary(),
        )

    # -- acting (only ever on gateway-approved actions) --------------------

    def _note_connection_problem(self, label: str) -> None:
        """Add one reconnect problem to the health record, keeping the rest."""
        try:
            from . import core_five, owner_brief

            current = (core_five.read_connection_health(self._root) or {}).get(
                "problems"
            ) or {}
            status_of = {core_five.RECONNECT: "unavailable", core_five.RETRY: "failed"}
            sources: dict[str, Any] = {}
            for source, name in (("gmail", "email"), ("calendar", "calendar")):
                problem = core_five.RECONNECT if name == label else current.get(name)
                if problem in status_of:
                    sources[source] = {"status": status_of[problem]}
            owner_brief.record_read_health(
                self._root, {"sources": sources}, datetime.now(timezone.utc), self._config
            )
        except Exception:  # noqa: BLE001 - the record never blocks the answer
            logging.getLogger("mwp_voice.foundation_bridge").warning(
                "execute: connection health not recorded", exc_info=True
            )

    def execute(self, action_id: str) -> ExecutionOutcome:
        """Run one approved action through the foundation's guarded path."""
        import state_db
        from action_execution import run_approved

        action = state_db.get_pending_action(self._config, action_id)
        if action is None:
            return ExecutionOutcome(False, "missing", f"No such action: {action_id}")
        if action.get("state") != "approved":
            return ExecutionOutcome(
                False,
                "not_approved",
                f"Action is {action.get('state')!r}; only an approved action can run.",
            )
        from . import app_writes

        from . import calendar_invite, google_files

        action_type = str(action.get("type") or action.get("action_type") or "")
        payload = action.get("payload") or {}
        if action_type in ("gmail.send", "mail.send"):
            call = lambda client, a: client.mail_send(  # noqa: E731
                **{k: a["payload"][k] for k in ("to", "subject", "body")}
            )
        elif action_type == calendar_invite.CALENDAR_CREATE:
            # Checked BEFORE anything is claimed: an item queued with no
            # time (older meeting-notes proposals) never reaches Google.
            problem = calendar_invite.payload_problem(payload)
            if problem is not None:
                return ExecutionOutcome(
                    False,
                    "invalid",
                    f"This calendar item can't be booked because {problem}. "
                    "Nothing was booked or sent. Cancel it and ask me to set "
                    "it up again.",
                )
            call = _calendar_call
        elif google_files.owns(action_type, payload):
            problem = google_files.payload_problem(action_type, payload)
            if problem is not None:
                return ExecutionOutcome(
                    False, "invalid",
                    f"This can't run because {problem}. Nothing was changed. "
                    "Cancel it and ask me to set it up again.",
                )
            call = google_files.provider_call
        elif action_type == app_writes.LINK_EMAIL:
            return self._run_link_email(action)
        elif action_type in app_writes.WRITE_TYPES:
            # WP79b: checked against the app again BEFORE anything is
            # claimed: same connection, same deal values, invoice still
            # unpaid and to the same address. Otherwise nothing runs.
            writer = app_writes.AppWriter(self._root, self._config)
            problem = writer.check(action)
            if problem is not None:
                return ExecutionOutcome(
                    False, "invalid",
                    f"{problem} {app_writes.nothing_line(action_type)}",
                )
            result = run_approved(self._config, action, writer, writer.call,
                                  check_capability=False)
            if result.ok:
                made = (result.result or {}).get("data") or {}
                line = app_writes.done_line(action_type, payload, made)
                if self.billing_offer(action_id):
                    # WP79d-1d: offered once, in words; nothing is queued unasked.
                    line += app_writes.billing_offer_line(payload)
                elif action_type == app_writes.CANCEL and self.relink_offer(action_id):
                    # WP79d-2b-2: the same, after a cancel: a new link, its own yes.
                    line += app_writes.relink_offer_line(payload)
                return ExecutionOutcome(
                    True, "executed", line, made.get("id") or None,
                )
            if isinstance(result.result, dict) and result.result.get("duplicate"):
                # WP79d-1b: QuickBooks itself refused the name; nothing was made.
                return ExecutionOutcome(False, result.stage,
                                        app_writes.duplicate_line(payload))
            if result.stage in ("call", "provider"):
                # The app may have been reached: never "nothing changed".
                made = isinstance(result.result, dict) and bool(result.result.get("created"))
                return ExecutionOutcome(
                    False, result.stage,
                    app_writes.unconfirmed_line(action_type, payload, created=made))
            return ExecutionOutcome(
                False, result.stage,
                f"It didn't go through. {app_writes.nothing_line(action_type)}",
            )
        else:
            # Never claimed: the action stays approved, untouched.
            return ExecutionOutcome(
                False,
                "unsupported",
                f"WorkPal can't run a {action_type or 'blank'} action from "
                "here yet. Nothing was done.",
            )
        result = run_approved(self._config, action, self._mailbox, call)
        if not result.ok:
            stage = str(result.stage)
            is_cal = action_type == calendar_invite.CALENDAR_CREATE
            if action_type in google_files.WRITE_TYPES and _needs_reconnect(
                str(result.error or "")
            ):
                # Never recorded as email: Gmail may be fine. Support is
                # not alerted for Drive, so the owner is told how to ask.
                return ExecutionOutcome(
                    False,
                    "reconnect",
                    "It didn't go through: your Google connection needs "
                    "reconnecting. Nothing was changed. " + reconnect_help(False),
                    support_told=False,
                )
            if _needs_reconnect(str(result.error or "")):
                # WP63: the connection could not even be used (an
                # expired token that could not be refreshed), so it did
                # not go through. Say that, say what to do, and put it
                # on the health record the app reads.
                from . import connect_cards

                label = "calendar" if is_cal else "email"
                self._note_connection_problem(label)
                told = self.support_told(label)
                # WP64: the same news as a card in the app, in the moment.
                connect_cards.add_notice(
                    self._root, "reconnect", what=label, support_told=told
                )
                # WP64: the owner cannot reconnect Google from the app;
                # support renews it. Say which of the two is true now.
                return ExecutionOutcome(
                    False,
                    "reconnect",
                    "It didn't go through: your Google connection needs "
                    "reconnecting. Nothing was "
                    + ("booked" if is_cal else "sent")
                    + ". "
                    + reconnect_help(told),
                    support_told=told,
                )
            if action_type in google_files.WRITE_TYPES and stage in ("call", "provider"):
                # Google may have been reached: never "nothing changed".
                where = (
                    f"your '{payload.get('title')}' sheet"
                    if action_type == google_files.SHEETS_APPEND
                    else "your Drive"
                )
                return ExecutionOutcome(
                    False,
                    stage,
                    f"I couldn't confirm that went through. Please check {where} "
                    "first, so we don't add it twice.",
                )
            if (
                action_type == calendar_invite.CALENDAR_CREATE
                and stage in ("call", "provider")
            ):
                # Google may have been reached: the honest line is that
                # we could not confirm it, never "nothing was sent".
                return ExecutionOutcome(
                    False,
                    stage,
                    "I couldn't confirm that went through. Please check your "
                    "calendar before asking me again.",
                )
            return ExecutionOutcome(False, stage, str(result.error))
        data = (result.result or {}).get("data") or {}
        if action_type == calendar_invite.CALENDAR_CREATE:
            guests = [
                str(g.get("name") or g.get("address") or "")
                for g in payload.get("guests") or []
                if isinstance(g, dict)
            ] or [str(a) for a in payload.get("attendees") or []]
            message = "Done. It's on your calendar"
            if guests:
                vendor = str(payload.get("vendor") or self.calendar_vendor())
                message += f", and {vendor} sent " + _join_names(guests) + " the invite"
            return ExecutionOutcome(True, "executed", message + ".", data.get("id"))
        if action_type == google_files.SHEETS_APPEND:
            return ExecutionOutcome(
                True, "executed",
                f"Done. The row is in your '{payload.get('title')}' sheet.",
                data.get("updated_range") or None,
            )
        if action_type == google_files.DOCS_CREATE:
            return ExecutionOutcome(
                True, "executed",
                f"Done. Your new doc '{payload.get('title')}' is in your Drive.",
                data.get("id") or None,
            )
        return ExecutionOutcome(
            True, "executed", "Sent through the guarded path.", data.get("message_id")
        )

    def _run_link_email(self, action: Mapping[str, Any]) -> ExecutionOutcome:
        """WP79d-2b-2: one approval, two writes, in order: Calendly makes the
        one-time link, then the owner's Gmail sends it to the approved address
        only (workspace_guardrails' _GRANT_STEPS holds both to that). Run with
        the mailbox as the client, so the claim checks the Gmail account."""
        from action_execution import run_approved

        from . import app_writes

        payload = action.get("payload") or {}
        writer = app_writes.AppWriter(self._root, self._config)
        # Checked BEFORE anything is claimed: same connection, the event
        # still on and one-to-one, and the mailbox still Gmail.
        problem = writer.check(action)
        if problem is None and self.gmail_sender() is None:
            problem = "Your main email isn't Gmail any more."
        if problem is None:
            # The mailbox's own capability is for the send, not the Calendly
            # type, so it is checked here, by name, instead of in run_approved.
            from workspace_capabilities import require_capability

            if require_capability(self._mailbox, "gmail.send", target=str(payload.get("to") or "")):
                problem = "Your Gmail can't send this here."
        if problem is not None:
            return ExecutionOutcome(False, "invalid",
                                    f"{problem} {app_writes.nothing_line(app_writes.LINK_EMAIL)}")
        made: dict[str, bool] = {}

        def call(client: Any, a: Mapping[str, Any]) -> dict[str, Any]:
            from payload_policy import check_payload
            from workspace_guardrails import grant_refused

            p = a["payload"]
            url = writer.make_link(a)   # NotAttempted: nothing anywhere
            made["link"] = True
            try:
                body = app_writes.filled_body(p, url)
            except ValueError:
                return {"success": False, "error": "link made; no place for it in the email",
                        "link_made": True, "sent": False}
            refusal = check_payload(self._config, "gmail.send",
                                    {"to": p["to"], "subject": p["subject"], "body": body})
            if refusal:
                return {"success": False, "error": f"link made; email refused ({refusal})",
                        "link_made": True, "sent": False}
            sent = client.mail_send(to=p["to"], subject=p["subject"], body=body)
            if isinstance(sent, dict) and sent.get("success", True) and not sent.get("error"):
                data = sent.get("data") if isinstance(sent.get("data"), dict) else sent
                return {"success": True, "data": {"sent": True, "link_made": True,
                                                  "message_id": data.get("message_id")
                                                  or data.get("id")}}
            error = str((sent or {}).get("error") if isinstance(sent, dict) else sent)[:200]
            if grant_refused("gmail.send"):
                return {"success": False, "error": "link made; the email was refused before sending",
                        "link_made": True, "sent": False}
            if _needs_reconnect(error):
                return {"success": False, "error": f"link made; email not sent ({error})",
                        "link_made": True, "sent": False, "reconnect": True}
            return {"success": False, "error": f"link made; email unconfirmed ({error})",
                    "link_made": True, "unconfirmed": True}

        result = run_approved(self._config, action, self._mailbox, call, check_capability=False)
        if result.ok:
            data = (result.result or {}).get("data") or {}
            return ExecutionOutcome(True, "executed",
                                    app_writes.done_line(app_writes.LINK_EMAIL, payload),
                                    data.get("message_id") or None)
        out = result.result if isinstance(result.result, dict) else {}
        if out.get("reconnect"):
            self._note_connection_problem("email")
            told = self.support_told("email")
            return ExecutionOutcome(
                False, "reconnect",
                app_writes.link_not_sent_line(payload) + " Your Google connection needs "
                "reconnecting. " + reconnect_help(told), support_told=told)
        if out.get("link_made") and out.get("sent") is False:
            return ExecutionOutcome(False, result.stage, app_writes.link_not_sent_line(payload))
        if result.stage in ("call", "provider"):
            # Calendly or Gmail may have been reached: never "nothing happened".
            return ExecutionOutcome(False, result.stage, app_writes.unconfirmed_line(
                app_writes.LINK_EMAIL, payload, created=bool(made.get("link"))))
        if result.stage == "refused" and str(result.error or "") in (
                "key_refused", "usage_limit", "not_active"):
            return ExecutionOutcome(False, result.stage, app_writes.link_not_made_line(payload))
        return ExecutionOutcome(False, result.stage,
                                f"It didn't go through. {app_writes.nothing_line(app_writes.LINK_EMAIL)}")

    def cancel(self, action_id: str, reason: str = "cancelled by owner on voice call") -> bool:
        """Cancel a still-pending action. Cancelled work can never execute."""
        import state_db

        if self.action_state(action_id) not in ("requested", "approved"):
            return False
        cancelled = state_db.cancel_pending_action(self._config, action_id, reason=reason)
        return bool(cancelled) and self.action_state(action_id) == "cancelled"
