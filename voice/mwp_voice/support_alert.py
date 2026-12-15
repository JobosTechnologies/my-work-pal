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
    return _post(message, key, opener, what=", ".join(broken))


def build_pin_paused_message(
    *,
    business: str,
    workspace: str,
    found_at: str,
    owner_told: str,
    operator_override: bool,
    sender: str,
    support: str,
) -> dict[str, Any]:
    """WP79e-1b-2c: the Resend payload when PIN approvals pause.

    Facts support needs and nothing more: never the PIN, its hash, the
    attempt counts, a phone number, the file contents or the error text.
    """
    business = clean_text(business) or "unnamed business"
    workspace = clean_text(workspace) or "unknown"
    lines = [
        f"WorkPal paused PIN approvals for {business}: the PIN attempt record "
        "could not be read.",
        "",
        f"Business: {business}",
        f"Workspace: {workspace}",
        f"Found by the worker at: {clean_text(found_at)}",
        f"Owner told on Slack: {clean_text(owner_told)}",
        "",
        "Nothing that needs the PIN can be approved until this clears. "
        "Approvals without a PIN are unaffected.",
        "Check that the workspace volume is mounted and healthy. Do not edit "
        "or delete the PIN files by hand: that would reset the wrong-try counts.",
    ]
    if operator_override:
        lines.append(
            "Operator recovery needed: this deployment sets MWP_OWNER_PIN_HASH, "
            "so the owner's in-app PIN reset is refused and cannot clear it."
        )
    else:
        lines.append("It clears when the owner resets their PIN in the app "
                     "(Settings, Forgot your PIN).")
    return {
        "from": sender,
        "to": [support],
        "subject": f"PIN approvals paused: {business}",
        "text": "\n".join(lines),
    }


def send_pin_paused_alert(
    *,
    business: str,
    workspace: str,
    found_at: str,
    owner_told: str,
    operator_override: bool,
    env: Mapping[str, str] | None = None,
    opener: Opener | None = None,
) -> bool:
    """Email support that PIN approvals paused. True only on a 2xx."""
    env = os.environ if env is None else env
    key = (env.get("RESEND_API_KEY") or "").strip()
    if not key:
        return False
    message = build_pin_paused_message(
        business=business,
        workspace=workspace,
        found_at=found_at,
        owner_told=owner_told,
        operator_override=operator_override,
        sender=(env.get("MWP_ALERT_FROM") or "").strip() or DEFAULT_FROM,
        support=(env.get("MWP_SUPPORT_EMAIL") or "").strip() or DEFAULT_SUPPORT,
    )
    return _post(message, key, opener, what="PIN approvals paused")


def send_low_pool_alert(
    *,
    free_left: int,
    env: Mapping[str, str] | None = None,
    opener: Opener | None = None,
) -> bool:
    """WP82c-carrier: email support when the number pool runs low.

    Counts only: never a phone number or a business name.
    """
    env = os.environ if env is None else env
    key = (env.get("RESEND_API_KEY") or "").strip()
    if not key:
        return False
    left = max(int(free_left), 0)
    text = "\n".join([
        f"The WorkPal number pool has {left} free number(s) left.",
        "",
        "New businesses on a trial or a paid plan wait for a number when the "
        "pool is empty. Signup still works; the app says the number is on its way.",
        "Buy numbers in the LiveKit project, then add them with: "
        "python -m mwp_voice.number_pool add <number> ...",
        "Waiting businesses get their number at their next sign-in.",
    ])
    message = {
        "from": (env.get("MWP_ALERT_FROM") or "").strip() or DEFAULT_FROM,
        "to": [(env.get("MWP_SUPPORT_EMAIL") or "").strip() or DEFAULT_SUPPORT],
        "subject": f"Number pool low: {left} left",
        "text": text,
    }
    return _post(message, key, opener, what="number pool low")


_EMAIL_SHAPE = None


def owner_address_ok(address: Any) -> bool:
    """A plain single address; never a reserved test domain."""
    import re

    global _EMAIL_SHAPE
    if _EMAIL_SHAPE is None:
        _EMAIL_SHAPE = re.compile(r"^[^@\s,;<>]{1,64}@[A-Za-z0-9.-]{1,190}\.[A-Za-z]{2,24}$")
    text = str(address or "").strip()
    return bool(_EMAIL_SHAPE.match(text)) and not text.lower().endswith(".example")


def pretty_number(number: str) -> str:
    digits = "".join(ch for ch in str(number or "") if ch.isdigit())
    if len(digits) == 11 and digits.startswith("1"):
        return f"+1 {digits[1:4]} {digits[4:7]} {digits[7:]}"
    return str(number or "")


def build_owner_number_message(*, kind: str, to: str, number: str, hold_until: str,
                               sender: str, calling_line: str = "",
                               support: str = DEFAULT_SUPPORT) -> dict[str, Any]:
    """WP82c-2: the two owner notices about their own WorkPal number.

    Wording from the product review. Nothing but the owner's own number and
    the hold date; no PIN, no links.
    """
    shown = pretty_number(number)
    if kind == "ready":
        subject = "Your WorkPal number is ready"
        text = (f"Your WorkPal number is ready: {shown}. Call it any time and WorkPal "
                "answers. Save it in your phone as WorkPal.")
    elif kind in ("own_lapsed", "own_lapsed_year", "own_lapsed_phone"):
        # WP82c-8b: the owner's own number needs verifying again. Copy from
        # the product review; never says calls go on when none will.
        line = pretty_number(calling_line)
        tail = ""
        if kind == "own_lapsed_year":
            subject = "Confirm your number for WorkPal"
            first = (f"It's been a year since you confirmed {shown} for WorkPal, so we "
                     "need to check it's still yours.")
            until = f"Until then, WorkPal calls you from {line}. Your calls haven't stopped."
        elif kind == "own_lapsed_phone":
            subject = "You changed your phone: confirm your number again"
            first = (f"You changed your phone in WorkPal, so we need to check {shown} "
                     "again before calling you from it.")
            until = f"Until then, WorkPal calls you from {line}."
            tail = f" Didn't change your phone? Email {support}."
        else:
            subject = "WorkPal is calling from its own line for now"
            first = (f"We couldn't confirm {shown} is still yours to call from, so "
                     f"WorkPal switched back to {line}.")
            until = "Your calls haven't stopped."
        if line:
            text = f"{first} {until} Verify it again in Settings > Business.{tail}"
        else:
            subject = "Your number needs checking again"
            first = first.split(", so WorkPal switched back")[0] + (
                "." if kind == "own_lapsed" else "")
            text = (f"{first} WorkPal won't call you from it until you verify it again in "
                    f"Settings > Business.{tail}")
    elif kind == "on_hold":
        subject = "Your WorkPal number is on hold"
        text = (f"Your plan ended. We're holding {shown} for you until {hold_until}. "
                "Restart your plan and it's yours again. You can still call WorkPal "
                "from the app.")
    else:
        raise ValueError("unknown notice")
    return {"from": sender, "to": [to.strip()], "subject": subject, "text": text}


def send_owner_number_email(*, kind: str, to: str, number: str, hold_until: str = "",
                            calling_line: str = "",
                            env: Mapping[str, str] | None = None,
                            opener: Opener | None = None) -> bool:
    """Email the owner about their own number. True only on a 2xx. Never
    logs the address or the number."""
    env = os.environ if env is None else env
    key = (env.get("RESEND_API_KEY") or "").strip()
    if not key or not owner_address_ok(to):
        return False
    message = build_owner_number_message(
        kind=kind, to=to, number=number, hold_until=hold_until, calling_line=calling_line,
        sender=(env.get("MWP_ALERT_FROM") or "").strip() or DEFAULT_FROM,
        support=(env.get("MWP_SUPPORT_EMAIL") or "").strip() or DEFAULT_SUPPORT)
    return _post(message, key, opener, what=f"owner number notice ({kind})")


def send_long_wait_alert(*, waiting: int, env: Mapping[str, str] | None = None,
                         opener: Opener | None = None) -> bool:
    """WP82c-2: support hears once per business that a business on a plan
    has waited 30 days for a number. Counts only."""
    env = os.environ if env is None else env
    key = (env.get("RESEND_API_KEY") or "").strip()
    if not key:
        return False
    message = {
        "from": (env.get("MWP_ALERT_FROM") or "").strip() or DEFAULT_FROM,
        "to": [(env.get("MWP_SUPPORT_EMAIL") or "").strip() or DEFAULT_SUPPORT],
        "subject": "A paying business has waited 30 days for a number",
        "text": (f"{int(waiting)} business(es) on a trial or paid plan have waited 30 days "
                 "for a WorkPal number. Add numbers to the pool: "
                 "python -m mwp_voice.number_pool add <number> ..."),
    }
    return _post(message, key, opener, what="long wait for a number")


_AUTOBUY_LINES = {
    "own_caller_id_daily_max": ("Own-number code sends hit the daily cap",
                                "WorkPal stopped sending own-number verification codes "
                                "today: the daily cap (MWP_OWN_CALLER_ID_DAILY_MAX) was "
                                "reached. Check for abuse before raising it."),
    "total_cap": ("Number auto-buy stopped at its total cap",
                  "WorkPal has bought {bought} number(s), its cap of {cap}. {waiting} "
                  "business(es) are waiting. Buy numbers by hand and add them with "
                  "python -m mwp_voice.number_pool add <number> ..., or raise "
                  "MWP_NUMBER_AUTOBUY_TOTAL."),
    "near_total_cap": ("Number auto-buy is near its total cap",
                       "WorkPal has bought {bought} of its {cap} number(s). Raise "
                       "MWP_NUMBER_AUTOBUY_TOTAL if more signups are expected."),
    "project_cap": ("Number auto-buy stopped: the LiveKit project is at its cap",
                    "The LiveKit project holds {held} number(s), the cap of {cap}. "
                    "{waiting} business(es) are waiting. Check the project's number quota "
                    "and MWP_NUMBER_AUTOBUY_PROJECT_MAX."),
    "sign_in": ("Number auto-buy can't sign in to LiveKit",
                "LiveKit refused the phone-number call (HTTP {status}). Check that the "
                "LiveKit API key may buy numbers (project Write role). Buying is paused "
                "for an hour at a time until it works."),
    "livekit_error": ("Number auto-buy: a LiveKit call failed",
                      "A LiveKit phone-number call failed (HTTP {status}, 0 = no answer). "
                      "Buying is paused for an hour at a time."),
    "order_dropped": ("Number auto-buy dropped an order LiveKit never listed",
                      "An auto-buy order wasn't listed by LiveKit within 10 minutes and "
                      "was dropped. Check the LiveKit project for a number held by nobody "
                      "and add it with python -m mwp_voice.number_pool add <number> ... "
                      "if it is there."),
    "state_unreadable": ("Number auto-buy state can't be read",
                         "The auto-buy state file next to the number pool can't be read, "
                         "so nothing is bought. Fix or remove it after checking LiveKit "
                         "for a number bought but not in the pool."),
}


def send_autobuy_alert(kind: str, counts: Mapping[str, int], *,
                       env: Mapping[str, str] | None = None,
                       opener: Opener | None = None) -> bool:
    """WP82c-4a: tell support about the number auto-buy. Counts only."""
    env = os.environ if env is None else env
    key = (env.get("RESEND_API_KEY") or "").strip()
    if not key or kind not in _AUTOBUY_LINES:
        return False
    subject, text = _AUTOBUY_LINES[kind]
    values = {k: int(v) for k, v in counts.items()}
    for name in ("bought", "cap", "waiting", "held", "status"):
        values.setdefault(name, 0)
    message = {
        "from": (env.get("MWP_ALERT_FROM") or "").strip() or DEFAULT_FROM,
        "to": [(env.get("MWP_SUPPORT_EMAIL") or "").strip() or DEFAULT_SUPPORT],
        "subject": subject,
        "text": text.format(**values),
    }
    return _post(message, key, opener, what="number autobuy")


def _post(message: Mapping[str, Any], key: str, opener: Opener | None, *, what: str) -> bool:
    """Send one Resend message. True only on a 2xx; never raises."""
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
        logger.info("support alert: sent for %s", what)
        return True
    logger.warning("support alert: unexpected status %s", status)
    return False
