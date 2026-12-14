#!/usr/bin/env python3
"""Safe action guardrails for workspace write operations.

Provides:
- is_write_action(action) → bool
- requires_confirmation(action) → bool
- confirm_action(action, **details) → bool (checks env for auto-approve)
- ActionResult dataclass for standardized return objects

Environment:
- CHIEF_OF_STAFF_AUTO_APPROVE=1  → skip confirmation prompts (CI/automation)
- CHIEF_OF_STAFF_AUDIT_STRICT=pipeline,invoices  → fail on audit errors for those skills
"""
from __future__ import annotations

import contextlib
import contextvars
import functools
import inspect
import os
import sys
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

# Actions that modify external state (Gmail, Calendar, Drive).
# Legacy gmail.*/drive.* ids are used by the Google/Microsoft providers;
# neutral mail.*/files.* ids are used by newer providers (m365). Semantics mirror
# each other exactly (e.g. mail.send gates like gmail.send).
#
# Both spellings MUST appear here. @guarded methods on the providers emit the
# legacy ids (gmail.archive, gmail.trash, drive.trash, …); m365 emits the
# neutral ids. confirm_action() is default-deny: anything not in READ_ACTIONS
# or WRITE_ACTIONS is blocked, so omitting a mutation id is a bypass.
WRITE_ACTIONS: frozenset[str] = frozenset({
    "gmail.draft",
    "gmail.send",
    "mail.draft",
    "mail.send",
    "calendar.create",
    "calendar.update",
    "calendar.delete",
    "calendar.cancel",   # m365 gates here; google uses it too (approval-queue gated)
    "calendar.uncancel",
    "drive.upload",
    "drive.download",
    "drive.delete",
    "files.delete",
    "files.upload",
    "files.download",
    "files.trash",       # m365 OneDrive recycle-bin (reversible)
    "files.untrash",     # restore from Drive trash / OneDrive recycle bin
    "drive.trash",
    "drive.untrash",
    "contacts.create",
    "contacts.update",
    "contacts.delete",
    # WP33 writes (google_api provider; see SAFE_WRITE_ACTIONS for why
    # they are approval-gated, not destructive-gated).
    "sheets.append",
    "docs.create",
    # WP35 write (slack provider): a channel/DM post — see
    # DESTRUCTIVE_ACTIONS for why it gates like mail.send.
    "slack.post",
    "mail.archive",      # m365 move -> Archive (reversible)
    "mail.unarchive",    # m365 move -> Inbox
    "mail.trash",        # m365 move -> Deleted Items (30-day recoverable)
    "mail.untrash",      # m365 move -> Inbox
    "mail.move",         # move to an arbitrary folder id / well-known name
    "mail.tag",          # m365 append Outlook category (trivially undoable)
    "mail.create_tag",   # m365 create Outlook master category
    "gmail.archive",
    "gmail.unarchive",
    "gmail.trash",
    "gmail.untrash",
    "gmail.label",
    "gmail.create_label",
    # WP79b: changes in the owner's connected apps (app writes),
    # run only inside an approved action's grant.
    "outlook.draft",
    "hubspot.deal_update",
    "quickbooks.send_invoice",
    # WP79b-2: new records in HubSpot (create only, destroy nothing).
    "hubspot.note",
    "hubspot.task",
    "hubspot.contact_create",
    "hubspot.deal_create",
    # WP79d-1a: QuickBooks records.
    "quickbooks.create_invoice",
    "quickbooks.record_payment",
    "quickbooks.customer_create",   # WP79d-1b
    "quickbooks.customer_email",    # WP79d-1d: its own approval, with the PIN
    "quickbooks.invoice_message",   # WP79d-1c-3a: its own approval, with the PIN
    "calendly.cancel",              # WP79d-2b-1: its own approval, with the PIN
    "calendly.link_email",          # WP79d-2b-2: make the link, then one Gmail send
})

# Explicit allowlist of read-only action IDs. confirm_action() permits these
# without a gate. Unknown IDs are denied (not treated as reads).
READ_ACTIONS: frozenset[str] = frozenset({
    "gmail.search",
    "gmail.read",
    "gmail.list",
    "mail.list",
    "gmail.labels.list",
    "calendar.list",
    "calendar.get",
    "calendar.search",
    "calendar.list_reminders",
    "drive.search",
    "drive.list",
    "drive.read",
    "mail.search",
    "mail.read",
    "mail.list_folders",
    "mail.list_tags",
    "files.search",
    "files.list",
    "files.read",
    "contacts.list",
    # WP33 reads.
    "files.get",
    "contacts.search",
    "sheets.read",
    "docs.read",
    # WP35 reads (slack provider).
    "slack.list",
    "slack.history",
    "slack.search",
    # NOTE: "unknown" is intentionally NOT in READ_ACTIONS. Unknown action
    # IDs must be denied by default-deny, not allowed as reads. Event
    # classification's "unknown" category is separate from executable
    # action IDs and must not bypass the guardrail.
})

# Actions that are destructive and should always require explicit confirmation
DESTRUCTIVE_ACTIONS: frozenset[str] = frozenset({
    "gmail.send",
    "mail.send",
    # WP35: a Slack post reaches other people and cannot be reliably
    # unsent — calibrated exactly like mail.send, so AUTO_APPROVE alone
    # cannot run it; the approved-execute path sets the dual gate.
    "slack.post",
    "calendar.delete",
    "drive.delete",
    "files.delete",
    "contacts.delete",   # permanent People API deleteContact — no trash step
    "contacts.update",   # overwrites supplied fields; no prior-value record to undo from
    # WP79b: a deal change overwrites values (the card keeps the old
    # ones, but nothing restores them on its own), and QuickBooks
    # emailing an invoice reaches the customer, like mail.send.
    "hubspot.deal_update",
    "quickbooks.send_invoice",
    # WP79d-1a: a payment changes what the customer owes in the books.
    "quickbooks.record_payment",
    # WP79d-1d: overwrites the customer's email; nothing restores it on its own.
    "quickbooks.customer_email",
    # WP79d-1c-3a: replaces the message the customer sees on an invoice.
    "quickbooks.invoice_message",
    # WP79d-2b-1: a cancelled booking can't be restored; the guest is emailed.
    "calendly.cancel",
    # WP79d-2b-2: the email it sends can't be unsent.
    "calendly.link_email",
})

# Actions that create new objects but don't destroy existing ones, OR whose
# effect is reversible by design (trash is 30-day recoverable; archive/tag/move
# are trivially undoable). These gate behind the auto-approve mechanism rather
# than executing unconditionally, and behind CHIEF_OF_STAFF_AUTO_APPROVE=1 in
# non-interactive contexts — they never require CHIEF_OF_STAFF_ALLOW_DESTRUCTIVE.
SAFE_WRITE_ACTIONS: frozenset[str] = frozenset({
    "gmail.draft",      # draft is not sent
    "outlook.draft",    # WP79b: an Outlook draft is not sent either
    # WP79b-2: create-only records in the owner's HubSpot; nothing is
    # overwritten and nobody is reached. Undo: delete the record.
    "hubspot.note",
    "hubspot.task",
    "hubspot.contact_create",
    "hubspot.deal_create",
    # WP79d-1a: a new QuickBooks invoice; nothing is sent. Undo: void it.
    "quickbooks.create_invoice",
    "quickbooks.customer_create",   # WP79d-1b: a new customer; reaches nobody
    "mail.draft",
    "calendar.create",  # creates new event, doesn't modify existing
    "drive.upload",     # uploads new file
    "drive.download",   # read-only (downloads to local)
    "files.upload",
    "files.download",
    # Reversible mutations (see WRITE_ACTIONS note above). Neutral and
    # legacy spellings are both listed so provider @guarded methods
    # gate the same way as m365.
    "files.trash",      # OneDrive recycle bin — reversible
    "files.untrash",    # restore from trash / recycle bin
    "drive.trash",
    "drive.untrash",
    "calendar.cancel",  # reversible on providers with an uncancel path
    "calendar.uncancel",
    "mail.archive",     # reversible: move back to Inbox
    "mail.unarchive",
    "mail.trash",       # reversible: 30-day Deleted Items recovery
    "mail.untrash",
    "mail.move",        # reversible: Outlook → prior folder id; Gmail → undo_* label batch
    "mail.tag",         # reversible: remove the category
    "mail.create_tag",  # reversible: delete the category
    "gmail.archive",
    "gmail.unarchive",
    "gmail.trash",
    "gmail.untrash",
    "gmail.label",
    "gmail.create_label",
    "contacts.create",   # creates a new contact, destroys nothing
    # WP33 writes: both create NEW content in the owner's own workspace
    # (an appended row; a new document) and destroy nothing — undo is
    # delete-the-row / trash-the-doc by hand. Same class as drive.upload
    # and contacts.create, so they gate on the approval alone.
    "sheets.append",
    "docs.create",
    # contacts.update deliberately NOT here: a supplied field REPLACES the
    # existing value with no prior-value record to reverse from. It sits in
    # DESTRUCTIVE_ACTIONS, so AUTO_APPROVE alone cannot run it — it needs the
    # ALLOW_DESTRUCTIVE dual gate, which the approved-execute path sets.
})


def is_read_action(action: str) -> bool:
    """Check if an action is an explicit read-only allowlist member."""
    return action in READ_ACTIONS


# Providers that hold long-lived credentials of their own. In a hosted cloud
# session these must not be used: environment variables there are stored in
# plain text and are readable by anyone who uses the environment, and no
# dedicated secrets store exists. The 'agent' provider is the safe one — it
# holds no credentials at all, because the AI agent's own connectors do the I/O.
CREDENTIAL_PROVIDERS: frozenset[str] = frozenset({
    "google_api",
    "m365",
})

# Set by Claude Code / Cowork in an Anthropic-hosted cloud session.
_HOSTED_SESSION_ENV = "CLAUDE_CODE_REMOTE_SESSION_ID"


def in_hosted_session() -> bool:
    """True when running inside a hosted cloud session (ephemeral VM)."""
    return bool(os.getenv(_HOSTED_SESSION_ENV, "").strip())


class HostedSessionRefusal(RuntimeError):
    """A credential-holding provider was requested in a hosted cloud session."""


def hosted_session_refusal(provider: str) -> str | None:
    """Return a refusal message if ``provider`` must not be used here.

    Returns None when the provider is safe, or when this is not a hosted
    session (a local machine has a real keychain and a persistent disk).
    """
    if not in_hosted_session():
        return None
    if str(provider or "").strip().lower() not in CREDENTIAL_PROVIDERS:
        return None
    return (
        f"Workspace provider '{provider}' holds long-lived credentials and must not "
        "be used in a hosted cloud session: environment variables there are stored "
        "in plain text and are readable by anyone who uses the environment, and "
        "there is no secrets store. Use the 'agent' provider instead — it holds no "
        "credentials, because your own connector tools perform the reads and you "
        "close the loop with review_queue.py claim / record-execution. To use "
        f"'{provider}', run Chief of Staff on a local machine or Remote Control session."
    )


def is_write_action(action: str) -> bool:
    """Check if an action modifies external state.

    Known writes (WRITE_ACTIONS) return True. Explicit reads return False.
    Unknown action IDs are treated as writes so default-deny cannot be
    bypassed by inventing a new mutation id.
    """
    if action in READ_ACTIONS:
        return False
    return True


def requires_confirmation(action: str) -> bool:
    """Check if an action requires explicit confirmation before executing.

    Destructive actions always require confirmation.
    Safe write actions only require confirmation if auto-approve is not set.
    Unknown/unclassified writes always require confirmation (fail-closed).

    Consistent with confirm_action's default-deny: unknown action IDs
    are treated as writes that need confirmation, not as reads that skip it.
    """
    if action in READ_ACTIONS:
        return False

    if action in DESTRUCTIVE_ACTIONS:
        return True  # always confirm destructive actions

    if action in SAFE_WRITE_ACTIONS:
        return not _is_auto_approved()

    # Unknown or unclassified write: always require confirmation.
    # This makes adding a new WRITE_ACTIONS entry fail-closed by default
    # — the author must also add it to SAFE_WRITE_ACTIONS or
    # DESTRUCTIVE_ACTIONS to get auto-approve behavior.
    return True


BREAK_GLASS_FLAGS: tuple[str, ...] = ("CHIEF_OF_STAFF_AUTO_APPROVE", "CHIEF_OF_STAFF_ALLOW_DESTRUCTIVE")


def break_glass_state() -> dict[str, bool]:
    """Live on/off state of the operator break-glass switches."""
    return {name: os.getenv(name, "").strip().lower() in ("1", "true", "yes") for name in BREAK_GLASS_FLAGS}


def _is_auto_approved() -> bool:
    """Check if auto-approve env var is set."""
    return os.getenv("CHIEF_OF_STAFF_AUTO_APPROVE", "").strip() in ("1", "true", "yes")


def _log_guardrail_blocked(action: str, reason: str) -> None:
    """Emit a ``guardrail_blocked`` runtime event naming the action and the gate
    that refused it. Best-effort: no-ops when no run is active and never raises
    into the caller."""
    try:
        from runtime_log import log_event
        log_event(
            "guardrail_blocked", level="warning", component="guardrails",
            action=str(action), reason=str(reason),
        )
    except Exception:  # pragma: no cover - logging must never break the caller
        pass


# ── Signed-approval execution grants (docs/SECURITY_MODEL.md) ──────────────
#
# For a store enrolled for signed approvals, the env break-glass flags and the
# TTY prompt are not approval: an agent can set an env var for one command or
# type "y" into a PTY. A guarded write passes only inside execution_grant(),
# which is tied to ONE action that is executing with a valid signature, and
# only for that action's own write type.

_GRANT: contextvars.ContextVar[Any] = contextvars.ContextVar("cos_execution_grant", default=None)


def _grant_aliases(action_type: str) -> frozenset[str]:
    names = {action_type}
    for a, b in (("gmail.", "mail."), ("drive.", "files.")):
        for name in list(names):
            if name.startswith(a):
                names.add(b + name[len(a):])
            elif name.startswith(b):
                names.add(a + name[len(b):])
    if action_type.endswith(".label") or action_type.endswith(".tag"):
        names |= {"gmail.create_label", "mail.create_tag"}
    return frozenset(names)


# WP79d-2b-2: a composite action is still ONE approval with ONE signature,
# but more than one write. Its writes run in exactly this order, each at
# most once, and nothing else runs under it. A step with a payload key must
# name that payload value and nothing else (the link is for the approved
# event type; the email goes to the approved "to" and nobody else). A
# refused step is final: no env flag or prompt lets it through. Every other
# type keeps the one-write grant.
_GRANT_STEPS: dict[str, tuple[tuple[str, str | None], ...]] = {
    "calendly.link_email": (("calendly.link_email", "event_type"), ("gmail.send", "to")),
}


def _grant_steps(action: Mapping[str, Any]) -> list[dict[str, Any]] | None:
    steps = _GRANT_STEPS.get(str(action.get("type") or ""))
    if steps is None:
        return None
    payload = action.get("payload") or {}
    out = []
    for name, key in steps:
        if key is None:
            out.append({"allowed": _grant_aliases(name), "targets": _grant_targets(action),
                        "exact": False})
        else:
            value = payload.get(key) if isinstance(payload, Mapping) else None
            out.append({"allowed": _grant_aliases(name),
                        "targets": _norm_targets(value) if isinstance(value, str) else set(),
                        "exact": True})
    return out


@contextlib.contextmanager
def execution_grant(config: Any, action_id: str):
    """Allow the guarded writes of one approved, executing action."""
    from approval_signing import enforced, verify_decision
    from state_db import get_pending_action

    action = get_pending_action(config, action_id)
    if not action or action.get("state") != "executing":
        raise PermissionError(f"no executing action {action_id}: claim or execute it first")
    is_enforced = enforced(config)
    if is_enforced:
        reason = verify_decision(config, action, "approve", str(action.get("approver") or "").strip(),
                                 action.get("approval_signature"))
        if reason:
            raise PermissionError(f"action {action_id}: {reason}")
    targets = _grant_targets(action)
    token = _GRANT.set({"action_id": action_id, "allowed": _grant_aliases(str(action.get("type") or "")),
                        "enforced": is_enforced, "config": config, "targets": targets, "used": False,
                        "steps": _grant_steps(action), "step": 0, "refused": None})
    try:
        yield
    finally:
        _GRANT.reset(token)


def _norm_targets(value: Any) -> set[str]:
    if isinstance(value, (list, tuple, set)):
        items = value
    else:
        items = str(value or "").replace(";", ",").split(",")
    return {str(v).strip().lower() for v in items if str(v).strip()}


def _grant_targets(action: Mapping[str, Any]) -> set[str]:
    """Everything the approved action may address: its target and payload values."""
    out = _norm_targets(action.get("target"))
    for value in (action.get("payload") or {}).values():
        if isinstance(value, (str, list, tuple)):
            out |= _norm_targets(value)
    return out


def _grant_allows(grant: dict, action: str, details: Mapping[str, Any]) -> bool:
    allowed = _grant_check(grant, action, details)
    # Read by grant_refused(). Kept only for a composite grant, whose
    # refusals are final in confirm_action, so "refused" means not attempted.
    grant["refused"] = None if allowed or grant.get("steps") is None else action
    return allowed


def _grant_check(grant: dict, action: str, details: Mapping[str, Any]) -> bool:
    steps = grant.get("steps")
    requested = set().union(*(_norm_targets(v) for v in details.values() if v)) if details else set()
    if steps is not None:
        # Composite: the next step only, in order, once each. A step past
        # the last, out of order, or to anyone but its own target is refused,
        # and confirm_action makes that final, signed store or not.
        if grant["step"] >= len(steps):
            return False
        step = steps[grant["step"]]
        if action not in step["allowed"]:
            return False
        if step["exact"] and not requested:
            return False   # the send must name its recipient
        if requested and not requested <= step["targets"]:
            return False
    else:
        if grant["used"] or action not in grant["allowed"]:
            return False
        if requested and not requested <= grant["targets"]:
            return False   # a different recipient / file / event than the one approved
    from state_db import get_pending_action

    live = get_pending_action(grant["config"], grant["action_id"]) or {}
    if live.get("state") != "executing":
        return False   # the grant ends when the action leaves executing
    if steps is not None:
        grant["step"] += 1
    elif grant["enforced"]:
        grant["used"] = True   # one approved write per signed action
    return True


def grant_refused(action: str) -> bool:
    """Did the current grant refuse this write (so it was never attempted)?"""
    grant = _GRANT.get()
    return grant is not None and grant.get("refused") == action


def _payload_path_refusal(config: Any, action_id: str, arguments: Mapping[str, Any]) -> str | None:
    """Local file paths on guarded uploads/downloads follow payload_policy,
    whatever called the client (queue executor, CLI, or a direct call)."""
    from payload_policy import DOWNLOAD_TYPES, UPLOAD_TYPES, check_payload

    family = action_id.split(".", 1)[-1]
    if action_id not in DOWNLOAD_TYPES | UPLOAD_TYPES and family not in {"upload", "download"}:
        return None
    kind = "files.download" if family == "download" else "files.upload"
    return check_payload(config, kind, {k: v for k, v in arguments.items() if isinstance(v, (str, os.PathLike))})


def _store_enforced(config: Any) -> bool:
    if config is None:
        return False
    try:
        from approval_signing import enforced

        return enforced(config)
    except Exception:
        from approval_signing import install_enrolled

        return install_enrolled()   # fail closed on an enrolled install


def confirm_action(action: str, *, config: Any = None, **details: Any) -> bool:
    """Check if an action should proceed.

    Returns True if:
    - The action is in READ_ACTIONS (reads always pass)
    - Auto-approve is enabled and the action is a non-destructive write
    - The user confirms interactively (if stdin is available)

    Returns False if:
    - The action is in neither READ_ACTIONS nor WRITE_ACTIONS (unknown = deny)
    - The action is destructive and auto-approve is set (still blocks — use CHIEF_OF_STAFF_ALLOW_DESTRUCTIVE=1)
    - The user declines
    - stdin is not available and auto-approve is not set
    """
    if action in READ_ACTIONS:
        return True
    if action not in WRITE_ACTIONS:
        print(
            f"⚠️  Unknown action '{action}' is not in the read or write allowlists. "
            f"Blocked (default-deny).",
            file=sys.stderr,
        )
        _log_guardrail_blocked(action, "unknown_action")
        return False

    grant = _GRANT.get()
    if grant is not None and _grant_allows(grant, action, details):
        return True
    if grant is not None and grant.get("steps") is not None:
        print(f"⚠️  '{action}' is not the next approved step of this action. Blocked.",
              file=sys.stderr)
        _log_guardrail_blocked(action, "grant_step_refused")
        return False
    if (grant is not None and grant["enforced"]) or (grant is None and _store_enforced(config)):
        print(
            f"⚠️  '{action}' needs a signed approval: propose it, then the user approves with "
            f"/<assistant name> approve <id> (or /cos approve <id>). Env flags and prompts do not count here.",
            file=sys.stderr,
        )
        _log_guardrail_blocked(action, "signed_approval_required")
        return False

    if action in DESTRUCTIVE_ACTIONS:
        if os.getenv("CHIEF_OF_STAFF_ALLOW_DESTRUCTIVE", "").strip() not in ("1", "true", "yes"):
            print(
                f"⚠️  Destructive action '{action}' needs explicit user approval.\n"
                f"   Preferred: send_email.py prepare → approve → execute\n"
                f"   Or set CHIEF_OF_STAFF_ALLOW_DESTRUCTIVE=1 after the user confirms,",
                file=sys.stderr,
            )
            _log_guardrail_blocked(action, "destructive_not_allowed")
            return False
        # Dual-gate: ALLOW_DESTRUCTIVE means the operator opted in; when
        # AUTO_APPROVE is also set (pending-action execute path), a human already
        # approved via the queue — skip a second interactive prompt.
        print(f"⚠️  Proceeding with destructive action: {action}", file=sys.stderr)
        if _is_auto_approved():
            return True

    if not requires_confirmation(action):
        return True

    # Non-interactive: only proceed if auto-approved
    if not sys.stdin.isatty():
        if _is_auto_approved():
            return True
        print(f"⚠️  Action '{action}' requires confirmation but no TTY available. "
              f"Set CHIEF_OF_STAFF_AUTO_APPROVE=1 to proceed.", file=sys.stderr)
        _log_guardrail_blocked(action, "no_tty_not_auto_approved")
        return False

    # Interactive: ask user
    detail_str = ", ".join(f"{k}={v}" for k, v in details.items() if v)
    prompt = f"Proceed with {action}"
    if detail_str:
        prompt += f" ({detail_str})"
    prompt += "? [y/N] "

    try:
        response = input(prompt).strip().lower()
    except (EOFError, KeyboardInterrupt):
        _log_guardrail_blocked(action, "interrupted")
        return False
    if response in ("y", "yes"):
        return True
    _log_guardrail_blocked(action, "user_declined")
    return False


@dataclass
class ActionResult:
    """Standardized result object for all workspace write actions.

    Fields:
        success: bool — whether the action completed
        action: str — the action name (e.g. "gmail.draft")
        provider: str — the provider that executed (e.g. "google_api")
        tool_slug: str — the provider tool/script identifier used (if applicable)
        target: str — a human-readable identifier for the target (email, event title, file name)
        data: dict — raw response data from the provider
        error: str | None — error message if not successful
        audited: bool — whether the action was written to the audit log
    """
    success: bool
    action: str = ""
    provider: str = ""
    tool_slug: str = ""
    target: str = ""
    data: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    audited: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "success": self.success,
            "action": self.action,
            "provider": self.provider,
            "tool_slug": self.tool_slug,
            "target": self.target,
            "data": self.data,
            "error": self.error,
            "audited": self.audited,
        }


def guarded(
    action_id: str,
    *,
    target_arg: str,
    audit_provider: str,
    audit_tool: str | Callable[[Any], str] = "google_api.py",
    audit_operation: str | None = None,
    tool_slug: str | Callable[[Any], str] = "",
    block_error: str = "cancelled by guardrail",
) -> Callable[[Callable[..., Any]], Callable[..., dict[str, Any]]]:
    """Factor out the confirm_action -> run -> audit -> ActionResult boilerplate.

    Decorate a provider write method whose body performs the raw work and either
    returns a data dict (success) or raises an exception (failure). The wrapper:

      1. Resolves the target from the ``target_arg`` parameter.
      2. Calls ``confirm_action(action_id, **{target_arg: target})``; if the
         guardrail refuses, audits status="blocked" (best-effort) and returns
         an error ActionResult WITHOUT invoking the body.
      3. Invokes the body. On success, audits the action (audit failure is
         logged and ``audited=False`` — it never masks a successful mutation)
         and returns a success ActionResult wrapping the body's returned dict.
         On exception, audits a failure and returns an error ActionResult
         carrying ``str(exc)``.

    The action id is passed explicitly so existing providers keep emitting their
    LEGACY ids ("gmail.send", "drive.upload", "calendar.create", ...) — stored
    pending-action queues and tests depend on those exact strings. Future
    providers pass neutral ids ("mail.send", "files.upload", ...).

    Args:
        action_id: ActionResult/confirm action id (also the default audit op).
        target_arg: name of the wrapped-method parameter holding the target.
        audit_provider: provider string written to the audit log
            (e.g. "google_api", "m365").
        audit_tool: tool identifier for the audit log
            ("google_api.py" or a Graph endpoint). May be a callable that
            receives ``self`` for providers whose tool slug depends on runtime
            config, such as the account family.
        audit_operation: audit operation string; defaults to ``action_id``.
        tool_slug: ActionResult.tool_slug value (tool id or "").
        block_error: error message returned when the guardrail blocks the action.
    """

    def decorator(fn: Callable[..., Any]) -> Callable[..., dict[str, Any]]:
        sig = inspect.signature(fn)

        @functools.wraps(fn)
        def wrapper(self: Any, *args: Any, **kwargs: Any) -> dict[str, Any]:
            # Import inside the wrapper so unittest.mock.patch of these module
            # attributes (workspace_guardrails.confirm_action /
            # workspace_audit.audit_workspace_action) is honoured at call time.
            from workspace_audit import audit_workspace_action
            from workspace_guardrails import ActionResult, confirm_action

            bound = sig.bind(self, *args, **kwargs)
            bound.apply_defaults()
            target = str(bound.arguments.get(target_arg, "") or "")
            path_refusal = _payload_path_refusal(getattr(self, "config", None), action_id, bound.arguments)
            if path_refusal:
                try:
                    from workspace_audit import audit_workspace_action

                    audit_workspace_action(getattr(self, "config", None), audit_provider, audit_operation or action_id,
                                           "guarded", target=target, status="blocked",
                                           extra={"reason": "payload_path_refused", "detail": path_refusal})
                except Exception:
                    pass
                provider = getattr(self, "provider_name", None) or getattr(self, "_provider_name", "unknown")
                return ActionResult(success=False, action=action_id, provider=provider,
                                    tool_slug=str(tool_slug(self) if callable(tool_slug) else tool_slug),
                                    target=target, error=path_refusal).to_dict()
            provider = getattr(self, "provider_name", None) or getattr(self, "_provider_name", "unknown")
            operation = audit_operation or action_id
            resolved_audit_tool = audit_tool(self) if callable(audit_tool) else audit_tool
            resolved_tool_slug = tool_slug(self) if callable(tool_slug) else tool_slug

            if not confirm_action(action_id, config=getattr(self, "config", None), **{target_arg: target}):
                # confirm_action already emitted guardrail_blocked with the
                # specific gate reason; emitting again here would duplicate the
                # event, so the decorator's block path stays silent. On success
                # nothing is logged either — the provider layer (_request)
                # covers the operational events. Denied writes ARE durably
                # audited (status="blocked") so they leave a trace even when
                # no run is active and runtime_log no-ops.
                try:
                    audit_workspace_action(
                        self.config, audit_provider, operation,
                        str(resolved_audit_tool), target=target, status="blocked",
                    )
                except Exception:  # pragma: no cover - audit must never mask the block
                    pass
                return ActionResult(
                    success=False, action=action_id, provider=provider,
                    tool_slug=str(resolved_tool_slug), target=target, error=block_error,
                ).to_dict()

            try:
                data = fn(self, *args, **kwargs)
            except Exception as exc:  # noqa: BLE001 — provider errors become ActionResult
                audit_workspace_action(
                    self.config, audit_provider, operation, str(resolved_audit_tool),
                    target=target, status="failed",
                )
                return ActionResult(
                    success=False, action=action_id, provider=provider,
                    tool_slug=str(resolved_tool_slug), target=target, error=str(exc), audited=True,
                ).to_dict()

            # Audit the success — failure here must NOT mask the mutation.
            audit_ok = True
            try:
                audit_workspace_action(
                    self.config, audit_provider, operation, str(resolved_audit_tool),
                    target=target,
                )
            except Exception:
                audit_ok = False
                try:
                    from runtime_log import log_event
                    log_event(
                        "audit_failed", level="warning", component="guardrails",
                        action=str(action_id), operation=str(operation),
                        target=target,
                    )
                except Exception:  # pragma: no cover - logging must never break the caller
                    pass

            return ActionResult(
                success=True, action=action_id, provider=provider,
                tool_slug=str(resolved_tool_slug), target=target,
                data=data if isinstance(data, dict) else {}, audited=audit_ok,
            ).to_dict()

        return wrapper

    return decorator
