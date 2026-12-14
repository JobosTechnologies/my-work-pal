"""WP79e-1b-2: send one routine run's reminders on a call, with one yes and
one keypad PIN.

The call's own door, made for a list:

* Only drafts that are exactly what the chase made are offered: still
  waiting, an email, from this run, its body still the chase text for its
  invoice, the invoice still overdue, and five at most on a call.
* The read-back names every draft by its exact recipient address, its
  exact subject and its amount. It counts as heard only when one turn
  that played to the end carried all of them (WorkPal reads it word for
  word; anything paraphrased is never heard, so nothing can be approved).
* Only an exact yes counts ("yes", "send all three"); "yes but skip Cole"
  is not a yes.
* The PIN is always needed, typed on the keypad. A wrong PIN counts
  against every draft in the list.
* After the PIN, the list is read again under the routines lock. If
  anything about it changed, nothing is approved.

Dark until MWP_ROUTINES_BATCH_CALL=1 (with MWP_ROUTINES_VOICE=1 and
MWP_ROUTINES=1).
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import routine_voice as rv
from . import routines as rt

FLAG = "MWP_ROUTINES_BATCH_CALL"
CALL_MAX = 5                       # the most read out on a call (the app sends up to 10)
SEND_TYPES = ("gmail.send", "mail.send")
KEY_PREFIX = "run:"
_ORDINALS = ("First", "Second", "Third", "Fourth", "Fifth")
_CURRENCY = {"USD": ("$", ""), "EUR": ("", " euros"), "GBP": ("", " pounds"),
             "CAD": ("", " Canadian dollars"), "AUD": ("", " Australian dollars")}
DEFAULT_REASON = "the email service didn't confirm it"

FLAG_OFF = "I can go through them one by one, or you can send them all at once in the app."
NOTHING = "Nothing from your invoice chase is waiting for you."
NO_PIN = ("Sending these needs your call PIN, and you haven't set one. Set it in the app's "
          "Settings. Nothing has gone out.")
NO_GATE = ("I can't send these together on this call. Nothing has gone out. We can go one by "
           "one, or tap Send all in the app.")
LOCKED = ("PIN approvals are locked for a while after wrong PIN tries, to keep your account "
          "safe. Nothing has gone out. It unlocks on its own.")
# WP79e-1b-2b: the PIN record can't be read; this pause doesn't clear on its own.
from .pin_gate import STORE_PAUSED_BATCH as STORE_PAUSED  # noqa: E402
CHANGED = "The list changed since I read it, so nothing went out. Want me to read it again?"
ALL_EDITED = "These reminders were changed, so we'll go through them one by one."
FINISH_FIRST = "First, let's finish this one. Type your PIN, then press #."
HELD_SOME = ("One of these reminders is on hold after wrong PIN tries, so I can't send these "
             "together. Nothing has gone out. You can clear the hold in the app.")
NOT_APPROVED = "I couldn't approve it"


def wrong_pin(left: int, spoken: bool) -> str:
    tries = f"You have {left} {'try' if left == 1 else 'tries'} left."
    if spoken:
        return ("That counts as a try, because I heard you speak. Type your PIN, then press #. "
                + tries)
    return f"That PIN didn't match. Type it again, then press #. {tries}"


def on(env: Mapping[str, str] | None = None) -> bool:
    env = os.environ if env is None else env
    return rv.on(env) and str(env.get(FLAG) or "").strip() == "1"


# -- words ------------------------------------------------------------------------------


def _all(n: int) -> str:
    """'it', 'both', 'all three'."""
    return "it" if n == 1 else "both" if n == 2 else f"all {rt.count_word(n)}"


def money(amount: str) -> tuple[str, str, str]:
    """('$1,200.00', '1,200.00', '$') from the chase's own 'USD 1,200.00'.

    The figure stays digits so it can be checked in what was spoken; the
    voice says it in words. Other currencies use the currency's name.
    """
    text = str(amount or "").strip()
    m = re.fullmatch(r"([A-Za-z]{3})\s+([\d,]+(?:\.\d+)?)", text)
    if not m:
        return text, text, ""
    code, figure = m[1].upper(), m[2]
    pre, post = _CURRENCY.get(code, ("", f" {code}"))
    return f"{pre}{figure}{post}", figure, (pre or post).strip()


def chase_name(routine: Mapping[str, Any]) -> str:
    """'Monday', 'daily', 'weekday', 'monthly', or '' (several days)."""
    cadence = routine.get("cadence")
    if cadence == "weekly":
        days = list(routine.get("days") or [])
        return rt.DAY_NAMES[days[0]] if len(days) == 1 else ""
    return {"daily": "daily", "weekdays": "weekday", "monthly": "monthly"}.get(str(cadence), "")


def _line(item: Mapping[str, Any]) -> str:
    return (f"{item['who']}: {item['money']}, to {item['to']}, "
            f"subject {item['subject']}.")


def _names(names: Sequence[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def edited_line(names: Sequence[str]) -> str:
    if not names:
        return ""
    if len(names) == 1:
        return (f"{names[0]}'s reminder was changed, so it isn't in this batch. "
                "I'll ask about it on its own.")
    return (f"{_names([n + chr(39) + 's' for n in names])} reminders were changed, so they "
            "aren't in this batch. I'll ask about them on their own.")


def cleared_line(names: Sequence[str]) -> str:
    """Drafts whose invoice is no longer overdue: left out, and said."""
    if not names:
        return ""
    if len(names) == 1:
        return f"{names[0]}'s invoice isn't overdue anymore, so I left that reminder out."
    return (f"{_names([n + chr(39) + 's' for n in names])} invoices aren't overdue anymore, so I "
            "left those reminders out.")


def question(n: int) -> str:
    return "Send it?" if n == 1 else "Send both?" if n == 2 else f"Send all {rt.count_word(n)}?"


def readback(routine: Mapping[str, Any], items: Sequence[Mapping[str, Any]],
             edited: Sequence[str] = (), cleared: Sequence[str] = ()) -> str:
    """The batch read-back, word for word."""
    name = chase_name(routine)
    opening = f"Your {name} invoice chase" if name else "Your invoice chase"
    n = len(items)
    if n == 1:
        parts = [f"{opening} drafted one reminder.", _line(items[0])]
    else:
        head = f"{opening} drafted {rt.count_word(n)} reminders"
        symbols = {i["symbol"] for i in items}
        if n >= 4 and len(symbols) == 1 and all(i["symbol"] == "$" for i in items):
            total = sum(float(i["figure"].replace(",", "")) for i in items)
            head += f", ${total:,.2f} in all"
        parts = [head + "."]
        parts += [f"{_ORDINALS[k]}, {_line(item)}" for k, item in enumerate(items)]
    if cleared:
        parts.append(cleared_line(cleared))
    if edited:
        parts.append(edited_line(edited))
    parts.append(question(n))
    return " ".join(parts)


def too_many(n: int) -> str:
    word = rt.count_word(n)
    return (f"Your invoice chase drafted {word} reminders. That's too many to read out on a "
            f"call. Tap Send all {word} in the app, or we can go one by one.")


def in_app(n: int) -> str:
    what = _all(n)
    return (f"Sending {what} needs your PIN, and this call has no keypad. Tap Send {what} in "
            "the app. Nothing goes out until you do.")


def held_line(who: str) -> str:
    return (f"{who}'s reminder is on hold after wrong PIN tries, so I can't send these "
            "together. Nothing has gone out. You can clear the hold in the app.")


def held_now(n: int) -> str:
    them = "it" if n == 1 else "both" if n == 2 else f"all {rt.count_word(n)}"
    return (f"That PIN didn't match three times, so I've held {them}. Nothing has gone out. "
            "You can clear the hold in the app.")


def pin_prompt(n: int) -> str:
    return (f"Type your PIN on your keypad, then press # to send {_all(n)}. Don't say anything "
            "until you press #. Anything you say counts as a wrong try.")


def which(n: int) -> str:
    return f"I can send {_all(n)}, or go one by one. Which?"


def sent_line(items: Sequence[Mapping[str, Any]], results: Mapping[str, tuple[bool, str]],
              next_day: str = "") -> str:
    """What the owner hears after the sends, from each recorded outcome.

    A draft never approved certainly did not go (it is still in the app);
    a send that failed may have gone, so the owner checks Sent mail.
    """
    n = len(items)
    outcome = {i["id"]: results.get(i["id"], (False, "")) for i in items}
    sent = [i for i in items if outcome[i["id"]][0]]
    unapproved = [i for i in items if not outcome[i["id"]][0]
                  and outcome[i["id"]][1] == NOT_APPROVED]
    failed = [i for i in items if not outcome[i["id"]][0] and i not in unapproved]
    if len(sent) == n:
        done = "Sent it." if n == 1 else f"Sent {_all(n)}."
        return f"{done} Your invoice chase runs again {next_day}." if next_day else done
    if len(unapproved) == n:
        return ("Nothing went out. I couldn't approve it, so it's still in the app." if n == 1 else
                "Nothing went out. I couldn't approve them, so they're still in the app.")
    parts = []
    if sent:
        parts.append(f"Sent {rt.count_word(len(sent))} of {rt.count_word(n)}.")
    if unapproved:
        one = len(unapproved) == 1
        parts.append(f"{_names([i['who'] + chr(39) + 's' for i in unapproved])} didn't go out: "
                     f"I couldn't approve {'it' if one else 'them'}. Check "
                     f"{'it' if one else 'them'} in the app.")
    if failed:
        reason = next((outcome[i["id"]][1] for i in failed if outcome[i["id"]][1]), "") \
            or DEFAULT_REASON
        if n == 1:
            parts.append(f"It may not have gone: {reason}.")
        elif len(failed) == n:
            parts.append(f"I can't confirm any of the {rt.count_word(n)} went out: {reason}.")
        else:
            parts.append(f"{_names([i['who'] + chr(39) + 's' for i in failed])} may not have "
                         f"gone: {reason}.")
        parts.append("Check your Sent mail before trying again.")
    return " ".join(parts)


# -- heard and yes ---------------------------------------------------------------------


def heard_in(items: Sequence[Mapping[str, Any]], text: str, readback_text: str = "") -> bool:
    """One spoken turn carried the whole read-back word for word (so each
    address, subject and amount sits on its own line, in order), and every
    draft's exact address, subject and amount. Paraphrased away means not
    heard."""
    said = re.sub(r"\s+", " ", str(text or ""))
    if not items or question(len(items)) not in said:
        return False
    if readback_text and re.sub(r"\s+", " ", readback_text).strip() not in said:
        return False
    for item in items:
        if item["to"] not in said or item["subject"] not in said or item["figure"] not in said:
            return False
        if item["symbol"] and item["symbol"] not in said:
            return False
    return True


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", " ", str(text or "").lower())).strip()


def exact_yes(text: str, n: int) -> bool:
    """Only these count for a batch: no extra words at all."""
    word = rt.count_word(n)
    allowed = {"yes", "yeah", "yep", "go ahead", "send them", "send it", "send both",
               f"send all {word}", f"send all {n}"}
    if n != 1:
        allowed.discard("send it")
    if n != 2:
        allowed.discard("send both")
    return _norm(text) in allowed


# -- what may be offered ---------------------------------------------------------------


def _template_ok(payload: Mapping[str, Any], who: str, due: Any = None) -> bool:
    """The body is still the chase text for this invoice: the customer's
    name, the amount, and the invoice's own due date (days overdue as
    written when it was drafted)."""
    from .jobs import chase_body, chase_subject

    inv = str(payload.get("invoice_id") or "")
    body = str(payload.get("body") or "")
    if not inv or str(payload.get("subject") or "") != chase_subject(inv):
        return False
    marks = ("\x00WHO\x00", "\x00AMT\x00", "\x00DUE\x00", "\x00DAYS\x00")
    shape = re.escape(chase_body(*marks[:1], inv, *marks[1:]))
    for mark, pattern in zip(marks, (r"(?P<who>.+?)", r"(?P<amt>[A-Z]{3} [\d,]+\.\d{2})",
                                     r"(?P<due>[^\n]+?)", r"(?P<days>\d+)")):
        shape = shape.replace(re.escape(mark), pattern, 1)
    m = re.fullmatch(shape, body)
    if not m or m["who"] != (who or "there"):
        return False
    return due in (None, "") or m["due"] == str(due)


def offered(bridge: Any, routine: Mapping[str, Any], *,
            overdue: Mapping[str, Mapping[str, Any]] | None = None,
            ) -> tuple[list[dict[str, Any]], list[str], list[str]]:
    """The run's drafts a batch may send, the names left out as edited, and
    the names left out because their invoice is no longer overdue."""
    import state_db

    run_id = str((routine.get("last_run") or {}).get("run_id") or "")
    waiting = rt.waiting_items(Path(bridge.root), bridge.config, routine,
                               state_of=bridge.action_state)
    if overdue is None:
        from . import core_five

        overdue = {str(i.get("id") or ""): i for i in
                   core_five.collect_bookkeeper_detail(bridge.config, bridge.root)
                   .get("overdue") or []}
    items, edited, cleared = [], [], []
    for item in waiting:
        action = state_db.get_pending_action(bridge.config, str(item.get("id") or ""))
        if not isinstance(action, Mapping) or action.get("state") != "requested":
            continue
        payload = action.get("payload") if isinstance(action.get("payload"), Mapping) else {}
        who = str(item.get("who") or "")
        if ((action.get("type") or action.get("action_type")) not in SEND_TYPES
                or payload.get("source") != "invoice_chase"
                or str(payload.get("routine_run") or "") != run_id or not run_id
                or not payload.get("to")):
            continue
        invoice = overdue.get(str(payload.get("invoice_id") or ""))
        if invoice is None:
            cleared.append(who or str(payload.get("to")))   # not overdue now: left out, said
            continue
        if not _template_ok(payload, who, invoice.get("due_date")):
            edited.append(who or str(payload.get("to")))
            continue
        m = re.search(r" for ([A-Z]{3} [\d,]+\.\d{2}) was due", str(payload.get("body")))
        said, figure, symbol = money(m[1] if m else str(item.get("amount") or ""))
        items.append({"id": str(action["id"]), "who": who or str(payload["to"]),
                      "to": str(payload["to"]), "subject": str(payload["subject"]),
                      "money": said, "figure": figure, "symbol": symbol,
                      "body": str(payload.get("body") or "")})
    return items, edited, cleared


def same(read: Sequence[Mapping[str, Any]], now: Sequence[Mapping[str, Any]]) -> bool:
    """The list is exactly what was read back: same drafts, same words."""
    keys = ("id", "to", "subject", "figure", "symbol", "body")
    return (len(read) == len(now)
            and sorted(tuple(i[k] for k in keys) for i in read)
            == sorted(tuple(i[k] for k in keys) for i in now))


def prompt_line(env: Mapping[str, str] | None = None) -> str:
    if not on(env):
        return ""
    return ("- Sending a routine's reminders at once: when the owner asks to send the reminders "
            "their invoice chase drafted, call read_back_run and read its text word for word, "
            "every address and subject as written. Then stop and listen: the call itself hears "
            "their yes, asks for the PIN and sends. Never call execute for those reminders, and "
            "never read any digits of a PIN.\n")
