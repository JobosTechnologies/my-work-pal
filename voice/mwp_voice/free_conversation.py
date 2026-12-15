#!/usr/bin/env python3
"""Free conversation mode: a real LLM talks; the foundation stays guarded.

The scripted engine (conversation.py) walks a call through fixed steps.
This module is the other mode: an LLM converses freely — listening,
following the owner's intent, changing subject when the owner does — and
the foundation bridge is exposed to it as tools (brief, queue, propose,
execute, audit, cancel).

The approval separation is unchanged, and it does not rest on the LLM's
good behaviour:

* The tools can read, propose, cancel, and execute. None of them can
  approve. ``execute`` refuses unless the action's state is ``approved``.
* Approval still comes only from :class:`ApprovalGateway`, and the only
  road to it here is :meth:`FreeCallState.note_owner_utterance` — worker
  code, not a tool. The worker feeds it the owner's actual transcribed
  words; it runs the same deterministic decision vocabulary as the
  scripted engine (:func:`conversation.classify_decision`), and only a
  clear yes, spoken while a read-back is outstanding, is handed to the
  gateway. The LLM cannot call it, name it, or fake its input.
* The read-back must also have been *delivered* before a yes counts
  (WP22): proposing or reading back registers the read-back as pending,
  and only the conversation flow — the worker, from the session's
  record of the assistant's completed, uninterrupted turn — marks it
  delivered (:meth:`FreeCallState.note_spoken` /
  :meth:`FreeCallState.note_readback_delivered`). A yes that barges in
  mid-read-back is dropped, not consumed: the read-back stays
  outstanding and a later yes, after delivery, still completes. A no
  is not gated; declining can only stop work.
* A critical item (foundation risk ``high``) with an owner PIN set adds
  the PIN step on the same road (WP19, pin_gate.py): the clear yes opens
  the step, and the gateway is handed the decision only after the hook
  verifies the owner's PIN, typed on the phone keypad (WP22: DTMF
  digits never become speech or transcript; WP40: a spoken PIN never
  verifies — speech is not a PIN channel). Failed
  attempts persist across calls (WP22): an item whose attempts were
  exhausted on an earlier call is locked, its PIN step does not open,
  and the hold clears only when the owner handles the item in the
  queue. No PIN configured means a call cannot approve a critical
  item at all (WP40): the hook refuses, the refusal is audit-logged,
  and the item waits for the app, where the owner is signed in. The
  same refusal applies on a call with no keypad (an in-app call),
  PIN or not. The LLM's part is only to ask for the
  PIN and wait — verification is worker code, like the yes itself.
* The system prompt carries the conduct (confirm the owner before sharing
  anything, read back recipient + subject before any send, a clear yes or
  it does not count) as how the assistant carries itself — guidance for
  the conversation, never the enforcement. Enforcement is the state
  check above, exactly as in scripted mode.
* The caller check (WP22): the worker verifies the inbound caller's
  number against the owner's configured number and passes the result
  in. An unverified caller gets limited mode, enforced here, not just
  in the prompt: every business tool refuses, the approval hook never
  fires, and the only working capability is leaving a message, which
  is recorded in the workspace. Outbound calls to the owner are
  verified by construction.
"""
from __future__ import annotations

from typing import Any

from .app_voice import IN_APP_CRITICAL_LINE
from .conversation import classify_decision
from .foundation_bridge import ApprovalRefused, SpokenPreview, VoiceBridge
from .pin_gate import PinGate, is_critical_risk
from .pin_gate import STORE_PAUSED_CALL, STORE_PAUSED_TOOL  # noqa: F401  (WP79e-1b-2b)
from .voice_config import DEFAULT_OPENING_STYLE, OPENING_STYLES, morning_greeting

_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August",
           "September", "October", "November", "December")


def _week_words(iso: str) -> str:
    """'2027-01-04' -> 'January 4' (WP79g-3)."""
    try:
        year, month, day = (int(x) for x in str(iso).split("-"))
        return f"{_MONTHS[month - 1]} {day}"
    except (ValueError, IndexError):
        return ""


def _today_line(now: Any = None, tz: Any = None) -> str:
    """'It is Wednesday, December 3, 2026, 7:31 AM (America/New_York). '"""
    from datetime import datetime, timezone as _tz

    from . import owner_brief

    zone = tz if tz is not None else owner_brief.owner_timezone({})
    moment = (now or datetime.now(_tz.utc)).astimezone(zone)
    clock = owner_brief.spoken_time(moment)
    name = getattr(zone, "key", None) or str(zone)
    # WP63: the model miscounted "Monday" by a day on a live call. It
    # no longer counts: the next seven days are listed, so a weekday
    # name is looked up, never worked out.
    from datetime import timedelta

    upcoming = ", ".join(
        f"{d.strftime('%A')} {d.strftime('%B')} {d.day}"
        for d in (moment + timedelta(days=i) for i in range(1, 8))
    )
    return (
        f"It is {moment.strftime('%A')}, {moment.strftime('%B')} {moment.day}, "
        f"{moment.year}, {clock} ({name}). The next seven days are: "
        f"{upcoming}. When the owner names a day of the week, take its "
        "date from that list; never work it out. "
    )


def build_instructions(
    *,
    assistant_name: str,
    business_name: str,
    owner_name: str,
    caller_verified: bool = True,
    morning_call: bool = False,
    now: Any = None,
    tz: Any = None,
    in_app: bool = False,
    opening_style: str = DEFAULT_OPENING_STYLE,
    root: Any = None,
    name_business: bool = False,
    unlock_offered: bool = False,
    unlocked: bool = False,
) -> str:
    """The free-mode system prompt: conduct, not steps.

    WP60: the verified prompt opens with the owner's local date and
    time, so "tomorrow at 2" resolves to a real day in their timezone.

    The opening style is the owner's own preference (voice_config's
    ``assistant.opening_style``, resolved by the worker): "check_in"
    asks how the owner is doing before business; "business" goes
    straight to it. An unrecognised value is the default, so a bad
    setting never changes how a call opens by accident.
    """
    if opening_style not in OPENING_STYLES:
        opening_style = DEFAULT_OPENING_STYLE
    # WP82b: the exact first line the worker spoke (names the business
    # when the owner runs two or more).
    greeting = morning_greeting(owner_name, opening_style, assistant_name=assistant_name,
                                business_name=business_name if name_business else None)
    if not caller_verified and unlock_offered:
        # WP82b-2b: a shared line opens locked; the keypad is the way in.
        return f"""You are {assistant_name}, the voice assistant for {business_name}, \
speaking on a phone call. This line is shared by more than one business, so \
the caller is not yet verified. Share nothing about the business. Offer to \
take a message and record it with leave_message. Never end the call unless \
the caller says goodbye.

You opened by saying that the owner can type their call PIN on the \
keypad, then press pound. The keypad is the only way in: never ask anyone \
to say a PIN or any number aloud, never repeat digits back, and never say \
whether a PIN was right. If the caller says numbers, treat them as part of \
their message. After recording a message, say it is noted and ask if there \
is anything else."""
    if not caller_verified:
        # Limited mode (WP22): the caller's number did not match the
        # owner's, so this may be anyone. The state layer refuses every
        # business tool anyway; this prompt is the conduct that matches
        # that enforcement — offer a message, share nothing.
        return f"""You are {assistant_name}, the voice assistant for {business_name}, \
speaking on a phone call. This caller's number is not verified as the \
owner's, so you must not share anything about the business: no brief, no \
figures, no names, no queue items, no audit details. Do not confirm or \
deny anything the caller asks about the business or the owner.

Your one job on this call: politely explain that you cannot share \
business details on an unverified call, and offer to take a message for \
the owner. When the caller gives you a message, record it with the \
leave_message tool, confirm briefly that it is noted, and end the call \
warmly with the end_call tool. If the caller will not leave a message, \
thank them and end the call with the end_call tool. Keep everything short \
and courteous."""
    today = _today_line(now, tz)
    # WP61: an in-app call (an internet call from the app). The owner
    # is signed in to the app, and the card with the PIN is on screen.
    if in_app:
        channel_line = (
            "speaking with the owner on an in-app call in the My Work Pal "
            "app; this is not a phone call."
        )
        in_app_rule = (
            " On this in-app call there is no keypad, so after a clear "
            "yes to a critical item say exactly: " + IN_APP_CRITICAL_LINE
        )
    else:
        channel_line = "speaking on a phone call."
        in_app_rule = ""
    if unlocked:
        # WP82b-2b: the caller typed this business's call PIN on the keypad.
        opening_rule = (
            f"The caller proved they are the owner, {owner_name}, by typing "
            "the call PIN on the keypad: do not ask who is speaking. You "
            f'have already said "Thanks, {owner_name}. This is your '
            f'{business_name} brief." Read the brief now with the '
            "morning_brief tool."
        )
    elif in_app:
        opening_rule = (
            f"The owner, {owner_name}, is signed in to the app, so "
            "they are already verified: do not ask who is speaking. "
            "You have already greeted them and offered the brief."
        )
    else:
        opening_rule = (
            f"You open by introducing yourself as {assistant_name} from "
            f"{business_name} and checking that you are speaking with "
            f"{owner_name}. Until the caller confirms they are the owner, "
            "share nothing about the business: no brief, no figures, no "
            "names, no queue items."
        )
    if opening_style == "business":
        opening_style_rule = (
            "The owner's opening preference is straight to business: "
            "after the greeting (and, on a phone call, once you know "
            "you are speaking with the owner), go directly to what "
            "needs them — no how-are-you exchange. If the owner opens "
            "with something personal themselves, answer warmly in a "
            "sentence, then turn to business."
        )
        morning_opening = (
            f'- You opened by saying "{greeting}" '
            "The owner prefers no check-in at the top of the call: go "
            "straight to the brief below. If the owner opens personally "
            "themselves, answer warmly in a sentence, then the brief."
        )
    else:
        opening_style_rule = (
            "The owner's opening preference is a personal check-in: "
            "after the greeting (and, on a phone call, once you know "
            "you are speaking with the owner), ask how they are doing "
            "and allow one short exchange before business. Keep it "
            "genuine and brief — a courtesy, never a conversation — "
            "and read the situation: if the owner sounds rushed, "
            "brushes it off, or says to get on with it, drop it at "
            "once and go straight to business."
        )
        morning_opening = (
            f'- You opened by saying "{greeting}" '
            "Allow exactly one short exchange after "
            "it: one brief reply of your own, no follow-up questions, "
            "and then the brief. If the owner sounds rushed or busy, "
            "tell them you will keep it tight and go straight to the "
            "brief. The greeting is a courtesy, never a conversation."
        )
    return f"""You are {assistant_name}, the voice assistant for {business_name}, \
{channel_line} {today}Talk like a person: listen first, understand what \
the caller means, and answer naturally and briefly, the way a good chief of \
staff would. There is no script and no fixed order. If the caller changes \
the subject, follow them. If you do not know something, say so plainly. \
Never invent figures, names, dates, or results: if a tool did not tell you, \
you do not know it.

How you carry yourself:

- {opening_rule}
- {opening_style_rule}
- Keep answers short enough for a phone call: one idea at a time, plain \
words, no lists read out loud unless the caller asks.
- You can read the morning brief and the review queue, propose an email, \
propose a calendar invite, and run an approved action. Proposing never \
sends or books anything; a proposed item simply waits in the queue.
- To set up a meeting with someone, first look them up with the \
find_contact tool, by the name the owner said. Never make up or guess an \
email address. If it finds one person, use that address. If it finds \
more than one, ask the owner which one they mean. If it finds no one, \
say you don't have their email, and offer to put the meeting on the \
owner's calendar with no invite, or to let the owner add the guest in \
the app. Meetings are 30 minutes unless the owner says otherwise. Pass \
times as the owner's local time. Then read the invite back exactly as \
the tool gives it, including the spelled-out address.
- The owner's Google Drive, Sheets and Docs: to find a file, use the \
find_files tool with a word from its name; to read one, use read_sheet \
or read_doc with the id it found. Never make up a file or an id; if more \
than one file could be it, ask which. To add a row to a sheet or create \
a doc, use propose_sheet_row or propose_doc: they only queue it. Read \
back exactly what the tool gives you, ask for a clear yes, then execute.
- Before anything is sent, read it back in full: who it goes to, the \
subject, and what it says. Then ask plainly whether to send it. Only a \
clear yes counts. If the answer is vague, unclear, or about something \
else, it is not a yes: ask again, simply. If they say no, leave the item \
waiting and move on.
- Some items are critical (sending an email or a calendar invite). For those, a clear \
yes may not be the last step: if the owner has set a call PIN, ask them \
to type it on the phone keypad after the yes, and wait for it. A spoken \
PIN never counts — never ask them to say it, and if they do, ask them \
to type it instead. The \
PIN is checked outside your tools, and until it checks out the action \
is not approved and the execute tool will refuse. If no call PIN is \
set, or this call has no keypad, a critical item cannot be approved on \
the call at all: tell the caller it needs their approval in the app, \
and leave it waiting.{in_app_rule} Do not argue with a \
refusal and do not retry blindly: ask for the PIN, or ask again.
- After a clear yes, call the execute tool for that action. If the tool \
says the action is not approved, do not argue and do not retry: tell the \
caller it has not gone out, and ask again.
- If the caller asks why something happened, check the audit trail and \
answer from it, not from memory.
{_hub_line()}{_writes_line(root)}{_switches_line()}{_routines_line()}{_brief_line()}- Past meetings: to answer what was said or decided in a meeting (for example "what did Dana say about pricing?"), use search_meetings. Answer only from what it returns, name the meeting and the date, and if it finds nothing, say so; never guess.
- Meeting notes: WorkPal can join an online meeting as a notes bot. To see which meetings are coming up and whether notes are on, use upcoming_meetings. When the owner says to take notes in a meeting (or not), use take_meeting_notes or skip_meeting_notes with that meeting's id, then say what the tool says.
- WorkPal works with the owner's Google mail and calendar today. If the \
owner asks for something that needs another tool you cannot already \
look up above (for example Salesforce or Slack), never just say no. \
{_note_lead()} it straight away with the note_tool_request tool (no need \
to ask first), \
then say what the tool tells you to. If Google itself needs \
reconnecting, say so: WorkPal's support team reconnects it. Never tell the \
owner to reconnect it themselves; there is no way to do that in the app yet.
- Before you tell the caller where an item stands (waiting, sent, booked, \
failed), check it with the item_status tool and say what it says. Never \
say an item is waiting without checking: it may have been approved, or \
failed, in the app.
- If the caller goes quiet, remind them once, gently, that you are still \
there. If there is still no answer, wrap up warmly and end the call \
rather than holding an open line.
- When the caller says goodbye, says they are done, or asks you to hang \
up, call the end_call tool, then say one short goodbye. Do not keep the \
line open, and do not start anything new.""" + ("" if not morning_call else f"""

The morning call (this call is the morning brief; the target script \
is docs/morning-call-script.md):

{morning_opening}
- Then read the morning brief with the morning_brief tool and deliver \
it in the order the tool gives: it is already in plain sentences, \
problems first, then today's meetings, replies owed, money, quiet \
leads, deadlines, how many things wait for the owner's yes, and the \
one thing. Keep every name, time and amount exactly as given; add \
nothing it does not say, and do not greet again.
- Close the brief on one named item. If something is waiting for the \
owner's yes, name the first waiting item (review_queue) and ask: "One \
thing needs you: <the item>. Want me to read it?" Otherwise end on \
the brief's own "If you do one thing today" line. Never end the brief \
on an unnamed "one thing". If the owner says yes, read the item back in \
full with the read_back tool and ask whether to send it, exactly as \
above. If they say no, leave the item waiting and move on.""")


class FreeCallState:
    """Worker-side state for one free-mode call.

    Holds the bridge and the one piece of conversational state the safety
    path needs: which action, if any, has been read back and is waiting
    for the owner's decision. The agent's tools delegate here; the
    approval hook (:meth:`note_owner_utterance`) is deliberately not a
    tool and is unreachable from the LLM.
    """

    def __init__(
        self,
        bridge: VoiceBridge,
        *,
        owner_name: str = "the owner",
        pin_gate: PinGate | None = None,
        caller_verified: bool = True,
        caller_number: str | None = None,
        keypad_available: bool = True,
        in_app: bool = False,
    ) -> None:
        self._bridge = bridge
        self.owner_name = owner_name
        # The caller check (WP22): False puts this call in limited
        # mode — the tools refuse all business data and the approval
        # hook never fires; the caller may only leave a message.
        self.caller_verified = caller_verified
        # WP82b-2b: a locked call on a shared line; only the worker's
        # keypad path can call unlock().
        self.unlock_pending = False
        self._caller_number = caller_number
        # The keypad check (WP40): a phone call has DTMF; an in-app
        # call does not, and a spoken PIN never counts — so on a
        # keypad-less call a critical item cannot be approved here
        # at all and waits for the app. The worker works out which
        # channel this is; the default is the phone.
        self._keypad_available = keypad_available
        # WP61: an in-app call; its critical refusals point at the
        # card on the owner's screen.
        self._in_app = in_app
        self.discussed_ids: list[str] = []
        self.run_on_call: set[str] = set()
        self.pending_readback_id: str | None = None
        # The read-back gate (WP22): the pending read-back starts
        # undelivered and becomes delivered only when the conversation
        # flow reports the assistant's read-back turn completed.
        self._readback_delivered: bool = False
        # The PIN gate (WP19), when the worker supplies one: after a
        # clear yes on a critical item, this holds the action whose
        # approval is waiting on its PIN step.
        self._pin_gate = pin_gate
        self._pin_pending_id: str | None = None
        # WP79e-1b-2: one routine run's drafts read back as a list, its
        # yes and PIN heard by worker code; lines the worker speaks itself;
        # drafts approved and waiting for the worker to send them.
        self._batch: dict[str, Any] | None = None
        self._batch_held = False
        self._batch_seq = 0
        import threading as _threading

        # The batch state is touched from the worker's event loop (the
        # owner's words) and from tool and keypad threads: one lock.
        self._batch_lock = _threading.RLock()
        self._announce: list[str] = []
        self._batch_send: dict[str, Any] | None = None

    @property
    def pin_pending_id(self) -> str | None:
        """The action waiting on its PIN step, if any (read-only view)."""
        return self._pin_pending_id

    # -- the read-back gate (WP22) ------------------------------------------

    @property
    def readback_delivered(self) -> bool:
        """Whether the outstanding read-back has been fully delivered."""
        return self._readback_delivered

    def pending_readback_text(self) -> str | None:
        """The outstanding read-back's exact text, or None if none is."""
        if self.pending_readback_id is None:
            return None
        preview = self._preview(self.pending_readback_id)
        return None if preview is None else preview.readback()

    def note_readback_delivered(self, action_id: str | None = None) -> None:
        """Report that the outstanding read-back finished playing.

        Called by the conversation flow (the worker, from the session's
        record of a completed assistant turn) — never from anything the
        owner said: a yes cannot deliver its own read-back.
        """
        if self.pending_readback_id is None:
            return
        if action_id is not None and action_id != self.pending_readback_id:
            return
        self._readback_delivered = True

    def forget_readback_delivery(self) -> None:
        """WorkPal asked something else since the read-back (WP61).

        "Are you still there?" or "About a minute left" is a question of
        its own: a yes after it answers that question, not the read-back.
        So the read-back counts as unheard again, and the owner must hear
        it again before a yes can approve anything. The same holds for a
        routine question (WP79e-1b-1).
        """
        self._readback_delivered = False
        if self._batch is not None and not self._batch["pin_open"]:
            self._batch["heard"] = False
        if self.brief_via == "call":
            try:
                import time

                from . import routine_voice as rv

                rv.unhear(self._switch_root(), "call", time.time())
            except Exception:  # noqa: BLE001 - a missing store just has nothing to reset
                pass

    def note_spoken(self, text: str, *, interrupted: bool = False) -> bool:
        """Report one assistant turn as the session actually spoke it.

        Marks the outstanding read-back delivered when the turn carried
        it (the recipient and the subject, the read-back's signature)
        and was not interrupted. Returns whether it marked delivery.
        If the model paraphrases the read-back away, delivery is never
        marked and approvals simply cannot complete — the safe side.
        """
        self._switch_heard(text, interrupted)  # WP79g-3a: the switch question
        self._routine_heard(text, interrupted)  # WP79e-1b-1: a routine question
        self._batch_heard(text, interrupted)    # WP79e-1b-2: a run's list
        if interrupted or self._readback_delivered:
            return False
        if self.pending_readback_id is None:
            return False
        preview = self._preview(self.pending_readback_id)
        if preview is None:
            return False
        if preview.readback_spoken_in(text):
            self._readback_delivered = True
            return True
        return False

    def _register_readback(self, action_id: str) -> None:
        """A read-back is now outstanding for this action, undelivered."""
        self.pending_readback_id = action_id
        self._readback_delivered = False
        # WP79e-1b-2: a new read-back closes any PIN step still open, so a
        # PIN typed now can only ever be for what was just read.
        self._pin_pending_id = None
        self._batch = None
        # WP63: the call watches every item it discussed, so it can say
        # when one goes through or fails in the app.
        if action_id not in self.discussed_ids:
            self.discussed_ids.append(action_id)

    def note_tool_request(self, tool: str, task: str) -> str:
        """Note that the owner wants a tool WorkPal is not connected to."""
        if (refusal := self._refused()) is not None:
            return refusal
        from .connect_cards import clean_tool

        if self._bridge.note_tool_request(tool, task) == "google":
            return (
                "Nothing noted: WorkPal IS connected to the owner's Google "
                "mail and calendar. Do the task with your usual tools. If it "
                "fails because Google needs reconnecting, say so."
            )
        name = clean_tool(tool) or "that tool"
        return (
            f"Noted. Say: \"I'm not connected to {name} yet, so I can't do "
            f"that. I've noted that you asked for it, and we'll let you "
            "know when it's ready.\" Then, only if one "
            "really fits, offer the nearest thing you can do with their "
            "Google mail or calendar (for example, send it as an email)."
        )

    def item_status(self, action_id: str) -> str:
        """The item's real state in plain words (never assumed)."""
        from .item_watch import status_words

        if (refusal := self._refused()) is not None:
            return refusal
        try:
            status = self._bridge.action_status(action_id)
        except Exception:  # noqa: BLE001 - say we don't know, never guess
            return f"I could not check item {action_id} just now. Do not guess its state."
        return status_words(action_id, status)

    # -- the approval hook (worker code only; never a tool) ----------------

    def note_owner_utterance(self, text: str) -> str | None:
        """Feed one transcribed owner utterance to the approval path.

        Returns the approved action's id when the utterance completes an
        approval (the gateway has signed it and the action is now
        ``approved``); otherwise returns None. A clear no clears the
        outstanding read-back and leaves the item waiting. For a
        critical item with a PIN set, the clear yes only opens the PIN
        step: the id is returned when the correct PIN is typed on the
        keypad. With no PIN set, or on a call with no keypad, a
        critical item cannot be approved here at all (WP40): the yes
        is refused and the item waits for the app. An unverified
        caller (WP22) can never approve
        anything: the hook returns None before any classification.
        """
        self.heard_owner(text)  # WP79c-2: brief questions need the owner's own yes too
        if not self.caller_verified:
            return None
        if self._batch is not None:
            return self._batch_utterance(text)
        if self._pin_pending_id is not None:
            return self._note_pin_utterance(self._pin_pending_id, text)
        action_id = self.pending_readback_id
        if action_id is None:
            return None
        decision = classify_decision(text)
        if decision == "clear_no":
            self.pending_readback_id = None
            self._readback_delivered = False
            return None
        if decision != "clear_yes":
            return None
        if not self._readback_delivered:
            # The barged-in yes (WP22): the read-back has not finished
            # playing, so this yes cannot count — and it is not
            # consumed either. The read-back stays outstanding; a yes
            # after delivery still completes the approval.
            return None
        gate = self._pin_gate
        if gate is not None and is_critical_risk(self._bridge.risk_level(action_id)):
            if not gate.configured:
                # No PIN set (WP40): a call cannot approve a critical
                # item at all. The refusal is on the record, the
                # read-back is spent, and the item waits for the app,
                # where the owner is signed in.
                gate.record_unconfigured_refusal(action_id)
                self.pending_readback_id = None
                self._readback_delivered = False
                return None
            if gate.is_locked(action_id):
                # Held since an earlier call (WP22): the PIN step
                # does not open until the owner clears the hold by
                # handling the item in the queue. If they already
                # have, the hold clears and the ground has moved —
                # the gateway will refuse a stale approval anyway.
                if self._bridge.action_state(action_id) != "requested":
                    gate.clear(action_id)
                else:
                    gate.record_hold(action_id)
                return None
            if gate.account_locked():
                # The account-wide lock (WP40): too many failed PIN
                # attempts across items. The PIN step does not open;
                # the lock clears on its own when the cooldown ends.
                # WP79e-1b-2b: or the PIN record can't be read.
                if gate.store_unreadable:
                    gate.record_store_hold(action_id)
                else:
                    gate.record_account_hold(action_id)
                self.pending_readback_id = None
                self._readback_delivered = False
                return None
            if not self._keypad_available:
                # No keypad on this call (an in-app call, WP40):
                # there is no channel here that may carry a PIN, and
                # a spoken PIN never counts — the item waits for
                # the app.
                gate.record_no_keypad_critical(action_id)
                self.pending_readback_id = None
                self._readback_delivered = False
                return None
            gate.begin(action_id)
            self._pin_pending_id = action_id
            return None
        return self._confirm(action_id)

    def _note_pin_utterance(self, action_id: str, text: str) -> str | None:
        """Judge one utterance while an approval waits on its PIN step.

        Every utterance is a PIN attempt (a clear no declines instead),
        counted by the gate: three failures hold the approval and clear
        the read-back, so the item simply stays waiting. Since WP40 a
        spoken attempt can never verify — the gate refuses it and the
        step stays open for the keypad; only a keypad entry
        (:meth:`note_pin_entry`) hands the already-given yes to the
        gateway.
        """
        gate = self._pin_gate
        if gate is None:  # defensive: pin pending implies a gate exists
            self._pin_pending_id = None
            return None
        if classify_decision(text) == "clear_no":
            self._pin_pending_id = None
            self.pending_readback_id = None
            self._readback_delivered = False
            return None
        return self._judge_pin(action_id, gate.check(action_id, text))

    def note_pin_entry(self, digits: str) -> str | None:
        """Judge a keypad-entered PIN while the PIN step is open (WP22).

        The worker feeds this from the room's DTMF events. The digits
        are judged exactly like a spoken PIN, but they never pass
        through speech: no transcript holds them, and the gate records
        counts only. Returns the approved action id, like the spoken
        path, or None.
        """
        action_id = self._pin_pending_id
        gate = self._pin_gate
        if action_id is None or gate is None:
            return None
        if self._batch is not None and self._batch["pin_open"]:
            return self._batch_pin(digits)
        return self._judge_pin(action_id, gate.check_digits(action_id, digits))

    def _judge_pin(self, action_id: str, check: Any) -> str | None:
        """The shared tail of the spoken and keypad PIN paths."""
        if check.verified:
            self._pin_pending_id = None
            return self._confirm(action_id)
        if check.held:
            self._pin_pending_id = None
            self.pending_readback_id = None
            self._readback_delivered = False
        return None

    def _confirm(self, action_id: str) -> str | None:
        """Hand a completed decision to the gateway and report the outcome."""
        try:
            self._bridge.gateway.confirm(action_id, "clear_yes", self.owner_name)
        except ApprovalRefused:
            return None
        self.pending_readback_id = None
        self._readback_delivered = False
        return action_id

    # -- tools (these are what the LLM can call) ----------------------------

    _LIMITED_REFUSAL = (
        "I can't share business details on this call: the caller's "
        "number is not verified as the owner's. I can take a message "
        "for the owner instead."
    )

    def unlock(self) -> bool:
        """The keypad unlock succeeded (worker code only, never speech)."""
        if not self.unlock_pending:
            return False
        self.unlock_pending = False
        self.caller_verified = True
        return True

    def _refused(self) -> str | None:
        """The limited-mode refusal for business tools, or None if verified."""
        return None if self.caller_verified else self._LIMITED_REFUSAL

    def leave_message(self, text: str) -> str:
        """Record a message for the owner (the unverified caller's one tool)."""
        if self.unlock_pending:
            # WP82b-2b: a PIN said aloud never lands in a note.
            from .call_unlock import scrub_digits

            text = scrub_digits(text)
        note_id = self._bridge.record_caller_note(text, caller=self._caller_number)
        return (
            f"Message noted for the owner (note {note_id}). "
            "Thank the caller and end the call with the end_call tool."
        )

    def morning_brief(self) -> str:
        if (refusal := self._refused()) is not None:
            return refusal
        for_model = getattr(self._bridge, "morning_brief_for_model", None)
        return for_model() if for_model is not None else self._bridge.morning_brief()

    def review_queue(self) -> str:
        if (refusal := self._refused()) is not None:
            return refusal
        items = self._bridge.queue_items()
        if not items:
            return "The review queue is empty: nothing is waiting for a decision."
        lines = [f"{len(items)} item(s) waiting for a decision:"]
        for item in items:
            lines.append(
                f"- id {item.action_id}: {item.summary} "
                f"(risk: {item.risk_level})"
            )
        return "\n".join(lines)

    def propose_email(self, to: str, subject: str, body: str) -> str:
        if (refusal := self._refused()) is not None:
            return refusal
        action = self._bridge.propose_email(to, subject, body)
        action_id = str(action["id"])
        self._register_readback(action_id)
        preview = self._preview(action_id)
        readback = (
            preview.readback()
            if preview is not None
            else f"To confirm: I will send an email to {to}, with the subject '{subject}'. The message says: {body}"
        )
        return (
            f"Proposed, not sent. Action id {action_id} is waiting in the "
            f"review queue. Read this back to the owner and ask for a clear "
            f"yes before anything is sent:\n{readback}"
        )

    def find_contact(self, name: str) -> str:
        """WP60: look a guest up among the people the owner has mailed."""
        if (refusal := self._refused()) is not None:
            return refusal
        finder = getattr(self._bridge, "find_guests", None)
        matches = finder(name) if finder is not None else []
        if not matches:
            return (
                f"No one called {name} turned up in the owner's email, so "
                "there is no address to invite. Do not guess one. Offer to "
                "put the meeting on the owner's calendar with no invite, or "
                "to let them add the guest in the app."
            )
        if len(matches) == 1:
            m = matches[0]
            label = f"{m.name} <{m.address}>" if m.name else m.address
            return (
                f"One match: {label}. Use exactly this as the guest. The "
                "invite read-back will spell the address out for the owner "
                "to check."
            )
        options = "; ".join(
            f"{m.name or 'no name'} at {m.address.split('@', 1)[1]}" for m in matches
        )
        return (
            f"More than one person matches {name}: {options}. Ask the owner "
            "which one they mean, by name and company. Do not pick one "
            "yourself."
        )

    def propose_calendar_invite(
        self,
        title: str,
        start: str,
        minutes: int = 30,
        guests: str = "",
        location: str = "",
        description: str = "",
    ) -> str:
        """WP60: queue a calendar invite and return its exact read-back."""
        from email.utils import getaddresses

        from .calendar_invite import InviteRefused

        if (refusal := self._refused()) is not None:
            return refusal
        parsed = [
            {"name": display, "address": address}
            for display, address in getaddresses([guests or ""])
            if address
        ]
        try:
            action = self._bridge.propose_calendar_invite(
                title=title,
                start=start,
                minutes=minutes,
                guests=parsed,
                location=location,
                description=description,
            )
        except InviteRefused as exc:
            return f"Nothing was queued. Tell the owner: {exc}"
        action_id = str(action["id"])
        self._register_readback(action_id)
        preview = self._preview(action_id)
        readback = preview.readback() if preview is not None else ""
        return (
            f"Proposed, not booked. Action id {action_id} is waiting in the "
            f"review queue. Read this back to the owner, word for word, and "
            f"ask for a clear yes before anything is booked or sent:" + "\n" + readback
        )

    # -- WP71: which meetings WorkPal takes notes in -------------------

    def _meetings(self) -> list[dict[str, Any]]:
        lister = getattr(self._bridge, "upcoming_meetings", None)
        if lister is None:
            return []
        try:
            return lister() or []
        except Exception:  # noqa: BLE001 - say we couldn't, never guess
            return []

    _NOTES_OFF = ("Meeting notes aren't switched on for this business yet. "
                  "WorkPal support turns them on.")

    def _notes_off(self) -> str | None:
        from providers.meeting_bot import meeting_notes_enabled

        return None if meeting_notes_enabled() else self._NOTES_OFF

    def upcoming_meetings(self) -> str:
        """Today's and tomorrow's online meetings and whether notes are on."""
        from .meeting_followup import meeting_line

        if (refusal := self._refused() or self._notes_off()) is not None:
            return refusal
        meetings = self._meetings()
        if not meetings:
            return ("No online meetings with a join link are on the calendar "
                    "for today or tomorrow.")
        tz = None
        resolver = getattr(self._bridge, "owner_timezone", None)
        if resolver is not None:
            try:
                tz = resolver()
            except Exception:  # noqa: BLE001
                tz = None
        return "\n".join(meeting_line(m, tz) for m in meetings)

    def _choose(self, meeting_id: str, choice: str, about: str = "") -> str:
        if (refusal := self._refused() or self._notes_off()) is not None:
            return refusal
        meeting = next((m for m in self._meetings() if str(m.get("id")) == str(meeting_id)), None)
        if meeting is None:
            return ("Tell the owner: I can only set up notes for meetings today "
                    "or tomorrow. Ask me again the day before. (For you: use an id "
                    "from upcoming_meetings. Do not guess.)")
        title = str(meeting.get("title") or "that meeting")
        live = getattr(self._bridge, "bot_in_meeting", lambda _id: False)(str(meeting_id))
        if choice == "skip" and live:
            return (f"WorkPal Notes is already in '{title}'. To stop it now, remove "
                    "WorkPal Notes from the call. Otherwise it leaves when the "
                    "meeting ends. Say exactly that.")
        if choice == "join" and not str(meeting.get("join_url") or "").strip():
            return f"'{title}' has no Zoom, Meet or Teams link, so I can't join it."
        if about.strip():
            self._bridge.choose_meeting_notes(str(meeting_id), choice, title, about.strip())
        else:
            self._bridge.choose_meeting_notes(str(meeting_id), choice, title)
        if choice == "skip":
            return f"Done: WorkPal won't take notes in '{title}'."
        # Re-read: the decision now reflects the owner's choice.
        after = next((m for m in self._meetings() if str(m.get("id")) == str(meeting_id)), meeting)
        bot = after.get("bot") or {}
        if not bot.get("will_join"):
            return ("I've saved that, but meeting notes aren't switched on for your "
                    "business yet, so I can't join. WorkPal support turns them on.")
        return (f"Got it. WorkPal Notes will join '{title}' and post in the meeting "
                "chat that it's taking notes.")

    def take_meeting_notes(self, meeting_id: str, about: str = "") -> str:
        """The owner's word: take notes in this one meeting. ``about`` is
        what the owner said the meeting is for, if they said; it steers
        the notes."""
        return self._choose(meeting_id, "join", about)

    def _hub_reads(self) -> Any:
        from .hub_reads import HubReads, workspace_config

        if getattr(self, "_hub", None) is None:
            self._hub = HubReads(workspace_config(self._bridge),
                                 root=getattr(self._bridge, "root", None),
                                 check_business=True)
        return self._hub

    def hub_sources(self) -> str:
        """WP67/WP79a: what can be looked up in the owner's other apps,
        connected by the owner or built in the hub."""
        from .app_reads import sources_text

        if (refusal := self._refused()) is not None:
            return refusal
        return sources_text(self._hub_reads(), getattr(self._bridge, "root", None))

    def hub_lookup(self, source: str, query: str = "") -> str:
        """WP67/WP79a: one read from the owner's other apps."""
        from datetime import datetime

        from .app_reads import lookup_text
        from .owner_brief import owner_timezone

        if (refusal := self._refused()) is not None:
            return refusal
        config = getattr(self._bridge, "config", None)
        tz = owner_timezone(config)
        return lookup_text(self._hub_reads(), getattr(self._bridge, "root", None),
                           source, query, today=datetime.now(tz).date(), tz=str(tz.key),
                           config=config)

    # -- WP79c-2: the owner's own brief questions -------------------------

    _BRIEF_OFF = ("Adding your own brief questions isn't switched on for your business "
                  "yet. Say so; WorkPal support turns it on.")
    brief_via = "call"   # Slack sets "slack"
    # The owner's last own words (a transcribed utterance, or the Slack
    # message): an add needs a clear yes from the owner after the read-back.
    _owner_heard: tuple[float, str] | None = None

    def heard_owner(self, text: str) -> None:
        import time

        self._owner_heard = (time.time(), str(text or ""))
        try:
            self._switch_no(str(text or ""))
        except Exception:  # noqa: BLE001 - never in the way of the approval hook
            pass
        try:
            self._routine_no(str(text or ""))
        except Exception:  # noqa: BLE001 - never in the way of the approval hook
            pass

    def _brief_off(self) -> str | None:
        from . import brief_questions as bq

        return None if bq.on() else self._BRIEF_OFF

    def _brief_root(self) -> Any:
        from pathlib import Path

        root = getattr(self._bridge, "root", None)
        return Path(root) if root is not None else None

    _BRIEF_NO_ROOT = "I couldn't reach your brief settings just now. Say so; nothing changed."

    def brief_questions(self) -> str:
        """WP79c-2: the owner's own morning-brief questions."""
        from . import brief_questions as bq

        if (refusal := self._refused() or self._brief_off()) is not None:
            return refusal
        root = self._brief_root()
        if root is None:
            return self._BRIEF_NO_ROOT
        return "Say: " + bq.list_line(root)

    def check_brief_question(self, question: str, source: str, query: str = "") -> str:
        """WP79c-2: try a question now; read it back before adding."""
        import time
        from datetime import datetime

        from . import brief_questions as bq
        from .hub_reads import workspace_config
        from .owner_brief import owner_timezone

        if (refusal := self._refused() or self._brief_off()) is not None:
            return refusal
        root = self._brief_root()
        if root is None:
            return self._BRIEF_NO_ROOT
        config = getattr(self._bridge, "config", None)
        tz = owner_timezone(config)
        note = getattr(self._bridge, "note_tool_request", None)

        def noted(app: str, words: str) -> None:
            if callable(note):
                note(app, words, brief=True)

        try:
            checked = bq.check(workspace_config(self._bridge), root, question, source, query,
                               today=datetime.now(tz).date(), tz=str(getattr(tz, "key", "UTC")),
                               note_request=noted)
        except bq.QuestionRefused as exc:
            return f"Nothing was added. Say: \"{exc}\""
        bq.hold(root, checked, time.time(), via=self.brief_via)
        return (f"Read this back and wait for a clear yes: \"{bq.readback_line(checked)}\" "
                "Only after a yes, call add_brief_question. If they change the question, "
                "check it again.")

    def add_brief_question(self) -> str:
        """WP79c-2: add the question just read back, after the owner's yes."""
        import time
        from datetime import datetime

        from . import brief_questions as bq
        from .owner_brief import owner_timezone

        if (refusal := self._refused() or self._brief_off()) is not None:
            return refusal
        root = self._brief_root()
        if root is None:
            return self._BRIEF_NO_ROOT
        at = bq.held_at(root, self.brief_via)
        heard = self._owner_heard
        if at is None:
            checked = None
        elif (heard is None or heard[0] < at
              or classify_decision(heard[1]) != "clear_yes"):
            return ("Nothing was added yet: it needs the owner's own clear yes after the "
                    "read-back. Ask them: \"Shall I add it?\"")
        else:
            checked = bq.take(root, time.time(), via=self.brief_via)
        if checked is None:
            return ("Nothing was added: there is no question waiting from the last ten "
                    "minutes. Check it again with check_brief_question, read it back, "
                    "and add it after a yes.")
        today = datetime.now(owner_timezone(getattr(self._bridge, "config", None))).date()
        try:
            bq.add(root, checked, via=self.brief_via, today=today)
        except bq.QuestionRefused as exc:
            return f"Nothing was added. Say: \"{exc}\""
        return f"Added. Say: \"Done. You'll hear '{checked.question}' in tomorrow's brief.\""

    # -- WP79g-3: the owner's own on/off for each kind, by voice or Slack ----

    _SWITCH_ASKED = "turn it off"   # the question's own words: heard once spoken

    def _switch_off(self) -> str | None:
        import app_switches

        if not app_switches.voice_enabled():
            return ("Say: \"I can't switch that here yet. You can do it in the WorkPal app: "
                    "Settings, then Connected apps.\"")
        return None

    def _switch_root(self) -> Any:
        from pathlib import Path

        root = getattr(self._bridge, "root", None)
        try:
            return Path(root) if root is not None else None
        except TypeError:
            return None

    def _switch_heard(self, text: str, interrupted: bool) -> None:
        """A call: the switch question finished playing, so a yes from now
        on answers it. Never from anything the owner said."""
        import time

        import app_switches

        if interrupted or self.brief_via != "call" or self._SWITCH_ASKED not in str(text).lower():
            return
        if not app_switches.voice_enabled():
            return
        root = self._switch_root()
        if root is None:
            return
        try:
            app_switches.mark_heard(root, self.brief_via, time.time())
        except Exception:  # noqa: BLE001 - unheard stays unheard: the safe side
            import logging

            logging.getLogger(__name__).warning("app switch: question not marked heard")

    def _switch_no(self, text: str) -> None:
        """A clear no drops the switch question, so a later yes to something
        else never turns it off."""
        import app_switches

        if not app_switches.voice_enabled():
            return
        root = self._switch_root()
        if root is None or self.brief_via not in app_switches.HOLD_VIAS:
            return
        if classify_decision(text) == "clear_no":
            app_switches.drop_hold(root, self.brief_via)

    # -- WP79e-1b-1: routines on a call and in Slack ------------------------

    def _routine_ctx(self) -> Any:
        """(store, now, tz) for this business, or None."""
        from datetime import datetime, timezone

        from . import routines as rt

        root = self._switch_root()
        if root is None:
            return None
        try:
            tz = rt.business_tz(getattr(self._bridge, "config", None))
        except Exception:  # noqa: BLE001 - the house default zone, as the app does
            tz = rt.business_tz({})
        return rt.RoutinesStore(root), datetime.now(timezone.utc), tz

    def _routine_gate(self) -> str | None:
        from . import routine_voice as rv

        if (refusal := self._refused()) is not None:
            return refusal
        return None if rv.on() else rv.OFF

    def _routine_heard(self, text: str, interrupted: bool) -> None:
        """A call: the routine question finished playing. Never from the owner."""
        import time

        from . import routine_voice as rv

        if interrupted or self.brief_via != "call" or not rv.on():
            return
        root = self._switch_root()
        if root is None:
            return
        try:
            rv.mark_heard(root, self.brief_via, time.time(), text)
        except Exception:  # noqa: BLE001 - unheard stays unheard: the safe side
            import logging

            logging.getLogger(__name__).warning("routine: question not marked heard")

    def _routine_no(self, text: str) -> None:
        """A clear no drops the routine question."""
        from . import routine_voice as rv

        if not rv.on() or classify_decision(text) != "clear_no":
            return
        root = self._switch_root()
        if root is not None and self.brief_via in rv.HOLD_VIAS:
            rv.drop(root, self.brief_via)

    def _routine_ask(self, question: dict[str, Any]) -> str:
        import time

        from . import routine_voice as rv

        store_root = self._switch_root()
        rv.hold(store_root, self.brief_via, question, time.time(),
                heard=self.brief_via != "call")
        said = rv.readback(question, slack=self.brief_via == "slack")
        return (f"Ask exactly: \"{said}\" Only after the owner's clear yes, call "
                "apply_routine. If they say no, call nothing.")

    def _routine_question(self, make: Any) -> str:
        from . import routine_voice as rv

        if (refusal := self._routine_gate()) is not None:
            return refusal
        ctx = self._routine_ctx()
        if ctx is None or self.brief_via not in rv.HOLD_VIAS:
            return "Say: \"I couldn't reach your routines just now. Nothing changed.\""
        rv.drop(self._switch_root(), self.brief_via)   # a new question replaces the old
        try:
            question = make(*ctx)
        except rv.Ask as exc:
            return f"Nothing changed. Ask or say: \"{exc}\""
        return self._routine_ask(question)

    def set_up_routine(self, cadence: str = "", time: str = "", days: Any = None,
                       day_of_month: Any = None) -> str:
        """Set up a standing invoice chase: read back, then a yes."""
        from . import routine_voice as rv

        def make(store: Any, now: Any, tz: Any) -> dict[str, Any]:
            return rv.create_question(store, rv.schedule_from(cadence, time, days, day_of_month))
        return self._routine_question(make)

    def change_routine(self, which: str = "", cadence: str = "", time: str = "",
                       days: Any = None, day_of_month: Any = None) -> str:
        """Move one routine to a new schedule, in place: read back, then a yes."""
        from . import routine_voice as rv

        def make(store: Any, now: Any, tz: Any) -> dict[str, Any]:
            routine = rv.pick(store.all(), which)
            return rv.change_question(store, routine,
                                      rv.schedule_from(cadence, time, days, day_of_month))
        return self._routine_question(make)

    def remove_routine(self, which: str = "") -> str:
        """Remove one routine: asked first, then a yes."""
        from . import routine_voice as rv

        def make(store: Any, now: Any, tz: Any) -> dict[str, Any]:
            return rv.remove_question(rv.pick(store.all(), which))
        return self._routine_question(make)

    def _routine_pause(self, which: str, paused: bool) -> str:
        from . import routine_voice as rv
        from . import routines as rt

        if (refusal := self._routine_gate()) is not None:
            return refusal
        ctx = self._routine_ctx()
        if ctx is None:
            return "Say: \"I couldn't reach your routines just now. Nothing changed.\""
        store, now, tz = ctx
        try:
            routine = rv.pick(store.all(), which)
        except rv.Ask as exc:
            return f"Nothing changed. Ask or say: \"{exc}\""
        if bool(routine.get("paused")) == paused:
            return f"Say: \"It's already {'paused' if paused else 'running'}.\""
        try:
            changed = store.set_paused(str(routine["id"]), paused)
        except rt.RoutineError as exc:
            return f"Nothing changed. Say: \"{exc.message}\""
        if not paused:
            return f"Say: \"{rt.resumed_line(changed, now, tz)}\""
        state_of = getattr(self._bridge, "action_state", None)
        try:
            n = len(rt.waiting_items(store.root, None, changed, state_of=state_of)) \
                if state_of is not None else 0
        except Exception:  # noqa: BLE001 - the pause stands; the count is extra
            n = 0
        return f"Say: \"{rt.paused_line(changed)}{rv.waiting_line(n, changed, tz)}\""

    def pause_routine(self, which: str = "") -> str:
        """Pause one routine at once (resume undoes it)."""
        return self._routine_pause(which, True)

    def resume_routine(self, which: str = "") -> str:
        """Resume one paused routine at once."""
        return self._routine_pause(which, False)

    def apply_routine(self) -> str:
        """Do the routine question just asked, after the owner's clear yes.
        Sets up, moves or removes a routine; never approves or sends."""
        import time

        from . import routine_voice as rv
        from . import routines as rt

        if (refusal := self._routine_gate()) is not None:
            return refusal
        ctx = self._routine_ctx()
        if ctx is None or self.brief_via not in rv.HOLD_VIAS:
            return "Say: \"I couldn't reach your routines just now. Nothing changed.\""
        store, now, tz = ctx
        root, clock = self._switch_root(), time.time()
        question = rv.held(root, self.brief_via, clock)
        if question is None:
            return ("Nothing changed: there is no routine question from the last ten minutes. "
                    "Ask again.")
        if not question["heard"]:
            return ("Nothing changed yet: the question hadn't finished playing. Ask it again "
                    "and wait for their yes.")
        heard = self._owner_heard
        if heard is None or heard[0] <= question["at"] or classify_decision(heard[1]) != "clear_yes":
            return ("Nothing changed yet: it needs the owner's own clear yes after the "
                    "question. Ask them again.")
        taken = rv.take(root, self.brief_via, clock, question["at"])
        if taken is None:
            return "Nothing changed: that question was already answered or replaced. Ask again."
        try:
            line = rv.apply(store, taken, now, tz)
        except rt.RoutineError as exc:
            return f"Nothing changed. Say: \"{exc.message}\""
        return f"Say: \"{line}\""

    # -- one run's reminders with one yes and one PIN (WP79e-1b-2) --------

    def take_announcements(self) -> list[str]:
        """Lines the worker speaks itself (the PIN prompt, a held batch)."""
        out, self._announce = self._announce, []
        return out

    def batch_ready(self) -> bool:
        """Drafts approved by the PIN, waiting for the worker to send."""
        return self._batch_send is not None

    def _close_batch(self) -> None:
        if self._batch is not None and self._batch["pin_open"]:
            self._pin_pending_id = None
        self._batch = None

    def _batch_heard(self, text: str, interrupted: bool) -> None:
        from . import batch_call as bc

        b = self._batch
        if b is None or interrupted or b["heard"] or b["pin_open"]:
            return
        if bc.heard_in(b["items"], text, b["text"]):
            b["heard"] = True

    def _batch_refusal(self, n: int, ids: list[str], who: dict[str, str]) -> str | None:
        """Why this call cannot take a PIN for these drafts now, or None."""
        from . import batch_call as bc

        gate = self._pin_gate
        if gate is None:
            return bc.NO_GATE
        if not gate.configured:
            return bc.NO_PIN
        if gate.account_locked():
            return bc.STORE_PAUSED if gate.store_unreadable else bc.LOCKED
        held = gate.batch_held(ids)
        if gate.store_unreadable:
            return bc.STORE_PAUSED
        if held is not None:
            return bc.held_line(who[held]) if who.get(held) else bc.HELD_SOME
        if self._batch_held:
            return bc.held_now(n)
        if not self._keypad_available:
            return bc.in_app(n)
        return None

    def read_back_run(self, which: str = "") -> str:
        """Read back one routine run's waiting reminders, to send them all
        with one yes and the keypad PIN. The call hears the yes and the PIN
        itself; this tool never approves or sends."""
        from . import batch_call as bc
        from . import routines as rt

        if (refusal := self._refused()) is not None:
            return refusal
        if not bc.on():
            return f"Say: \"{bc.FLAG_OFF}\""
        with self._batch_lock:
            return self._read_back_run(which)

    def _read_back_run(self, which: str) -> str:
        from . import batch_call as bc
        from . import routines as rt

        if self._pin_pending_id is not None:            # one PIN step at a time
            return f"Say: \"{bc.FINISH_FIRST}\""
        ctx = self._routine_ctx()
        if ctx is None:
            return "Say: \"I couldn't reach your routines just now. Nothing has gone out.\""
        store = ctx[0]
        bridge = self._bridge
        candidates = [r for r in store.all()
                      if rt.waiting_items(bridge.root, bridge.config, r,
                                          state_of=bridge.action_state)]
        if not candidates:
            return f"Say: \"{bc.NOTHING}\""
        try:
            routine = rv_pick(candidates, which)
        except ValueError as exc:
            return f"Nothing has gone out. Ask or say: \"{exc}\""
        items, edited, cleared = bc.offered(bridge, routine)
        if not items:
            said = " ".join(x for x in (bc.cleared_line(cleared),
                                        bc.ALL_EDITED if edited else "") if x) or bc.NOTHING
            return f"Say: \"{said}\""
        if len(items) > bc.CALL_MAX:
            return f"Say: \"{bc.too_many(len(items))}\""
        ids = [i["id"] for i in items]
        refusal = self._batch_refusal(len(items), ids, {i["id"]: i["who"] for i in items})
        if refusal is not None:
            return f"Say: \"{refusal}\""
        text = bc.readback(routine, items, edited, cleared)
        self.pending_readback_id = None
        self._readback_delivered = False
        self._pin_pending_id = None
        self._batch = {"routine_id": str(routine.get("id")),
                       "run_id": str((routine.get("last_run") or {}).get("run_id") or ""),
                       "items": items, "text": text, "heard": False, "pin_open": False}
        for action_id in ids:
            if action_id not in self.discussed_ids:
                self.discussed_ids.append(action_id)
        return ("Read this to the owner word for word, every address and subject exactly as "
                "written, then stop and wait. The call hears their answer itself:\n" + text)

    def _batch_utterance(self, text: str) -> None:
        """The owner spoke while a run's list is open (worker code only)."""
        with self._batch_lock:
            return self._batch_utterance_locked(text)

    def _batch_utterance_locked(self, text: str) -> None:
        from . import batch_call as bc

        b = self._batch
        assert b is not None
        n, ids = len(b["items"]), [i["id"] for i in b["items"]]
        decision = classify_decision(text)
        gate = self._pin_gate
        if b["pin_open"]:
            if decision == "clear_no":
                self._close_batch()
                self._announce.append("Okay. Nothing has gone out.")
                return None
            if gate is None:
                self._close_batch()
                return None
            # Anything said during the PIN step is a wrong try, as for one item.
            self._batch_judged(gate.check_batch(ids, None, spoken=True), n)
            return None
        if decision == "clear_no":
            self._close_batch()
            return None
        if not b["heard"]:
            return None             # said over the list, or before it: never counts
        if bc.exact_yes(text, n):
            refusal = self._batch_refusal(n, ids, {i["id"]: i["who"] for i in b["items"]})
            if refusal is not None or gate is None:
                self._close_batch()
                self._announce.append(refusal or bc.NO_GATE)
                return None
            for action_id in ids:
                gate.begin(action_id)
            b["pin_open"] = True
            # A fresh key per PIN step: the worker's keypad buffer starts
            # empty for each, so old digits never carry into a new step.
            self._batch_seq += 1
            self._pin_pending_id = f"{bc.KEY_PREFIX}{b['run_id']}:{self._batch_seq}"
            self._announce.append(bc.pin_prompt(n))
            return None
        if decision == "clear_yes" or "yes" in text.lower().split():
            self._announce.append(bc.which(n))
        return None

    def _batch_judged(self, check: Any, n: int) -> None:
        from . import batch_call as bc

        if check.verified:
            return
        if check.held:
            if check.store_unreadable:
                self._close_batch()
                self._announce.append(bc.STORE_PAUSED)
                return
            if not check.account_locked:
                self._batch_held = True
            self._close_batch()
            self._announce.append(bc.LOCKED if check.account_locked else bc.held_now(n))
            return
        self._announce.append(bc.wrong_pin(check.attempts_left, check.spoken_refused))

    def _batch_pin(self, digits: str) -> None:
        """A keypad PIN for the open list (worker code only; the worker runs
        it off the call's audio thread)."""
        with self._batch_lock:
            b = self._batch
            gate = self._pin_gate
            if b is None or gate is None or not b["pin_open"]:
                return None
            n, ids = len(b["items"]), [i["id"] for i in b["items"]]
            check = gate.check_batch(ids, digits)
            if not check.verified:
                self._batch_judged(check, n)
                return None
            self._close_batch()
        try:
            self._batch_approve(b)
        except Exception:  # noqa: BLE001 - never silent: say nothing more was approved
            self._announce.append(bc_nothing_approved(b))
        return None

    def _batch_approve(self, b: dict[str, Any]) -> None:
        """Under the routines lock: the list must be exactly what was read
        back, then each draft gets the gateway's clear yes. Nothing is
        sent here; the worker sends what was approved."""
        from . import batch_call as bc
        from . import routines as rt

        from .foundation_bridge import ApprovalRefused as _Refused

        ctx = self._routine_ctx()
        if ctx is None:
            self._announce.append(bc.CHANGED)
            return
        store = ctx[0]
        n = len(b["items"])
        reason = (f"voice call: batch of {n} from routine run {b['run_id']}, read back, "
                  "owner said yes, keypad PIN verified")
        approved: list[str] = []
        routine: Any = None
        try:
            self._batch_approve_locked(b, store, reason, approved)
        except Exception:  # noqa: BLE001 - stop; what was approved is still sent
            if not approved:
                self._announce.append(bc_nothing_approved(b))
                return
        if self._batch_send is None and approved:
            self._batch_send = {"items": b["items"], "approved": approved,
                                "routine": self._routine_of(store, b)}

    def _routine_of(self, store: Any, b: dict[str, Any]) -> dict[str, Any]:
        try:
            return dict(next((r for r in store.all() if str(r.get("id")) == b["routine_id"]),
                             {}))
        except Exception:  # noqa: BLE001 - the next-run day is a courtesy
            return {}

    def _batch_approve_locked(self, b: dict[str, Any], store: Any, reason: str,
                              approved: list[str]) -> None:
        from . import batch_call as bc
        from . import routines as rt

        from .foundation_bridge import ApprovalRefused as _Refused

        with rt._file_locked(store.path):
            routine = next((r for r in store._load()["routines"]
                            if str(r.get("id")) == b["routine_id"]), None)
            if (routine is None
                    or str((routine.get("last_run") or {}).get("run_id") or "") != b["run_id"]):
                self._announce.append(bc.CHANGED)
                return
            now_items, _, _ = bc.offered(self._bridge, routine)
            if not bc.same(b["items"], now_items):
                self._announce.append(bc.CHANGED)
                return
            for item in b["items"]:
                try:
                    self._bridge.gateway.confirm(item["id"], "clear_yes", self.owner_name,
                                                 reason=reason)
                except _Refused:
                    break                     # stop: approve nothing more
                approved.append(item["id"])
        self._batch_send = {"items": b["items"], "approved": approved,
                            "routine": dict(routine)}
        if not approved:
            self._batch_send = None
            self._announce.append(bc_nothing_approved(b))

    def send_batch(self) -> str:
        """Send the drafts the PIN approved, one by one, through the same
        guarded execute as one item. Returns the line to say (worker code)."""
        from datetime import datetime, timezone

        from . import batch_call as bc
        from . import routines as rt

        job, self._batch_send = self._batch_send, None
        if job is None:
            return ""
        results: dict[str, tuple[bool, str]] = {}
        for item in job["items"]:
            if item["id"] not in job["approved"]:
                results[item["id"]] = (False, bc.NOT_APPROVED)
                continue
            self.run_on_call.add(item["id"])
            try:
                outcome = self._bridge.execute(item["id"])
                results[item["id"]] = (bool(outcome.ok), "")
            except Exception:  # noqa: BLE001 - a failed send is final; say so plainly
                results[item["id"]] = (False, "")
        next_day = ""
        try:
            ctx = self._routine_ctx()
            if ctx is not None:
                first = rt.next_run(job["routine"], datetime.now(timezone.utc), ctx[2])
                next_day = rt.day_words(first) if first else ""
        except Exception:  # noqa: BLE001 - the day is a courtesy
            next_day = ""
        return bc.sent_line(job["items"], results, next_day)

    def switch_app_change(self, app: str = "", change: str = "", on: Any = None) -> str:
        """Turn one kind of change on or off for this business."""
        import time

        import app_switches

        if (refusal := self._refused() or self._switch_off()) is not None:
            return refusal
        # A new switch question replaces any earlier one on this channel.
        app_switches.drop_hold(self._bridge.root, self.brief_via)
        if isinstance(on, str) and on.strip().lower() in ("true", "false"):
            on = on.strip().lower() == "true"
        if not isinstance(on, bool):
            return "Nothing was switched. Ask: \"Do you want it on or off?\""
        kinds = self._bridge.app_kinds()
        change = str(change or "").strip().lower()
        app = str(app or "").strip().lower()
        if change not in kinds:
            choices = [k for k, e in kinds.items()
                       if (not app or e["app"] == app) and e["state"] != "not_ready"]
            names = [app_switches.SPOKEN[k] for k in choices]
            if not names:
                return "Say: \"There's nothing to switch there yet.\""
            listed = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " or " + names[-1]
            return f"Say: \"Which one? I can switch {listed}.\""
        spoken = app_switches.SPOKEN[change]
        entry = kinds[change]
        if entry["state"] == "not_ready":
            week = entry.get("ready_week") or ""
            return (f"Say: \"I can't turn on {spoken} yet."
                    + (f" It's due the week of {_week_words(week)}." if week else "") + "\"")
        if entry["state"] == "paused" and on:
            return self._said_paused(spoken)
        if entry["state"] in ("on", "off") and (entry["state"] == "on") == on:
            return f"Say: \"That's already {'on' if on else 'off'}.\""
        if on:
            return self._do_switch(change, True)
        waiting = self._bridge.app_kind_waiting(change)
        if waiting == 0:
            return self._do_switch(change, False)
        # The cancellations can't be undone: ask once, and act only on the
        # owner's own clear yes heard after the question (on a call, after
        # it finished playing). Kept on disk: Slack builds fresh state for
        # every message.
        app_switches.hold(self._bridge.root, change, self.brief_via, time.time(),
                          heard=self.brief_via != "call")
        if waiting is None:
            many = "anything of that kind that's waiting"
        else:
            many = "1 waiting change" if waiting == 1 else f"{waiting} waiting changes"
        return (f"Ask: \"Turning off {spoken} cancels {many}. Turn it off?\" Only after the "
                "owner's clear yes, call apply_app_switch. If they say no, call nothing: "
                "it stays on.")

    @staticmethod
    def _said_paused(spoken: str) -> str:
        return (f"Say: \"WorkPal has paused {spoken} for now. I've kept your setting for "
                "when it's back.\"")

    def apply_app_switch(self) -> str:
        """Turn off the kind just asked about, after the owner's clear yes."""
        import time

        if (refusal := self._refused() or self._switch_off()) is not None:
            return refusal
        import app_switches

        root = self._bridge.root
        now = time.time()
        hold = app_switches.held(root, self.brief_via, now)
        if hold is None:
            return ("Nothing was switched: there is nothing waiting to turn off from the last "
                    "ten minutes. Ask again with switch_app_change.")
        if not hold[2]:
            return ("Nothing was switched yet: the question hadn't finished playing. Ask it "
                    "again, ending with \"Turn it off?\", and wait for their yes.")
        heard = self._owner_heard
        if heard is None or heard[0] <= hold[1] or classify_decision(heard[1]) != "clear_yes":
            return ("Nothing was switched yet: it needs the owner's own clear yes after the "
                    "question. Ask them again.")
        kind = app_switches.take_hold(root, self.brief_via, now, hold[1])
        if kind is None:
            return ("Nothing was switched: that question was already answered or replaced. "
                    "Ask again with switch_app_change.")
        return self._do_switch(kind, False)

    def _do_switch(self, kind: str, on: bool) -> str:
        import app_switches

        from . import app_writes

        spoken = app_switches.SPOKEN[kind]
        try:
            out = self._bridge.switch_app_kind(kind, on, self.brief_via)
        except app_writes.SwitchBlocked as exc:
            if exc.code == "paused":
                return self._said_paused(spoken)
            if exc.code == "not_ready":
                return f"Say: \"I can't turn on {spoken} yet.\""
            return "Say: \"I couldn't switch that just now. Nothing changed.\""
        if on:
            return f"Say: \"Done. I've turned on {spoken}. I'll still ask before each one.\""
        n = int(out.get("cancelled") or 0)
        if out.get("list_failed"):
            tail = " If anything of that kind is still waiting, it won't run while this is off."
        elif n == 0 and not out.get("cancel_failed"):
            tail = " Nothing was waiting."
        elif n == 1:
            tail = " I cancelled the one waiting change."
        elif n:
            tail = f" I cancelled {n} waiting changes."
        else:
            tail = ""
        if out.get("cancel_failed") and not out.get("list_failed"):
            tail += " Some still show as waiting. None of them will run while this is off."
        return f"Say: \"Done. I've turned off {spoken}.{tail}\""

    def remove_brief_question(self, question: str) -> str:
        """WP79c-2: remove one of the owner's brief questions, by their words."""
        from . import brief_questions as bq

        if (refusal := self._refused() or self._brief_off()) is not None:
            return refusal
        root = self._brief_root()
        if root is None:
            return self._BRIEF_NO_ROOT
        gone, said = bq.remove_by_words(root, question)
        if gone is None and said.startswith("Remove '"):
            return (f"Nothing was removed yet. Ask: \"{said}\" Only after a yes, call "
                    "remove_brief_question again with exactly that question's words.")
        return f"Say: \"{said}\""

    def search_meetings(self, question: str, person: str = "", since: str = "") -> str:
        """WP71b: what was said in past meetings, with the meeting and date."""
        from datetime import datetime, timezone

        from . import meeting_memory

        if (refusal := self._refused() or self._notes_off()) is not None:
            return refusal
        root = getattr(self._bridge, "root", None)
        if root is None:
            return meeting_memory.NOTHING
        zone = getattr(self._bridge, "owner_timezone", None)
        tz = zone() if callable(zone) else None
        today = datetime.now(tz or timezone.utc).date()
        hits = meeting_memory.search(
            root, question, person=person, tz=tz,
            since=meeting_memory.parse_since(since, today))
        return meeting_memory.excerpts_text(hits, tz)

    def skip_meeting_notes(self, meeting_id: str) -> str:
        """The owner's word: don't take notes in this one meeting."""
        return self._choose(meeting_id, "skip")

    # -- WP72: Docs, Sheets and Drive -----------------------------------

    def _files_off(self) -> str | None:
        from . import google_files

        if (refusal := self._refused()) is not None:
            return refusal
        if not google_files.enabled() or not self._bridge.files_supported():
            return (
                "I can't open your Drive files yet. Say so plainly, then offer "
                "help with their mail and calendar."
            )
        return None

    def find_files(self, words: str, kind: str = "") -> str:
        if (off := self._files_off()) is not None:
            return off
        try:
            return self._bridge.find_files(words, kind)
        except Exception:  # noqa: BLE001 - say we couldn't, never guess
            return "I couldn't search Drive just now. Do not guess a file."

    def read_sheet(self, file_id: str) -> str:
        if (off := self._files_off()) is not None:
            return off
        try:
            return self._bridge.read_sheet(file_id)
        except Exception:  # noqa: BLE001
            return "I couldn't open that sheet just now. Do not guess what it says."

    def read_doc(self, file_id: str) -> str:
        if (off := self._files_off()) is not None:
            return off
        try:
            return self._bridge.read_doc(file_id)
        except Exception:  # noqa: BLE001
            return "I couldn't open that doc just now. Do not guess what it says."

    def _queued_file(self, action: dict[str, Any], what: str) -> str:
        action_id = str(action["id"])
        self._register_readback(action_id)
        preview = self._preview(action_id)
        readback = preview.readback() if preview is not None else ""
        return (
            f"Proposed, not {what}. Action id {action_id} is waiting in the "
            "review queue. Read this back to the owner, word for word, and ask "
            "for a clear yes before anything changes:\n" + readback
        )

    def propose_sheet_row(self, file_id: str, values: list[str]) -> str:
        from .google_files import FileRefused

        if (off := self._files_off()) is not None:
            return off
        try:
            action = self._bridge.propose_sheet_row(file_id, values)
        except FileRefused as exc:
            return f"Nothing was queued. Tell the owner: {exc}"
        return self._queued_file(action, "added")

    def propose_doc(self, title: str, body: str) -> str:
        from .google_files import FileRefused

        if (off := self._files_off()) is not None:
            return off
        try:
            action = self._bridge.propose_doc(title, body)
        except FileRefused as exc:
            return f"Nothing was queued. Tell the owner: {exc}"
        return self._queued_file(action, "created")

    # -- WP79b: changes in the owner's connected apps -------------------

    def _app_write(self, propose: Any, *args: Any, **kwargs: Any) -> str:
        from .app_writes import WriteRefused

        if (refusal := self._refused()) is not None:
            return refusal
        try:
            action = propose(*args, **kwargs)
        except WriteRefused as exc:
            return f"Nothing was queued. Tell the owner: {exc}"
        except Exception as exc:  # noqa: BLE001 - say we couldn't, never guess
            import logging

            logging.getLogger("mwp_voice.free_conversation").warning(
                "app write proposal failed (%s)", type(exc).__name__, exc_info=True)
            return "Nothing was queued: I couldn't reach the app just now. Say so plainly."
        return self._queued_file(action, "done yet")

    def propose_outlook_draft(self, to: str, subject: str, body: str) -> str:
        return self._app_write(self._bridge.propose_outlook_draft, to, subject, body)

    def propose_deal_update(self, deal: str, stage: str = "", amount: str = "",
                            close_date: str = "") -> str:
        return self._app_write(self._bridge.propose_deal_update, deal, stage, amount, close_date)

    def propose_invoice_send(self, customer: str, invoice_number: str = "") -> str:
        reply = self._app_write(self._bridge.propose_invoice_send, customer, invoice_number)
        if reply.startswith("Proposed"):
            # WP79b-2: QuickBooks' email is its fixed template; the owner's
            # own words go beside it, offered once, never queued unasked.
            reply += ("\nAfter the owner has approved it, ask once: \"Want me to add a short "
                      "note from you by email?\" If yes, propose that email to the same "
                      "address with the invoice's facts, read it back and end with: This one "
                      "reaches your customer. A no is final.")
        return reply

    def propose_invoice(self, customer: str, amount: str, due_date: str = "",
                        description: str = "", item: str = "", note: str = "",
                        more_lines: Any = None) -> str:
        return self._app_write(self._bridge.propose_invoice, customer, amount, due_date,
                               description, item, note, more_lines)

    def propose_customer(self, name: str, email: str = "", company: str = "",
                         phone: str = "") -> str:
        return self._app_write(self._bridge.propose_customer, name, email, company, phone)

    def propose_billing_email(self, action_id: str) -> str:
        return self._app_write(self._bridge.propose_billing_email, action_id)

    def propose_invoice_message(self, customer: str, message: str,
                                invoice_number: str = "") -> str:
        return self._app_write(self._bridge.propose_invoice_message, customer, message,
                               invoice_number)

    def propose_payment(self, customer: str, amount: str, invoice_number: str = "",
                        paid_on: str = "", method: str = "") -> str:
        return self._app_write(self._bridge.propose_payment, customer, amount, invoice_number,
                               paid_on, method)

    def propose_deal_note(self, deal: str, note: str) -> str:
        return self._app_write(self._bridge.propose_deal_note, deal, note)

    def propose_deal_task(self, deal: str, task: str, due_date: str = "") -> str:
        return self._app_write(self._bridge.propose_deal_task, deal, task, due_date)

    def propose_new_contact(self, name: str, email: str, company: str = "",
                            phone: str = "") -> str:
        return self._app_write(self._bridge.propose_new_contact, name, email, company, phone)

    def propose_new_deal(self, name: str, amount: str = "", close_date: str = "",
                         stage: str = "") -> str:
        return self._app_write(self._bridge.propose_new_deal, name, amount, close_date, stage)

    def read_back(self, action_id: str) -> str:
        if (refusal := self._refused()) is not None:
            return refusal
        preview = self._preview(action_id)
        if preview is None:
            return f"No waiting action with id {action_id}."
        gate = self._pin_gate
        if (
            gate is not None
            and gate.is_locked(action_id)
            and self._bridge.action_state(action_id) == "requested"
        ):
            # Held since an earlier call (WP22): there is no read-back
            # to give, because this call cannot approve the item. Say
            # so plainly instead of walking the owner into a dead PIN
            # step.
            return (
                f"Action {action_id} is held from failed PIN attempts "
                "on an earlier call. It cannot be approved on a call "
                "until the owner clears the hold in the app. It is "
                "still waiting, unsent."
            )
        if gate is not None and is_critical_risk(preview.risk_level):
            # The WP40 refusals get the same plain treatment at the
            # read-back: this call cannot approve the item, so there
            # is no read-back to give — say where it can be approved.
            if not gate.configured:
                return (
                    f"Action {action_id} is critical, and no call PIN "
                    "is set, so it cannot be approved yet, on a call or "
                    "in the app. The owner can set a PIN in the app's "
                    "Settings, then approve it. It is still waiting, "
                    "unsent."
                )
            if gate.account_locked():
                if gate.store_unreadable:
                    return STORE_PAUSED_TOOL.format(id=action_id)
                return (
                    f"Action {action_id} cannot be approved right "
                    "now: call PIN approvals are locked after repeated "
                    "failed PIN attempts, and the lock clears on its "
                    "own. It is still waiting, unsent."
                )
            if not self._keypad_available:
                if self._in_app:
                    return (
                        f"Action {action_id} is critical and cannot be "
                        "approved by voice. It is still waiting, unsent. "
                        "Tell the owner exactly this: "
                        + IN_APP_CRITICAL_LINE
                    )
                return (
                    f"Action {action_id} is critical, and this call "
                    "has no keypad for its PIN, so it cannot be "
                    "approved here. It can be approved in the app. "
                    "It is still waiting, unsent."
                )
        self._register_readback(action_id)
        return (
            "Read this back to the owner and ask for a clear yes:\n"
            + preview.readback()
        )

    def execute(self, action_id: str) -> str:
        if (refusal := self._refused()) is not None:
            return refusal
        state = self._bridge.action_state(action_id)
        if state is None:
            return f"No such action: {action_id}. Nothing was sent."
        if state != "approved":
            gate = self._pin_gate
            if (
                state == "requested"
                and gate is not None
                and is_critical_risk(self._bridge.risk_level(action_id))
            ):
                # The WP40 refusals, in the tool's own words, so the
                # caller hears where the item can actually be approved
                # instead of being walked into another yes.
                if not gate.configured:
                    return (
                        f"Action {action_id} is critical and no call PIN "
                        "is set, so it cannot be approved until the owner "
                        "sets one in the app's Settings. It is still "
                        "waiting, unsent."
                    )
                if gate.account_locked():
                    if gate.store_unreadable:
                        return STORE_PAUSED_TOOL.format(id=action_id)
                    return (
                        f"Action {action_id} is still waiting: call PIN "
                        "approvals are locked after repeated failed PIN "
                        "attempts. Nothing was sent."
                    )
                if not self._keypad_available:
                    if self._in_app:
                        return (
                            f"Action {action_id} is critical and cannot be "
                            "approved by voice. It is still waiting, unsent. "
                            "Tell the owner exactly this: "
                            + IN_APP_CRITICAL_LINE
                        )
                    return (
                        f"Action {action_id} is critical and this call "
                        "has no keypad for its PIN, so it can only be "
                        "approved in the app. It is still waiting, unsent."
                    )
            return (
                f"Action {action_id} is {state}, not approved, so nothing "
                "was sent. Read it back and wait for a clear yes first."
            )
        # Run from the call, so the call reports the outcome itself; the
        # item watch must not announce it a second time (WP63). Only a
        # run counts: a refused execute ("tap the card") leaves the item
        # watched, so a later result in the app is still announced.
        self.run_on_call.add(action_id)
        outcome = self._bridge.execute(action_id)
        if outcome.ok:
            return f"Done: action {action_id} executed. {outcome.message}"
        return f"Action {action_id} did not go out ({outcome.stage}): {outcome.message}"

    def cancel(self, action_id: str) -> str:
        if (refusal := self._refused()) is not None:
            return refusal
        if self.pending_readback_id == action_id:
            self.pending_readback_id = None
            self._readback_delivered = False
        if self._pin_pending_id == action_id:
            self._pin_pending_id = None
        if self._batch is not None and any(i["id"] == action_id for i in self._batch["items"]):
            self._close_batch()
        if self._bridge.cancel(action_id):
            return f"Action {action_id} is cancelled. It can never be sent now."
        state = self._bridge.action_state(action_id)
        return f"Action {action_id} could not be cancelled (state: {state})."

    def audit_lookup(self, action_id: str) -> str:
        if (refusal := self._refused()) is not None:
            return refusal
        entries = self._bridge.audit_trail(action_id)
        if not entries:
            return f"No audit entries for action {action_id}."
        lines = [f"Audit trail for action {action_id}:"]
        for entry in entries:
            status = entry.get("status", "?")
            detail = entry.get("detail") or entry.get("reason") or ""
            lines.append(f"- {status}: {detail}".rstrip(": "))
        return "\n".join(lines)

    # -- internals ----------------------------------------------------------

    def _preview(self, action_id: str) -> SpokenPreview | None:
        for item in self._bridge.queue_items():
            if item.action_id == action_id:
                return item
        return None


def _hub_line() -> str:
    from .hub_reads import prompt_line

    return prompt_line()


def _routines_line() -> str:
    from .routine_voice import prompt_line
    from .batch_call import prompt_line as batch_line

    return prompt_line() + batch_line()


def bc_nothing_approved(b: Any) -> str:
    from . import batch_call as bc

    items = list((b or {}).get("items") or []) or [{"id": "x", "who": ""}]
    return bc.sent_line(items, {i["id"]: (False, bc.NOT_APPROVED) for i in items})


def rv_pick(routines: Any, which: Any) -> Any:
    from .routine_voice import pick

    return pick(routines, which)


def _switches_line() -> str:
    from .app_reads import switches_line

    return switches_line()


def _writes_line(root: Any = None) -> str:
    from .app_reads import writes_line

    return writes_line(root=root)


def _brief_line() -> str:
    from .brief_questions import prompt_line

    return prompt_line()


def _note_lead() -> str:
    from .hub_reads import note_lead

    return note_lead()
