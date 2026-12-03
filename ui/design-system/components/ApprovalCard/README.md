# ApprovalCard

The approval card holds one message WorkPal has drafted and will not send until the owner approves it.

Structure, top to bottom: a title naming the channel and the recipient ("Follow-up email to John Tan at Acme Corp"), one line on what the draft covers, the full draft in an inset box under a DRAFT label, Approve & send with Hold beside it, and the assurance line.

- The `amber-border` outline marks it as waiting. Remove the card once the owner acts; do not leave approved cards in the rail.
- Show the whole draft. Never truncate a message the owner is approving.
- Hold keeps the draft and moves it to Client messages. It never discards.
- Stack several cards with 16px between them, newest first, under a "Needs your approval" heading with a count badge.
- An Edit action, when added, goes as a ghost button after Hold.

The consumer provides the title, summary, draft text and the approve and hold handlers.
