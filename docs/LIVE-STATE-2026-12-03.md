# Live state, from RoseDen, 2026-12-03

This is the deployment and live-account state that cannot be read from the code. It is written for any agent working on this repo, so nobody has to guess what is actually running.

## One workspace, mapped by name only

The worker runs one workspace, the pilot, from a Railway volume at /data/jobos. The web service maps owners to that workspace by business name only. Verified on 2026-12-03: the business ID pin (MWP_PILOT_BUSINESS_ID) was never set on the web service. Only MWP_PILOT_BUSINESS_NAME is set. Fixing this is RoseDen's next job.

## No approval has ever completed end to end

No approval has ever run the full path on the pilot: read back, owner says yes, PIN entered, item sent, audit record written. The owner has not set his call PIN yet. Because of that, the two approval doors behave differently today. The phone path refuses high risk items when no PIN is configured. The app path lets them through after read back. That asymmetry is live right now, not a design on paper.

## Outbound calls are blocked at the carrier

The scheduler places calls on its own. On 2026-12-01 it placed a follow up call by itself and Telnyx refused it with a SIP 403. The engine works; the carrier is the wall. The Telnyx account is still on the trial tier, and the upgrade is parked with the owner. The free Telnyx number is reclaimed if the account is not upgraded by about 2026-12-29.

## The pilot Google token, and its silent failure mode

The pilot's Google token was re-consented on 2026-11-30 and carries 15 granted scopes, wider than the original five. If that token dies, nothing warns anyone. The morning brief would simply come out empty.

## Tests have never run in CI

The test suite has only ever run locally, on RoseDen's machine. GitHub has never run it. There is no CI on this repo.

## The pilot number and git history

The pilot phone number was scrubbed from the current files on all three branches on 2026-12-03, at head 514ab80. It remains in git history, where it entered on 2026-11-29 and 2026-11-30. Whether to rewrite history or change the number is the owner's decision, and it is still open. The number is never printed in this document or anywhere else in the repo.

## The distance to a second business

The distance between this repo and a real second business is three things: the name pin described above, the email connection step that still sits outside the signup wizard, and Google's app verification clock.
