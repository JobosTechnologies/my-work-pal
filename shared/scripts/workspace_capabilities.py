#!/usr/bin/env python3
"""Provider capability matrix.

Each provider declares which workspace actions it supports.
Skills can check client.supports("files.upload") before calling.
Workflow-level capabilities are derived from base action capabilities.

Capability keys are PROVIDER-NEUTRAL (mail.*, files.*, calendar.*). Legacy
Gmail/Drive-flavored keys (gmail.*, drive.*) are still accepted everywhere via
LEGACY_ACTION_ALIASES so existing callers keep working. get_capabilities()
returns a MERGED dict containing both neutral and legacy keys.
"""
from __future__ import annotations
from typing import Any

# Legacy (Gmail/Drive-flavored) action key -> neutral action key.
# Gmail labels ≈ Outlook categories, so labels map to the neutral "tag" verbs.
LEGACY_ACTION_ALIASES: dict[str, str] = {
    "gmail.search": "mail.search",
    "gmail.draft": "mail.draft",
    "gmail.send": "mail.send",
    "gmail.archive": "mail.archive",
    "gmail.trash": "mail.trash",
    "gmail.labels.list": "mail.list_tags",
    "gmail.label": "mail.tag",
    "gmail.create_label": "mail.create_tag",
    "drive.search": "files.search",
    "drive.upload": "files.upload",
    "drive.download": "files.download",
    "drive.trash": "files.trash",
    "drive.untrash": "files.untrash",
    # calendar.* keys are already neutral (unchanged).
}

# Canonical, provider-neutral capability keys stored per provider.
CAPABILITIES: dict[str, dict[str, bool]] = {
    "google_api": {
        "mail.search": True,
        "mail.draft": True,         # Gmail drafts.create via SA REST (gmail.modify) — execution-verified 2026-07-16 (draft landed in Drafts)
        "mail.send": True,          # supported but destructive / guardrailed
        "mail.list_folders": False, # Gmail uses labels, not Outlook folders
        "mail.move": False,         # no folder-move surface on google_api
        "mail.archive": True,       # via gmail modify --remove-labels INBOX
        "mail.trash": True,         # via gmail modify --add-labels TRASH
        "mail.list_tags": True,     # via gmail labels (read-only)
        "mail.tag": True,           # via gmail modify --add-labels (apply existing label)
        "mail.create_tag": True,    # via gmail labels --create (if supported)
        "calendar.list": True,
        "calendar.create": True,
        "calendar.update": True,
        "calendar.cancel": True,    # via calendar update --status cancelled
        "files.search": True,
        "files.upload": True,
        "files.download": True,
        "files.trash": True,        # via drive delete (default is trash, reversible)
        "files.untrash": True,      # SA: Drive REST trashed=False; no key: google_api.py drive untrash (WP84h)
        # Contacts — list via google_api.py. Writes are True in this table but
        # depend on the install: People API with a service account, else a
        # google_api.py that has the subcommand (the shipped skill has only
        # `list`). GoogleWorkspaceClient.supports() and capability_report
        # apply that per install (providers/google_contacts.py). The CLI write
        # path was execution-verified 2026-09-25 against a script that had
        # the subcommands.
        "contacts.list": True,
        "contacts.create": True,
        "contacts.update": True,
        "contacts.delete": True,
        # WP33 — Drive metadata + Contacts search reads, Sheets, Docs.
        # The queued writes are the action types themselves
        # ("sheets.append", "docs.create"); the reads use read-shaped keys.
        "files.get": True,
        "contacts.search": True,
        "sheets.read": True,
        "sheets.append": True,
        "docs.read": True,
        "docs.create": True,
        # WP35 — Slack is its own provider (providers/slack_workspace.py).
        "slack.list": False,
        "slack.history": False,
        "slack.search": False,
        "slack.post": False,
    },
    # WP5 sample provider — providers.sample_google_workspace. Seeded data,
    # no credentials, no network; mirrors the google_api surface the brief
    # and Review Queue use so WP5 flows run before a real account connects.
    "sample_google": {
        "mail.search": True,
        "mail.draft": True,
        "mail.send": True,           # guarded; lands in an in-memory outbox only
        "mail.list_folders": False,  # Gmail uses labels, not folders
        "mail.move": False,
        "mail.archive": False,
        "mail.trash": False,
        "mail.list_tags": True,
        "mail.tag": False,
        "mail.create_tag": False,
        "calendar.list": True,
        "calendar.create": True,
        "calendar.update": True,
        "calendar.cancel": True,
        "files.search": True,
        "files.upload": True,        # records metadata only; nothing is uploaded
        "files.download": False,
        "files.trash": False,
        "files.untrash": False,
        "contacts.list": True,
        "contacts.create": False,
        "contacts.update": False,
        "contacts.delete": False,
        # WP33 — the sample seeds files/contacts, so those two reads work;
        # it has no Sheets/Docs data, so those stay off.
        "files.get": True,
        "contacts.search": True,
        "sheets.read": False,
        "sheets.append": False,
        "docs.read": False,
        "docs.create": False,
        # WP35 — no Slack surface on the sample provider.
        "slack.list": False,
        "slack.history": False,
        "slack.search": False,
        "slack.post": False,
    },
    # Microsoft 365 (Graph) provider — providers.m365_graph.M365GraphClient.
    # Every neutral action below is implemented over Microsoft Graph REST v1.0.
    # mail.send is destructive (env-gated identically to gmail.send).
    # calendar.cancel is False: Graph cannot reinstate a cancelled event
    # (calendar_uncancel raises NotImplementedError and the recreate-event
    # workflow is not implemented), so cancel has no restore path and must not
    # be offered behind the reversible soft-delete promise.
    "m365": {
        "mail.search": True,        # GET /messages ($filter/$search)
        "mail.draft": True,         # POST /messages
        "mail.send": True,          # POST /sendMail — destructive / guardrailed
        "mail.list_folders": True,  # GET /mailFolders
        "mail.move": True,          # POST /messages/{id}/move
        "mail.archive": True,       # POST /messages/{id}/move -> archive
        "mail.unarchive": True,     # move -> inbox
        "mail.trash": True,         # move -> deleteditems (reversible)
        "mail.untrash": True,       # move -> inbox
        "mail.list_tags": True,     # GET /outlook/masterCategories
        "mail.tag": True,           # PATCH /messages/{id} categories (append)
        "mail.create_tag": True,    # POST /outlook/masterCategories
        "calendar.list": True,      # GET /calendarView
        "calendar.create": True,    # POST /events
        "calendar.update": True,    # PATCH /events/{id}
        "calendar.cancel": False,   # no uncancel/restore path in Graph — the
                                    # recreate-event workflow is not implemented,
                                    # so cancel cannot honour the reversible
                                    # soft-delete promise (see m365_graph.calendar_cancel)
        "files.search": True,       # GET /drive/root/search — OneDrive
        "files.upload": True,       # PUT /drive/root:/{name}:/content (<4MB)
        "files.download": True,     # GET /drive/items/{id}/content
        "files.trash": True,        # DELETE /drive/items/{id} (recycle bin)
        # files.untrash: method wired (Personal Graph restore; Business via
        # SharePoint REST RecycleBin/RestoreByIds with a host-scoped SPO token +
        # Sites.ReadWrite.All) but kept False — no live m365/Entra environment has
        # exercised the SharePoint restore path. Flip only after a live run.
        "files.untrash": False,
        # Contacts — not implemented on M365GraphClient (Graph contacts API not
        # wired); stays False until implemented and live-verified.
        "contacts.list": False,
        "contacts.create": False,
        "contacts.update": False,
        "contacts.delete": False,
        # WP33 — Sheets/Docs ride the Google path; the Graph equivalents
        # are not wired (they belong to the hub/Outlook pass later).
        "files.get": False,
        "contacts.search": False,
        "sheets.read": False,
        "sheets.append": False,
        "docs.read": False,
        "docs.create": False,
        # WP35 — Slack is its own provider.
        "slack.list": False,
        "slack.history": False,
        "slack.search": False,
        "slack.post": False,
    },
    # Claude-native agent provider — actions are performed by the agent/tools,
    # not by script-callable provider methods, so every script-callable action
    # is False here.
    "agent": {
        "mail.search": False,
        "mail.draft": False,
        "mail.send": False,
        "mail.list_folders": False,
        "mail.move": False,
        "mail.archive": False,
        "mail.trash": False,
        "mail.list_tags": False,
        "mail.tag": False,
        "mail.create_tag": False,
        "calendar.list": False,
        "calendar.create": False,
        "calendar.update": False,
        "calendar.cancel": False,
        "files.search": False,
        "files.upload": False,
        "files.download": False,
        "files.trash": False,
        "files.untrash": False,
        "contacts.list": False,
        "contacts.create": False,
        "contacts.update": False,
        "contacts.delete": False,
        "files.get": False,
        "contacts.search": False,
        "sheets.read": False,
        "sheets.append": False,
        "docs.read": False,
        "docs.create": False,
        "slack.list": False,
        "slack.history": False,
        "slack.search": False,
        "slack.post": False,
    },
    # Slack provider (WP35) — providers/slack_workspace.py. Slack is a
    # messaging surface, not a mail/calendar/files workspace: it reads
    # its own channels/DMs/search and has exactly one write, the queued
    # action "slack.post". Every workspace family stays False here.
    "slack": {
        "mail.search": False,
        "mail.draft": False,
        "mail.send": False,
        "mail.list_folders": False,
        "mail.move": False,
        "mail.archive": False,
        "mail.trash": False,
        "mail.list_tags": False,
        "mail.tag": False,
        "mail.create_tag": False,
        "calendar.list": False,
        "calendar.create": False,
        "calendar.update": False,
        "calendar.cancel": False,
        "files.search": False,
        "files.upload": False,
        "files.download": False,
        "files.trash": False,
        "files.untrash": False,
        "contacts.list": False,
        "contacts.create": False,
        "contacts.update": False,
        "contacts.delete": False,
        "files.get": False,
        "contacts.search": False,
        "sheets.read": False,
        "sheets.append": False,
        "docs.read": False,
        "docs.create": False,
        # WP35 — the Slack surface itself. Reads are read-shaped keys;
        # the write is the action type itself ("slack.post"), HIGH risk
        # and destructive-gated like mail.send.
        "slack.list": True,      # conversations.list (channels + DMs)
        "slack.history": True,   # conversations.history
        "slack.search": True,    # search.messages (mentions)
        "slack.post": True,      # chat.postMessage — queued write only
    },
}

# Derived workflow capabilities — a workflow is supported if all base actions
# are supported. Requirements use legacy keys (resolved transparently by
# client.supports); this keeps existing callers/tests stable.
WORKFLOW_REQUIREMENTS: dict[str, list[str]] = {
    "document.handoff": ["drive.upload", "gmail.draft"],
    "meeting.gather": ["calendar.list", "gmail.search", "drive.search"],
    "weekly.collect": ["calendar.list", "gmail.search", "drive.search"],
}

# Human-readable reasons for why a specific provider doesn't support an action.
# Keyed by legacy action ids (callers pass legacy ids today).
_M365_UNTRASH_REASON = (
    "OneDrive Business restore via SharePoint REST RecycleBin/RestoreByIds is wired "
    "on m365 but not live-verified (needs Entra app SharePoint Sites.ReadWrite.All + "
    "a host-scoped SPO token). Flip m365 only after a live restore."
)

_CONTACTS_REASONS = {
    "m365": "Contacts are not implemented on the Microsoft Graph client — use provider "
            "google_api for contacts",
    "agent": "The agent provider has no contacts reads or writes wired — use provider "
             "google_api for contacts, or manage them with your own connector",
}

# WP35 — Slack is a messaging surface: it has no mail/calendar/files/
# contacts surface (those live on google_api / m365), and no other
# provider posts to Slack.
_SLACK_WORKSPACE_REASON = (
    "Slack is a messaging surface with no mail, calendar, files or contacts "
    "surface — use provider google_api or m365 for those"
)
_SLACK_ONLY_REASON = (
    "Slack reads and posts live on the slack provider "
    "(providers/slack_workspace.py) — use provider slack for this workflow"
)

UNSUPPORTED_REASONS: dict[tuple[str, str], str] = {
    ("m365", "calendar.cancel"): "Microsoft Graph has no uncancel/restore path and the "
                                 "recreate-event workflow is not implemented, so cancel cannot "
                                 "be honoured behind the reversible soft-delete promise — "
                                 "cancel the event via Outlook, or delete and recreate it",
    ("m365", "files.untrash"): _M365_UNTRASH_REASON,
    ("m365", "drive.untrash"): _M365_UNTRASH_REASON,
    **{(provider, f"contacts.{op}"): _CONTACTS_REASONS[provider.split(":")[0]]
       for provider in ("m365", "agent")
       for op in ("list", "create", "update", "delete")},
    **{("slack", action): _SLACK_WORKSPACE_REASON
       for action in ("mail.search", "mail.send", "calendar.list", "calendar.create",
                      "files.search", "files.upload", "contacts.list", "contacts.create",
                      "sheets.read", "sheets.append", "docs.read", "docs.create")},
    **{(provider, action): _SLACK_ONLY_REASON
       for provider in ("google_api", "sample_google", "m365", "agent")
       for action in ("slack.list", "slack.history", "slack.search", "slack.post")},
}

# Provider recommendations for each action/workflow.
PROVIDER_RECOMMENDATIONS: dict[str, str] = {
    "gmail.draft": "google_api or m365",
    "document.handoff": "google_api or m365",
    "gmail.send": "google_api or m365",
    "calendar.create": "google_api or m365",
    "calendar.update": "google_api or m365",
    "drive.upload": "google_api or m365",
    "drive.download": "google_api or m365",
    "drive.untrash": "google_api or m365",
    "files.untrash": "google_api or m365",
    "meeting.gather": "google_api or m365",
    "weekly.collect": "google_api or m365",
    "contacts.list": "google_api",
    "contacts.create": "google_api",
    "contacts.update": "google_api",
    "contacts.delete": "google_api",
    # WP33
    "files.get": "google_api",
    "contacts.search": "google_api",
    "sheets.read": "google_api",
    "sheets.append": "google_api",
    "docs.read": "google_api",
    "docs.create": "google_api",
    # WP35
    "slack.list": "slack",
    "slack.history": "slack",
    "slack.search": "slack",
    "slack.post": "slack",
}


def _resolve_action(action: str) -> str:
    """Resolve a (possibly legacy) action key to its neutral equivalent."""
    return LEGACY_ACTION_ALIASES.get(action, action)


def get_capabilities(provider: str) -> dict[str, bool]:
    """Return capability dict for a provider. Unknown providers get empty dict.

    The returned dict is MERGED: it contains the neutral keys plus every legacy
    alias key (pointing at the same value) so both `caps["mail.send"]` and
    `caps["gmail.send"]` resolve. This preserves back-compat for callers that
    still use Gmail/Drive-flavored keys.
    """
    neutral = CAPABILITIES.get(provider)
    if not neutral:
        return {}
    merged: dict[str, bool] = dict(neutral)
    for legacy, target in LEGACY_ACTION_ALIASES.items():
        if target in neutral:
            merged[legacy] = neutral[target]
    return merged


def supports(provider: str, action: str) -> bool:
    """Check if a provider supports a specific action (neutral or legacy key)."""
    neutral = CAPABILITIES.get(provider, {})
    if not neutral:
        return False
    return bool(neutral.get(_resolve_action(action), False))


def unsupported_actions(provider: str) -> list[str]:
    """Return list of actions this provider does NOT support.

    Includes both neutral and legacy key spellings so callers checking either
    form find their key.
    """
    caps = get_capabilities(provider)
    return [action for action, supported in caps.items() if not supported]


def all_actions() -> list[str]:
    """Return all known action keys (neutral and legacy spellings)."""
    actions: set[str] = set()
    for caps in CAPABILITIES.values():
        actions.update(caps.keys())
    actions.update(LEGACY_ACTION_ALIASES.keys())
    return sorted(actions)


def recommend_provider_for(action: str) -> str:
    """Return a provider recommendation for a given action or workflow."""
    if action in PROVIDER_RECOMMENDATIONS:
        return PROVIDER_RECOMMENDATIONS[action]
    # Fall back to the neutral spelling if a legacy key was passed.
    return PROVIDER_RECOMMENDATIONS.get(_resolve_action(action), "google_api or m365")


def get_unsupported_reason(provider: str, action: str) -> str:
    """Return a human-readable reason for why a provider doesn't support an action."""
    if (provider, action) in UNSUPPORTED_REASONS:
        return UNSUPPORTED_REASONS[(provider, action)]
    return f"{action} is not supported by {provider}"


def workflow_supported(client: Any, workflow: str) -> tuple[bool, list[str]]:
    """Check if a client supports a derived workflow.

    Returns (supported, missing_actions).
    """
    requirements = WORKFLOW_REQUIREMENTS.get(workflow)
    if requirements is None:
        return (False, [workflow])
    missing = [a for a in requirements if not client.supports(a)]
    return (not missing, missing)


def require_capability(client: Any, action: str, target: str | None = None) -> dict[str, Any] | None:
    """Check if a client supports an action. Return None if supported,
    or an ActionResult-shaped error dict if not supported.

    Error messages include a specific reason and provider recommendation.
    """
    if not client.supports(action):
        install_reason = getattr(client, "unsupported_reason", lambda _a: None)(action)
        if isinstance(install_reason, str) and install_reason:
            error = install_reason
        else:
            reason = get_unsupported_reason(client.provider_name, action)
            recommendation = recommend_provider_for(action)
            error = (f"{action} is not supported by provider {client.provider_name} because {reason}. "
                     f"Use provider={recommendation} for this workflow.")
        return {
            "success": False,
            "action": action,
            "provider": client.provider_name,
            "target": target or "",
            "data": {},
            "error": error,
            "audited": False,
        }
    return None
