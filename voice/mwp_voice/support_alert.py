"""Tell JobOS support when a business's email or calendar stops reading (WP58).

WP53 made the brief say a connection broke. Reconnecting is not
self-serve yet: support re-imports the account's access. So when the
daily run finds a connection that needs reconnecting, this module
emails support once per break, and the owner hears "we've been told"
instead of being asked to write in.

This is WorkPal's own operational mail to its own support inbox, not
mail sent on the owner's behalf: it never touches the owner's mailbox
and needs no approval. It carries the business's name, its workspace,
which connection broke and when. Never the provider's error text,
never a token, never anything from the owner's mail.

Off unless ``RESEND_API_KEY`` is set on the worker. Variables:

* ``RESEND_API_KEY`` — the Resend API key (secret). Unset: no alert,
  and the owner keeps the "email support" copy.
* ``MWP_ALERT_FROM`` — the sender, default ``WorkPal
  <notifications@jobos.us>``. Its domain must be verified in Resend.
* ``MWP_SUPPORT_EMAIL`` — the recipient, default ``support@jobos.us``.

Never raises: a failed send is logged by status and returns False, so
the run stays as it was and the next run tries again.
"""
from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.request
from typing import Any, Callable, Mapping, Sequence

logger = logging.getLogger("mwp_voice.support_alert")

RESEND_URL = "https://api.resend.com/emails"
DEFAULT_FROM = "WorkPal <notifications@jobos.us>"
DEFAULT_SUPPORT = "support@jobos.us"
TIMEOUT_SECONDS = 10

# Tests pass a stub; production uses urllib.request.urlopen.
Opener = Callable[..., Any]


def configured(env: Mapping[str, str] | None = None) -> bool:
    """Whether support alerts are switched on for this worker."""
    env = os.environ if env is None else env
    return bool((env.get("RESEND_API_KEY") or "").strip())


_MAX_FIELD = 80


def clean_text(value: Any) -> str:
    """One line, no control characters, capped: safe in a subject."""
    text = "".join(ch if ch.isprintable() else " " for ch in str(value or ""))
    text = " ".join(text.split())
    return text[:_MAX_FIELD]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect: the API key must reach only Resend."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def _default_opener() -> Opener:
    return urllib.request.build_opener(_NoRedirect).open


def build_message(
    *,
    business: str,
    workspace: str,
    broken: Sequence[str],
    checked_at: str,
    sender: str,
    support: str,
) -> dict[str, Any]:
    """The Resend payload. Plain text; facts support needs, nothing more."""
    business = clean_text(business) or "unnamed business"
    workspace = clean_text(workspace) or "unknown"
    what = " and ".join(clean_text(b) for b in broken)
    lines = [
        f"WorkPal could not read the {what} connection for {business}.",
        "",
        f"Business: {business}",
        f"Workspace: {workspace}",
        f"Broken: {what}",
        f"Found by the daily run at: {checked_at}",
        "",
        "The owner has been told we will reconnect it within one business day.",
        "Re-import the account's token through the admin token relay to fix it;",
        "the owner's alert clears as soon as the import succeeds.",
    ]
    return {
        "from": sender,
        "to": [support],
        "subject": f"Reconnect needed: {business} ({what})",
        "text": "\n".join(lines),
    }


def send_reconnect_alert(
    *,
    business: str,
    workspace: str,
    broken: Sequence[str],
    checked_at: str,
    env: Mapping[str, str] | None = None,
    opener: Opener | None = None,
) -> bool:
    """Email support about a broken connection. True only on a 2xx."""
    env = os.environ if env is None else env
    key = (env.get("RESEND_API_KEY") or "").strip()
    if not key or not broken:
        return False
    message = build_message(
        business=business,
        workspace=workspace,
        broken=broken,
        checked_at=checked_at,
        sender=(env.get("MWP_ALERT_FROM") or "").strip() or DEFAULT_FROM,
        support=(env.get("MWP_SUPPORT_EMAIL") or "").strip() or DEFAULT_SUPPORT,
    )
    request = urllib.request.Request(
        RESEND_URL,
        data=json.dumps(message).encode("utf-8"),
        method="POST",
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "User-Agent": "WorkPal-support-alert",
        },
    )
    opener = opener or _default_opener()
    try:
        with opener(request, timeout=TIMEOUT_SECONDS) as response:
            status = int(getattr(response, "status", 0) or response.getcode())
    except urllib.error.HTTPError as exc:
        logger.warning("support alert: Resend refused the send (HTTP %s)", exc.code)
        return False
    except Exception as exc:  # noqa: BLE001 - never break the daily run
        logger.warning("support alert: send failed (%s)", type(exc).__name__)
        return False
    if 200 <= status < 300:
        logger.info("support alert: sent for %s", ", ".join(broken))
        return True
    logger.warning("support alert: unexpected status %s", status)
    return False
