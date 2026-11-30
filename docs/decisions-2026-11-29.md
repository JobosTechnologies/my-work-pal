# My Work Pal decisions, 2026-11-29

Settled in one evening from four sources: Ibrahim's own walk-through of the live site, Grok's two audits, the product manager's research review (docs/product-review-2026-11-29.md), and the Claude and ChatGPT design comparison (docs/design-comparison-2026-11-29.md). This page is the record the builds follow. Where a source disagreed, the decision below is what won and why.

## Theme

The homepage as it is, the light Paper look, is the default design identity for the whole product: landing page, onboarding, and the app inside. Dark (Forest) is a user choice through the theme picker, never the forced default. Grok and the product manager both leaned the other way (cream front door, dark app); Ibrahim ruled Paper, and RoseDen's advice agreed: the customer is a non-technical owner, the calm light feel is the brand, and the visible seam between onboarding and app was the original complaint. The Claude package becomes the app's component and token library with its default flipped to Paper and its picker options renamed Paper and Forest.

## Plans and payment

- "No card to start" stays, as launch copy, revisited when there is data against it.
- Free plan: the inbox scan, one sample brief, then about 7 days of morning calls, then the owner chooses a plan. Written cost limits apply, because free calls cost real money.
- Free plan has NO number of its own. WorkPal calls the owner's mobile from a shared line. This settles the old contradiction in favour of the pricing table: your own line is a paid feature, and the FAQ and step 7 copy must match that.
- Paid plans ($79 WorkPal, $149 WorkPal Team, held at these prices until the pilot produces real per-minute costs) start with a 14-day trial, card on file when the trial starts, not at signup.
- The plan moment sits at step 7, where the number is claimed. A Plan row lives in Settings.

## Onboarding

Eight steps become six. The kind-of-work filter stays, folded into the jobs step, because it makes the job list feel personal. The tools step retires (it asked about tools the flow never connects; connecting belongs in the app). The assistant name moves out of step 7. The scan shows at most three findings. Step 8's preview must be a faithful picture of the real app home, not a simplified cream mock.

## App home

Rebuilt as the morning call on paper: the one thing that needs the owner first, the brief second, suggestions collapsed. The duplicated approval queue (right rail and Jobs, two names) becomes one queue. The duplicated suggestion lists become one. A first-run state retires itself once the owner has heard a brief and approved a draft.

## Wiring and selling

Wiring is the gate, not a later step. The spine, in order: accounts, the one-step Google connect the signup promises, wizard choices landing in the app, the home reading the real scan and the real queue, Stripe last. A screen counts as wired when the choice made on it is the choice the system acts on. Until the spine exists, the shell carries a "Pilot preview" label.

Selling starts before the wiring finishes: a concierge pilot, sold and run with a human behind the system, while the spine is wired in parallel with the onboarding and home fixes.

## Safety gate

The WP22 safety pack (PIN on keypad, caller verification, read-back gate, audit log) must be live and proven on real calls before anyone is charged. That runs through the worker deploy (Railway volume and environment) and the Telnyx account upgrade, both already in motion.

## Voices

Step 7 voice previews are live. Cartesia carries no Nigerian-accented voice; the fourth card's preview is a South African voice (Anele) until a real Nigerian voice exists on the route. The card label decision sits with Ibrahim.
