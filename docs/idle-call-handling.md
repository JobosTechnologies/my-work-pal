# Idle call handling (owner requirement, 2026-11-27)

Raised by Ibrahim from his own experience on a live call: a call that stays
open while nobody is speaking still burns paid minutes. My Work Pal must not
leave a call hanging in silence.

## Policy

- While a call is live, watch for extended silence from the human side.
- After a set stretch of silence, the assistant speaks a short reminder that
  it is still there and asks if they want to continue.
- If there is still no answer after the reminder, the assistant wraps up
  politely and ends the call itself.
- Applies to inbound calls, outbound scheduled calls (morning brief, urgent
  calls), and in-app calls alike.
- A wrapped-up call is logged in the audit trail like any other call outcome,
  with the reason recorded as no response after reminder.

## Why

Every minute on a real phone line costs money (number usage plus agent and
model minutes). Silence is the most expensive kind of minute because it
produces nothing for the owner. The reminder-then-wrap-up pattern protects
the owner's bill without cutting off someone who is simply thinking.

## Open settings (owner-configurable later, not hardcoded)

- How long the silence stretch is before the reminder.
- Whether there is one reminder or two before wrap-up.
