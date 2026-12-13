#!/usr/bin/env python3
"""Risk classification helpers for pending Chief-of-Staff actions.

The daily briefing and review queue both use these helpers to present
operator-facing risk levels consistently before any action is executed.
"""
from __future__ import annotations


HIGH_RISK_TYPES: set[str] = {
    "gmail.send",
    "mail.send",
    # WP79b: QuickBooks emails the invoice to the customer: it reaches
    # someone outside the business and can't be unsent, like mail.send.
    "quickbooks.send_invoice",
    # WP79d-1a: recording a payment changes what a customer owes in the
    # books, like bookkeeper.invoice.mark_paid: the PIN.
    "quickbooks.record_payment",
    # WP79d-1d: changing a customer's email in QuickBooks changes where
    # their future invoices go: the PIN, on its own approval.
    "quickbooks.customer_email",
    # WP79d-1c-3a: the owner's message on an invoice is seen by the
    # customer, and replaces any message there: the PIN.
    "quickbooks.invoice_message",
    # WP79d-2b-1: Calendly emails the guest and a cancel can't be undone.
    "calendly.cancel",
    # WP79d-2b-2: an email from the owner's Gmail that can't be unsent.
    "calendly.link_email",
    # WP35: a Slack post reaches other people and cannot be reliably
    # unsent — calibrated exactly like mail.send.
    "slack.post",
    "gmail.trash",
    "drive.trash",
    "calendar.cancel",
    # Creating or changing an event notifies attendees, so these reach
    # people outside the business exactly like a send does (WP22).
    "calendar.create",
    "calendar.update",
    "contacts.delete",
    "bookkeeper.invoice.mark_paid",
    "bookkeeper.invoice.delete",
    "pipeline.deal.delete",
    "notion.page.archive",
    # Changes the structure of the operator's database.
    "notion.db.add_property",
    # Pre-authorises paid calls up to its cap: approve one at a time.
    "data.spend_envelope",
}

MEDIUM_RISK_TYPES: set[str] = {
    "contacts.create",
    "contacts.update",
    # WP79b: a draft reaches nobody; a deal change stays inside the
    # business and the card says how to set it back.
    "outlook.draft",
    "hubspot.deal_update",
    # WP79b-2: new records in the owner's own HubSpot; they reach nobody.
    "hubspot.note",
    "hubspot.task",
    "hubspot.contact_create",
    "hubspot.deal_create",
    # WP79d-1a: a new invoice in the owner's QuickBooks; nothing is sent.
    "quickbooks.create_invoice",
    # WP79d-1b: a new customer record in the owner's QuickBooks; reaches nobody.
    "quickbooks.customer_create",
    "drive.upload",
    # WP33 writes, calibrated like drive.upload / contacts.create: they
    # change only the owner's own workspace content, reach nobody
    # outside the business, and are undone by hand (delete the row /
    # trash the doc). NOT high like gmail.send or calendar.create,
    # which reach other people and cannot be taken back.
    "sheets.append",
    "docs.create",
    "gmail.archive",
    "mail.move",
    "bookkeeper.invoice.record",
    "bookkeeper.invoice.update",
    "pipeline.deal.add",
    "pipeline.deal.move_stage",
    "notion.page.create",
    "notion.page.update",
    "notion.pull",
    "notion.link",
    "notion.resolve",
}

LOW_RISK_TYPES: set[str] = {
    "gmail.label",
    "gmail.create_label",
    "contacts.list",
    "drive.search",
    "gmail.search",
    # WP33 reads (never queued in practice; classified for completeness).
    "contacts.search",
    "files.get",
    "sheets.read",
    "docs.read",
    # WP35 reads (never queued in practice; classified for completeness).
    "slack.list",
    "slack.history",
    "slack.search",
    "pipeline.deal.add_note",
    "pipeline.deal.link_document",
    # Mirrors the operator's own records into their own Notion; Notion keeps
    # page history, and the planner never overwrites a Notion-side edit.
    "notion.db.upsert",
}

ACTION_RISK_MAP: dict[str, str] = {
    **{action_type: "high" for action_type in HIGH_RISK_TYPES},
    **{action_type: "medium" for action_type in MEDIUM_RISK_TYPES},
    **{action_type: "low" for action_type in LOW_RISK_TYPES},
}

RISK_LEVELS: tuple[str, str, str] = ("high", "medium", "low")

_RISK_ICONS: dict[str, str] = {
    "high": "🔴",
    "medium": "🟡",
    "low": "🟢",
}

_RISK_EXPLANATIONS: dict[str, str] = {
    "high": "This action can change or remove user-visible data and should be reviewed before execution.",
    "medium": "This action changes workspace state and should be checked for accuracy before execution.",
    "low": "This action is read-only or low-impact and is generally safe to run.",
}

_ACTION_EXPLANATIONS: dict[str, str] = {
    "gmail.send": "Sending email can contact external recipients and cannot be fully undone.",
    "mail.send": "Sending email can contact external recipients and cannot be fully undone.",
    "mail.move": "Moving mail to another folder changes mailbox organisation and may hide messages from the inbox.",
    "gmail.trash": "Trashing email removes it from normal mailbox views and may hide important correspondence.",
    "drive.trash": "Trashing Drive files removes them from normal file views and can disrupt shared work.",
    "calendar.cancel": "Cancelling calendar events can notify attendees and remove scheduled commitments.",
    "contacts.create": "Creating a contact adds an entry to the address book; delete it if made in error.",
    "contacts.update": "Updating a contact overwrites the supplied fields; prior values are not recorded.",
    "contacts.delete": "Deleting a contact is permanent — there is no trash step to restore from.",
    "calendar.create": "Creating calendar events changes schedules and may notify invited attendees.",
    "calendar.update": "Updating calendar events changes schedules and may notify invited attendees.",
    "drive.upload": "Uploading files changes Drive contents and may expose documents to configured sharing rules.",
    "gmail.archive": "Archiving email removes it from the inbox and may make follow-up easier to miss.",
    "gmail.label": "Applying Gmail labels organizes messages without changing their contents or recipients.",
    "gmail.create_label": "Creating Gmail labels changes mailbox organization without affecting existing message contents.",
    "drive.search": "Searching Drive reads metadata or file listings without changing workspace data.",
    "gmail.search": "Searching Gmail reads message listings without changing mailbox data.",
    "drive.download": "Downloading Drive files reads existing data without modifying the workspace.",
    "sheets.append": "Appending a row adds data to one of the owner's spreadsheets; delete the row to undo it. It reaches nobody outside the business.",
    "docs.create": "Creating a document adds a new file to the owner's Drive; trash it to undo it. It reaches nobody outside the business.",
    "sheets.read": "Reading spreadsheet values changes nothing.",
    "docs.read": "Reading a document's text changes nothing.",
    "contacts.search": "Searching contacts reads the address book without changing it.",
    "files.get": "Reading one file's metadata changes nothing.",
    "outlook.draft": "Saving a draft in the owner's Outlook sends nothing; delete the draft to undo it.",
    "hubspot.deal_update": "Changing a deal's stage, amount or close date in HubSpot overwrites those values; the card says what to set them back to. It reaches nobody outside the business.",
    "hubspot.note": "Adding a note to a deal in the owner's HubSpot; delete the note to undo it. It reaches nobody.",
    "hubspot.task": "Adding a task to a deal in the owner's HubSpot; delete the task to undo it. It reaches nobody.",
    "hubspot.contact_create": "Adding a contact to the owner's HubSpot; delete the contact to undo it. It reaches nobody.",
    "hubspot.deal_create": "Creating a deal in the owner's HubSpot; delete the deal to undo it. It reaches nobody.",
    "quickbooks.send_invoice": "QuickBooks emails the invoice to the customer. It reaches someone outside the business and can't be unsent.",
    "quickbooks.create_invoice": "Creating an invoice in the owner's QuickBooks; nothing is sent to the customer. Void or delete it to undo it.",
    "quickbooks.customer_create": "Adding a customer to the owner's QuickBooks; it reaches nobody. Make the customer inactive to undo it.",
    "quickbooks.customer_email": "Saving an address as the customer's email in the owner's QuickBooks; new invoices for them use it. It reaches nobody. Set the old email back to undo it.",
    "quickbooks.invoice_message": "Putting the owner's message on an invoice in QuickBooks; the customer sees it on the invoice, online at once if it was already emailed. Nothing is emailed. Put the old message back to undo it.",
    "calendly.link_email": "Making a one-time booking link in the owner's Calendly and emailing it from the owner's Gmail to one person. The email can't be unsent; the link works for one booking.",
    "calendly.cancel": "Cancelling one booking in the owner's Calendly; Calendly emails the guest, with the owner's reason if given. It can't be undone: the guest would have to book again.",
    "quickbooks.record_payment": "Recording a payment changes what the customer owes in the owner's books. No card is charged; delete the payment in QuickBooks to undo it.",
    "slack.post": "Posting to Slack puts a message in front of other people and cannot be reliably unsent; deleting it later does not unnotify anyone.",
    "slack.list": "Listing Slack channels and DMs reads membership without changing anything.",
    "slack.history": "Reading Slack message history changes nothing.",
    "slack.search": "Searching Slack messages changes nothing.",
}


def get_action_risk(action_type: str) -> str:
    """Return the risk level for an action type.

    Known types use ACTION_RISK_MAP. Unknown types are classified by
    action verb — write actions are NOT silently defaulted to 'low'.
    """
    if action_type in ACTION_RISK_MAP:
        return ACTION_RISK_MAP[action_type]
    # Unknown action — classify by verb
    at = action_type.lower()
    # Write/mutate verbs → high
    write_verbs = ("send", "trash", "cancel", "delete", "upload")
    for verb in write_verbs:
        if verb in at:
            return "high"
    # Moderate write verbs → medium
    moderate_verbs = ("create", "update", "archive", "label", "modify", "move", "rename")
    for verb in moderate_verbs:
        if verb in at:
            return "medium"
    # Read verbs → low
    read_verbs = ("search", "download", "get", "list", "read", "query", "fetch")
    for verb in read_verbs:
        if verb in at:
            return "low"
    # Truly unknown → medium (needs_review)
    return "medium"


def get_risk_icon(risk: str) -> str:
    """Return the display icon for a risk level."""
    return _RISK_ICONS.get(risk, "🟢")


def group_actions_by_risk(actions: list[dict]) -> dict[str, list[dict]]:
    """Group action dictionaries by risk level.

    Each action is expected to contain an ``action_type`` key. Missing or unknown
    action types are grouped as low risk.
    """
    grouped: dict[str, list[dict]] = {risk: [] for risk in RISK_LEVELS}
    for action in actions:
        action_type = str(action.get("action_type", ""))
        risk = get_action_risk(action_type)
        grouped[risk].append(action)
    return grouped


def get_risk_explanation(action_type: str, risk: str) -> str:
    """Return a deterministic explanation for why an action's risk matters."""
    if action_type in _ACTION_EXPLANATIONS:
        return _ACTION_EXPLANATIONS[action_type]
    return _RISK_EXPLANATIONS.get(risk, _RISK_EXPLANATIONS["low"])
