# QuickAction

Quick actions are one-tap starts for the jobs an owner asks for most.

Show three to five chips in one row under the composer. Each label is a verb phrase the owner could have typed ("Draft a follow-up"). Tapping a chip fills and sends the composer, so the result appears in the chat like any other request.

- `mwp-chip--call` is the only teal chip and always comes first, because calling is the fastest way to reach WorkPal.
- Other chips use `amber-text` icons on `surface-200`.
- On narrow screens the row scrolls sideways; it never wraps to three lines.

The consumer provides the label, icon and the request each chip sends.
