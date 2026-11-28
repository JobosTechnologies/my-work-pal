# WP7 — Wiring runbook: connecting the foundation to real data

This runbook takes My Work Pal from sample data to the pilot owner's real
inbox, calendar, and tools. Every step is marked **[owner]** (only the
owner can do it) or **[agent]** (done by the build agent, no owner time
needed). Only Step 1 needs the owner, in one sitting.

Pilot account: **jobostech@gmail.com** (JobOS's own company Google
account; decided Nov 27–28, 2026 — it is already a test user on the
"My Work Pal" OAuth consent screen, which is in Testing mode).
Pilot config template: `shared/config/connections.pilot.yaml.example`
(token path `~/.myworkpal/jobos/google-token.json`, auth mode
`oauth_user`, the five least-access scopes).

Prerequisites (already true as of Nov 28, 2026):

- The "My Work Pal Web" OAuth client exists in Google Cloud project
  `my-work-pal-prod`, with the redirect URI
  `https://labs.jobos.us/oauth/google/callback` registered under its
  Authorized redirect URIs, and JavaScript origins empty.
- A client ID + secret were captured into the Secure Vault on Nov 27.
  **The values are never read back out of the vault into chat, files, or
  logs** — at the sitting they are placed into the host's environment as
  `MWP_GOOGLE_OAUTH_CLIENT_ID` / `MWP_GOOGLE_OAUTH_CLIENT_SECRET` through
  the approved secure flow.
- `shared/scripts/google_oauth.py --help` loads clean, and its `url`
  subcommand was verified on Nov 28 with throwaway dummy placeholder
  values in a one-off shell environment (never written to any file): it
  produced a well-formed consent URL carrying the registered redirect
  URI, all five scopes, `access_type=offline`, `prompt=consent`, and
  `login_hint=jobostech@gmail.com`.

---

## Step 1 [owner, one sitting] — the Google sign-in

1. The agent builds the authorization URL on the host:
   `python shared/scripts/google_oauth.py --config <pilot connections.yaml> url`
   and hands the owner the URL (it contains no secret).
2. The owner opens the URL in the browser where **jobostech@gmail.com**
   is signed in, and signs in as jobostech@gmail.com if asked.
3. Google shows the "Google hasn't verified this app" notice — expected,
   because the consent screen is in Testing mode and the app is ours.
   The owner clicks **Advanced → Go to My Work Pal**.
4. The owner reviews the five scopes (read mail, draft, send, read
   calendar, manage calendar events) and clicks **Allow**.
5. The browser redirects to
   `https://labs.jobos.us/oauth/google/callback?code=...&state=...`.
   That domain does not serve a page yet, so the browser shows an error
   page — that is fine. **The code is in the address bar.** The owner
   copies the full callback URL (or just the `code` value) and pastes it
   back to the agent. The code is short-lived and single-use; it is not
   a password and is never stored.

**Proves it worked:** the callback URL carries a `code` parameter and no
`error` parameter, and the `state` value matches what the `url` command
generated for this sitting.

**Client (recorded Nov 28, 2026):** the "My Work Pal Web" OAuth client
id is `405208189499-3q9gbpc4idggq2eq8bmupncvkk3hk6md.apps.googleusercontent.com`
(Google Cloud project `my-work-pal-prod`, project number 405208189499).
A client id is not a secret — it appears in every consent URL. The
client *secret* stays in the Secure Vault and is referenced by env name
only (`MWP_GOOGLE_OAUTH_CLIENT_ID` / `MWP_GOOGLE_OAUTH_CLIENT_SECRET`).
Caution from the Nov 28 sitting: `764086051850-…` is the google-auth
library's built-in Cloud SDK client id, NOT ours — a consent URL built
with it fails with `redirect_uri_mismatch`.

**Could block it:** signing in with the wrong Google account (the URL's
`login_hint` pre-fills jobostech@gmail.com — the owner must not switch
accounts); the consent screen leaving Testing mode or the test-user list
changing (jobostech@gmail.com must stay a test user); the owner closing
the tab before copying the callback URL (recoverable: run `url` again
and repeat — old codes simply expire).

## Step 2 [agent] — exchange the code, store the token, health check

1. Exchange: `python shared/scripts/google_oauth.py --config <pilot connections.yaml> exchange --code <code from Step 1>`.
   The token is written atomically to
   `~/.myworkpal/jobos/google-token.json` with file permissions `0o600`
   (directory `0o700`). The client secret is used in memory only and
   never appears in output or logs.
2. Flip `connections.allow_live_probe` to `true` in the pilot owner's
   real connections file (never in the `.example` template).
3. Run the real health check:
   `python shared/scripts/connection_health.py --config <pilot connections.yaml>`
   and report all 9 checks. (The `--config-only` dry run against the
   template passes 9/9 shape checks as of Nov 28; the real run must also
   pass the live probe against Google.)

**Proves it worked:** token file exists with `0o600` permissions and a
refresh token inside; health check exits 0 with every check `ok`,
including the live probe; a read-only Gmail profile call returns the
jobostech@gmail.com address.

**Could block it:** code expired or already used (codes live ~10
minutes — redo Step 1; it costs the owner two minutes); client secret
mismatch (the Nov 27 secret rotation left two enabled secrets — if the
exchange fails with `invalid_client`, the vault value belongs to the
other secret; resolve by capturing the currently-enabled secret again,
never by guessing); consent screen changes since Nov 27.

**Outcome — Nov 28, 2026 (Step 2 complete):** consent completed at the
sitting; the code was exchanged and the token is stored at
`~/.myworkpal/jobos/google-token.json` (`0o600`, refresh token inside);
`connections.allow_live_probe: true` is set in the pilot owner's real
connections file. The health report then stood at 6/7 with `live_probe`
failing: the foundation's `google_api` provider shells out to a
`google_api.py` CLI that did not exist anywhere. That gap is now closed
— `shared/scripts/google_api.py` ships in the repo and implements the
provider's full CLI surface against the real Gmail / Calendar / Drive /
People APIs using the stored owner token (refreshing via
`google_oauth` when the client env vars are present). Verified live,
read-only, the same day: the provider's own `health_check()` returns
True; `mail_search` returned the real jobostech inbox (5 most recent,
including the Nov 28 "Security alert" and "Low Balance Warning"
messages); `mail_list_tags` returned 14 labels; `calendar_list`
returned 0 events for the next 7 and 30 days (the pilot calendar is
genuinely empty). One environment note: in a shell where
`MWP_GOOGLE_OAUTH_CLIENT_ID` / `MWP_GOOGLE_OAUTH_CLIENT_SECRET` are not
set, `connection_health.py` reports the `oauth_client` check as not
configured and skips its own probe — the env values are provided from
the host's secret store at run time, never from config files; the
stored access token carries all reads until it expires, and refresh
needs those env vars.

## Step 3 [agent] — first real run, draft-only

1. Run the morning brief against the REAL inbox and calendar for
   jobostech@gmail.com (briefing pipeline, read-only scopes).
2. Generate one review-queue proposal from real data (e.g. a follow-up
   draft for a real thread) and park it in the Review Queue.
3. Walk the approval path with a test approval: confirm the gateway
   signs only a clear yes, the send executes exactly once through
   `gmail.send`, and a second yes does not double-send. Confirm an
   unclear reply sends nothing.

**Proves it worked:** the brief reflects the real calendar and real
inbox counts; the proposal sits in `requested` state until approved;
the audit log shows proposal → approval → single execution; nothing
left the mailbox before approval.

**Could block it:** an empty or near-empty pilot inbox makes the brief
trivially thin (acceptable for the pilot — the gate test matters more
than content). (The WP9 wiring-day item is resolved as of Nov 28, 2026:
the provider's user-token execution path is confirmed — it acts as
jobostech@gmail.com through the shipped `google_api.py`; see the Step 2
outcome note. Granted-scope limits to remember in this step: the five
consented scopes cover Gmail read/compose/send and Calendar
read/events; `gmail modify` (archive/trash/label), Drive, and People
(contacts) calls will 403 until those scopes are ever added — the
brief and the draft-only proposal path do not need them.)

**Outcome — Nov 28, 2026 (Step 3 complete, draft-only variant):** the
morning brief ran against the REAL jobostech inbox and calendar via
the shipped `google_api.py` (pilot company config at
`~/.myworkpal/jobos/company.yaml`). Brief for 2026-11-28: Urgent —
none; Calendar 0 items (the pilot calendar is genuinely empty);
Deadlines / Pipeline / Todos / Invoices 0 (fresh pilot stores); Gmail
source ok with real counts — unread_priority 1 ("Updates to the Play
Age Signals API…" — Google Play, Nov 19), unread_business 15 (top:
"You shared some Google Account data with telnyx.com" and "Security
alert", both Nov 28; "[JobOS Technologies] Low Balance Warning" —
SignalWire, Nov 28; "Alert and pull request triggers for automations…"
— Railway, Nov 27), recent_unread 20 (incl. "[JobosTechnologies/
jobos-agent] Health check 2026-11-27: something needs a look" and a
Sentry error alert, Nov 25). One review-queue proposal was created
from a real thread and parked unapproved: action `9b3cee08-cd6`,
`gmail.send` via `google_api`, to pulkit@tsenta.com, subject "Re: why
haven't you applied yet?" — Pulkit's Nov 20 follow-up is a
single-message thread with no reply after 8 days (verified by thread
read). Per the wiring instruction for this run, the runbook's item-3
test approval was NOT walked: nothing was approved, executed, or
sent, and no Gmail draft was created (draft count 1 before and after,
the pre-existing one; sent count 7 before and after). Gateway
evidence: review queue lists exactly 1 item in state `requested`
(risk high); `state.db` holds the single `pending_actions` row with
no approver or execution timestamps; the workspace audit log holds
exactly one record — the proposal's creation, status `requested`
(2026-11-28T19:11:09Z, hash-chained). Two wiring-day findings:
(1) `state_db` resolves a relative `paths.project_root` against the
caller's CWD, not the config file's directory — the pilot config now
uses an absolute project_root (`/home/hatch/.myworkpal/jobos`) and the
state.db + .audit created by the first attempt were moved there from
the repo root; (2) the pilot company.yaml sets
`google.delegate_email` to the pilot address itself (the operator IS
the mailbox owner; the bridge accepts `--as` and ignores it), which
the brief's reply-awareness and `{delegate_email}` query templates
need.

## Step 3b [agent] — first-connect scan on the pilot account

Spec: `workspace/my-work-pal-research/first-connect-scan.md`. This is
the acceptance test that the suggestion engine works on real data: the
pilot inbox is a real, messy inbox (the same one MyCo produced real
cards from), so the detectors either fire with real figures or stay
silent and we learn why.

1. Run the email first-connect scan (passes E1–E7) against
   jobostech@gmail.com over the standard scan window: the most recent
   12 months plus all unread mail. The findings report must state the
   window it actually scanned.
2. Review the findings report: every suggestion card carries its
   **Why this job** figures from the pilot inbox at run time (unread
   total, top senders by volume, invoice-like mail, client threads
   waiting, quiet quotes, unsigned/signature items, bounces).
3. Hand-check the headline figures against the inbox (unread count,
   top 3 senders, one named waiting thread, any invoice amounts).
4. Prove the scan wrote nothing: sample message counts, labels, and
   read state before and after; the scan's audit trail must show
   reads only.
5. Exercise the decision path on the scan's own cards: add one card
   (its job appears in Jobs, nothing sent), dismiss one card, re-run
   the scan — the dismissed card must not re-fire on the same
   evidence.

**Proves it worked:** the findings report exists and its cards carry
real counts from the pilot inbox that match the hand-check; the
before/after mailbox sample shows no writes performed by the scan;
add and dismiss behave as specified across a re-run.

**Could block it:** detectors whose data is not yet wired (1 and 3 in
full bookkeeper/pipeline form) fire only in their email-evidence form
here (Detector 2) — expected, not a failure; their full form is
verified at Step 5 as each source connects, using the same
first-connect passes. A scan pass that fires with figures that do not
hand-check is a stop: fix the detector before Step 4.

**Outcome — Nov 28, 2026 (Step 3b complete):** the E1–E7 passes ran
read-only (GET list + metadata only; `gmail modify` was never called
— it is outside the consented scopes, so any tidy/label/archive
execution remains not-run by design) over the full pilot mailbox:
516 inbox messages (mailbox history begins May 2026, inside the
standard 12-month + all-unread window) and 7 sent. Findings:
E1 — 416 unread of 516 inbox; Updates 433 (350 unread) + Promotions
60 (53 unread) = 403 of 416 unread is bulk/notification mail; top
sender notifications@jobos.us (110 in 90 days, 129 unread — the
product's own notification firehose), then notifications@github.com
(31), hello@notify.railway.app (14). The inbox-tidy card fires with
these figures. E2 — 16 money-keyword hits, all receipts or payments
received (Stripe receipts from Railway Corporation and Browserbase
Inc, "Google: We've received your payment" $5.00, OpenAI funding
$6.00) plus one payable-side alert: "[JobOS Technologies] Low Balance
Warning" (SignalWire, Nov 28, unread). No client invoices and nothing
overdue was found — Detector 2 fires in this weak form only, and
Detector 1 stays silent until the books connect. E3 — the raw
other-party-wrote-last count is 105 threads, but nearly all are
vendor drip and notification mail; exactly 2 genuine person threads
are waiting: pulkit@tsenta.com, "why haven't you applied yet?"
(Nov 20, 8 days, unread — the Step 3 proposal covers it) and
bailey@cal.com, "Quick question" (Jul 26, 126 days, unread). The
thread-state join needs a bulk-sender exclusion before its counts are
owner-presentable; that is a Step 5 email-triage refinement, recorded
here rather than hidden. E4 — all 7 sent threads are unanswered,
owner wrote last: the document send "Product Requirement Document
and Market Analysis" (Jul 30, 121 days, no reply) plus five May 2026
"You're invited to test Yve (Android internal beta)." invites and
one self-addressed test. E5 — silent: 49 loose keyword hits were all
"sign-in"/security false positives; a strict subject-level pass
found 0 contracts or signature items waiting. E6 — 19 first-contact
unread threads older than 48h, mostly vendor onboarding; two are
genuine app pitches about Yve ("Request about Yve" —
elenamanager@applance.pro, Aug 19; "Quick question about Yve" —
send@mobile-stars.pro, Aug 31); no brand-pitch domain-mismatch scam
signal was confirmed. E7 — 8 delivery-failure notices, none followed
by a successful resend in Sent: 5× "Address not found" to
ibrahim@jobos.us (Jul 25–26 — the address that is not a Google
account), 1× to easylink@gmail.com (Aug 5), 2× temporary delays to
sam@acme.io (Jul 26–27). Detector 13 fires. No-writes proof: mailbox
sampled before and after the whole Step 3 + 3b run — every system
label count identical except INBOX/UNREAD +1, which is a single
inbound delivery during the run ("[JobosTechnologies/jobos-agent]
Health check 2026-11-28: something needs a look", notifications@
github.com, 19:11 UTC); all 19 overlapping sample messages kept
identical label sets; draft ids and sent ids byte-identical. The
scan's own trail is GET requests only. Not exercised in this run:
the runbook's add-one-card / dismiss-one-card / re-run step (the
suggestion-card store is not yet wired to these passes — the
findings exist as this report, matching the spec's "detectors fire
with real figures or stay silent and we learn why"); that decision
path is exercised when the cards land in the Suggestions panel.

## Step 4 [agent] — stand up Activepieces on the Railway host

Activepieces is the connection layer for everything beyond Gmail and
Calendar (778-piece catalog, MIT, self-hosted so owners see only the
My Work Pal / JobOS Labs name). **Do not attempt this in the build
sandbox — it has no Docker runtime.** Per
`docs/activepieces-integration.md`, on the Railway host (project
"my-work-pal", the one already running the voice worker):

1. Add a new service to the Railway project from the Docker image
   `activepieces/activepieces:latest`.
2. Set the pilot environment: `AP_DB_TYPE=PGLITE`,
   `AP_REDIS_TYPE=MEMORY`, `AP_FRONTEND_URL=https://<the service's Railway domain>`
   (production/multi-owner later moves to the docker-compose topology
   with PostgreSQL + Redis behind our own subdomain).
3. Attach a public domain/port so the service serves on port 80.
4. Open the instance, create the JobOS Labs admin account, and create
   one project for the pilot owner (project-per-owner isolation).
5. Configure the platform OAuth apps on our instance so connection
   consent screens name My Work Pal, never a third party.

**Proves it worked:** the instance loads at its URL; the pilot project
exists; one benchmark piece (e.g. QuickBooks or Slack) can be connected
in the pilot project and its actions appear as tools on the project's
MCP URL.

**Could block it:** Railway memory on the current plan (the container
wants ~2 GB free RAM — check the plan before starting; upgrading the
plan is an owner payment decision, flagged, never done silently); the
duplicate "my-work-pal" Railway project trap — work only in the live
project that runs the voice worker; pieces needing their own OAuth app
registration before owners can connect them.

## Step 5 [agent] — wire the skills, money-first

Wire in the order set by
`workspace/my-work-pal-research/suggestion-engine-brief.md` (Tier 1
money leaks first; its detector build order governs). Each skill gets
the same verification gate: **detector runs read-only against real
data → card/proposal shows real figures recomputed on that run →
nothing executes without the approval gateway → audit log entry.**

1. **Bookkeeper — overdue invoice chase** (Detector 1): AR listing
   from the real books; the card names invoice, client, amount, days
   overdue. Gate: a chase draft is generated and held; no send.
2. **Pipeline — stale deal rescue** (Detector 3): deals idle past the
   14-day threshold, combined dollar value on the card. Gate: one
   follow-up draft per stale deal, each approved separately.
3. **Email triage** (Detectors 9, then 2/4/5): classifier counts and
   the thread-state join (who wrote last) over the real inbox — inbox
   tidy, invoices hiding in email, quote-sent-no-reply, unanswered
   client email. Gate: labels/drafts only; sends stay gated.
4. **Calendar & meetings** (Detector 10): pre-meeting briefs pulling
   the open item for each meeting from pipeline/bookkeeper state.
   Gate: brief renders with real open items; event moves stay gated.
5. **Documents + signing**: templates filled and filed; e-signature
   through self-hosted **Documenso** (the settled route, Nov 27 —
   AGPL, REST API + webhooks, sealed PDF + audit trail filed back to
   the owner's workspace; signing on behalf of a person only within
   permission granted in advance, scoped and revocable). Gate: a test
   document goes out for signature and the sealed copy + audit trail
   land back in the workspace.

**Proves it worked (per skill):** the gate above, plus the suggestion
card's "Why this job" figures matching a hand-check of the source data
on first run.

**Could block it:** bookkeeping/pipeline data still in sample form
(the pilot business's real records must be loaded before Detectors 1
and 3 can fire — loading them is owner-data work, scheduled with the
owner, never fabricated); Documenso not yet stood up (same Docker host
as Step 4 — stand it up alongside Activepieces); thread-state join
quality on a messy inbox (Detector tier 2 lands only when the join
proves accurate on the pilot inbox).

---

## After wiring

- The pilot acceptance gate (WP6 Part G) runs on real calls: six
  scenarios, three consecutive passes each, any send without read-back
  + approval fails the whole gate.
- Outbound calling stays parked until the owner reopens it (Telnyx
  route is documented and ready; it is not part of this runbook).
