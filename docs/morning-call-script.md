# The morning call: target script

The standard every brief call is judged against, written 2026-11-29
after Grok's review of the demo. Dana is the sample owner; in a real
call the owner's own name, business and items take her place.

## The call

**The human beat (one short exchange, never more)**

> WorkPal: Good morning, Dana. How are you doing?
> Dana: Good, thanks. A bit rushed today.
> WorkPal: Then I'll keep it tight. Here's your morning.

If she answers at length, one short reply from WorkPal, then the
brief. If she sounds rushed, straight to the brief. The greeting is
a courtesy, not a conversation.

**The brief (news, then the calendar, then the one thing)**

> Overnight: two new inquiries came in, and the Miller invoice was
> paid.
>
> Today: your 10 AM with Acme is confirmed, and your 2 PM is a site
> visit across town, so leave by 1:15.
>
> One thing needs you: the Acme contract is drafted and waiting for
> your yes. Want me to read it?

The last line always names the item and says what happens next. No
brief ends on "just one thing needs you" with the thing unnamed.

**Approval, and the PIN only when it is critical**

> Dana: Yes, read it.
> WorkPal: [reads the draft]
> WorkPal: Send it as drafted?
> Dana: Yes.
> WorkPal: That one goes to a client, so I need your PIN on the
> keypad.
> Dana: [enters PIN on the keypad]
> WorkPal: Sent. That's everything. Have a good morning, Dana.

The PIN step appears only when the approved item is high risk. It is
entered on the keypad, never spoken.

## Rules the script encodes

- One greeting exchange at most; a rushed owner skips it.
- Brief order is fixed: overnight news, today's calendar, the one
  thing that needs the owner.
- The closing line names the item and the next step, and asks.
- A yes is only taken after the read-back has fully played (WP22).
- The PIN guards critical approvals only, on the keypad (WP22).

## Implementation notes

- The worker's brief call should open with the greeting beat and
  listen for a rushed owner before starting the brief.
- The sample brief audio on the landing page should be regenerated
  from a script in this shape, with the production voice, so the
  demo sounds like the target.
