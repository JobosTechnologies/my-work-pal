#!/usr/bin/env python3
"""The conversation layer: how a My Work Pal call actually talks.

Transport-agnostic on purpose. The engine consumes one owner utterance (text,
from speech-to-text or from the mock provider) and produces the assistant's
next lines plus events. LiveKit owns the audio: barge-in, turn detection, and
silence timing live there (see livekit_worker.py); this layer owns intent,
context, and repairs, and it is the layer the spoken scenarios judge.

Hard rules, from the Phase 1 plan (WP3 and WP4):

* The engine can propose, preview, and read back. It cannot approve. When the
  owner gives a clear yes, the engine emits a ``decision_made`` event and
  stops; turning that into a signed approval is the ApprovalGateway's job,
  and execution happens only when the driver hands the gateway's approved
  action back to :meth:`ConversationEngine.on_approved`.
* A yes must be clear. Silence, an unclear sound, or an answer to a
  different question is not a yes: the engine asks again, and after two
  unclear replies it leaves the item open in the queue and moves on. Nothing
  is ever approved from a guess.
* A yes must also be *late enough* (WP22): the read-back registers when
  the engine generates it, but a decision counts only once that read-back
  has actually been delivered — the driver (or the worker, from the
  session's own record of what was spoken) reports delivery through
  :meth:`ConversationEngine.note_readback_delivered` /
  :meth:`ConversationEngine.note_spoken`. A yes that barges in while the
  read-back is still being spoken is dropped, not consumed: the engine
  reads the item back again and waits. A no is not gated — declining can
  only stop work, never start it.
* A critical item (foundation risk ``high``: it sends or changes something
  outside the business) needs one more proof when the owner has set a call
  PIN: after the clear yes, the engine asks for the PIN and the decision
  event is emitted only when the PIN gate verifies it. Three failed
  attempts hold the item open, unsent, on the record. With no PIN set, the
  yes alone proceeds and the gate puts that on the audit record. The gate
  is not the gateway: verifying a PIN signs nothing (see pin_gate.py).
* "Say that again" repeats the last thing said: same words, shorter
  sentences, nothing added or changed.
* "The other one" offers the other waiting item and starts its read-back
  fresh. Nothing carries over between items.
* "Stop the task" / "forget that" cancels the pending work at once, through
  the bridge, and cancelled work cannot execute afterwards.
* "Why did you do that?" is answered from the audit trail, not from memory.
* The morning brief call follows the target script
  (docs/morning-call-script.md) when the worker marks the call as one
  (``morning_call=True``): after the owner is confirmed, it opens with
  one greeting exchange — a rushed owner gets three words of
  acknowledgement and the brief — and the brief closes by naming the
  one item that needs the owner and asking whether to read it, never
  an unnamed "one thing". A yes to the reading enters the ordinary
  read-back and decision flow above; the PIN still guards only the
  critical items, exactly as above.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from .call_unlock import opening_line, scrub_digits, unlocked_line
from .app_voice import IN_APP_CRITICAL_LINE
from .foundation_bridge import SpokenPreview, VoiceBridge
from .pin_gate import PinGate, is_critical_risk
from .pin_gate import STORE_PAUSED_CALL, STORE_PAUSED_TOOL  # noqa: F401  (WP79e-1b-2b)
from .voice_config import morning_greeting
from .voice_config import DEFAULT_OPENING_STYLE, OPENING_STYLES

# -- spoken decision vocabulary -------------------------------------------
# Deliberately small. A decision phrase must be the whole utterance or
# LEAD it: speech-to-text returns whole sentences, so an owner who says
# "yes, please send the email to John now" has given a clear yes even
# though the sentence is longer than the vocabulary entry. A yes that
# does not lead ("I said yes earlier, but not now") is not a yes, and a
# negation or hold word anywhere after the lead voids it ("yes, but
# don't send it yet"). Anything else is "unclear", which is the safe
# direction: unclear never approves.

_CLEAR_YES = {
    "yes", "yeah", "yep", "yes please", "yes go ahead", "go ahead",
    "yes do it", "do it", "yes send it", "send it", "approve", "approved",
    "yes approve it", "confirm", "yes confirm", "okay yes", "ok yes",
}
_CLEAR_NO = {
    "no", "nope", "no don't", "don't", "do not", "not now", "no thanks",
    "leave it", "no leave it", "skip it", "no skip it",
}
_REPEAT = {
    "say that again", "say it again", "repeat that", "repeat", "what was that",
    "pardon", "come again", "can you repeat that",
}
_OTHER = {"the other one", "no the other one", "the other", "other one"}
_STOP = {
    "stop the task", "stop", "forget that", "forget it", "cancel the task",
    "cancel that", "cancel it",
}
_NEXT = {"next", "next item", "next one", "move on", "go on"}
_BAD_TIME = {"it's a bad time", "bad time", "call me later", "this is a bad time"}

# The greeting beat (morning-call script): words that say the owner is
# rushed, and words that say the morning is not a good one. Either way
# the acknowledgement is one short line and then the brief — the
# greeting is a courtesy, never a conversation.
_RUSHED_MARKERS = (
    "rushed", "in a rush", "busy", "in a hurry", "hurry", "quick",
    "short on time", "running late", "got to run", "have to run",
    "gotta go", "in a meeting", "driving",
)
_ROUGH_MARKERS = ("tired", "not great", "not good", "rough", "sick", "unwell")


def _greeting_acknowledgement(text: str) -> str:
    """The one short reply to the owner's greeting answer."""
    norm = _normalize(text)
    if any(marker in norm for marker in _RUSHED_MARKERS):
        return "Then I'll keep it tight. Here's your morning."
    if any(marker in norm for marker in _ROUGH_MARKERS):
        return "Sorry to hear that. Here's your morning."
    return "Glad to hear it. Here's your morning."


def _normalize(text: str) -> str:
    text = text.strip().lower()
    text = re.sub(r"[.,!?;:'\"]+", "", text)
    return re.sub(r"\s+", " ", text)


# Words that void a leading yes: the owner qualified or reversed it.
_YES_VOIDERS = {"no", "not", "dont", "never", "wait", "stop", "cancel", "hold", "back"}
# Words that void a leading no, symmetrically.
_NO_VOIDERS = {"yes", "yeah", "yep"}


def _led_by(norm: str, phrases: set[str]) -> str | None:
    """The remainder when ``norm`` is led by a phrase, else None.

    Longest phrase wins, so "yes go ahead" beats "yes". An exact match
    returns the empty remainder.
    """
    for phrase in sorted(phrases, key=len, reverse=True):
        if norm == phrase:
            return ""
        if norm.startswith(phrase + " "):
            return norm[len(phrase) + 1:]
    return None


def classify_decision(text: str) -> str:
    """'clear_yes', 'clear_no', or 'unclear' — unclear is the safe default."""
    norm = _normalize(text)
    if norm in _CLEAR_YES:
        return "clear_yes"
    if norm in _CLEAR_NO:
        return "clear_no"
    rest = _led_by(norm, _CLEAR_YES)
    if rest is not None:
        return "unclear" if set(rest.split()) & _YES_VOIDERS else "clear_yes"
    rest = _led_by(norm, _CLEAR_NO)
    if rest is not None:
        return "unclear" if set(rest.split()) & _NO_VOIDERS else "clear_no"
    return "unclear"


@dataclass
class Event:
    kind: str
    data: dict[str, Any] = field(default_factory=dict)


@dataclass
class TurnResult:
    say: list[str] = field(default_factory=list)
    events: list[Event] = field(default_factory=list)


def _shorten(lines: list[str]) -> list[str]:
    """The same words, in shorter sentences (the 'say that again' repair).

    Splits sentences at commas and semicolons only, so the word multiset of
    the repetition is identical to the original: nothing added, nothing
    changed, nothing dropped.
    """
    out: list[str] = []
    for line in lines:
        for sentence in re.split(r"(?<=[.!?])\s+", line.strip()):
            if not sentence:
                continue
            parts = [p.strip() for p in re.split(r"[,;]\s+", sentence) if p.strip()]
            for part in parts:
                part = part.rstrip(".!?")
                if part:
                    out.append(part[0].upper() + part[1:] + ".")
    return out


class ConversationEngine:
    """One call. Feed it utterances with :meth:`hear`; speak what it returns."""

    def __init__(
        self,
        bridge: VoiceBridge,
        *,
        assistant_name: str = "Pal",
        business_name: str = "the business",
        owner_name: str = "the owner",
        pin_gate: PinGate | None = None,
        caller_verified: bool = True,
        caller_number: str | None = None,
        morning_call: bool = False,
        keypad_available: bool = True,
        in_app: bool = False,
        opening_style: str = DEFAULT_OPENING_STYLE,
        name_business: bool = False,
        unlock_offered: bool = False,
    ) -> None:
        self._bridge = bridge
        # WP82b-2b: a locked call on a shared line. The opening offers the
        # keypad unlock; only the worker's keypad path can call unlock().
        self._unlock_pending = bool(unlock_offered) and not caller_verified
        # WP82b: with two or more businesses, the morning line names it.
        self._name_business = bool(name_business)
        self.assistant_name = assistant_name
        self.business_name = business_name
        self.owner_name = owner_name
        # The caller check (WP22): an unverified inbound caller never
        # reaches the brief or the queue — start() puts the call in
        # limited mode, where the only capability is leaving a message.
        # Outbound calls to the owner are verified by construction.
        self.caller_verified = caller_verified
        self._caller_number = caller_number
        # The PIN gate, when the call's owner channel supplies one. It
        # can only delay or hold a decision event; it holds no approval
        # power either (test_engine_holds_no_approval_power still holds:
        # there is no gateway or signer here).
        self._pin_gate = pin_gate
        # The keypad check (WP40): a phone call has DTMF; an in-app
        # call does not, and a spoken PIN never counts — so on a
        # keypad-less call a critical item cannot be approved here
        # at all and waits for the app. The worker works out which
        # channel this is; the default is the phone.
        self._keypad_available = keypad_available
        # WP61: an in-app call (an internet call from the app). Its
        # critical items still cannot be approved by voice; the
        # refusal points at the card on the owner's screen.
        self._in_app = in_app
        # The morning brief call (docs/morning-call-script.md): the
        # worker sets this from the dispatch's reason. It changes the
        # opening (greeting beat) and the brief's close (the named
        # one-thing offer); nothing about approvals changes with it.
        self._morning_call = morning_call
        # The owner's opening preference (voice_config's
        # assistant.opening_style, resolved by the worker): on a
        # morning call, "business" skips the greeting beat and goes
        # straight to the brief after a plain good morning. An
        # unrecognised value is the default, as in resolution.
        self._opening_style = (
            opening_style if opening_style in OPENING_STYLES
            else DEFAULT_OPENING_STYLE
        )
        self.state = "new"  # new -> await_owner_confirm | await_greeting -> brief -> await_read_offer -> await_decision -> await_pin -> done
        self.transcript: list[tuple[str, str]] = []
        self.pending_say: list[str] = []
        self._last_say: list[str] = []
        self._items: list[SpokenPreview] = []
        self._index = 0
        self._decision_attempts = 0
        self._offer_attempts = 0
        self._pin_action_id: str | None = None
        self._unknown_streak = 0
        self._last_executed: SpokenPreview | None = None
        self._ended = False
        # The read-back gate (WP22): which action's read-back is
        # outstanding, and whether it has been fully delivered yet.
        # _present registers it undelivered; only the conversation flow
        # (driver/worker) can mark it delivered — never the owner.
        self._readback_action_id: str | None = None
        self._readback_delivered: bool = False

    # -- call lifecycle ----------------------------------------------------

    def start(self, *, owner_confirmed: bool) -> TurnResult:
        """Open the call: identify, verify the owner, then brief and queue."""
        result = TurnResult()
        opening = (
            f"Hello, this is {self.assistant_name}, your assistant from "
            f"{self.business_name}."
        )
        if not self.caller_verified and self._unlock_pending:
            # WP82b-2b: a shared line opens locked. Who is answering,
            # nothing private, and the keypad offer; a message works too.
            self.state = "await_message"
            result.say = [opening_line(self.assistant_name, self.business_name)]
            return self._emit(result)
        if not self.caller_verified:
            # Limited mode (WP22): the caller's number is not the
            # owner's. No brief, no queue, no owner name to confirm —
            # just the offer to take a message.
            self.state = "await_message"
            result.say = [
                opening,
                "I can't share business details on this call, but I "
                "can take a message for the owner. What would you "
                "like me to pass on?",
            ]
            return self._emit(result)
        if not owner_confirmed:
            self.state = "await_owner_confirm"
            result.say = [opening, f"Am I speaking with {self.owner_name}?"]
            return self._emit(result)
        if self._morning_call:
            if self._opening_style == "business":
                # The owner's opening preference: a plain good
                # morning, then the brief in the same turn — no
                # greeting beat to answer first. The brief's close
                # (the named one-thing offer) is unchanged.
                result.say = [self._greeting_line()]
                result.say.extend(self._brief_and_queue())
                return self._emit(result)
            # The morning call opens with the greeting beat; the brief
            # waits for the owner's one short answer to it.
            self.state = "await_greeting"
            result.say = [self._greeting_line()]
            return self._emit(result)
        result.say = [opening]
        result.say.extend(self._brief_and_queue())
        return self._emit(result)

    def _greeting_line(self) -> str:
        """The morning call's opening line (the target script's first)."""
        return morning_greeting(
            self.owner_name, self._opening_style, assistant_name=self.assistant_name,
            business_name=self.business_name if self._name_business else None)

    def interrupt(self) -> None:
        """Barge-in at the conversation layer: pending speech is dropped.

        LiveKit stops the audio; this drops the lines the engine had queued
        behind the current one, so the owner's new utterance is answered
        against what was actually heard, not what was planned.
        """
        self.pending_say = []
        self.transcript.append(("system", "(owner interrupted)"))

    def hear(self, text: str) -> TurnResult:
        """Process one owner utterance."""
        if self._ended:
            return TurnResult()
        self.transcript.append(("owner", text))
        result = TurnResult()
        norm = _normalize(text)

        # Repairs and global intents work in (almost) every state.
        if norm in _REPEAT and self._last_say:
            result.say = _shorten(self._last_say)
            return self._emit(result, keep_last=True)
        if self.state == "await_message":
            # Limited mode routes before every other intent: a global
            # intent answered normally could confirm queue state to an
            # unverified caller (WP22).
            return self._emit(self._handle_caller_message(text, result))
        if norm in _STOP:
            return self._emit(self._handle_stop(result))
        if norm in _OTHER:
            return self._emit(self._handle_other(result))
        if norm.startswith("why did you"):
            return self._emit(self._handle_why(result))

        if self.state == "await_owner_confirm":
            return self._emit(self._handle_owner_confirm(text, result))
        if self.state == "await_greeting":
            return self._emit(self._handle_greeting(text, result))
        if self.state == "await_read_offer":
            return self._emit(self._handle_read_offer(text, result))
        if self.state == "await_decision":
            return self._emit(self._handle_decision(text, result))
        if self.state == "await_pin":
            return self._emit(self._pin_turn(text, result))
        if (
            self.state == "done"
            and self._last_executed is not None
            and classify_decision(text) == "clear_yes"
        ):
            # The WP4 double-yes row, at the conversation layer: the second
            # yes finds the work already done and creates nothing.
            result.say = [
                "That is already done. It was sent once, and a second yes "
                "does not send it again."
            ]
            return self._emit(result)
        if norm in _NEXT:
            return self._emit(self._advance(result))
        if norm in _BAD_TIME:
            result.say = [
                "No problem. I will note that and end the call. "
                "Nothing has been changed."
            ]
            result.events.append(Event("bad_time", {}))
            self._end(result)
            return self._emit(result)
        return self._emit(self._handle_unknown(result))

    def hear_pin(self, digits: str) -> TurnResult:
        """Process a keypad-entered PIN (WP22): digits, never speech.

        The worker feeds this from the room's DTMF events while the PIN
        step is open. Keypad entry is the only entry that can verify
        (WP40: a spoken PIN never counts). The digits are never
        written into the transcript — the record shows only that a
        keypad entry happened. Outside the PIN step this is a no-op:
        stray keypad presses decide nothing.
        """
        if self._ended or self.state != "await_pin" or self._pin_action_id is None:
            return TurnResult()
        self.transcript.append(("owner", "(PIN entered on the keypad)"))
        return self._emit(self._pin_turn(digits, TurnResult(), keypad=True))

    def on_approved(self, action_id: str) -> TurnResult:
        """The driver calls this with the gateway's approved action id.

        This is the only road to execution, and it starts from the gateway's
        approval, never from anything the engine heard. The bridge re-checks
        the action's state before the guarded path runs.
        """
        result = TurnResult()
        item = self._current()
        outcome = self._bridge.execute(action_id)
        if outcome.ok:
            self._last_executed = item
            if item is not None and getattr(item, "kind", "email") == "calendar":
                done = outcome.message or "Done. It's on your calendar."
                result.say = [f"{done} It is recorded in the audit log."]
            else:
                result.say = [
                    f"Done. The email to {item.to if item else 'the recipient'} "
                    "has been sent, and it is recorded in the audit log."
                ]
            result.events.append(
                Event("executed", {"action_id": action_id, "message_id": outcome.message_id})
            )
        else:
            result.say = [
                "That action did not run. "
                f"The safety check stopped it at the {outcome.stage} step: {outcome.message}"
            ]
            result.events.append(
                Event("execution_refused", {"action_id": action_id, "stage": outcome.stage})
            )
        self._decision_attempts = 0
        result.say.extend(self._advance_lines())
        return self._emit(result)

    # -- the read-back gate (WP22) ------------------------------------------

    @property
    def readback_delivered(self) -> bool:
        """Whether the outstanding read-back has been fully delivered."""
        return self._readback_delivered

    def pending_readback_text(self) -> str | None:
        """The outstanding read-back's exact text, or None if none is."""
        item = self._current()
        if item is None or item.action_id != self._readback_action_id:
            return None
        return item.readback()

    def note_readback_delivered(self) -> None:
        """Report that the outstanding read-back finished playing.

        Called by the conversation flow — the mock driver after it has
        spoken a turn in full, the worker from the session's record of
        a completed, uninterrupted assistant turn. Never called from
        anything the owner said: a yes cannot deliver its own read-back.
        """
        if self._readback_action_id is not None:
            self._readback_delivered = True

    def forget_readback_delivery(self) -> None:
        """WorkPal asked something else since the read-back (WP61).

        "Are you still there?" or "About a minute left" is a question of
        its own: a yes after it answers that question, not the read-back.
        So the read-back counts as unheard again, and the owner must hear
        it again before a yes can approve anything.
        """
        self._readback_delivered = False

    def note_spoken(self, text: str, *, interrupted: bool = False) -> bool:
        """Report one assistant turn as the session actually spoke it.

        Marks the outstanding read-back delivered when the turn carried
        it (the recipient and the subject, the read-back's signature)
        and was not interrupted. Returns whether it marked delivery.
        An interrupted turn proves the opposite: the owner barged in
        before the words landed, so nothing is marked.
        """
        if interrupted or self._readback_delivered:
            return False
        item = self._current()
        if item is None or item.action_id != self._readback_action_id:
            return False
        spoken_in = getattr(item, "readback_spoken_in", None)
        carried = (
            spoken_in(text)
            if spoken_in is not None
            else bool(item.to and item.subject and item.to in text and item.subject in text)
        )
        if carried:
            self._readback_delivered = True
            return True
        return False

    # -- state handlers ------------------------------------------------------

    def _handle_caller_message(self, text: str, result: TurnResult) -> TurnResult:
        """Limited mode (WP22): the caller's one capability — a message.

        The first substantive thing the caller says is recorded in the
        workspace as a note for the owner, and the call ends. A stop
        intent ends the call with nothing recorded. Nothing about the
        business is read, confirmed, or denied on the way.
        """
        if _normalize(text) in _STOP:
            result.say = ["No problem. Goodbye."]
            result.events.append(Event("call_ended", {"reason": "caller_left_no_message"}))
            self._end(result)
            return result
        if self._unlock_pending:
            # WP82b-2b: a PIN said aloud never lands in a note.
            text = scrub_digits(text)
        note_id = self._bridge.record_caller_note(text, caller=self._caller_number)
        result.events.append(Event("caller_message", {"note_id": note_id}))
        if self._unlock_pending:
            # WP82b-2b: the owner may still type their call PIN, so the
            # line stays open after a message.
            result.say = ["Thanks, I've noted that for the owner. Anything else?"]
            return result
        result.say = [
            "Thank you — I've noted that for the owner. Goodbye."
        ]
        self._end(result)
        return result

    @property
    def unlock_pending(self) -> bool:
        return self._unlock_pending

    def unlock(self) -> TurnResult:
        """The keypad unlock succeeded (worker code only, never speech).

        The call becomes the owner's: thanks, then the brief and queue.
        """
        result = TurnResult()
        if not self._unlock_pending or self._ended:
            return result
        self._unlock_pending = False
        self.caller_verified = True
        self.state = "brief"
        result.say = [unlocked_line(self.owner_name, self.business_name)]
        result.say.extend(self._brief_and_queue())
        return self._emit(result)

    def _handle_owner_confirm(self, text: str, result: TurnResult) -> TurnResult:
        decision = classify_decision(text)
        if decision == "clear_yes":
            self._unknown_streak = 0
            if self._morning_call:
                # Identity settled, the morning call proper opens:
                # the greeting beat, then the brief.
                self.state = "await_greeting"
                result.say = [self._greeting_line()]
                return result
            result.say = [f"Thank you, {self.owner_name}."]
            result.say.extend(self._brief_and_queue())
            return result
        if decision == "clear_no":
            # WP2 wrong-person rule: a short message, no private detail, end.
            result.say = [
                f"This is {self.assistant_name} from {self.business_name}. "
                "I will call back at a better time. Goodbye."
            ]
            result.events.append(Event("call_ended", {"reason": "not_the_owner"}))
            self._end(result)
            return result
        result.say = [
            f"I need to be sure I am speaking with {self.owner_name} "
            "before I share anything. Is that you? Please say yes or no."
        ]
        return result

    def _handle_greeting(self, text: str, result: TurnResult) -> TurnResult:
        """The greeting beat: one short exchange, then the brief.

        Whatever the owner answers, the reply is one short line and
        the brief follows in the same turn. A rushed owner hears that
        it will be kept tight. Nothing in the answer is a decision on
        anything: the state moves to the brief regardless of its words.
        """
        result.say = [_greeting_acknowledgement(text)]
        result.say.extend(self._brief_and_queue())
        return result

    def _handle_read_offer(self, text: str, result: TurnResult) -> TurnResult:
        """The brief's closing question: read the named item, or not.

        A clear yes presents the item through the ordinary read-back
        flow, and the decision still waits for its own clear yes after
        the read-back. A clear no leaves the item queued, unsent, and
        offers the next waiting item the same way, or closes the call
        when none is left. Unclear twice and the item is presented
        anyway: presenting is not approving, and standing still helps
        nobody.
        """
        item = self._current()
        if item is None:
            self.state = "done"
            return self._handle_unknown(result)
        decision = classify_decision(text)
        if decision == "clear_yes":
            self._offer_attempts = 0
            self._unknown_streak = 0
            result.say = list(self._present(item))
            return result
        if decision == "clear_no":
            self._offer_attempts = 0
            result.say = ["Understood. That one stays in your queue, unsent."]
            result.say.extend(self._offer_next_lines())
            return result
        self._offer_attempts += 1
        if self._offer_attempts >= 2:
            self._offer_attempts = 0
            result.say = ["Let me read it to you, then."]
            result.say.extend(self._present(item))
            return result
        result.say = [
            "I want to be sure I heard you right. "
            f"One thing needs you: {item.summary}. Want me to read it? "
            "Say yes to hear it, or no to leave it in your queue."
        ]
        return result

    def _offer_next_lines(self) -> list[str]:
        """Offer the next still-waiting item by name, or close the call."""
        for nxt in range(self._index + 1, len(self._items)):
            candidate = self._items[nxt]
            if self._bridge.action_state(candidate.action_id) == "requested":
                self._index = nxt
                self.state = "await_read_offer"
                return [
                    f"One more thing needs you: {candidate.summary}. "
                    "Want me to read it?"
                ]
        self.state = "done"
        summary = self._bridge.queue_summary()
        waiting = summary["by_state"].get("requested", 0)
        executed = summary["by_state"].get("executed", 0)
        return [
            f"That is everything for now. {waiting} item(s) still waiting, "
            f"{executed} executed. Everything is on the record."
        ]

    def _handle_decision(self, text: str, result: TurnResult) -> TurnResult:
        item = self._current()
        if item is None:
            self.state = "queue"
            return self._handle_unknown(result)
        decision = classify_decision(text)
        if decision == "clear_yes":
            if (
                self._readback_action_id == item.action_id
                and not self._readback_delivered
            ):
                # The barged-in yes (WP22): the read-back has not
                # finished playing, so this yes cannot count — and it
                # is not consumed either. Read the item back again and
                # wait for a decision after the words have landed. The
                # re-read registers a fresh, undelivered read-back.
                self._readback_delivered = False
                result.say = [
                    "Let me finish reading that back first.",
                    item.readback(),
                    "Say yes to approve it, or no to leave it in your queue.",
                ]
                return result
            self._decision_attempts = 0
            self._unknown_streak = 0
            if self._pin_gate is not None and is_critical_risk(item.risk_level):
                gate = self._pin_gate
                if not gate.configured:
                    # No PIN set (WP40): a call cannot approve a
                    # critical item at all. The refusal is on the
                    # record. Since WP51 the app refuses it too until
                    # a PIN is set, so the owner is pointed at
                    # Settings, not at an app approval that would fail.
                    gate.record_unconfigured_refusal(item.action_id)
                    result.say = [
                        "This one reaches outside the business, and no "
                        "call PIN is set, so I cannot approve it yet. It "
                        "stays in your queue, unsent. Set your PIN in the "
                        "app's Settings, then you can approve it."
                    ]
                    result.events.append(
                        Event(
                            "held_open",
                            {"action_id": item.action_id, "reason": "pin_not_configured"},
                        )
                    )
                    result.say.extend(self._advance_lines())
                    return result
                if gate.is_locked(item.action_id):
                    # Held since an earlier call (WP22): the PIN
                    # step does not open until the owner clears the
                    # hold by handling the item in the queue.
                    if self._bridge.action_state(item.action_id) != "requested":
                        # It was handled: the hold clears, and the
                        # ground has moved — say so and move on.
                        gate.clear(item.action_id)
                        result.say = [
                            "That one is no longer waiting, so there "
                            "is nothing to approve."
                        ]
                        result.say.extend(self._advance_lines())
                        return result
                    gate.record_hold(item.action_id)
                    result.say = [
                        "That one is held from PIN attempts on an "
                        "earlier call, so I cannot take its PIN today. "
                        "It stays in your queue, unsent. You can clear "
                        "the hold in the app."
                    ]
                    result.events.append(
                        Event(
                            "held_open",
                            {"action_id": item.action_id, "reason": "pin_hold_locked"},
                        )
                    )
                    result.say.extend(self._advance_lines())
                    return result
                if gate.account_locked():
                    # The account-wide lock (WP40): too many failed
                    # PIN attempts across items. The PIN step does
                    # not open; the lock clears on its own when the
                    # cooldown ends.
                    if gate.store_unreadable:
                        # WP79e-1b-2b: the PIN record can't be read. Not
                        # the lock's words: this doesn't clear on its own.
                        gate.record_store_hold(item.action_id)
                        result.say = [STORE_PAUSED_CALL]
                        reason = "pin_store_unreadable"
                    else:
                        gate.record_account_hold(item.action_id)
                        result.say = [
                            "PIN approvals are locked for a while after "
                            "repeated failed PIN attempts, so I cannot "
                            "take this one's PIN. It stays in your queue, "
                            "unsent. The lock clears on its own."
                        ]
                        reason = "pin_account_locked"
                    result.events.append(
                        Event(
                            "held_open",
                            {"action_id": item.action_id, "reason": reason},
                        )
                    )
                    result.say.extend(self._advance_lines())
                    return result
                if not self._keypad_available:
                    # No keypad on this call (an in-app call, WP40):
                    # there is no channel here that may carry a PIN,
                    # and a spoken PIN never counts — the item waits
                    # for the app.
                    gate.record_no_keypad_critical(item.action_id)
                    result.say = [
                        IN_APP_CRITICAL_LINE
                        if self._in_app
                        else "This one reaches outside the business, and "
                        "this call has no keypad for its PIN, so I "
                        "cannot approve it here. It stays in your "
                        "queue, unsent — you can approve it in the app."
                    ]
                    result.events.append(
                        Event(
                            "held_open",
                            {"action_id": item.action_id, "reason": "pin_no_keypad"},
                        )
                    )
                    result.say.extend(self._advance_lines())
                    return result
                # Critical, and the owner set a PIN: the yes opens
                # the PIN step; the decision event waits for it.
                gate.begin(item.action_id)
                self._pin_action_id = item.action_id
                self.state = "await_pin"
                result.say = [
                    "Thank you. This one reaches outside the business, "
                    "so I need your PIN before it goes out. "
                    "Please type your PIN on your phone keypad, then "
                    "press #. I cannot take a spoken PIN."
                ]
                result.events.append(
                    Event("pin_requested", {"action_id": item.action_id})
                )
                return result
            return self._emit_yes(result, item)
        if decision == "clear_no":
            self._decision_attempts = 0
            result.say = [
                "Understood. That one stays in your queue, unsent."
            ]
            result.events.append(
                Event(
                    "decision_made",
                    {"action_id": item.action_id, "decision": "clear_no"},
                )
            )
            result.say.extend(self._advance_lines())
            return result
        # Unclear is not a yes. Ask again; twice unclear and the item is
        # held open in the queue (WP3), never approved from a guess.
        self._decision_attempts += 1
        if self._decision_attempts >= 2:
            self._decision_attempts = 0
            result.say = [
                "I still do not have a clear yes or no, so I will leave "
                "this one open in your queue. Nothing has been sent."
            ]
            result.events.append(
                Event("held_open", {"action_id": item.action_id, "reason": "unclear_reply"})
            )
            result.say.extend(self._advance_lines())
            return result
        result.say = [
            "I want to be sure I heard you right. That was not a clear yes "
            "or no. " + item.readback() + " Say yes to approve, or no to leave it."
        ]
        # The read-back is being spoken again from the top: the new
        # delivery is what a later yes must wait for (WP22).
        self._readback_delivered = False
        return result

    def _emit_yes(
        self,
        result: TurnResult,
        item: SpokenPreview,
        *,
        say: str = "Thank you. Recording your approval now.",
        pin: str | None = None,
    ) -> TurnResult:
        """The clear-yes decision event: the engine's only approval-shaped act.

        It is still only an event. The driver hands it to the gateway,
        which signs or refuses; nothing in this layer approves anything.
        ``pin`` records how the PIN gate figured in this decision
        ("verified", when a critical item's keypad PIN checked out)
        for the driver's record.
        """
        result.say = [say]
        data: dict[str, Any] = {
            "action_id": item.action_id,
            "decision": "clear_yes",
            "approver": self.owner_name,
        }
        if pin is not None:
            data["pin"] = pin
        result.events.append(Event("decision_made", data))
        return result

    def _pin_turn(self, text: str, result: TurnResult, *, keypad: bool = False) -> TurnResult:
        """The PIN step for a critical item whose owner already said yes.

        The yes is on the record; what is decided here is only whether
        the decision event may be emitted. A correct PIN emits it. A
        clear no declines the item, exactly as a no at the decision step
        does. Anything else is one failed attempt; three hold the item
        open in the queue, unsent, with the hold audit-logged by the
        gate.
        """
        item = self._current()
        gate = self._pin_gate
        if (
            item is None
            or gate is None
            or item.action_id != self._pin_action_id
            or self._bridge.action_state(item.action_id) != "requested"
        ):
            # The ground moved (the item was stopped, or the owner
            # switched items): the PIN wait is over, so judge the words
            # as a fresh decision on whatever is current.
            self._pin_action_id = None
            self.state = "await_decision" if item is not None else "queue"
            return self._handle_decision(text, result)
        if classify_decision(text) == "clear_no":
            self._pin_action_id = None
            self.state = "await_decision"
            result.say = ["Understood. That one stays in your queue, unsent."]
            result.events.append(
                Event(
                    "decision_made",
                    {"action_id": item.action_id, "decision": "clear_no"},
                )
            )
            result.say.extend(self._advance_lines())
            return result
        check = gate.check_digits(item.action_id, text) if keypad else gate.check(item.action_id, text)
        if check.verified:
            self._pin_action_id = None
            self.state = "await_decision"
            return self._emit_yes(
                result,
                item,
                say="PIN confirmed. Recording your approval now.",
                pin="verified",
            )
        if check.held:
            self._pin_action_id = None
            if check.store_unreadable:
                result.say = [STORE_PAUSED_CALL]
                reason = "pin_store_unreadable"
            elif check.account_locked:
                # The account-wide lock tripped (WP40): this is not
                # the item's own three attempts, and the say line
                # must not claim it is.
                result.say = [
                    "Too many failed PIN attempts, so PIN approvals "
                    "are locked for a while. This one stays in your "
                    "queue, unsent, and the lock is on the record."
                ]
                reason = "pin_account_locked"
            else:
                result.say = [
                    "That is three attempts that did not match, so I am "
                    "holding this one. It stays in your queue, unsent, and "
                    "the hold is on the record."
                ]
                reason = "pin_attempts_exceeded"
            result.events.append(
                Event(
                    "held_open",
                    {"action_id": item.action_id, "reason": reason},
                )
            )
            result.say.extend(self._advance_lines())
            return result
        tries = "attempt" if check.attempts_left == 1 else "attempts"
        if check.spoken_refused:
            # WP40: the words were a PIN attempt, but speech is not a
            # PIN channel. The step stays open for the keypad; the
            # refusal is the same whether the digits were right or
            # wrong, so it can never confirm a guess.
            if check.heard_digits:
                result.say = [
                    "I can't take a spoken PIN — it would end up in "
                    "the call record. Please type your PIN on your "
                    "phone keypad, then press #. "
                    f"You have {check.attempts_left} {tries} left."
                ]
            else:
                result.say = [
                    "I did not hear PIN digits in that, and I can't "
                    "take a spoken PIN anyway. Please type your PIN "
                    "on your phone keypad, then press #. "
                    f"You have {check.attempts_left} {tries} left."
                ]
            return result
        if check.heard_digits:
            result.say = [
                "That PIN did not match. Please type it on your "
                "keypad again. "
                f"You have {check.attempts_left} {tries} left."
            ]
        else:
            result.say = [
                "I did not hear PIN digits in that. Please type just "
                "your PIN digits on your keypad. "
                f"You have {check.attempts_left} {tries} left."
            ]
        return result

    def _handle_stop(self, result: TurnResult) -> TurnResult:
        item = self._current()
        if item is not None and self._bridge.action_state(item.action_id) in (
            "requested",
            "approved",
        ):
            self._bridge.cancel(item.action_id)
            result.say = [
                "Stopped. That task is cancelled, and it cannot send or "
                "run later. The cancellation is on the record."
            ]
            result.events.append(Event("task_cancelled", {"action_id": item.action_id}))
            self._decision_attempts = 0
            result.say.extend(self._advance_lines())
            return result
        if self._last_executed is not None:
            result.say = [
                "That one has already been sent, so it cannot be stopped. "
                f"To reverse it: {self._last_executed.reversal}"
            ]
            return result
        result.say = ["There is nothing pending to stop."]
        return result

    def _handle_other(self, result: TurnResult) -> TurnResult:
        others = [
            it for i, it in enumerate(self._items) if i != self._index
            and self._bridge.action_state(it.action_id) == "requested"
        ]
        if not others:
            result.say = ["There is only one item waiting, so there is no other one."]
            return result
        other = others[0]
        self._index = self._items.index(other)
        self._decision_attempts = 0
        result.say = ["Of course, the other one."]
        result.say.extend(self._present(other))
        return result

    def _handle_why(self, result: TurnResult) -> TurnResult:
        item = self._last_executed
        if item is None:
            result.say = ["I have not sent anything on this call yet."]
            return result
        trail = self._bridge.audit_trail(item.action_id)
        steps = ", ".join(
            f"{e.get('status')} at {e.get('timestamp')}" for e in trail
        )
        result.say = [
            f"From the audit log: you approved that on this call, after I "
            f"read back the recipient and subject. The record shows: {steps}."
        ]
        return result

    def _handle_unknown(self, result: TurnResult) -> TurnResult:
        """The misunderstanding ladder: ask plainly, offer meanings, hold open."""
        self._unknown_streak += 1
        if self._unknown_streak >= 2:
            self._unknown_streak = 0
            waiting = len(
                [i for i in self._items if self._bridge.action_state(i.action_id) == "requested"]
            )
            result.say = [
                "Let me summarise where we are, and we can pick this up "
                f"from the thread instead. {waiting} item(s) are still "
                "waiting in your queue, untouched. Nothing has been sent "
                "or changed by guessing."
            ]
            result.events.append(Event("held_open", {"reason": "not_understood"}))
            return result
        result.say = [
            "I did not understand that. You can say: next item, say that "
            "again, the other one, or stop the task."
        ]
        return result

    # -- queue walking -------------------------------------------------------

    def _brief_and_queue(self) -> list[str]:
        lines: list[str] = []
        if not self._morning_call:
            lines.append("Here is your morning brief.")
        brief = self._bridge.morning_brief().strip()
        if brief:
            lines.append(brief)
        self._items = self._bridge.queue_items()
        self._index = 0
        if not self._items:
            lines.append("Nothing is waiting for your approval.")
            self.state = "done"
            return lines
        if self._morning_call:
            # The script's close: the brief ends by naming the one
            # thing and asking. The item is presented only when the
            # owner says yes to the reading.
            first = self._items[0]
            self.state = "await_read_offer"
            lines.append(
                f"One thing needs you: {first.summary}. Want me to read it?"
            )
            return lines
        lines.append(
            f"You have {len(self._items)} item(s) waiting for your approval."
        )
        lines.extend(self._present(self._items[0]))
        return lines

    def _present(self, item: SpokenPreview) -> list[str]:
        self.state = "await_decision"
        # A fresh read-back is outstanding from this moment, and it is
        # NOT delivered yet: it becomes delivered only when the flow
        # reports the presenting turn finished playing (WP22).
        self._readback_action_id = item.action_id
        self._readback_delivered = False
        return [
            f"Item: {item.summary}.",
            item.what,
            f"Why: {item.why}",
            f"Risk: {item.risk_text}",
            f"Reversal: {item.reversal}",
            item.readback(),
            "Say yes to approve it, or no to leave it in your queue.",
        ]

    def _current(self) -> SpokenPreview | None:
        if 0 <= self._index < len(self._items):
            return self._items[self._index]
        return None

    def _advance(self, result: TurnResult) -> TurnResult:
        result.say.extend(self._advance_lines())
        return result

    def _advance_lines(self) -> list[str]:
        """Move to the next still-waiting item, or close the queue segment."""
        for nxt in range(self._index + 1, len(self._items)):
            candidate = self._items[nxt]
            if self._bridge.action_state(candidate.action_id) == "requested":
                self._index = nxt
                return ["Next item."] + self._present(candidate)
        self.state = "done"
        summary = self._bridge.queue_summary()
        waiting = summary["by_state"].get("requested", 0)
        executed = summary["by_state"].get("executed", 0)
        return [
            f"That is everything for now. {waiting} item(s) still waiting, "
            f"{executed} executed. Everything is on the record."
        ]

    # -- plumbing --------------------------------------------------------------

    def _end(self, result: TurnResult) -> None:
        self._ended = True
        self.state = "done"

    def _emit(self, result: TurnResult, *, keep_last: bool = False) -> TurnResult:
        for line in result.say:
            self.transcript.append(("assistant", line))
        if result.say and not keep_last:
            self._last_say = list(result.say)
        self.pending_say = list(result.say)
        return result
