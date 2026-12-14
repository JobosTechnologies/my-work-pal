"""WP79e-1b-1: routines on a call and in Slack.

The owner sets up, changes, pauses, resumes and removes a routine in plain
words. Set-up, a change and a remove are asked back first and happen only
on the owner's own clear yes heard after the question (on a call, after it
finished playing; in Slack, in a later message), within ten minutes: the
WP79g-3a rule, with its own hold file per channel so a routine question
and a switch question never replace each other. Pause and resume happen at
once (one step undoes them, as in the app).

A routine only drafts. Nothing here approves, sends or touches the queue:
a yes in Slack sets up a routine, never a send. Every change goes through
the same ``RoutinesStore`` the app uses. Off unless ``MWP_ROUTINES_VOICE=1``
with ``MWP_ROUTINES=1``.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import threading
from pathlib import Path
from typing import Any, Mapping, Sequence

from . import routines as rt

VOICE_FLAG = "MWP_ROUTINES_VOICE"
HOLD_SECONDS = 600
HOLD_VIAS = ("call", "slack")
# Each question's own words: on a call it counts as heard once a turn that
# carried them finished playing, uninterrupted.
ASKED = {"create": "set that up?", "change": "move your", "remove": "remove your"}

OFF = ("Say: \"I can't change routines here yet. In the WorkPal app, go to Everyday "
       "jobs.\"")


def on(env: Mapping[str, str] | None = None) -> bool:
    env = os.environ if env is None else env
    return rt.on(env) and str(env.get(VOICE_FLAG, "")).strip() == "1"


class Ask(ValueError):
    """Something to ask or say before anything can be held or changed."""


# -- the question waiting for a yes, one per channel, on disk ----------------------------


def hold_path(root: Path, via: str) -> Path:
    if via not in HOLD_VIAS:
        raise Ask("Routines by voice work only on a call or in Slack.")
    return Path(root) / f"routine-hold.{via}.json"


def hold(root: Path, via: str, question: Mapping[str, Any], now: float, heard: bool) -> None:
    if question.get("action") not in ASKED:
        raise Ask("That isn't a routine question.")
    target = hold_path(root, via)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=target.name + ".", suffix=".tmp", dir=str(target.parent))
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump({**question, "via": via, "at": now, "heard": heard}, fh)
    os.replace(tmp, target)


def _valid(data: Any, via: str, now: float) -> dict[str, Any] | None:
    if not isinstance(data, dict) or data.get("via") != via or data.get("action") not in ASKED:
        return None
    try:
        at = float(data["at"])
    except (KeyError, TypeError, ValueError):
        return None
    if not 0 <= now - at <= HOLD_SECONDS:
        return None
    return {**data, "at": at, "heard": data.get("heard") is True}


def held(root: Path, via: str, now: float) -> dict[str, Any] | None:
    try:
        data = json.loads(hold_path(root, via).read_text(encoding="utf-8"))
    except (OSError, ValueError, Ask):
        return None
    return _valid(data, via, now)


def mark_heard(root: Path, via: str, now: float, spoken: str) -> bool:
    """A call: the question finished playing, so a yes from now on counts."""
    found = held(root, via, now)
    if found is None or found["heard"] or ASKED[found["action"]] not in str(spoken).lower():
        return False
    if held(root, via, now) != found:     # replaced since the read: leave it unheard
        return False
    question = {k: v for k, v in found.items() if k not in ("via", "at", "heard")}
    hold(root, via, question, now, heard=True)
    return True


def unhear(root: Path, via: str, now: float) -> None:
    """WorkPal asked something else since ("Are you still there?"): a yes now
    answers that, so the routine question must be heard again."""
    found = held(root, via, now)
    if found is None or not found["heard"]:
        return
    question = {k: v for k, v in found.items() if k not in ("via", "at", "heard")}
    hold(root, via, question, now, heard=False)


def take(root: Path, via: str, now: float, at: float) -> dict[str, Any] | None:
    """Claim the held question once, in any process: rename first, then act
    only if it is the very question the yes was checked against."""
    try:
        path = hold_path(root, via)
    except Ask:
        return None
    claimed = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.claimed")
    try:
        os.replace(path, claimed)
    except OSError:
        return None
    try:
        data = json.loads(claimed.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    finally:
        claimed.unlink(missing_ok=True)
    found = _valid(data, via, now)
    if found is None or not found["heard"] or found["at"] != at:
        return None
    return found


def drop(root: Path, via: str) -> None:
    try:
        hold_path(root, via).unlink(missing_ok=True)
    except (OSError, Ask):
        pass


# -- words -------------------------------------------------------------------------------


def short_clock(hhmm: str) -> str:
    """'09:00' -> '9', '09:15' -> '9:15', '13:00' -> '1'."""
    hour, minute = (int(x) for x in hhmm.split(":"))
    return f"{hour % 12 or 12}" + (f":{minute:02d}" if minute else "")


def _ampm(hhmm: str) -> str:
    hour = int(hhmm.split(":")[0])
    return short_clock(hhmm) + (" AM" if hour < 12 else " PM")


def describe(routine: Mapping[str, Any]) -> str:
    """'Mondays at 9', 'every day at 9', 'the 1st of each month at 9'."""
    words = rt.cadence_words(routine)
    if routine.get("cadence") != "weekly":
        words = words[:1].lower() + words[1:]
    return f"{words} at {short_clock(str(routine['time']))}"


def label(routine: Mapping[str, Any]) -> str:
    """'Monday 9 AM' for the remove question."""
    cadence = routine.get("cadence")
    if cadence == "weekly":
        when = rt._join([rt.DAY_NAMES[d] for d in routine.get("days") or []])
    else:
        when = {"daily": "daily", "weekdays": "weekday"}.get(str(cadence), "monthly")
    return f"{when} {_ampm(str(routine['time']))}"


def _to_words(schedule: Mapping[str, Any]) -> str:
    words = rt.cadence_words(schedule)
    if schedule.get("cadence") != "weekly":
        words = words[:1].lower() + words[1:]
    return f"{words} at {rt._spoken_clock(schedule)}"


def readback(question: Mapping[str, Any], slack: bool) -> str:
    tail = " Reply yes to confirm." if slack else ""
    return str(question["text"]) + tail


# -- what the owner said, as a schedule ---------------------------------------------------

_DAYS = {name.lower(): i for i, name in enumerate(rt.DAY_NAMES)}
_DAYS.update({name.lower(): i for i, name in enumerate(rt.DAY_SHORT)})
_OTHER_WEEK = ("every other week", "biweekly", "bi-weekly", "fortnightly", "every two weeks",
               "every_other_week", "every other")


def _days_of(days: Any) -> list[int]:
    if isinstance(days, str):
        days = [w for w in re.split(r"[^A-Za-z0-9]+", days) if w and w.lower() != "and"]
    out = []
    for d in days or []:
        if isinstance(d, int) and not isinstance(d, bool) and 0 <= d <= 6:
            out.append(d)
            continue
        key = str(d).strip().lower()
        if key not in _DAYS and key.endswith("s"):
            key = key[:-1]                       # "Mondays"
        if key in _DAYS:
            out.append(_DAYS[key])
        elif key:
            raise Ask("Which day of the week?")
    return sorted(set(out))


def _time_of(text: Any, days: Sequence[int]) -> str:
    raw = str(text or "").strip()
    if not raw:
        on_days = rt._join([rt.DAY_NAMES[d] + "s" for d in days])
        raise Ask(f"What time on {on_days}?" if on_days else "What time?")
    match = re.fullmatch(r"(\d{1,2}):(\d{2})", raw)
    if not match or not (0 <= int(match[1]) <= 23 and 0 <= int(match[2]) <= 59):
        raise Ask("What time? For example 9 in the morning.")
    hour, minute = int(match[1]), int(match[2])
    if minute % rt.SNAP_MINUTES:
        low = hour * 60 + minute - minute % rt.SNAP_MINUTES
        high = min(low + rt.SNAP_MINUTES, 23 * 60 + 45)
        a, b = (f"{t // 60:02d}:{t % 60:02d}" for t in (low, high))
        raise Ask(f"I can do {short_clock(a)} or {short_clock(b)}. Which one?")
    return f"{hour:02d}:{minute:02d}"


def schedule_from(cadence: Any = "", time: Any = "", days: Any = None,
                  day_of_month: Any = None) -> dict[str, Any]:
    """A schedule from the tool's arguments, or Ask with the one question
    to ask the owner. Never a guess."""
    word = str(cadence or "").strip().lower()
    day_list = _days_of(days)
    if any(w in word for w in _OTHER_WEEK):
        when = (f"Every {rt._join([rt.DAY_NAMES[d] for d in day_list])}" if day_list
                else "Every week")
        at = f" at {short_clock(_time_of(time, day_list))}" if str(time or "").strip() else ""
        raise Ask(f"I can't do every other week yet. {when}{at} instead?")
    word = {"every day": "daily", "day": "daily", "everyday": "daily", "weekday": "weekdays",
            "week": "weekly", "month": "monthly"}.get(word, word)
    if not word:
        word = "weekly" if day_list else "monthly" if day_of_month not in (None, "") else ""
    if word not in rt.CADENCES:
        raise Ask("How often: every day, weekdays, one day a week, or once a month?")
    if word == "weekly" and not day_list:
        raise Ask("Which day of the week?")
    body: dict[str, Any] = {"cadence": word, "time": _time_of(time, day_list if word == "weekly"
                                                              else [])}
    if word == "weekly":
        body["days"] = day_list
    if word == "monthly":
        try:
            n = int(str(day_of_month).strip())
        except (TypeError, ValueError):
            raise Ask("Which day of the month, from 1 to 28?") from None
        if 29 <= n <= 31:
            raise Ask(f"Not every month has a {rt._ordinal(n)}. The 28th instead?")
        if not 1 <= n <= 28:
            raise Ask("Which day of the month, from 1 to 28?")
        body["day_of_month"] = n
    try:
        return rt.clean_schedule(body)
    except rt.ScheduleError as exc:
        raise Ask(str(exc)) from None


# -- which routine ------------------------------------------------------------------------


def pick(routines: Sequence[Mapping[str, Any]], which: Any) -> dict[str, Any]:
    """The one routine the owner means, or Ask which one."""
    if not routines:
        raise Ask("You don't have any routines yet.")
    text = str(which or "").lower()
    found = list(routines)
    days = {i for name, i in _DAYS.items() if re.search(rf"\b{name}s?\b", text)}
    if days:
        found = [r for r in found if r.get("cadence") == "weekly" and days <= set(r.get("days") or [])]
    if "weekday" in text:
        found = [r for r in found if r.get("cadence") == "weekdays"]
    elif re.search(r"\b(every day|daily)\b", text):
        found = [r for r in found if r.get("cadence") == "daily"]
    nth = re.search(r"\b(\d{1,2})(?:st|nd|rd|th)\b", text)
    if nth or "month" in text:
        found = [r for r in found if r.get("cadence") == "monthly"
                 and (not nth or int(r.get("day_of_month") or 0) == int(nth[1]))]
    at = re.search(r"\b(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)?(?!st|nd|rd|th)\b",
                   re.sub(r"\b\d{1,2}(?:st|nd|rd|th)\b", " ", text))
    if at:
        hour, minute = int(at[1]) % 12, int(at[2] or 0)
        half = (at[3] or "").replace(".", "")
        found = [r for r in found if (int(str(r["time"])[:2]) % 12, int(str(r["time"])[3:]))
                 == (hour, minute)
                 and (not half or (int(str(r["time"])[:2]) >= 12) == (half == "pm"))]
    if len(routines) == 1:
        if found or not text.strip():
            return dict(routines[0])
        raise Ask(f"I don't see that one. Your only invoice chase runs {describe(routines[0])}.")
    if len(found) == 1 and text.strip():
        return dict(found[0])
    lead = "I don't see that one. " if text.strip() and not found else ""
    shown = found if 2 <= len(found) <= 3 else list(routines)
    if len(shown) > 3:
        raise Ask(f"{lead}You have {rt.count_word(len(routines))} invoice chases. Which one? "
                  "Tell me when it runs, like Mondays at 9.")
    plain = [describe(r) for r in shown]
    names = list(plain)
    for i, r in enumerate(shown):
        if plain.count(plain[i]) > 1:             # 9 AM and 9 PM read the same
            words = describe(r).rsplit(" at ", 1)[0]
            names[i] = f"{words} at {rt._spoken_clock(r)}"
    listed = (" or ".join(names) if len(names) == 2
              else ", ".join(names[:-1]) + ", or " + names[-1])
    raise Ask(f"{lead}Which one: {listed}?")


# -- the questions and the changes ---------------------------------------------------------


def create_question(store: rt.RoutinesStore, schedule: Mapping[str, Any]) -> dict[str, Any]:
    existing = store.all()
    if len(existing) >= rt.MAX_ROUTINES:
        raise Ask(f"You have {rt.count_word(rt.MAX_ROUTINES)} routines, the most I can keep. "
                  "Remove one first, then ask me again.")
    draft = {"kind": "chase_invoices", **schedule}
    shape = rt._shape("chase_invoices", schedule)
    if any(rt._shape(str(r.get("kind")), r) == shape for r in existing):
        raise Ask(f"I already chase your invoices {rt._on_words(draft)} at "
                  f"{short_clock(str(schedule['time']))}.")
    return {"action": "create", "kind": "chase_invoices", "schedule": dict(schedule),
            "text": rt.readback(draft)}


def change_question(store: rt.RoutinesStore, routine: Mapping[str, Any],
                    schedule: Mapping[str, Any]) -> dict[str, Any]:
    if rt._shape(str(routine.get("kind")), routine) == rt._shape(str(routine.get("kind")),
                                                                 schedule):
        raise Ask(f"It already runs {describe(schedule)}.")
    shape = rt._shape(str(routine.get("kind")), schedule)
    if any(r.get("id") != routine.get("id") and rt._shape(str(r.get("kind")), r) == shape
           for r in store.all()):
        raise Ask(f"Another routine already chases your invoices {rt._on_words(schedule)} at "
                  f"{short_clock(str(schedule['time']))}.")
    return {"action": "change", "routine_id": routine["id"], "schedule": dict(schedule),
            "text": f"Move your invoice chase from {describe(routine)} to "
                    f"{_to_words(schedule)}?"}


def remove_question(routine: Mapping[str, Any]) -> dict[str, Any]:
    return {"action": "remove", "routine_id": routine["id"],
            "text": f"Remove your {label(routine)} invoice chase? Reminders it already drafted "
                    "stay in your approvals."}


def moved_line(moved: Mapping[str, Any], now: Any, tz: Any) -> str:
    """After a move, on a call, in Slack or on the card (WP79e-1b-3a)."""
    if moved.get("paused"):
        return "Done. It's still paused, so it won't run until you resume it."
    first = rt.next_run(moved, now, tz)
    return f"Done. Next run {rt.day_words(first)}." if first else "Done."


def apply(store: rt.RoutinesStore, question: Mapping[str, Any], now: Any, tz: Any) -> str:
    """Do the held question after the owner's yes. Returns the line to say."""
    action = question["action"]
    if action in ("create", "change"):
        try:
            schedule = rt.clean_schedule(question["schedule"])
        except rt.ScheduleError as exc:
            raise rt.RoutineError("bad_schedule", str(exc)) from None
    if action == "create":
        made = store.create(str(question["kind"]), schedule, now=now)
        return rt.created_line(made, now, tz)
    if action == "change":
        moved = store.reschedule(str(question["routine_id"]), schedule, now=now)
        return moved_line(moved, now, tz)
    gone = store.remove(str(question["routine_id"]))
    return rt.removed_line(gone)


def waiting_line(n: int, routine: Mapping[str, Any], tz: Any) -> str:
    """' Its three reminders from Monday are still waiting for you.'"""
    if n <= 0:
        return ""
    when = rt._parse((routine.get("last_run") or {}).get("at"))
    day = f" from {rt.DAY_NAMES[when.astimezone(tz).weekday()]}" if when else ""
    what = "reminder" if n == 1 else "reminders"
    verb = "is" if n == 1 else "are"
    return f" Its {rt.count_word(n)} {what}{day} {verb} still waiting for you."


def prompt_line(env: Mapping[str, str] | None = None, *, slack: bool = False) -> str:
    """The instruction bullet, or nothing until the flag is on."""
    if not on(env):
        return ""
    return ("- Routines (a standing invoice chase that only drafts): to set one up, change its "
            "schedule, pause, resume or remove it, call set_up_routine, change_routine, "
            "pause_routine, resume_routine or remove_routine and say what it returns. Pass the "
            "time as 24-hour HH:MM; if the owner gave an hour from 1 to 6 without morning or "
            "evening, ask \"Morning or evening?\" first. If it returns a question, ask exactly "
            "that, and call apply_routine only after their clear yes to it. If they say no, "
            "call nothing. A routine never sends anything; its drafts each wait for a yes."
            + (" In Slack the owner's typed yes, in a later message, confirms a routine only; "
               "it never approves or sends anything. Asked to send all, say: \"I can't send "
               "from Slack. Open Approvals in the WorkPal app, or say yes on your next call.\""
               if slack else "") + "\n")
