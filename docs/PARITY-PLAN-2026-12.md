# Parity plan: wire the hub, then beat Lindy and MyCo where it counts

Written 2026-12-04, after WP65. The program manager reviewed it: "GO
WITH CHANGES", and the changes are folded in.

Owner's direction (Ibrahim, 2026-12-04): wire the Activepieces hub into
WorkPal first, then make sure WorkPal does everything Lindy and MyCo do,
and does it better. The text channel (SMS, iMessage, WhatsApp) waits.

Each work package (WP) below goes through the same steps:

1. A plan review.
2. Its own branch.
3. A code review.
4. RoseDen merges and deploys it, worker first.
5. It is done only with a live proof.

Further rules:

- **Edge.** Each WP names what WorkPal does that Lindy and MyCo don't.
- **Feature flag.** Every WP ships behind a flag that is **off by
  default**. Rolling back means turning the flag off and reverting the
  deploy. The live direct Google path is never touched.
- **Write proofs.** Every proof of a write includes: the owner said yes,
  on the phone or in the app, and the audit row links that approval.
- **Allowlist, everywhere (global rule).** WorkPal calls only tools and
  actions named on an allowlist. Anything unknown or unlisted is refused,
  whatever the path: hub reads, hub writes, Slack, meetings or direct
  providers. Adding a tool to the allowlist is a reviewed code change.

## Where we start (facts, not hopes)

- **What works today.** WorkPal's tools run through direct providers:
  Google mail and calendar, the phone line, the in-app call, and the
  brief. Slack, Drive, Sheets and Docs are wired directly but not proven
  live. The pilot's Google token is recorded with 15 scopes, including
  Drive, Sheets and Docs (`STATUS-AND-WIRING.md` §2.4). This is to be
  checked before WP72.
- **The hub.** It is a self-hosted Activepieces in the same Railway
  project: Activepieces 0.82.0, Community Edition (current is 0.95.0).
  Nine connections were recorded Active on 2026-11-29, and the hub has
  764 pieces installed, including QuickBooks (plus its sandbox),
  HubSpot, Salesforce, Zoho CRM, Slack and Outlook (WP66a).
- **Nothing calls the hub.** On 2026-11-30 the team decided the engine
  stays on direct providers (`docs/wiring-audit-2026-11-30.md`, item 5).
  **This plan reverses that decision on the owner's word.**
- **Answered by WP66a (`docs/WP66A-HUB-CHECK-2026-12-03.md`):**
  - WorkPal reaches the hub through the **per-project MCP server**. It is
    live on our instance, included in the Community Edition, and enforces
    a bearer token.
  - **No per-business Connect button on our edition.** Embed (connect
    inside WorkPal's own UI) is an Enterprise feature. So are the
    platform API keys that would create projects automatically. On our
    edition, a business's connections are made by an operator signed into
    the hub, with the owner present: operator-assisted, not self-serve.
  - QuickBooks and the CRMs need no direct connection for capability
    reasons; their pieces are installed. A direct connection is a
    per-app fallback, used only if a piece proves too shallow in testing.

## Connections: login and Google data are split (decided 2026-12-04)

Ibrahim's decision. It amends this plan.

1. **Login stays on our own Google app, permanently.**
   - Sign-in asks only who the owner is: the identity scopes `openid`,
     `email` and `profile`.
   - These scopes need no assessment and cost nothing.
   - Our name is on the login screen from day one.
2. **The Google data connection runs through Composio as a launch
   bridge.** In Connected Apps, the owner's Gmail, Calendar and Drive use
   Composio's managed, Google-verified app.
   - **Why:** our own app is not verified yet. Its warning screen ("Google
     hasn't verified this app", continue only through an "Advanced" link)
     is the worst moment in the connect flow for non-technical owners,
     and many will stop there. Composio's app is verified today.
   - **Precedent:** a live competitor, readywhen (app.readywhen.ai), runs
     this exact route. Its dialog says "readywhen connects through
     Composio, a trusted partner", and Google's screen then reads "to
     continue to Composio". Ibrahim's screenshots are dated 2026-12-03.
3. **A disclosure dialog is required, not optional.**
   - Before the owner reaches Google's screen, our UI names Composio in
     plain language and says what it means for their data. Composio
     holds the Google connection on our behalf, and Google's screen will
     say "Composio".
   - **Not copied from readywhen:** its "ISO 27001 certified" line. Our
     rule is no compliance claims we cannot back.
4. **The exit (this is a bridge, not a home).**
   - Our own Google verification, including the CASA assessment for the
     restricted Gmail scopes, continues in parallel and unchanged.
   - When it lands, owners reconnect their Google data to our own app
     (one consent each, at pilot scale), and Composio is removed from the
     data path.
5. **Nothing else changes.** The hub route for the long tail of apps
   stands as WP66a found it. Every write still passes the owner's
   approval, and the global allowlist applies to Composio tools too.

**This reverses an earlier decision.** In November 2026, Composio and
Hermes were removed because every consent screen was to say "My Work
Pal". That rule now holds for login. The Google data connection is the
one stated exception, for the length of the bridge.

**Work this creates (the Composio bridge; a new WP, before self-serve
sign-up):**

- **Provider.** Bring back a Composio provider for Gmail, Calendar and
  Drive. The earlier provider was removed from the repo.
- **One connection per business.** Each business gets its own Composio
  connection, and the provider sits behind the existing approval gate and
  audit trail.
- **Flag.** It ships behind `MWP_COMPOSIO_GOOGLE`, off by default.
- **Secrets.** The Composio API key lives on the worker only, as
  `COMPOSIO_API_KEY`. It is never in the repo or in chat.
- **Copy checks before the bridge goes live:**
  - **"Never shared."** The website line "Never sold, never shared, never
    used to train models" must stay true. Name Composio in the privacy
    policy as a processor that holds the Google connection.
  - **"Never used to train models."** Confirm Composio's terms on data
    retention and training before keeping that claim for Google data.
  - **The disclosure dialog's wording** goes through product and UI
    review.
- **Proof.** A test owner connects Gmail through the disclosure dialog,
  sees no "unverified app" warning, and the next brief reads their real
  mail.
- **Exit check.** The migration back to our own app is written down
  before launch: which owners reconnect, and what the app and the brief
  say while they do.

## Launch cut (launch week of 2026-12-07)

**Before launch:**

1. Outbound calls: the Telnyx 403 is an **account sitting** with
   Ibrahim (the trial allowance), not a code fix.
2. The live retest call (an approval runs end to end).
3. WP66a (hub check and decision): **done**, answered "MCP, yes".
4. WP70, owner only (Slack).
5. WP72 (Docs, Sheets and Drive on the direct path).
6. WP71, only if a real meeting proves it in time.

**After launch:** WP66b–69, WP73–77.

**Self-serve sign-up for any business that uses Gmail cannot launch until
Google verifies the app** (restricted scopes: a security assessment that
takes weeks). Until then, launch is open to test users only.

Verification **started 2026-12-04**, and RoseDen prepares the packet:

- No new domain.
- The app homepage and privacy policy live on `myworkpal.jobos.us`, a
  subdomain of jobos.us pointed at the web service.
- jobos.us is the verified authorised domain.

## Phase A: WorkPal works through the hub

### WP66a: Hub check and decision memo (done 2026-12-03)

**Result:** the MCP route is live on the Community Edition, so it is the
hub path. Embed and platform API keys are Enterprise-only. See the memo.
The plan as first written:

**Do:** take a read-only inventory of the live hub:

- its version and projects;
- the real state of each of the 9 connections;
- whether each project has an MCP server and how it authenticates;
- whether projects can be created per business by API on the community
  edition;
- whether the hub's Google connection still uses the old KH2b secret,
  which has been exposed and is due to be deleted.

**Decides:** "hub path" or "direct path" for WP67–69, WP74 and WP75.

**Fallback if there is no MCP:** WP74 and WP75 use the Intuit and CRM APIs
directly, through the same approval gate.

**Proof:** a memo showing each of the 9 connections in its real state,
plus the decision.

### WP66b: `hub_client`

**Before building, Ibrahim and RoseDen hold one operator sitting** (from
the WP66a memo):

1. Turn on the MCP server for the "JobOS Pilot" project.
2. Move its token into `MWP_ACTIVEPIECES_MCP_TOKEN` on railway-worker.
3. Re-enter the current Google client secret in each Google piece.
4. Only after that, delete the old Nov 27 secret. **Why this order:** every
   hourly token refresh presents the stored client secret. If the hub still
   holds the old secret and the old one is deleted first, every Google
   connection in the hub breaks until someone re-enters the secret.
   Re-entering first is harmless either way.

**Decide:** upgrade the hub from 0.82.0, or build on it as it stands.

**Do:**

- Build a small MCP client: tool discovery, timeouts, and errors in plain
  words.
- Test it against a fake MCP server.
- Ship it behind the flag `MWP_HUB_READS`.
- The address is `MWP_ACTIVEPIECES_MCP_URL` (added in the build), next
  to `MWP_ACTIVEPIECES_MCP_TOKEN`. Both are worker variables for the
  pilot only. WP69a moves the address and token into each business's
  own config (`connections.activepieces`). Plain http is allowed only
  if the hub is reachable on Railway's private network; RoseDen
  confirms where it runs.

**Proof:** run on railway-worker over `railway ssh` (not `railway run`,
which runs locally). `python -m mwp_voice.hub_client tools` lists the
real tools of the "JobOS Pilot" project: the names include the
connected pieces, and the count matches the hub UI. "0 tools" is a
failure. At least an hour after the old Google secret is deleted, the
hub still shows the Google connections as connected.

### WP67: Reads through the hub, on calls and in the brief

**Do:**

- An allowlist of read actions (search, list, get) from connected apps.
- "What's in the Q4 sheet" and "find Dana in the CRM" work on a call
  and in Slack.
- Writes are refused.

**Found in the build (Activepieces 0.82.0 source):** the hub's MCP
server does not expose app actions directly. It offers one tool per
enabled flow that starts with the MCP trigger, plus its own `ap_*`
admin tools. So each read is a small flow an operator builds (MCP
trigger → for example Google Sheets "find rows" → Return response),
listed by exact tool name in the business's
`connections.activepieces.reads`. WorkPal refuses every `ap_*` tool, and
the sitting turns off every one that can be turned off.

**Edge:** answers come from the owner's own tools, spoken on a call.

**Proof:** on a live call, the owner asks what's in the Q4 sheet and
WorkPal speaks a value MetaMuse checks against the real Sheet, naming
the source. The same question in Slack gives the same answer. A source
that isn't listed is refused.

### WP67b: Hub sources in the brief

The brief has no question to ask, so it needs its own config: which
reads run each morning, and how each becomes one line. It has its own
proof on a live morning call. Split out of WP67 (2026-12-04).

**Built:** a listed read with a `brief:` question gives one line,
checked so every number came from the app. Failures show in the app
only.

**Proof:** on a live morning call, the brief speaks one line from the
pilot's listed source, and MetaMuse checks it against the real Sheet.

### WP68: Writes through the hub, behind the approval gate

**Do:** one new action type, `hub.action` (app, action, inputs):

- **Default-deny:** an action that is unknown or not on the allowlist is
  refused.
- It is read back in plain words before it runs.
- Each action has a risk level; a critical one needs the PIN.
- The action is claimed before it runs, runs inside `run_approved`, and
  is audited.
- A write is never retried silently. A failure that may have reached the
  app says "check".
- It ships behind the flag `MWP_HUB_ACTIONS`.

**Edge:** every write in every app is read back and waits for the
owner's yes. Lindy lets users switch its "Ask for Confirmation" step off.

**Proof:** a row is added to a real Sheet after the owner's yes, and the
audit row links the approval.

### WP69a: Each business gets its own hub project; Connected Apps shows the truth

**On our edition this is operator-assisted (WP66a):** an operator creates
the project in the hub UI and connects the owner's apps with them. No API
creates projects on the Community Edition.

**Do:**

- An operator runbook: one hub project per business, set up at
  onboarding.
- Keep each business's hub token in a per-business store, referenced by
  env name. One shared `MWP_ACTIVEPIECES_MCP_TOKEN` cannot serve many
  businesses.
- Connected Apps reads the real state from the hub.

**Proof:** a second test business sees its own connections, and only
its own.

### WP69b: A real Connect button, under the My Work Pal name

**Dropped 2026-12-04:** owners connect apps themselves through Composio
(Phase C, WP79). Kept below for the record.

**Blocked on the edition.** Self-serve Connect inside WorkPal needs
Activepieces Embed (Enterprise). There are two alternatives:

- budget for Enterprise; or
- build WorkPal's own direct OAuth for each app, the route Google already
  takes.

Ibrahim decides when self-serve is wanted. Until then, copy must not
promise a self-serve Connect button.

**Do (once unblocked):**

- Register our own OAuth apps in the hub: Google, Slack, Intuit and
  Microsoft.
- The WP64 cards and the Connected Apps dialog get a real **Connect**
  button.

**Depends on:** Google verification for Gmail; Microsoft publisher
verification and handling of admin consent.

**Proof:** a second test business connects Google or Slack through the
branded consent screen, and its brief or call reads from it.

## Phase B: Beat them feature by feature

### WP70: WorkPal in Slack (owner only at launch)

**Do:**

- The owner DMs WorkPal or @mentions it and asks: "what's on today",
  "where's the Acme proposal", "did Dana pay".
- It answers from the brief, the queue, and connected apps.
- Anything it would *do* goes to the approval queue. Approvals stay with
  the owner, never with someone else pressing a button in Slack.
- At launch it answers **only the owner** (`owner_user_id`), so a
  teammate cannot read the owner's mail or calendar.
- Teammate access comes later, with its own scoping.
- Slack events arrive on a public HTTPS endpoint, most likely on the web
  service. RoseDen confirms whether the worker has public ingress.
- It ships behind the flag `MWP_SLACK_EVENTS`.

**Edge:** one assistant, one queue, across phone, app and Slack.

**Proof:** the owner asks in Slack and gets an answer from real data.

**Split (owner decision, 2026-12-04).** The owner wants WorkPal to work
like a coworker in Slack. That ships in two parts:

- **WP70a (launch week): the owner.**
  - It uses the same model as calls (LiveKit Inference), so no new key.
  - Its tools are a fixed allowlist: brief, queue, item status, find
    contact, propose (email, invite, sheet row, doc), files, and note
    a tool request. It has no approve, execute, cancel or read-back.
  - A yes typed in Slack approves nothing. Approvals stay in the app
    or on a call.
  - Answers go only to the owner's own DM, a channel @mention
    included.
- **Teammates at launch.** A teammate who asks gets one fixed line,
  at most once a day. The owner gets a DM saying who asked and what.
  No model runs and no data reaches the teammate.
- **What WorkPal may post in Slack.** Exactly two things post without
  the queue: WorkPal's own reply in the owner's DM (like speaking to
  the owner on a call), and the one fixed teammate line. Neither takes
  a free channel. Every other post stays `slack.post`, queued and
  approved.
- **Usage.** Each answer is a model turn, capped per day by
  `MWP_SLACK_DAILY_LIMIT`.
- **WP70b (after launch): teammates.**
  - Teammates link their own accounts.
  - Their answers come from shared business info only, never the
    owner's mail or calendar. The code enforces this with a separate
    tool set.
  - Their requests reach the owner's queue marked "Requested by".
  - Approve buttons in Slack work for the owner only, checked on
    every click, with no admin override.

### WP71: Meeting notes, live (Zoom, Teams, Meet)

**Do:**

- Auto-join is opt-in per meeting.
- The bot announces itself. The plan makes no claim about recording law.
- Notes and decisions are saved, and action items go into the approval
  queue.
- The next call or brief opens with "two things came out of your 2pm".
- Results come back from Recall either by webhook (which needs a public
  endpoint) or by polling. WP71's plan picks one.

**Edge:**

- Lindy records on a Mac or imports from Fathom. MyCo has no meeting
  notes.
- Ours covers all three platforms with no desktop app, and action items
  become approved work by voice.

**Proof:** a real meeting produces notes, and an action item reaches the
queue.

### WP72: Docs, Sheets and Drive, proven (direct path)

**Do:**

- "Put these numbers in a sheet", "draft the proposal as a doc", "file
  this attachment".
- These use the direct Google path, which is already wired. Moving them
  to the hub comes later, if ever.
- First check the token's scopes. Ask for re-consent only if a scope is
  missing.

**Edge:** done from a voice call with a read-back, landing in the
owner's own Drive.

**Proof:** after the owner's yes, each action runs live with an audit
row.

### WP73: Outlook and Microsoft 365

**Do:**

- Serve a business that runs on Outlook end to end: brief, sorting,
  drafts, calendar.
- Use the M365 path, which is already built.
- The owner gives a one-time delegated consent, which produces
  `M365_REFRESH_TOKEN`.
- Self-serve for many tenants needs publisher verification and admin
  consent (WP69b).

**Proof:** the owner of an Outlook test business hears the Outlook brief
on the morning call.

### WP74: QuickBooks and invoices (MyCo's core)

**Do:** sandbox first, production later.

- Invoices and the receivables aging report feed the brief.
- Reminder drafts include the payment link, behind approval.
- "Invoice Dana $1,200 for the December shoot" works on a call: it is
  read back, then runs on the owner's yes.

**Production needs:**

- a real QuickBooks Online company;
- Intuit's production review;
- Intuit terms and privacy URLs that point to our own site, not the
  mirror.

**Edge:**

- It works with QuickBooks, which most small businesses already use.
  MyCo's invoices are tied to HoneyBook.
- WorkPal calls the owner about overdue money.

**Proof (sandbox):** after the owner's yes, an invoice is created by
voice in the Intuit sandbox company, and the audit row links the
approval.

### WP75: CRM (HubSpot or Zoho)

**Do:**

- Leads and deals feed the pipeline in the brief.
- After a meeting, WorkPal updates the deal, behind approval.
- Follow-up drafts go to quiet leads.

**Edge:** "This lead has gone quiet for 9 days. Want me to send the
follow-up?", asked on the morning call.

**Proof:** a real deal goes stale, gets a follow-up drafted, the owner
approves it, and the audit row links the approval.

### WP76: Routines and Usage pages

**Do:**

- A Routines page: standing behaviours in plain words, each with a
  switch, including a "how often may I call you" control.
- New recurring jobs said once in plain words.
- A Usage page built from real records only. Nothing estimated is shown
  as fact.

**Proof:** a routine set in plain words runs on schedule and is visible
on the Usage page.

### WP77: Research

**Do:** wire the research skills that already exist, so "research Acme
before my 3pm" lands in the meeting brief.

**Proof:** a real meeting gets a research brief before it starts.

## Phase C: Owners connect their own apps (decided 2026-12-04)

Ibrahim's decisions, 2026-12-04:

- Composio is the **long-term** home for the apps owners connect
  themselves beyond Google. It is not a bridge for these apps.
- HubSpot may launch under Composio's name, behind the disclosure notice,
  until our own HubSpot app is approved.
- **Standing rule for every package.** WorkPal matches the agentic
  systems owners already know, or beats them. It never ships below them.
  - A limit that exists today is a **gap**: it is named with a package
    and a date to close it, never called a design choice.
  - The one restriction that is not a gap is the owner's yes before
    anything leaves the business. The field's leaders work the same way.
- **Two reversals follow from the rule:**
  - Owners add brief questions themselves, by voice and in the app
    (WP79c). Each question is grounded against an existing read. One that
    can't be grounded gets a plain refusal and a noted request.
  - Meaning-based meeting recall is WP71b's planned upgrade, not an
    optional extra.

**What this changes in the plan:**

- WP69b (Enterprise Embed) is dropped. WP69a is on hold.
- WP73, WP74 and WP75 become app cards here.
- The hub (WP66b, WP67, WP67b) stays as the operator path for rare apps.

**The program manager reviewed it: "GO WITH CHANGES".** The work is split,
with QuickBooks first, and the changes are folded in below.

### WP79a: Connect QuickBooks yourself, and hear who owes you

**Do:**

- **A Connect button on the QuickBooks card.**
  - One notice comes before Intuit's screen. It names Composio, which
    holds the connection.
  - Intuit's screen shows our own Intuit app, through a Composio custom
    auth config.
  - Each business gets one connected account. Its record (0600, no
    token) is kept at `<root>/connected-apps/quickbooks.json`, with its
    own attempt file, so it never touches Google's.
  - On return, three things are checked before anything is saved: the
    attempt, the nonce, and Composio's own record (ACTIVE, this
    business, the QuickBooks toolkit).
  - A reconnect removes the earlier grant.
  - Disconnect removes the account at Composio first, then our record.
    It works with the switch off.
- **Reads with no hand-built flow** (`shared/scripts/composio_reads.py`).
  - Each read is a reviewed, in-code entry: one Composio tool, the
    toolkit version it was written against (`20261120_00`), and the exact
    arguments.
  - The model picks a read id, never a tool. Every other tool, and every
    write, is refused.
  - The reads:
    - who owes money (`QUICKBOOKS_QUERY_INVOICES`, unpaid);
    - overdue invoices (the same tool, status Overdue);
    - a customer by name (`QUICKBOOKS_QUERY_CUSTOMERS`). The name is
      cleaned before it goes into the query.
  - Totals, counts and days late are computed **in code** from the rows.
    Currencies are never added together.
  - A shape we don't recognise is a failure, never a guess.
- **One tool pair on calls and in Slack.**
  - `hub_sources` and `hub_lookup` cover both roads. Connected-app reads
    use the ids `app:<read>`, and hub flows keep their names, so the two
    can't collide.
  - The prompt line appears when either road is on.
- **Brief.**
  - A connected QuickBooks adds one line, built in code with no model:
    "From QuickBooks: 2 overdue invoices, $3,200.50 in all. The oldest:
    Oak & Ivy, invoice 1042, $2,000, 15 days late."
  - "Nothing is overdue" and a failed read show in the app only.
  - The WP67b sentence check still applies to hub flows, and these lines
    never pass through it.
  - App lines and hub lines run side by side in one 8-second budget.
    App lines come first, and at most 3 lines are spoken in all.
- **Flag:** `MWP_COMPOSIO_APPS`, off by default, on both the web service
  and the worker. With it off, the card keeps "Ask for" and nothing
  reaches Composio.
- **Secrets and config:**
  - `COMPOSIO_API_KEY` stays on the worker only.
  - `MWP_COMPOSIO_AUTH_QUICKBOOKS` (the auth config id) is set on the
    worker.

**Edge:**

- The owner connects QuickBooks without an operator.
- Owed money comes from the owner's own books, with every figure
  computed in code, on the morning call and whenever they ask.

**Gaps, each with a package and a date:**

| Gap | Package | Date |
|---|---|---|
| HubSpot and Outlook connect and read | WP79a-2 | the week of 2026-12-14 |
| Writes (invoice, deal update, Outlook draft), behind the owner's yes | WP79b | the week of 2026-12-14 |
| Owner-added brief questions, in the app | WP79c-1 (built) | the week of 2026-12-14 |
| Owner-added brief questions, on a call and in Slack | WP79c-2 (built) | the week of 2026-12-14 |
| Real owners on QuickBooks (Intuit production keys on the auth config) | operator sitting | before WP79a's step 5 |
| Outlook as the owner's main mailbox | WP73 on the Composio connection | the week of 2026-12-21 |
| Calendly (bookings, cancel, one-time links) | WP79d-2 | the week of 2026-12-21 |
| Square reads (payments, invoices, customers) | WP79d-3 | the week of 2026-12-21 |
| Square writes (Composio has no Square invoice or payment tool; a Composio proxy call if confirmed) | WP79f | the week of 2026-12-28 |
| HubSpot under our own name | HubSpot app review | when the review lands |

**Deploy (RoseDen):**

1. Merge and deploy the worker with the flag off. The routes are absent.
2. Deploy the web service with the flag off. The card keeps "Ask for".
3. Confirm `COMPOSIO_API_KEY` is on the worker.
4. Set `MWP_COMPOSIO_AUTH_QUICKBOOKS` on the worker.
5. Turn on `MWP_COMPOSIO_APPS=1`, worker first, then web.

**Rollback:**

1. Turn the flag off, web first, then the worker. Saved records stay but
   are not used.
2. An operator disconnects at Composio any account left behind.

**Proof:**

1. A test owner taps Connect on QuickBooks and signs in to the Intuit
   sandbox company, with no operator. Count the taps.
2. On a call, "Who still owes me money?" is answered from the sandbox.
   MetaMuse checks every figure.
3. The next morning brief speaks the overdue line.
4. Disconnect. The next call says QuickBooks isn't connected, the
   account is gone at Composio, and the Google connection is untouched.
5. With production keys, one pilot owner connects their real
   QuickBooks. MetaMuse checks the spoken overdue line against
   QuickBooks' own A/R aging screen and records that no write tool was
   offered.

### WP79a-2: HubSpot and Outlook, connected by the owner (reads)

**Shipped WP79a as PR #30 (merged 2026-12-04, 4,829 tests).** Turn-on
note from the merge: the line "It will show WorkPal's name" was true
only if the auth config is built on our own app, which the code can't
check. WP79a-2 closes it, below.

**Do:**

- **HubSpot and Outlook cards connect** on the same checked road as
  QuickBooks. The toolkit check ignores case: Composio's pages show the
  slugs in capitals.
- **Whose name the app's screen shows.** For each app, the notice says
  "It will show WorkPal's name" only when the operator sets
  `MWP_COMPOSIO_OWN_APP_<APP>=1` after checking that the auth config is
  built on our own app. Otherwise it says the screen will say
  "Composio". This covers QuickBooks too, and HubSpot until our HubSpot
  app is approved.
- **Reads**, each pinned to the toolkit version it was written against
  (HubSpot `20261116_01`, Outlook `20261204_00`):
  - HubSpot:
    - open deals (`HUBSPOT_SEARCH_DEALS`, open only, least recently
      contacted first). A deal is quiet when nobody has contacted it for
      more than the business's own stale threshold
      (`stale_threshold_days`, 14 by default). Last contact is read
      first, then the last logged activity; the last edit is never
      used, so a workflow's edit never makes a deal look active. A deal
      with neither is counted from the day it was created and is said as
      "no contact logged in HubSpot since it was created …" (WP79b-2;
      before that, it fell back to the last edit);
    - a contact by name, company or email.
  - Outlook:
    - find an email (`OUTLOOK_SEARCH_MESSAGES`). Subject, sender and
      date only; the body is never read.
    - today's calendar (`OUTLOOK_GET_CALENDAR_VIEW`) for the owner's own
      day in their timezone.
  - Search words are cleaned of quotes, colons and brackets.
  - Figures are computed in code. A reply in any other shape fails, and
    the operator log shows its key names only, never values, so the
    sandbox proof can confirm the real shape.
- **Brief:** "From HubSpot: 2 open deals have gone quiet for more than
  2 weeks. The quietest is …", built in code. A local lead already named
  in a quiet HubSpot deal is not said twice. It runs beside QuickBooks and
  the hub flows within the same budget.
- **The card copy promises reads only.** Drafting replies and updating
  deals come with WP79b.

**Flag:** the same `MWP_COMPOSIO_APPS`. Add `MWP_COMPOSIO_AUTH_HUBSPOT`
and `MWP_COMPOSIO_AUTH_OUTLOOK` on the worker, and
`MWP_COMPOSIO_OWN_APP_<APP>` only after the check.

**Gaps:**

| Gap | Package | Date |
|---|---|---|
| Writes: deal updates, Outlook drafts, the payment reminder, behind the owner's yes | WP79b (done) | the week of 2026-12-14 |
| Owner-added brief questions (app: WP79c-1, built; call and Slack: WP79c-2) | WP79c | the week of 2026-12-14 |
| Outlook as the main mailbox (brief and replies, as with Gmail) | WP73 on this connection | the week of 2026-12-21 |
| The brief reads the Outlook calendar too | WP73 | the week of 2026-12-21 |
| Promises made in Outlook email are caught, as with Gmail | WP73 | the week of 2026-12-21 |
| "Find an email" can say what the email says (the body), as with Gmail | WP73 | the week of 2026-12-21 |
| A quiet-deal follow-up offered on the call | WP79b (done) | the week of 2026-12-14 |

**Proof:**

1. A test owner connects HubSpot and Outlook with no operator.
2. On a call, "Which deals have gone quiet?" and "What's on my Outlook
   calendar today?" are answered, and MetaMuse checks the answers
   against HubSpot and Outlook.
3. The next brief speaks the quiet-deals line.
4. The log shows no "shape WorkPal doesn't read" warning for any of the
   four tools.
5. Disconnect both; the accounts are gone at Composio.

### WP79b: changes in connected apps, after the owner's yes

**Do:** three writes, and nothing else ever runs. Each is planned in code
from the owner's words, queued, read back in full, and run only after the
owner's yes, on the same gate as an email (`run_approved`, the
guardrail's single-use grant, the audit row).

| Write | Composio tool | Risk | Read back |
|---|---|---|---|
| Save an Outlook draft (`outlook.draft`) | `OUTLOOK_CREATE_DRAFT` | medium | the address, the subject, the whole text; "It won't be sent." |
| Change one open HubSpot deal's stage, amount or close date (`hubspot.deal_update`) | `HUBSPOT_UPDATE_DEAL` | medium | each change, from → to |
| QuickBooks emails an unpaid invoice to the customer again (`quickbooks.send_invoice`) | `QUICKBOOKS_SEND_INVOICE` | high: the PIN | the number, the amount, the due date, and the address it goes to |

- **The deal and the invoice are found in code** from the name the owner
  says, never from an id the model typed. More than one match: WorkPal
  asks which. A deal on the owner's own stages moves by their own stage
  names (WP79b-2).
- **The approval covers exactly what runs.** The invoice goes to the
  address that was read back (`send_to`), never QuickBooks' later choice.
  The approval names the connected account.
- **Checked again before anything is claimed:**
  - the app's writes are still on;
  - it is still connected on the same account;
  - the deal still has the values that were read back;
  - the invoice is still unpaid and still goes to the same address.

  Otherwise: "Nothing was changed" (or "saved", or "sent"), and the item
  is not claimed.
- **A failure once Composio was called says "check".** For example: "I
  couldn't confirm the invoice went out. Please check invoice 1042 in
  QuickBooks before sending again". It is final and never re-run.
- **On the call:** after quiet deals are named, WorkPal offers to draft a
  follow-up. It looks the contact up first and asks which mailbox when
  it doesn't know.
- **In the app:**
  - each change has its own card, with an undo line;
  - each app's "what it can change" lines follow its switch;
  - a card stops saying "Reads only" once that app's changes are on.

**Flag:** `MWP_COMPOSIO_WRITES=outlook,hubspot,quickbooks` on the worker,
one app at a time, on top of `MWP_COMPOSIO_APPS`. The customer-facing
invoice email can stay off on its own.

**Edge:** every change is read back and waits for the owner's yes. The
invoice email also needs the PIN, and is re-checked so a paid invoice is
never chased.

**Gaps:**

| Gap | Package | Date |
|---|---|---|
| A note on a deal; a new deal, contact or task in HubSpot | WP79b-2 (done) | the week of 2026-12-14 |
| Deals on the owner's own pipeline stages | WP79b-2 (done) | the week of 2026-12-14 |
| Sending from Outlook after the yes (as with Gmail) | WP73 | the week of 2026-12-21 |
| A written note from the owner's mailbox offered beside the invoice email | WP79b-2 (done) | the week of 2026-12-14 |
| An invoice sent from the owner's own mailbox, in their words, with the QuickBooks invoice (QuickBooks' own email has no message field) | WP79d-1c-3b | the week of 2027-01-11 |
| Create an invoice; record a payment in QuickBooks | WP79d-1a (built) | the week of 2026-12-21 |
| A standing weekly chase of unpaid invoices | WP79e-1 (built; off until `MWP_ROUTINES=1`) | the week of 2026-12-21 |
| Owner questions on any schedule (today: three, in the morning brief; MyCo runs plain-language jobs on any schedule). The brief keeps three, so the call stays short | WP79e-2 (question routines) | the week of 2027-01-04 |
| Editing a change on the card in the app before the yes (on a call, WorkPal cancels and proposes it again) | WP79b-3b (done) | the week of 2026-12-14 |
| A text-message reminder to the customer | the text channel (deferred) | named with the text channel |
| The invoice re-check before sending compares the amount too, so a partial payment after the yes stops it | WP79b-3a (done) | the week of 2026-12-14 |
| The quiet-deal follow-up says "draft" only for Outlook; for Gmail, an email that goes out after the yes | WP79b-3a (done) | the week of 2026-12-14 |
| Same-name deals told apart by amount, stage and close date in "which one?" | WP79b-3a (done) | the week of 2026-12-14 |
| The owner's names for HubSpot's stages, on read-backs and in the quiet-deals answer | WP79b-3a (done) | the week of 2026-12-14 |
| Picking another invoice or billing address from the invoice card (today: reject, then ask again) | WP79d-1b-2 (built) | the week of 2026-12-21 |

**Deploy (RoseDen):**

1. Merge after PR #31. Deploy the worker with `MWP_COMPOSIO_WRITES`
   unset: nothing is offered, and anything queued is refused before the
   claim.
2. Deploy the web service. The card and the dialog keep "Reads only".
3. For the test owner only, set `MWP_COMPOSIO_WRITES=hubspot`, then
   `outlook`, then `quickbooks`, running the proof for each.

**Rollback:**

1. Unset `MWP_COMPOSIO_WRITES`. Queued items are refused before the
   claim.
2. Anything stuck in `executing` goes to `doctor --fix`, which closes it
   as failed.
3. A wrong change is undone by hand in the app, using the card's undo
   line.

**Proof, on the Railway pilot. MetaMuse checks each app's own screen:**

1. An Outlook draft appears in Drafts after the yes. With a no, nothing
   appears.
2. A test deal's stage changes, and HubSpot's history shows it.
3. Change the stage by hand after the yes. The item is refused, and
   nothing changes.
4. After the yes and the PIN, a test invoice arrives in a team inbox
   MetaMuse controls.
5. With the flag off and an item queued, the owner hears "Nothing was
   changed".
6. Each audit row names the approval.
7. The log shows no "shape WorkPal doesn't read" warning.

### WP79b-2: more in HubSpot, the owner's own stages, the quiet rule

**Do:** four more HubSpot writes, on the same gate as WP79b. Each reaches
nobody outside the business.

| Write | Composio tools | Risk | Read back |
|---|---|---|---|
| A note on one open deal (`hubspot.note`) | `HUBSPOT_CREATE_NOTE`, then `HUBSPOT_CREATE_DEFAULT_ASSOCIATION` notes → deals | medium | the deal and the whole note |
| A follow-up task on one open deal (`hubspot.task`) | `HUBSPOT_CREATE_TASK`, then the same link, tasks → deals | medium | the deal, the task, the due date |
| A new contact (`hubspot.contact_create`) | `HUBSPOT_CREATE_CONTACT` | medium | the name, the email, the company and phone if given |
| A new deal (`hubspot.deal_create`) | `HUBSPOT_CREATE_DEAL` | medium | the name, the stage, the amount and close date if given |

- **Two calls, one approval.** A note or task is made, then linked to the
  deal. Once the first call ran, any failure is final and honest: "The
  note is in HubSpot, but I couldn't confirm it's on the Acme refit deal.
  Please check there before asking again." The audit row keeps the new
  record's id.
- **No duplicates.** A new contact is looked up by email first; a match
  is refused ("Dana Ruiz is already in HubSpot, so I didn't add them
  again"), and a lookup that can't run adds nobody. A new deal with the
  name of an open deal is refused. Both are checked again before the
  claim.
- **A task needs a due date.** WorkPal asks; it never picks one. It is
  due at noon in the owner's own timezone (sent to HubSpot as that
  moment in UTC), never noon UTC, which would show at 7 AM in New York.
- **The owner's own stages.** Stages come from
  `HUBSPOT_RETRIEVE_ALL_PIPELINES_FOR_SPECIFIED_OBJECT_TYPE`. A deal on
  its own pipeline moves by that pipeline's stage names only. A new deal
  starts on the first stage of the default pipeline unless the owner
  names one. A reply in any other shape fails closed.
- **The invoice email.** QuickBooks' tool has no message field, so after
  the invoice is approved, WorkPal offers once to add a short note from
  the owner's mailbox, read back and approved on its own.
- **Changing something still waiting, on a call:** WorkPal cancels it
  and proposes it again, read back in full. In the app: WP79b-3.
- **The quiet rule (correction from the WP79a-2 review):** last contact,
  then the last logged activity; never the last edit. A deal with
  neither is counted from its creation and said as "no contact logged".
- **In the app:** a card per write, with the undo line "delete the note
  in HubSpot by hand." and so on.

**Flag:** `MWP_COMPOSIO_WRITES=hubspot,hubspot_records`. `hubspot` alone
keeps WP79b's deal changes only.

**Needs (RoseDen):** the HubSpot auth config must have the write scopes
for contacts and deals (`crm.objects.contacts.write`,
`crm.objects.deals.write`) and whatever HubSpot lists for creating notes
and tasks; RoseDen confirms that list on the auth config rather than us
guessing it. If scopes are added later, owners reconnect HubSpot once.

**Before `hubspot_records` turns on for anyone:**

1. The HubSpot auth config exists and `MWP_COMPOSIO_AUTH_HUBSPOT` is set
   on the worker. Today only `COMPOSIO_API_KEY` is set in production; no
   `MWP_COMPOSIO_AUTH_*` is. The write scopes above are on it.
2. The argument shapes of `HUBSPOT_CREATE_NOTE`, `HUBSPOT_CREATE_TASK`,
   `HUBSPOT_CREATE_CONTACT`, `HUBSPOT_CREATE_DEAL` and
   `HUBSPOT_CREATE_DEFAULT_ASSOCIATION` confirmed in the sandbox.
3. A test task shows in HubSpot at noon in the test owner's timezone.

**Deploy (RoseDen):**

1. Merge after PR #32. Deploy the worker and the web service with
   `hubspot_records` not in `MWP_COMPOSIO_WRITES`: nothing new is
   offered.
2. Confirm the write scopes above on the HubSpot auth config.
3. For the test owner only, add `hubspot_records` and run the proof.

**Rollback:** remove `hubspot_records` from `MWP_COMPOSIO_WRITES`.
Anything queued is refused before the claim. A record made by mistake is
deleted by hand in HubSpot, using the card's undo line.

**Proof, on the Railway pilot. MetaMuse checks HubSpot's own screen:**

1. A note and a task appear on the test deal's timeline after the yes.
2. With a no, nothing is added.
3. A new contact and a new deal appear; asking for the same contact
   again is refused.
4. A deal on a custom pipeline moves to a stage named in the owner's
   words.
5. A forced link failure (MetaMuse removes the test deal between the
   yes and the run, or a sandbox stub) gives the honest "check" line.
6. The audit row shows the approval and the new record's id.
7. After an invoice email is approved, the offered note is a draft
   waiting for its own yes, and is not sent.
8. A deal with no contact logged shows as "no contact logged" in the
   quiet deals answer.
9. MetaMuse tries the inline `associations` field of
   `HUBSPOT_CREATE_NOTE` in the sandbox. If it works, a later change can
   make a note one call.

### WP79b-3a: trust fixes from the WP79b review

**Do:**

- **The invoice amount is checked again before it is emailed.** A part
  payment since the yes stops it: "Invoice 1042 now has $700 left to
  pay, not the $1,200 I read back. Ask me again to send it for $700.
  Nothing was sent." The invoice card says "The email wording comes from
  QuickBooks."
- **Same-name deals are told apart.** "You have 2 open deals called Acme
  refit. One: $4,000, Contract sent, closes December 12. Two: $900,
  Qualified to buy, no close date. Which one?" The owner picks by number
  or amount. The read-back and the card name the chosen one: "Acme refit
  ($900, Qualified to buy)". More than five: five are listed, then "…and
  3 more. Tell me the amount of the one you mean." The order is HubSpot's
  id order; the read-back is the backstop if it shifts.
- **The owner's names for stages.** A deal change always reads the
  owner's pipelines fresh and fails closed. The quiet-deals answer and
  the brief use the same names, cached for 10 minutes per connection;
  if that read fails they say HubSpot's built-in names (words only;
  nothing runs from them).
- **"Draft" only where it is one.** On a call, the follow-up after quiet
  deals is "an email that only goes out after your yes" for Google mail
  and "saved in your Outlook drafts" for Outlook.

**Flag:** none new. Everything sits behind `MWP_COMPOSIO_WRITES` and
`MWP_COMPOSIO_APPS`, both off in production.

**Deploy (RoseDen):** worker only, then web (the invoice card hint).
Nothing changes while the switches are off.

**Rollback:** redeploy the previous worker and web.

**Proof, on the test owner once the auth configs exist:**

1. Part-pay a test invoice after the yes: it is not sent, and the owner
   hears the new amount.
2. Two test deals with the same name: the question tells them apart, and
   "number two" picks the second; the read-back names it.
3. Rename a built-in stage in HubSpot: the read-back and the quiet-deals
   answer use the new name.
4. On a real call, hear "only goes out after your yes" for Gmail and
   "Outlook drafts" for Outlook.

### WP79b-3b: edit a waiting change in the app, before the yes

**Do:** an **Edit** button on each waiting connected-app card (between
Approve and Reject). The form, "Change it before you say yes", opens
with the item's values:

| Card | Fields |
|---|---|
| Outlook draft | To, Subject, Message |
| HubSpot deal change | Stage, Amount ($), Close date |
| Note | Note |
| Task | Task, Due date |
| New contact | Name, Email, Company, Phone |
| New deal | Deal name, Stage, Amount ($), Close date |

A note, task or deal change shows "On deal: Acme refit" and "Wrong deal?
Tap Reject and ask again." The deal itself can't be changed. The invoice
email has no Edit: QuickBooks decides its wording, and the card says so.

**Save changes** (`POST /api/queue/<id>/revise` → worker
`/internal/queue/<id>/revise`):

1. The new item is planned in code with the same reads and checks as a
   new proposal (duplicates, stages, due date at noon in the owner's
   timezone). A note, task or deal change stays on the same deal, by id.
   Nothing is stored yet. If it can't be planned: "Couldn't make that
   change: <reason>. Your original is still here, unchanged."
2. The old item is cancelled only while it is still waiting, checked and
   set in one step (`state_db.cancel_waiting_action`). If it was approved
   meanwhile (on a call): "This was already approved, so it can't be
   changed. Nothing new was added." An approved item is never cancelled.
3. The new item is queued and needs its own read-back and yes (and the
   PIN where it applies). The card says "Changed. Check it, then
   approve." The audit links both: the old row's cancel reason says it
   was replaced, and the new row has a `revised` entry naming the old id.

Nothing runs on an edit. The revise route refuses when that app's
changes are switched off.

**Flag:** none new.

**Deploy (RoseDen):** worker first, then web. A web deployed first would
call a route the old worker doesn't have (404, nothing changes).

**Rollback:** redeploy the previous web first (Edit disappears), then the
previous worker. Changed items already in the queue are normal
proposals and stay valid.

**Proof (test owner, once the auth configs exist):**

1. Edit a waiting Outlook draft's subject in the app. The new card reads
   back the new subject, the old card is gone (audit: cancelled,
   replaced; new row revised from it), and the yes saves the edited
   draft only.
2. Edit a deal change to a stage that doesn't exist: refused, and the old
   card is unchanged.
3. Approve on the phone while saving an edit in the app: exactly one item
   survives, and the approved one is never cancelled.
4. After an edit, a call reads only the new card.

### WP79c-1: the owner's own brief questions, in the app

**Do:**

- **Settings → "Morning brief questions".** Up to three, in the owner's
  words: "Your question", "Answer it from" (the reads WorkPal has for
  this business now, by plain name) and "Look for" when the read needs
  words (a customer's name). Each row says "· from QuickBooks" with
  Remove. No reads: "Connect an app to add your own questions."
- **Checked before it is kept.** Add runs the read now and puts the
  answer through the WP67b sentence step and checks: every number from
  the data, a name or number from the data, no number words, no links.
  "Added. Today's answer: … You'll hear it in tomorrow's brief." Nothing
  today is a pass.
- **Refusals keep nothing.** The read failed or the sentence didn't
  pass: "I can't answer that from QuickBooks yet, so I didn't add it.
  I've noted that you asked, and we'll let you know when it's ready."
  No read covers it: "None of your connected apps can answer that yet…".
  Both note the request: the tool-request audit (`tool.requested`,
  `brief: true`) for RoseDen's weekly review, and a card naming the app,
  never the question. A repeat, a fixed brief line (overdue invoices,
  quiet deals) or a fourth question is refused in plain words. An
  outage is not a request: "I couldn't reach QuickBooks just now, so I
  didn't add it. Try again in a few minutes." Nothing is noted.
- **The brief.** The owner's lines run beside the others in the same 8
  seconds, after QuickBooks' line and before HubSpot and the operator's
  hub questions, inside the same three spoken lines; the rest show in
  the app. A line naming a debt QuickBooks' line already said stays in
  the app, so each debt is said once. With QuickBooks and two owner
  lines, HubSpot's quiet deals move to the app. An answer that fails
  the checks says, in the app only,
  "Couldn't answer '…' today. I'll try again tomorrow." Own day cache.

**Flag:** `MWP_BRIEF_QUESTIONS=1`, on the worker and the web. Off: the
routes are 404, the card stays hidden, the brief is unchanged.

**Deploy (RoseDen):** worker, then web, both with the flag off. Then
set it on the worker, then the web.

**Rollback:** unset `MWP_BRIEF_QUESTIONS` (web, then worker). The
questions stay in `brief-questions.json` and come back with the flag;
delete the file to clear them.

**Proof:** needs a read that is live on the pilot. Production has no
`MWP_COMPOSIO_AUTH_*` yet, so no connected app answers there; a hub
flow listed for the pilot works if hub reads are on. Until one is live,
WP79c-1 is not proven.

0. After the deploy with the flag off: Settings shows no brief-questions
   section, `GET /api/brief-questions` is 404, and the next brief matches
   the day before.
1. Add a question from a live read: today's answer shows, and the next
   morning's brief says it; MetaMuse checks the figures against the app.
2. A refusal can't be set up on purpose from the app (it lists only
   reads that are available; the other refusal needs the model's
   sentence to fail the checks). Record whichever refusal happens:
   nothing is kept, the request card appears, and the audit has
   `tool.requested` with `brief: true`. If none happens, step 2 is
   proven by tests only.
3. Remove it: the next brief no longer says it.

### WP79c-2: brief questions on a call and in Slack

**Do:**

- **Add by voice.** "Add to my brief: who owes me money." WorkPal says
  "One moment, I'll see if I can answer that.", runs the read and the
  WP79c-1 checks, then reads back: "Each morning I'll check QuickBooks
  and answer: 'Who owes me money?' Today: … Shall I add it?" After a
  yes: "Done. You'll hear 'Who owes me money?' in tomorrow's brief."
- **Exactly what was read back, after the owner's own yes.** The checked
  question is held for ten minutes in the workspace
  (`.brief-question-pending.json`, 0600), for the channel it was read
  back on. `add_brief_question` takes no words, so the model can't change
  the question. It adds only after the owner's own clear yes, spoken or
  typed after the read-back and judged in code by the approval path's
  classifier ("sure" asks again). The model can't add in the same turn
  as the check. The hold is claimed by an atomic rename, so a yes on a
  call and in Slack can't both add it; room and repeats are checked
  again.
- **List and remove.** "You have two: 'Who owes me money?' from
  QuickBooks, and …". Empty: "You haven't added any brief questions
  yet. Just say 'add to my brief' and the question." Remove by the
  owner's words. Not their exact words: "Remove '…'?" first, and
  nothing is removed until they confirm (judged by the model, not by
  code; a removed question can simply be added again). Unclear: "Which one: 'A', 'B'
  or 'C'?".
  Removed: "Removed 'Who owes me money?'. It's out of your brief from
  tomorrow." (The owner hears which one went.)
- **Slack.** The same four tools. The owner's typed yes is enough here:
  it is not an approval, it changes only WorkPal's own brief, never the
  queue. The record says "slack".
- Refusals and noted requests are the same as in WP79c-1. An unverified
  caller can't use these tools.

**Flag:** the same `MWP_BRIEF_QUESTIONS=1`. Off: the call and Slack
prompts are unchanged; the four tools exist but refuse ("isn't switched
on for your business yet").

**Deploy (RoseDen):** the code is worker only (Slack runs on the
worker too). Then the web, for the one empty-state line in the app.
1. Worker, with the flag as it is now (RoseDen confirms its state on
   both services).
2. MetaMuse: one normal call and one Slack message, both unchanged.
3. Web (text only).
4. Leave `MWP_BRIEF_QUESTIONS` unset until a read is live.

**Rollback:** unset the flag on the worker, or redeploy the previous
worker. The web line can stay. A leftover `.brief-question-pending.json`
expires in ten minutes and nothing reads it with the flag off.

**Proof:** waits on a read live on the pilot: QuickBooks once RoseDen
sets `MWP_COMPOSIO_AUTH_QUICKBOOKS` and the owner connects it, or a hub
flow listed for the pilot. Until then, report WP79c-2 as not proven.
When it's live, with the flag on:
1. On a call, ask to add a question and hear the read-back. Say "sure":
   it is not added. Say "yes": it shows in Settings.
2. Remove it with words that differ from the question: hear "Remove
   '…'?" first, then confirm.
3. In Slack, add one and see it in Settings, recorded as "slack" in
   `brief-questions.json`.

### WP79d-1a: a new QuickBooks invoice, and a payment on one, after the yes

**Do:**

- **Create an invoice.** "Invoice Oak & Ivy $1,200 for the kitchen
  consult, due December 31." Everything is found in code:
  - the customer by name;
  - the item: the one the owner named; the only billable item; or a question
    ("Which QuickBooks item: Consulting, like last time? Or Design, or
    Materials?"). Stock items are never offered.

  Then WorkPal reads back: "Invoice for Oak & Ivy: Consulting, $1,200
  plus any tax QuickBooks adds, for the kitchen consult, due December 31.
  Your note on it: '…'. Billing email: …. I'll create it in QuickBooks
  and send nothing. Create it?" The owner's note goes on the invoice
  (`customer_memo`, up to 1,000 characters). Medium risk.
- **Nothing is sent.** Once the invoice is made: "Invoice 1043 is in
  QuickBooks, $1,296 with tax. Want me to email it to Oak & Ivy? That
  needs your PIN." Emailing it is the existing `quickbooks.send_invoice`,
  approved on its own.
- **No double invoice.** When the invoice is planned, WorkPal notes this
  customer's invoices for the same amount, before or after tax.
  - One already dated today is said first in the read-back: "Oak & Ivy
    already has a $1,200 invoice dated today: 1043. This makes another."
  - If another one appears after the read-back (asked twice, both
    approved), nothing is made: "A new $1,200 invoice for Oak & Ivy
    appeared in QuickBooks after I read this back. Check QuickBooks before
    asking again."
- **Record a payment** the customer already made. "Oak & Ivy paid
  invoice 1042, $700, by check." Read-back: "Recording $700 from Oak &
  Ivy on invoice 1042, paid by check on December 12. That leaves $500
  owed. No card is charged and nothing goes to Oak & Ivy. Record it?"
  - **High risk: the PIN.** It changes what the customer owes in the books,
    like the local `bookkeeper.invoice.mark_paid`.
  - **Never a charge.** `process_payment` is always false, set in code.
  - **Never more than the balance.** "Invoice 1042 only has $500 left, so I
    can't record $700. Nothing was recorded. Record $500 instead?"
  - **Which invoice?** Several unpaid invoices: "… has 2 unpaid invoices:
    1042, $1,200, due December 1; and 1051, $300, due December 20. Which
    one did they pay?" Already paid: "Invoice 1042 is already paid in full."
  - **Checked again before the claim.** If the balance moved after the
    read-back, nothing is recorded: "Invoice 1042 changed since I read it
    back. It now has $500 left. Tell me the amount again."
- **The gate is the same one every app write uses:**
  1. the plan is made in code;
  2. it is queued;
  3. it is read back in full;
  4. the owner says yes;
  5. `AppWriter.check` runs before the claim;
  6. `run_approved` runs it inside the guardrail's single-use grant.

  A failure after QuickBooks was called is final, and the owner hears
  "check QuickBooks before asking again". Each new tool is pinned at
  QuickBooks toolkit version `20261207_00`:
  - `QUICKBOOKS_CREATE_INVOICE`;
  - `QUICKBOOKS_CREATE_PAYMENT`;
  - `QUICKBOOKS_QUERY_ITEMS`.
- **On a call, in Slack and in the app.** The tools are `propose_invoice`
  and `propose_payment`. The app shows each on its own card, with no ids.
  The payment card shows "Card charged: No". The Connected Apps dialog
  lists both writes when they are on.
- **Found by id, newest first.** A payment finds the customer first, then
  only that customer's unpaid invoices. A customer's invoices are read
  newest first (`ORDERBY MetaData.CreateTime DESC`), so the
  double-invoice check sees the latest ones. If QuickBooks ever refuses
  that query, the read fails and nothing is queued.

**Flag:** add `quickbooks_records` to `MWP_COMPOSIO_WRITES`, alongside
`quickbooks`. With it off:
- the prompt is unchanged;
- the tools exist but refuse ("I can't add records to QuickBooks here
  yet.");
- a queued item gets "Changes in QuickBooks are switched off right now.
  Nothing was recorded."

**Gaps:**

| Gap | Package | Date |
|---|---|---|
| A customer who isn't in QuickBooks yet (today: "I can't find … in QuickBooks. Nothing was made.") | WP79d-1b-1 (built) | the week of 2026-12-21 |
| Changing a waiting invoice or payment on the card (today: reject, then ask again) | WP79d-1b-1 (built) | the week of 2026-12-21 |
| More than one line on an invoice | WP79d-1c-2a (built, not proven) | the week of 2026-12-28 |
| One payment across several invoices | WP79d-1c-1 (built) | the week of 2026-12-28 |
| One customer with more than 100 unpaid invoices: a payment is looked up among 100 of them only, so it can hear "no unpaid invoice" (nothing is recorded) | WP79d-1b-1 (built: up to 1,000) | the week of 2026-12-21 |

**Deploy (RoseDen):** there are no new variables.
1. Deploy the worker, then the web service. Leave `quickbooks_records`
   out of `MWP_COMPOSIO_WRITES`, so nothing changes. Confirm the variable
   holds the same names on both services.
2. Once QuickBooks is connected on the pilot, with write access (as
   `quickbooks.send_invoice` already needs), add `quickbooks_records`
   (with `quickbooks`) on both services.

**Rollback:**
1. Remove `quickbooks_records` from `MWP_COMPOSIO_WRITES`. Anything still
   waiting is refused before the claim.
2. If the code itself misbehaves, redeploy the previous worker and web.
3. Use `doctor --fix` for an item stuck in `executing`. It becomes
   `failed`, never `approved`.
4. Anything that did run is undone by hand in QuickBooks: void or delete
   the invoice, or delete the payment. Check QuickBooks before asking
   again.

**Proof:** use a QuickBooks sandbox or a test customer, with the switch on.
1. Ask for an invoice and say no. Nothing is in QuickBooks.
2. Ask again and say yes. The invoice is in QuickBooks with the note,
   shows as not sent, and has no email history. On a taxed customer, the
   total in the done line matches QuickBooks.
3. Ask for the same invoice twice and approve both. The second is refused
   when it runs, and only one invoice exists. Ask once more: the read-back
   says one is already dated today.
4. Ask to record more than the balance. It is refused.
5. Record a part payment. Before approving it, record another payment in
   QuickBooks by hand. After the yes, nothing is recorded, and the new
   balance is heard.
6. Record a payment with the PIN. QuickBooks shows it on the invoice and
   not processed through QuickBooks Payments, and no receipt is emailed.
   The audit row names the approval.
7. Queue one, remove the switch name, and approve it. You hear "switched
   off" and nothing runs.
8. The worker log has no "answered in a shape" warning. MetaMuse keeps
   the call audio of each read-back.
9. Void the test invoice and delete the test payment in QuickBooks.

Until this runs, report WP79d-1a as not proven.

### WP79d-1b-1: a new QuickBooks customer, and editing waiting QuickBooks items

The program manager split WP79d-1b in two. This first part touches only
the owner's own QuickBooks records. The invoice email card, the part that
reaches the customer, is WP79d-1b-2.

**Do:**

- **Add a customer.** `quickbooks.customer_create` is medium risk and uses
  the switch name `quickbooks_records`. Its tool is
  `QUICKBOOKS_CREATE_CUSTOMER` at `20261207_00`, with the arguments
  `display_name`, `PrimaryEmailAddr {Address}`, `CompanyName` and
  `PrimaryPhone {FreeFormNumber}`. The field names are verbatim from
  Composio's docs; the two inner shapes are QuickBooks' own, and the
  sandbox proof confirms them.
  - Read-back: "Add Oak & Ivy to QuickBooks as a new customer: email
    dana@…, company Oak & Ivy LLC. Nothing goes to them. Add them?"
  - Done: "Oak & Ivy is in QuickBooks. Want me to make their invoice
    now?"
  - An invoice for a name WorkPal can't find: "I can't find Oak & Ivy in
    QuickBooks, so nothing was made. If they're under another name, tell
    me. If they're new, want me to add them first?" A payment never offers
    to add them.
- **Names are unique in QuickBooks.**
  - A customer with the same name is refused before queueing and again
    before the claim. Active: "…so I didn't add a second one. Want me to
    make their invoice?" Inactive: "…but marked inactive. Turn them back
    on in QuickBooks, then ask me again."
  - If QuickBooks itself refuses the name (a supplier or an employee has
    it), the owner hears: "Nothing was added. QuickBooks already uses the
    name Oak & Ivy, maybe for a supplier, an employee or an old customer.
    Want to add them under a slightly different name?"
  - The note on an invoice is labelled "Note the customer sees" on the
    card, because QuickBooks prints it on the invoice.
- **Edit a waiting invoice, payment or new customer on the card** in the
  app, on the WP79b-3b path.
  - An invoice keeps its customer, and a payment keeps its invoice. Both are
    read by id. The edit form says "For Oak & Ivy. Wrong customer? Tap
    Reject and ask again."
  - The new item is planned with the same reads and checks, including
    amount ≤ balance and the double-invoice check. It needs its own
    read-back and yes.
  - In this part the item is a text field, matched to the owner's
    QuickBooks items in code. Pick lists come with WP79d-1b-2, which needs
    live options.
- **More unpaid invoices are read.** The unpaid-invoice reads (per
  customer, and for the invoice email) take up to 1,000, QuickBooks' most
  in one read.

**Gaps:**

| Gap | Package | Date |
|---|---|---|
| Picking another invoice or billing address on the invoice email card, with pick lists in the edit form | WP79d-1b-2 (built) | the week of 2026-12-21 |
| More than one line on an invoice | WP79d-1c-2a (built, not proven) | the week of 2026-12-28 |
| One payment across several invoices | WP79d-1c-1 (built) | the week of 2026-12-28 |
| One customer with more than 1,000 unpaid invoices: a payment is looked up among 1,000 of them only (nothing is recorded) | WP79d-1c-1 (built: found by number) | the week of 2026-12-28 |
| An invoice sent from the owner's own mailbox in their words, with the QuickBooks invoice attached (the PDF comes as a short-lived link; our mail send has no attachments yet) | WP79d-1c-3b | the week of 2027-01-11 |
| The owner's message on an existing invoice (the customer sees it; QuickBooks has no private note) | WP79d-1c-3a (built, not proven) | the week of 2027-01-04 |

**Deploy (RoseDen):** there are no new variables.
1. RoseDen confirms which services run the worker and the web.
2. Deploy the worker, then the web straight after. MetaMuse makes no new
   QuickBooks items in between.
3. It is live wherever `quickbooks_records` is already on. Otherwise
   nothing changes.

**Rollback:**
1. Remove `quickbooks_records` from `MWP_COMPOSIO_WRITES`.
2. Before redeploying the previous code, reject any waiting "add
   customer" items, because older code can't read them.
3. Make any added test customer inactive by hand in QuickBooks.

**Proof:** use a QuickBooks sandbox or a test customer, with the switch on.
1. Add a test customer with an email and a phone number. QuickBooks shows
   both on the customer, which confirms `PrimaryEmailAddr {Address}` and
   `PrimaryPhone {FreeFormNumber}`.
2. Ask to add a name that is already in QuickBooks: an active customer, an
   inactive one, and a vendor.
   - The first two are refused before the yes.
   - The vendor is refused by QuickBooks, with the plain line.
3. Ask for an invoice, change its amount on the card, and approve. The new
   read-back says the new amount, and QuickBooks has that amount.
4. Change a waiting payment to more than the balance. It is refused, and
   the original stays.
5. For a customer with more than 100 unpaid invoices, record a payment on
   invoice 101 or later. It is found and recorded.

Until this runs, report WP79d-1b-1 as not proven.

### WP79d-1b-2: another invoice or another address on the invoice email card

The second half of WP79d-1b. It changes the one QuickBooks item that
reaches the customer, so it ships on its own, after WP79d-1b-1.

**Do:**

- **Edit the waiting invoice email** (`quickbooks.send_invoice`) in the app,
  on the WP79b-3b path. The new item is read back on its own and still
  needs the PIN.
  - **Invoice:** a pick list of this customer's unpaid invoices only, "1042
    · $1,200 · due Dec 1", with the help line "Only Oak & Ivy's unpaid
    invoices." The customer is the old invoice's, read fresh, never one the
    form names. Another customer's invoice, or a paid one, is refused, and
    the original stays.
  - **Send to:** the addresses on the customer's record (the invoice's
    billing email, then the customer's own email), or "Another address…".
    A typed address gets the note "Not on Oak & Ivy's record. Check the
    spelling. The invoice goes here after your PIN." It is checked as an
    email ("That doesn't look like an email address.").
- **The pick lists are read fresh when Edit opens.** A new read-only request
  on the existing queue route, `POST /api/queue/<id>/options`, goes through
  to the worker's `/internal/queue/<id>/options`. Nothing is stored.
- **Whether an address is on the record is worked out on the server** from
  a fresh read, never taken from the form.
  - An address on the record keeps the WP79d-1a item shape, so items queued
    before the deploy still run.
  - Only a typed address adds `on_record: false`. Its read-back says "…to
    accounts@…, an address that isn't on Oak & Ivy's record", and the card
    flags it in a "Check" row: "Not on Oak & Ivy's record. Check the
    spelling."
- **A typed address comes only from the owner's own typing in the app.** The
  call and Slack tools have no address argument.
- **Checked again before the claim:**
  - an address on the record must still be on it (the billing email, or
    the customer's own email, read fresh);
  - a typed one is the owner's choice, approved with the PIN, and isn't
    compared.
  - This also applies to items queued before the deploy: one whose
    address is now only the customer's own email (the billing email
    changed) still runs, because the address is still on their record.
- **The invoice must still be on the same customer.** If QuickBooks moved
  it to another customer, Edit offers nothing and changes nothing ("that
  invoice is on Acme Corp in QuickBooks now, not Oak & Ivy. Reject it and
  ask again.").
- **The current invoice is never switched quietly.** If it isn't in the
  fresh list, it stays selected at the top.

| Gap | WP | Date |
|---|---|---|
| The invoice list shows a customer's 50 newest unpaid invoices; an older one can't be picked from it | WP79d-1c-1 (built: by number) | the week of 2026-12-28 |
| After a send to a typed address, offer to save it as the customer's billing email (its own approval) | WP79d-1d-1 (built, dark); the save itself WP79d-1d-2 | the week of 2027-01-04 |

**Deploy (RoseDen):** there are no new variables. Merge after WP79d-1b-1.
1. RoseDen confirms which services run the worker and the web.
2. Deploy the worker first, then the web straight after. MetaMuse makes
   no new invoice-email items in between.
3. It is live wherever `quickbooks` is in `MWP_COMPOSIO_WRITES`, the
   switch the invoice email already uses.

**Rollback:**
1. Remove `quickbooks` from `MWP_COMPOSIO_WRITES`. The invoice email stops
   entirely, and anything waiting is refused before the claim.
2. Before redeploying the previous code, reject any waiting invoice email
   to a typed address. Older code refuses that shape before the claim
   ("can't run"), so nothing would go out, but the card would linger.

**Proof:** use a QuickBooks sandbox or a test customer that has two unpaid
invoices and two addresses.
1. Open Edit on a waiting invoice email. The list shows only that
   customer's unpaid invoices and their addresses.
2. Pick the other invoice and approve with the PIN. QuickBooks shows that
   invoice, not the original, as emailed.
3. Type a test address. The note shows; the read-back says it isn't on
   their record; approve with the PIN. The test inbox receives it.
4. An invoice email queued before the deploy is approved and sent after
   it.

Until this runs, report WP79d-1b-2 as not proven.

### WP79d-1c-1: one payment over several invoices, and invoices found by number

The parts of WP79d-1c that need no new QuickBooks tool. It is stacked on
WP79d-1b-2. It turns no switch on: QuickBooks writes stay exactly as they
are set.

**Do:**

- **One payment over several invoices.** "Juniper paid $350 for 1050 and
  1051" is one payment in QuickBooks with a line per invoice.
  - The money goes oldest due first. Each invoice is paid in full until
    the money runs out, so only the last may be part paid. With no due
    date, the invoice date counts. Ties go by invoice date, then id.
  - Every split is read back: "Recording $350 from Juniper Cafe, paid by
    check on December 12, over 2 invoices, oldest due first: $300 on
    invoice 1050, paying it in full; $50 on invoice 1051, leaving $30
    owed. No card is charged and nothing goes to Juniper Cafe. Record it?"
    With 4 or more, the ones paid in full are named once ("1060, 1061 and
    1062 paid in full, and $50 on invoice 1063, leaving $50 owed"), so a
    call doesn't run on. The card still shows every invoice.
  - With no numbers, it covers them all only when the amount is exactly
    everything the customer owes (10 invoices or fewer). Otherwise it
    asks which, and says more than one is fine.
  - Refused, with nothing recorded:
    - more than the named invoices have left ("Is another invoice part of
      it? Tell me its number, or record the extra $20 in QuickBooks
      yourself.");
    - money that runs out before an invoice the owner named;
    - an invoice that is paid, unknown, or numbered twice in QuickBooks;
    - more than 10 invoices ("One payment can cover up to 10 invoices.
      Tell me the first 10 and what was paid on them, then the rest.");
    - an unpaid invoice with no number among them (two would sound the
      same in the read-back);
    - mixed currencies.
  - It is one QuickBooks payment, so it can't be half recorded. Each line
    and the total come from the same rounded amounts, so QuickBooks keeps
    no unapproved credit. `process_payment` is still always false.
  - **Checked before the claim:** every invoice is read again (same
    customer, same currency, same balance). Any that moved stops it all,
    and the owner hears which.
  - **The card** shows one row per invoice ("Invoice 1050: $300, paid in
    full").
  - **Editing** in the app changes the amount, date or method and splits
    again over the same invoices. Other invoices mean reject and ask
    again.
  - The PIN is needed, as for every payment.
- **Invoices found by number, directly.** A named invoice is read by its
  number for that customer (`DocNumber = … AND CustomerRef = …`), not
  looked for in a list. So a customer with more than 1,000 unpaid
  invoices no longer hides one. Numbers keep the marks QuickBooks allows
  ("2024/15", "A.7"); quotes and backslashes are dropped, so nothing leaves
  the query's quotes. If the exact number isn't found, their unpaid
  invoices are matched ignoring marks, as WP79d-1a did. "1050 1051" is two
  numbers. A customer's unpaid invoices are read newest first
  (`ORDERBY TxnDate DESC`), and with no number and more than 10 unpaid the
  owner is asked for the numbers (no count is claimed).
- **An invoice past the pick list.** The invoice email's Edit form has
  "Another invoice number…", which shows a box. That number is looked up
  among this customer's invoices only, and it must be unpaid.
- **A typed address is for that invoice only.** The card, the read-back
  and the form say "Only this invoice goes there; their record isn't
  changed." The send path never writes the customer record.

**Deploy (RoseDen):** there are no new variables. Merge after WP79d-1b-2.
1. Before planning the proof, RoseDen confirms what `MWP_COMPOSIO_WRITES`
   is set to on the pilot. This change doesn't touch it.
2. Deploy the worker, then the web straight after. Either order fails
   safe: older code refuses a payment over several invoices before the
   claim. MetaMuse checks that its card is only unapprovable in the gap,
   not broken.

**Rollback:**
1. Remove `quickbooks_records` from `MWP_COMPOSIO_WRITES`. That stops
   payments, new invoices and new customers. Remove `quickbooks` too if
   the invoice-number box misbehaves (that stops invoice emails).
2. Before redeploying older code, reject any waiting payment over several
   invoices. Older code would refuse it anyway; this only clears the
   queue.

**Proof:** in MetaMuse's QuickBooks sandbox, with the switches on there
only, never on the pilot.
1. Record one payment over two invoices. QuickBooks shows **one** Payment
   with two linked lines, no unapplied amount, and both balances down by
   the read-back's splits.
2. **Negative:** queue a payment over two invoices, change one balance in
   QuickBooks after the yes, then approve. Nothing is recorded, and both
   balances are unchanged.
3. Edit a waiting split payment's amount in the app. The new card splits
   again as read back.
4. Pick an invoice older than the newest 50 by its number, and email it.
5. Email an invoice to a typed address. It arrives, and the customer's
   record in QuickBooks is unchanged.
6. A payment queued before the deploy still records.
7. A fresh one-invoice payment named by its number records. This is the
   first real run of the new `DocNumber … AND CustomerRef …` read.
8. Open Edit on a waiting invoice email: the list starts with the newest
   unpaid invoice (the new `ORDERBY TxnDate DESC`).

The more-than-1,000-invoices case is proven by tests only (a fake list of
1,000 without the invoice; the read by number still finds it). Until the
proof runs, report WP79d-1c-1 as not proven.

**Gaps:**

| Gap | WP | Date |
|---|---|---|
| More than one line on an invoice (a line list in the edit form, items from QuickBooks) | WP79d-1c-2a (built, not proven) | the week of 2026-12-28 |
| The owner setting each invoice's share of a payment by hand (today: oldest due first) | WP79d-1c-2b | the week of 2027-01-04 |
| A payment above what the invoices owe, kept as credit (today: refused) | WP79d-1c-2b | the week of 2027-01-04 |
| After a send to a typed address, offer "Save this as the customer's billing email in QuickBooks?" (customer, current and proposed email; its own approval; skipping changes nothing) | WP79d-1d-1 (built, dark); the save itself WP79d-1d-2 | the week of 2027-01-04 |
| An invoice sent from the owner's own mailbox, in their words, with the QuickBooks PDF attached | WP79d-1c-3b | the week of 2027-01-11 |
| The owner's message on an existing invoice (sandbox-probed 2026-12-12) | WP79d-1c-3a (built, not proven) | the week of 2027-01-04 |

### WP79d-1c-2a: an invoice with more than one line

WP79d-1c-1 merged in #44; this PR targets unified-main. It turns no
switch on: a new invoice is still
made only where `quickbooks_records` is in `MWP_COMPOSIO_WRITES`, and it
is still made **not sent**.

**Do:**

- **On a call or in Slack.** "Invoice Acme $1,200 for the kitchen consult,
  plus $300 design and $120 materials for tiles" is one invoice with three
  lines. `propose_invoice` takes the first line as before and
  `more_lines`, one "amount | item | what it's for" per extra line, up to
  10 lines in all.
  - Each line's item is matched against the owner's active service
    items, as for one line. If it isn't clear: "Which QuickBooks item for
    line 2, the $300 one: Consulting, Design or Materials?"
  - Refused, with nothing made: a line with no amount ("how much is line
    2?"), a line it can't read ("I didn't catch line 2. Say it as the
    amount, the item, then what it's for."), a discount or minus amount
    ("line 2 has to be more than zero. I can't put a discount or credit on
    an invoice yet."), an item not found, more than 10 lines ("Split it
    into two invoices, or combine some lines.").
- **Every line is read back,** then the total: "Invoice for Acme Builders,
  3 lines: Consulting, $1,200, for the kitchen consult; Design, $300;
  Materials, $120, for tiles. $1,620 plus any tax QuickBooks adds, due
  December 31." The card shows a row per line and a Total row.
- **One line keeps the old shape** exactly, so items queued before the
  deploy still run, and the second-invoice check (same customer, same
  total, made after the read-back) works on the total.
- **Editing in the app** shows the invoice as a list of lines: Product or
  service (picked from QuickBooks, read fresh), Amount before tax, What
  it's for, Remove, and "Add a line" (up to 10). Lines are sent with the
  item's QuickBooks id; an item no longer active is refused ("the item on
  line 1 isn't active in QuickBooks any more. Pick another."). The same
  lines written another way change nothing. A page loaded before the
  deploy can't fold a several-line invoice into one line: it hears "this
  page is out of date. Reload it to change this invoice. Nothing was
  changed." Each line has its own screen-reader name ("Line 2, Amount
  before tax"), the running total before tax shows under the lines, and
  a missing piece names its line ("Line 2 needs an amount.").
- **On the phone,** the yes only counts if the read-back named each
  line's item and amount together, so a swapped split with the same total
  is never accepted.
- **In QuickBooks** it is one `QUICKBOOKS_CREATE_INVOICE` call with one
  `SalesItemLineDetail` line per line. Tax is still QuickBooks' own.
- **Checked exactly before it runs:** 2 to 10 lines, each with exactly an
  item id, an item name, an amount and a description; amounts to the cent
  and adding up to the total. Any other shape never runs.

**Deploy (RoseDen):** there are no new variables.
1. RoseDen confirms what `MWP_COMPOSIO_WRITES` is set to on the pilot and
   on MetaMuse's sandbox, before and after the deploy. This change
   doesn't touch it.
2. Deploy the worker, then the web straight after. The worker does all
   the planning, editing, item lists, Slack and execution; the web only
   serves the page and passes calls through. Either order fails safe:
   - Worker first: an old page posts one line's fields, and the new
     worker answers "this page is out of date".
   - Web first: the new page posts `lines`, and the old worker refuses
     the change. An old worker also refuses a payload with `lines`
     before any claim, so it never runs half of one.

**Rollback:**
1. Find several-line invoices that are waiting or approved: their cards
   show "Line 1", "Line 2" rows. On the worker, once per owner config, run
   `review_queue.py list --type quickbooks.create_invoice --state
   requested` and again with `--state approved` (the list shows no
   payload), then `review_queue.py preview --action-id <id>` on each and
   look for `"lines"`.
2. Reject them with the card's Reject button, or `review_queue.py
   dismiss`. Older code would refuse them anyway (an approved one would
   never be claimed and would stay approved); this clears the queue so
   the owner isn't left with cards that can't run.
3. Redeploy the older worker and web. One-line invoices run as before.
4. To stop new invoices entirely, remove `quickbooks_records` from
   `MWP_COMPOSIO_WRITES`. Where it is already off, this step does nothing:
   no invoice was being made there.

**Proof:** MetaMuse runs and records it in the QuickBooks sandbox company
connected through Composio (connected 2026-12-12, the same one WP79d-1c-3
uses), with the switch on there only, never on the pilot.
1. On a call, propose a three-line invoice. The phone read-back and the
   app card name the same lines and total.
2. Approve it in the app. The call no longer offers it (a yes on one
   channel clears it on the other).
3. QuickBooks shows **one** invoice with three lines, their items,
   amounts and descriptions, the total as read back plus QuickBooks' tax.
   Its email status in QuickBooks is **not sent** (checked in QuickBooks,
   not on the card).
4. Propose the same invoice in Slack; it reads back the same lines.
5. Edit a waiting three-line invoice in the app: remove a line, change an
   item, add a line. The new card matches, and approving it makes that
   invoice.
6. **Negative:** post an edit from a page loaded before the deploy to a
   several-line invoice. It is refused, and the card is unchanged.
7. A one-line invoice queued before the deploy is edited with the old
   fields and still makes its invoice.
8. The full suite delta is in the PR.

Until the proof runs, report WP79d-1c-2a as not proven.

**Gaps:**

| Gap | WP | Date |
|---|---|---|
| The owner setting each invoice's share of a payment by hand (today: oldest due first) | WP79d-1c-2b | the week of 2027-01-04 |
| A payment above what the invoices owe, kept as credit (today: refused) | WP79d-1c-2b | the week of 2027-01-04 |
| Quantity times rate on a line, a tax code per line, and discounts (today: one amount per line, QuickBooks' own tax) | WP79d-1c-4 | the week of 2027-01-11 |
| More than 10 lines on one invoice (today: refused, nothing made) | WP79d-1c-4 | the week of 2027-01-11 |
| After a send to a typed address, offer "Save this as the customer's billing email in QuickBooks?" | WP79d-1d-1 (built, dark); the save itself WP79d-1d-2 | the week of 2027-01-04 |
| An invoice sent from the owner's own mailbox with the QuickBooks PDF | WP79d-1c-3b | the week of 2027-01-11 |
| The owner's message on an existing invoice | WP79d-1c-3a (built, not proven) | the week of 2027-01-04 |

### WP79d-1d-1: offer to save a typed invoice address as the customer's billing email

The owner's decision (2026-12-12): after a successful send to an address
they typed, offer "Save this as the customer's billing email in
QuickBooks?", showing the customer name, current email and proposed email.
It needs a separate approval. Skipped, the customer record is unchanged.

Split by the program manager. Composio's QuickBooks toolkit (pinned
`20261207_00`) documents **no tool that changes a customer** (only create,
read and query). So:

- **WP79d-1d-1 (this):** the offer, the item, its card and read-back, and
  the check before the claim. **Dark:** the type has no entry in the
  table of Composio tools, so it is never offered, proposed or run,
  whatever `MWP_COMPOSIO_WRITES` says. Nothing in production changes.
- **WP79d-1d-2 (the week of 2027-01-04):** the save itself, once
  RoseDen's probe run names the exact QuickBooks tool and its shape (a
  customer tool in a newer toolkit, the batch tool, or Composio's proxy to
  QuickBooks' own customer update, which must be `sparse: true` with the
  SyncToken so no other field is wiped). If none works, 1d-2 goes on hold
  as a gap with a new date. No shape is guessed.

  **Probe result (RoseDen, 2026-12-12):** no customer update tool in the
  pinned toolkit (124 tools) or the newest (132). The proxy answered 404 on
  a customer read, both path forms. The batch tool
  (`QUICKBOOKS_EXECUTE_BATCH_OPERATION`) takes a `Customer` object with
  `operation: "update"`, so 1d-2 uses one batch item:
  `{"bId": "...", "operation": "update", "Customer": {"Id", "SyncToken",
  "sparse": true, "PrimaryEmailAddr": {"Address"}}}`. Its response puts
  either `Customer` or a `Fault` per item, so a fault is read as "not
  saved". The sandbox run in 1d-2's proof confirms this before it is
  switched on.

**Do in WP79d-1d-2:**

- Add `BILLING_EMAIL` to the tools table with the batch tool, and remove
  the `call` clause that refuses `BILLING_EMAIL` (`NotAttempted`) on
  purpose, with a test that it runs only after the yes and PIN.
- Read the customer before offering, and don't offer when the address is
  already theirs.
- Add the `quickbooks_customers` switch and the deploy and rollback steps
  for it.
- After a failed save (final, may have landed): the card says to check the
  customer in QuickBooks; asking again re-reads the customer, so a save
  that did land is refused as "already their email" and nothing is
  queued twice.

**Do (built in 1d-1):**

- **The offer.** Only after an invoice email to a typed address
  (`on_record: false`) went out. Said once, in words, at the end of the
  "Sent." line: "Save accounts@example.com as Juniper Cafe's billing email
  in QuickBooks? That needs its own yes. If not, their record stays as it
  is." Nothing is queued unasked.
  - **In the app,** the sent card stays with **Save as billing email**
    and **Not now**. The button only queues the item; a new card waits for
    its own approval.
  - **On a call or in Slack,** `propose_billing_email(action_id)` takes only
    the sent invoice email's id, never an address. A no, or moving on,
    queues nothing and isn't asked again.
  - Offered once per send, and not if a save from that send is waiting
    or done. A rejected one may be asked for again. If the address is
    already the customer's email, asking is refused and nothing is
    queued ("... is already Juniper Cafe's email in QuickBooks. Nothing to
    change."); 1d-2 reads the customer before offering, so that offer is
    never made.
  - Refused, nothing queued, if the invoice now belongs to another
    customer, or QuickBooks was reconnected since the send.
- **The item** (`quickbooks.customer_email`, high risk: the PIN). Read
  back: "Change Juniper Cafe's billing email in QuickBooks from
  owner@example.com to accounts@example.com? New invoices, statements and
  receipts go there; old invoices keep theirs. Nothing is sent. Change
  it?" It replaces the customer's one main email (owner's call,
  2026-12-12: replace, not add). With no email today:
  "Add accounts@example.com as Juniper Cafe's billing email in
  QuickBooks? They have none today. ... Add it?" The card shows Customer,
  Current email, New email, Applies to, and Sent to customer: No, and
  says how to undo it. Nothing on it is editable.
- **What it changes (1d-2):** the customer's `PrimaryEmailAddr`, the email
  QuickBooks puts on their new invoices. Invoices already made keep their
  own billing email, so an invoice email queued with the old address
  still matches its invoice.
- **Checked before the claim:** the customer is read again; the same
  version (SyncToken) and the same current email, or it stops: "Juniper
  Cafe changed in QuickBooks since I read this back. Ask me again."
  Until 1d-2, the check refuses first, with "Changing QuickBooks customers
  isn't on yet. Nothing was changed."
- **Registered** as a write in the guardrail's allowlist and its
  destructive list (it overwrites a value), high risk, and final on
  failure (a failed save may have landed).
- **The offer never fails a send.** If checking for the offer errors, the
  invoice email still reports as sent, with no offer.

**Deploy (RoseDen):** no new variables. No switch is added or changed;
`quickbooks_customers` stays absent everywhere.
1. Merge after PR #45 (both change `composio_writes.py`).
2. Deploy the worker, then the web. Both carry the new `save_email`
   route; neither can reach it while the type has no tool. Either order
   is safe: the web's route answers through the worker, which refuses.
3. MetaMuse confirms `MWP_COMPOSIO_WRITES` on the pilot is unchanged.

**Rollback:** revert the commit and redeploy the worker and web. No item of
this type can exist (it can't be proposed), so the queue needs nothing.

**Proof:** 1d-1 is dark, so its proof is the tests and the suite delta.
The outcome is proven in 1d-2, in the QuickBooks sandbox connected through
Composio, recorded by MetaMuse:
1. Send an invoice to a typed address; approve the offer with the PIN.
   QuickBooks shows the customer's email as the new address, and every
   other customer field unchanged (before/after JSON).
2. A second invoice email to that customer lists the new address as on
   the record.
3. A skipped offer leaves the customer record byte-identical.

**Gaps:**

| Gap | WP | Date |
|---|---|---|
| The save itself (no customer update tool; 1d-2 uses the batch tool, proven in the sandbox first) | WP79d-1d-2 | the week of 2027-01-04 |
| Changing any other customer field (phone, address, name) | WP79d-1d-3 | the week of 2027-01-18 |

### WP79d-1c-3a: the owner's message on an existing QuickBooks invoice

RoseDen's sandbox probe (2026-12-12, QuickBooks through Composio, toolkit
`20261207_00`) lifted the block on WP79d-1c-3:

- `QUICKBOOKS_UPDATE_SPARSE_INVOICE` with `{invoice: {Id, SyncToken,
  sparse: true, CustomerMemo: {value}}}` set the message, moved the
  SyncToken, and changed nothing else. Nothing was emailed.
- `QUICKBOOKS_GET_INVOICE_PDF` returns a short-lived download link, not
  the file.
- QuickBooks invoices carry **no private note**, only the message to the
  customer. So "the owner's note on an invoice" is a message the customer
  sees.

Split by the program manager:

- **WP79d-1c-3a (this package):** the owner's message on an invoice.
- **WP79d-1c-3b (the week of 2027-01-11):** the invoice sent from the
  owner's own Gmail, in their words, with the QuickBooks PDF attached. It
  needs attachment support in the mail send, an outside download, and its
  own approval checks.

**Do (built):**

- **Proposing it.** `propose_invoice_message(customer, message,
  invoice_number)` works on a call, in Slack, and in the app's queue. It
  finds one unpaid invoice the way the invoice email does (the number is
  needed if there are several). Then it reads that invoice fresh: its
  version (SyncToken), the message on it now, and whether it was already
  emailed.
- **What is refused, with nothing queued:**
  - an empty message;
  - a message over 1,000 characters (QuickBooks' limit);
  - a paid invoice (Balance 0);
  - the same message as the one already there.
- **The item** (`quickbooks.invoice_message`, high risk: the PIN, because
  the customer sees it). The read-back speaks the whole message:

  > Invoice 1050 for Juniper Cafe. Juniper Cafe will see this message on
  > it: "…". It replaces: "…". They already got this invoice by email, so
  > they can see the change from their link right away. I won't email
  > them. Put it on?

  Not yet emailed, it ends: "They'll see it when the invoice is sent. I
  won't email them now. Put it on?" The old message is read aloud only
  if it is 120 characters or less ("It replaces the message on it now."
  otherwise); the whole of it is on the card. The new message is always
  read in full. The card shows Invoice, New message, Current message, Who
  sees it, and Sends an email: No. Nothing on it is editable: reject and
  ask again. Line breaks in both messages are kept, so an old message
  goes back as it was.
- **Checked before the claim:** the invoice is read again. It must be
  unpaid, with the same SyncToken and the same message as at the
  read-back, or it stops:
  - "Invoice 1050 changed in QuickBooks since I read this back. Ask me
    again."
  - "Invoice 1050 is paid now, so I left it as it is."
- **The call** is sparse, with the version read back, and sets only
  `CustomerMemo`. QuickBooks itself refuses it if the invoice moved.
- **Undo** is a new item with its own yes: "put the old message back" (the
  old message is on the card). It is not automatic, and the customer may
  already have seen the new one; the undo line says so. With no old
  message, the owner removes it in QuickBooks.
- **The probe** writes only to an invoice whose link is on
  `developer.intuit.com` (a sandbox company), whatever flags are typed.
- **Registered** as high risk, in the guardrail's write and destructive
  lists (it overwrites a value), and final on failure: a save that may
  have landed is never retried, and the owner is told to check the
  invoice.
- **Its own switch:** `quickbooks_messages` in `MWP_COMPOSIO_WRITES`, on top
  of `quickbooks`. `quickbooks_records` does not turn it on.
- **Not paired with the invoice email.** No "message first?" offer before
  an invoice email. If both were queued, the email could run first,
  without the message. The pairing is a gap below.

**Deploy (RoseDen):** no new variables.
1. Merge after PR #46 (both change the registration lists; rebase this
   branch on `unified-main` once #46 is in).
2. Deploy the worker, then the web. The switch is off, so nothing changes.
3. MetaMuse confirms that `MWP_COMPOSIO_WRITES` on the pilot has no
   `quickbooks_messages`, and that nothing in the pilot changed.
4. To turn it on, add `quickbooks_messages` to `MWP_COMPOSIO_WRITES` on the
   worker and the web.

**Rollback:** take `quickbooks_messages` out of `MWP_COMPOSIO_WRITES`. No
redeploy is needed, and anything waiting is refused before the claim. To
remove the code, also reject any waiting `quickbooks.invoice_message` items,
then revert and redeploy.

**Proof** (on Railway, with the switch on and the QuickBooks sandbox
connected through Composio; MetaMuse records it and says which QuickBooks
company it ran on):
1. On a call, ask for a message on invoice N. Hear the full read-back,
   approve with the PIN. QuickBooks shows the message on the invoice. In
   the before/after JSON, only `CustomerMemo`, `SyncToken` (+1) and
   `MetaData.LastUpdatedTime` change, and `EmailStatus` is the same. The
   audit log has the row.
2. Ask again with different words, approve, then ask to put the old
   message back and approve that too. The first message is back.
3. Queue a message, then edit that invoice in QuickBooks before approving.
   It is refused before the claim and nothing changes.
4. Before claiming that an empty message clears it: in the sandbox, check
   that a sparse update with an empty `CustomerMemo` clears the message.
   Until then, removing a message is done in QuickBooks.

Until the proof runs, report WP79d-1c-3a as built, not proven.

**Gaps:**

| Gap | WP | Date |
|---|---|---|
| The invoice from the owner's own Gmail, in their words, with the QuickBooks PDF attached | WP79d-1c-3b | the week of 2027-01-11 |
| From Outlook, with the PDF attached | WP73, then WP79d-1c-3b | the week of 2027-01-18 |
| "Want a message from you on the invoice first?" before an invoice email, with the email checking the message it was approved with | WP79d-1c-3b | the week of 2027-01-11 |
| Removing a message by asking (empty message), once the sandbox proves it | WP79d-1c-4 | the week of 2027-01-11 |
| A message on a paid invoice, such as a thank-you (today: refused) | WP79d-1c-4 | the week of 2027-01-11 |
| Editing the message on the waiting card in the app (today: reject and ask again) | WP79d-1c-4 | the week of 2027-01-11 |
| The owner's own on/off for each kind of change, in Settings → Connected apps (today: an operator switch, `MWP_COMPOSIO_WRITES`; it stays only as a ceiling) | WP79g-1 (engine, dark), WP79g-2 (the card) | the week of 2026-12-21 |
| Turning a kind of change on or off on a call or in Slack ("turn off QuickBooks messages") | WP79g-2 | the week of 2026-12-21 |

### WP79g-1: the owner's own on/off for each kind of change (engine, the week of 2026-12-14)

The CEO's principle (2026-12-13): capability belongs to the owner. Once a
kind of change passes WorkPal's check, turning it on is the owner's switch
in their own Settings, not an operator variable. The one control that
stays is the owner's yes on each change.

Split by the program manager:

- **WP79g-1 (this package, dark):** the owner layer, the worker and web
  routes, the audit, and the one-off migration.
- **WP79g-2:** the Settings card. It follows once 79g-1 is merged and the
  layer is on.

**Do (built):**

- **Two layers.**
  - `MWP_COMPOSIO_WRITES` stays as WorkPal's ceiling: the kinds that are
    built and checked here, and the emergency stop. Changing it on Railway
    needs a restart.
  - The owner's choice, per business, is stored in
    `connected-apps/switches.json` under the business's own workspace root.
    It has a version and is written atomically (0600).
  - A kind is offered only when both say yes.
- **The kinds** are the ceiling's own names, grouped by app:
  - QuickBooks: `quickbooks` (email invoices), `quickbooks_records` (new
    invoices and payments), `quickbooks_messages` (the owner's message on
    an invoice), `quickbooks_customers` (customer emails);
  - HubSpot: `hubspot` (deal changes), `hubspot_records` (new notes,
    tasks, contacts, deals);
  - Outlook: `outlook` (email drafts).

  The owner's switches are independent: turning the invoice email off
  never turns new invoices off.
- **Defaults (product manager):**
  - A kind the ceiling allows starts **on**, because each change still
    needs the owner's yes.
  - No PIN to turn a kind on or off.
  - An unreadable file counts as everything off, so a damaged file never
    turns on what the owner turned off.
- **Switched off:**
  - it is not offered;
  - it is left out of the call and Slack prompts;
  - asking for it gets: "You switched that off in Settings, so I won't do
    it. To turn it back on, open the app and go to Settings, then Connected
    apps.";
  - an item already approved is refused before the claim ("Nothing was
    changed. You switched this off in Settings after you approved it.");
  - the worker cancels that business's items of that kind still waiting
    for a decision ("Cancelled: you switched this off in Settings.").
  - An item proposed at the same moment the owner switches off can still be
    queued. Its read-back and yes are still needed, and the check refuses
    it before the claim. If the owner turns the kind back on before it
    expires, an item they approved can then run.
- **Routes.**
  - The worker has a `switch` step on `/internal/composio-apps/<step>`.
    The business comes from the registry, and the step works even with the
    apps switch off, because turning off must always be possible.
  - Turning on a kind the ceiling doesn't allow is refused (`not_ready`, or
    `paused` during WorkPal's emergency stop), so a later change on Railway
    never switches it on without the owner choosing again.
  - The web has `POST /api/apps/switch {kind, on}`. The business and the
    owner id always come from the signed-in session, never the request.
  - `GET /api/apps/connections` passes each kind's state: `on`, `off`,
    `not_ready` (with the week it is due) or `paused` (WorkPal's emergency
    stop; the owner's choice is kept).
- **Dates in the code.** `NOT_READY_UNTIL` in `shared/scripts/app_switches.py`
  holds the week each unready kind is due (`quickbooks_messages` and
  `quickbooks_customers`: 2027-01-04). Update it whenever WP79d-1c-3a's
  proof or WP79d-1d-2 moves.
- **Audit.** Each change is one line in `.audit/app-switches.log` under the
  business's root: the owner's id (never an email), the kind, on or off,
  before, and when.
- **Migration.** `python shared/scripts/app_switches.py migrate --registry
  "$MWP_BUSINESS_REGISTRY" --root "$MWP_WORKSPACE_DIR" [--dry-run]`.
  - For each business with a connected app, it records "on" (marked
    migrated) for each kind the ceiling allows today.
  - Choices already stored are kept.
  - It runs once only; a second run writes nothing.
  - It prints business ids and kind names only.
  - Run it in the worker service's own shell on Railway: it reads that
    process's `MWP_COMPOSIO_WRITES`. Run it before the flag is set (its lock
    covers one process).

**Flag:** `MWP_COMPOSIO_OWNER_SWITCHES=1`, on **every** service that runs
worker code: the LiveKit agent, Slack chat and the workspace API. Set on one
and not another, the call and the app would disagree about what is off.
Unset, the ceiling alone decides, exactly as today, and the `switch` step
answers 404. It is set only with WP79g-2 (product manager): before the
Settings card exists, the call's line would send owners to a page with no
switch on it.

**Deploy (RoseDen):**
1. Merge PR #47 first. This branch is stacked on it; it is rebased onto
   `unified-main` once #47 is in. Do not merge it before #47.
2. Merge, with the flag unset everywhere. Deploy the worker, then the web.
   Nothing changes.
3. RoseDen confirms:
   - which kinds `MWP_COMPOSIO_WRITES` names on the worker;
   - whether the LiveKit agent, Slack chat and the workspace API are one
     Railway service or several, and that they read the same volume.
4. In the worker's Railway shell, run the migration with `--dry-run`,
   check the list, then run it without `--dry-run`.
5. The flag is **not** set in this package. With WP79g-2's web card
   deployed: set `MWP_COMPOSIO_OWNER_SWITCHES=1` on every service from
   step 3 and restart them. MetaMuse confirms that `status` shows the same
   kinds on as before.

**Rollback:**
- Before the flag is set: nothing to undo.
- After: unset the flag on every service and restart. The ceiling alone
  decides again. Any kind an owner switched off can be offered again (each
  change still needs their yes). To keep a kind off during a rollback, take
  it out of `MWP_COMPOSIO_WRITES`.
- To remove the code, revert the merge and redeploy the worker and the web.
  The switches files and the audit log can stay; they are harmless.

**Proof** (on the pilot, after WP79g-2 sets the flag, with a kind
`MWP_COMPOSIO_WRITES` names today, such as `quickbooks` (invoice email) or
`hubspot` (deal changes); MetaMuse records it):
1. Queue one item of that kind and approve a second.
2. Switch the kind off (the card in WP79g-2, or the route). The waiting item
   shows as cancelled in the web queue and on the phone queue. Running the
   approved item is refused with the Settings line, and nothing changes in
   the app. The audit line has the `own_` id.
3. On the next call, asking for it gets the Settings line, and the call
   doesn't offer it.
4. Switch it back on. One change the owner approves runs.
5. `status` before and after shows every other kind unchanged.

Until the proof runs, report WP79g-1 as built, not proven.

**Gaps:**

| Gap | WP | Date |
|---|---|---|
| The owner's own on/off in use (today: built, dark; the flag is set with the card) | WP79g-2 | the week of 2026-12-21 |
| The Settings card: "What WorkPal can change", one switch per kind, "2 of 4 on" per app, "Not ready yet. Coming the week of …", "Paused by WorkPal…", and a confirm before turning off when something is waiting | WP79g-2 (built) | the week of 2026-12-21 |
| Turning a kind on or off on a call or in Slack ("turn off QuickBooks messages"); until then the call says where in Settings | WP79g-3a | the week of 2026-12-28 |
| A lock that also covers a second process | WP79g-2 (built) | the week of 2026-12-21 |
| A standing yes for recurring work: one yes per run, covering only the drafts read back by name and amount; never a yes for a future run | WP79e-1 (built: the batch yes in the app); on a call WP79e-1b-2 (built, not proven; see below) | live after PRs #50, #53 and #59 merge |

### WP79g-2: the owner's switch card in Settings (the week of 2026-12-21)

Stacked on PR #48 (WP79g-1), which is stacked on PR #47. Merge in order:
#47, then #48, then this, rebasing onto `unified-main` after each.

Split by the program manager: switching a kind by call or in Slack is
WP79g-3, so the card and the flag don't wait on it.

**Do (built):**

- **The card.** Settings → Connected apps, under each connected app's
  Disconnect row: "What WorkPal can change", "Each change still waits for
  your yes.", "2 of 4 on", then one row per kind with its label, one line,
  and a switch. The labels and lines are the product manager's (WP79g).
  - The count is of the kinds the owner can switch now, then what is
    locked: "1 of 2 on · 2 not ready yet" (and "· 1 paused"). The Apps
    dialog uses the same words.
  - Not ready: the switch is locked, with "Not ready yet. Coming the week
    of Jan 4." (from `NOT_READY_UNTIL`).
  - Paused: the switch shows the owner's saved choice, locked, with "Paused
    by WorkPal while we fix a problem. It comes back on when we're done." (or
    "It stays off when we're done.").
  - Shown only when the worker sends each kind's state, so it stays hidden
    until the flag is on.
- **Turning off.**
  - Nothing waiting: it just turns off, with no confirm, because one tap
    turns it back on.
  - Before turning off, the page asks the worker for the count again
    (something may have been queued since it loaded).
  - Something waiting: one inline confirm, because the cancellations can't
    be undone: 'Turn off "{label}"? 1 waiting change will be cancelled.'
    ("changes" for more), with "Turn off" / "Keep on" (Esc keeps it on). If
    the count can't be read: 'Turn off "{label}"? Anything waiting will be
    cancelled.'
  - After: "Turned off: {label}." or "Turned off: {label}. 2 waiting changes
    cancelled." The count is what the worker actually cancelled. If a cancel
    failed: "Some still show as waiting. None of them will run while this
    is off." If the list couldn't be read: "If anything of that kind is
    still waiting, it won't run while this is off." (WP79g-3a wording; the
    check before the claim refuses them.)
- **Turning on:** "Turned on: {label}. Each change still waits for your
  yes." No confirm and no PIN: turning on changes nothing outside WorkPal.
- **Saving:** the knob moves at once and the switch is busy until the
  worker answers.
- **Save refused** (the worker said no): "Couldn't save. Nothing changed.
  Try again." **No answer:** "That may not have saved. The switch shows
  where it is now." Either way the page reloads what the worker has, and
  the line also shows under the row that was touched.
- **The Apps page dialog** gets one line, not a second card: "What WorkPal
  can change: 2 of 4 on · Change in Settings", under the list. The link opens
  Settings at that app's switches. One place to change it, so the two can
  never disagree.
- **Waiting counts.** The worker's status step counts each kind's items
  still waiting for a decision, from that business's `state.db`, once per
  status call. Nothing is written during the status read.
- **The lock.** Every read-change-write of the switches file holds a thread
  lock and a lock file (`switches.json.lock`; `flock` on Linux, `msvcrt` on
  Windows), so processes that share the volume never lose each other's
  writes: the worker and the migration run in its shell; the voice process
  only if it mounts the same volume (RoseDen confirms, before WP79g-3 writes
  from calls). Tested with seven real processes.
- **Accessibility (UI designer):** `button role="switch"` with
  `aria-checked`; locked rows use `aria-disabled` and stay focusable so the
  reason is read out; a 44px tap area; the heading names the app for screen
  readers; focus returns to the switch after a save. The 44px tap area is
  on every `.mwp-switch`, so the Routines and Skills switches get it too.

**Flag:** this package sets `MWP_COMPOSIO_OWNER_SWITCHES=1`, on every service
that runs worker code (see WP79g-1).

**Deploy (RoseDen):**
1. #47 and #48 are merged and deployed with the flag unset, and WP79g-1's
   migration has run (WP79g-1 deploy steps 1–4).
2. Merge this, still with the flag unset. Deploy the worker, then the web.
   The card stays hidden. Nothing changes.
3. Set `MWP_COMPOSIO_OWNER_SWITCHES=1` on every service RoseDen listed in
   WP79g-1 step 3, in one change, and restart them all. MetaMuse confirms
   that `status` shows the same kinds on as before.

**Rollback:**
- Unset the flag everywhere and restart. The card hides and the ceiling
  decides alone again. Kinds the owner turned off can then be offered again
  (each still needs their yes). To keep one off, take it out of
  `MWP_COMPOSIO_WRITES`.
- To remove the code, revert the merge and redeploy the worker and the web.

**Proof** (MetaMuse, on the pilot, through the card; it is also WP79g-1's
proof):
1. Before and after the flag, `status` shows the same kinds on.
2. With one waiting and one approved item of a kind `MWP_COMPOSIO_WRITES`
   names today (such as `quickbooks` or `hubspot`): turning it off asks
   "Turn off {label}? 1 waiting will be cancelled.", then says "{label}
   off. 1 waiting cancelled."
3. The item shows cancelled in the web queue and the phone queue. Running
   the approved item is refused with the Settings line, and nothing changes
   in the app. The audit line has the `own_` id.
4. On the next call it isn't offered.
5. Turned back on, one change the owner approves runs.
6. The QuickBooks rows show "Not ready yet" for messages and customer
   emails, with the week.

Until the proof runs, report WP79g-2 as built, not proven.

**Gaps:**

| Gap | WP | Date |
|---|---|---|
| Turning a kind on or off on a call or in Slack (on: just done; off with something waiting: one yes first) | WP79g-3a (built, dark) | the week of 2026-12-28 |
| A "New" tag for 7 days on a kind that just became available, from a stamp the worker records at startup (today: no tag, never a guess) | WP79g-3b | the week of 2026-12-28 |
| Listing the waiting items in the confirm, not only their number | WP79g-3b | the week of 2026-12-28 |
| The Settings Disconnect confirm inline, like the switch's (today: the browser's confirm box) | WP79g-3c (from `unified-main`, not stacked) | the week of 2026-12-28 |

### WP79g-3a: switching a kind on or off on a call or in Slack (the week of 2026-12-28)

Stacked on PR #49 (WP79g-2), then #48 and #47. Split by the program manager
into three: **3a** (this: calls and Slack), **3b** (the "New" tag and the
list of waiting items, both in status and the card), **3c** (the inline
Disconnect confirm, web only, from `unified-main`).

**Do (built):**

- **The tools.** `switch_app_change(app, change, on)` and
  `apply_app_switch()`, on calls and in Slack. The owner says "turn off
  QuickBooks messages" or types it. `on` must be a real true or false (or
  the text "true"/"false"); anything else asks "Do you want it on or off?"
  and switches nothing.
- **Spoken names** (product manager): each kind has a name that works
  mid-sentence and names the app, for example "your note on QuickBooks
  invoices" or "HubSpot deal changes" (`app_switches.SPOKEN`). The app
  keeps its card labels.
- **Replies (product manager):**
  - **On:** done at once: "Done. I've turned on {spoken}. I'll still ask
    before each one." It only widens what WorkPal may suggest.
  - **Off, nothing waiting:** done at once: "Done. I've turned off
    {spoken}. Nothing was waiting."
  - **Off, something waiting:** the cancellations can't be undone, so it
    asks once: "Turning off {spoken} cancels {n} waiting changes. Turn it
    off?" ("1 waiting change" for one; "anything of that kind that's
    waiting" when the count can't be read). After the yes: "I cancelled the
    one waiting change." / "I cancelled {n} waiting changes."
  - "That's already on." / "That's already off."; "I can't turn on {spoken}
    yet. It's due the week of January 4."; "WorkPal has paused {spoken} for
    now. I've kept your setting for when it's back."; "Which one? I can
    switch {listed}." (kinds not ready are left out).
  - If the waiting list can't be read: "If anything of that kind is still
    waiting, it won't run while this is off." If some cancels fail: "Some
    still show as waiting. None of them will run while this is off." The
    Settings card uses the same two lines.
  - An unverified caller can switch nothing.
- **The yes (code review and program manager).** `apply_app_switch` acts
  only on the owner's own clear yes heard after the question, within ten
  minutes (the brief-question rule).
  - On a call, the question counts as asked only once it has finished
    playing: the session's own record of the turn, uninterrupted, with
    "Turn it off?" in it. A yes said over the question doesn't count (the
    WP22 read-back rule).
  - A yes heard before the question, or on the other channel, doesn't
    count. In Slack, a switch and an apply in the same message are
    refused; a test drives the real Slack message path.
  - A clear no drops the question, and so does a new switch question, so
    a later yes to something else never turns it off.
  - The yes acts only on the very question it was checked against: the
    claim renames the file first, then checks it is that question.
- **The question is kept on disk**, one file per channel
  (`connected-apps/switch-hold.call.json` and `switch-hold.slack.json`),
  because Slack builds fresh state for every message. A Slack question
  never replaces a call's.
- **One path.** The app, calls and Slack all save through
  `composio_writes.switch_kind`: the ceiling check, the owner's choice,
  then cancelling waiting items of that kind. A cancelled item now says
  "Cancelled: you switched this kind of change off." ("… on a call." / "…
  in Slack."), not "in Settings".
- **Slack rule (product manager, signed off).** Slack never approves or
  sends. It may cancel waiting items only by switching a kind off, after
  the owner's typed yes to that question. The Slack allowlist comment and
  the WP70a test say so.
- **Audit.** A call or Slack switch is recorded with `actor` and `via` set
  to "call" or "slack". It never records a phone number or Slack user id,
  and never an owner id copied from the web. The log already lives under
  each business's root, so it carries no business id.
- **Prompt.** One line on calls and in Slack, only while the flag is on. In
  Slack, the owner's typed yes to that question is enough: switching is
  not an approval.

**Flag:** `MWP_SWITCH_BY_VOICE=1` on the LiveKit agent and Slack chat (with
`MWP_COMPOSIO_OWNER_SWITCHES=1`). Unset, the tools answer "I can't switch
that here yet. You can do it in the WorkPal app: Settings, then Connected
apps."
and the prompt doesn't mention them.

**Deploy (RoseDen):**
1. #47, #48 and #49 are merged, and WP79g-2's step 3 is done (the owner
   layer is on).
2. Merge this with `MWP_SWITCH_BY_VOICE` unset. Deploy the worker. The
   web switch route now saves through the shared path (behind WP79g-2's
   flag): MetaMuse switches one kind off and on in the web once.
3. RoseDen confirms that the LiveKit agent and Slack chat share the
   worker's volume (the switches file and `state.db`), and that their
   `MWP_COMPOSIO_WRITES` is the same as the worker's.
4. Set `MWP_SWITCH_BY_VOICE=1` on them and restart.

**Rollback:** unset `MWP_SWITCH_BY_VOICE` and restart. To remove the code,
revert the merge and redeploy.

**Proof** (MetaMuse, on the pilot, with a kind `MWP_COMPOSIO_WRITES` names
today and one item waiting):
1. On a call, asking to turn off that kind gets the cancel question.
   After the owner's yes, the card shows Off, the item shows cancelled in
   the web and phone queues with "… on a call.", and the audit line has
   `via: call`.
2. In Slack, "turn it back on" turns it on, and the card shows On. Then
   "turn it off" and "yes" as two messages: the question survives between
   them. After the Slack switch, the web card shows the change without a
   restart (this proves the shared volume), and the audit line has
   `via: slack` with no Slack user id.
3. A yes from before the question is refused, and an unverified number is
   refused.

Until then, report WP79g-3a as built, not proven.

**Gaps:**

| Gap | WP | Date |
|---|---|---|
| The "New" tag and the list of waiting items in the card's confirm | WP79g-3b | the week of 2026-12-28 |
| The Settings Disconnect confirm inline | WP79g-3c | the week of 2026-12-28 |

### WP79e-1: routines, starting with a standing invoice chase (the week of 2026-12-21)

Based on `unified-main`, not stacked on the WP79g PRs. Off unless
`MWP_ROUTINES=1` on the worker and the web service.

**What the owner gets.** On the Everyday jobs page, "Your routines"
replaces the sample "Invoice chasing" switch, which did nothing. The
owner picks how often (daily, weekdays, weekly on chosen days, or monthly
on day 1 to 28) and a time (15-minute steps, in the business's time
zone), taps Review, reads the worker's read-back, and taps Set it up:

> Every Monday at 9 in the morning, I'll find unpaid invoices and draft a
> reminder for each. Nothing goes out until you say yes. Set that up?
> Done. First run Monday the 21st.

Each row reads "Chase unpaid invoices · Mondays, 9:00 AM · Next: Mon Dec
21", with Pause (or Resume) and Remove (with an inline confirm), and the
last run ("Last run Mon 9:00 AM: nothing overdue."). Up to 10 routines
per business. After a one-off chase, the job card offers "Want me to do
this every Monday at 9?"

**A run only drafts.** Each overdue invoice with an email on file gets
one reminder draft in the approval queue, with the same wording as the
one-off chase (one shared helper). The guards:

- An invoice with a draft already waiting is not drafted again.
- An invoice drafted in the last 7 days is skipped, whether that draft was
  sent, is waiting, or was turned down, and whether a routine or a one-off
  chase drafted it (both are read from the approval queue). A turned-down
  draft is not drafted again until the week is up.
- After 3 sent reminders it stops drafting and says: "Bloom has had three
  reminders. You may want to call them."

**After a run.** No new outbound calls. If Slack is connected, a DM:
"Monday invoice chase: Three reminders ready. Acme $1,200, Bloom $450,
Cole $300. Nothing goes out until you say yes, in the app or on your
next call." (Slack never approves.) The card shows the same
notice with "Send all three, or go one by one?", and the next call opens
with it while the drafts are still waiting. Nothing found: no message,
only the card line. A failed run: "Your Monday chase didn't run because
I couldn't read your invoices. I'll try again next Monday." (A daily
routine says "tomorrow".)

**The batch yes (decided).** "Standing yes" means one yes per run,
covering only the drafts read back by name and amount. It never approves
a future run, so "Nothing goes out until you say yes" stays true. In the
app, "Send all three" lists each reminder by name and amount, with its
recipient and subject read fresh from the queue (what the phone's
read-back says; a draft with nothing to show is never offered); the PIN is
asked once and covers only those items. The worker refuses the whole
batch (409 `run_changed`, with the list as it is now) unless the ids
match that run's drafts still waiting, exactly. Each item then goes
through the single-approve door (gateway clear yes, guarded execute), and
the app says "Sent three." only from each execution's recorded outcome
("Sent two of three. Cole's reminder didn't go: …"). One yes sends at most
10; a bigger run is approved one by one. If the app loses the answer
mid-way, it says "We couldn't confirm what went out. Check your approvals
before trying again.", never "not sent". This is not
`approve --all` (low risk and type filters only), which stays as it is.

**How it is safe to run.**

- Each business's routines live in its own workspace root
  (`routines.json`). The scheduler runs on its own thread and loops over
  every business in the registry (or the one workspace), so routines are
  not pilot-only. A root listed twice runs once. The store takes a lock
  file other processes honour (WP79g-2's pattern), so a second worker
  replica can't claim the same run.
- Starting a run writes the local date (`last_period`) and `running` in
  one locked write, before any work. A restart, a second tick, or two
  ticks at once find the period taken. Times are wall-clock in the
  business's own zone (its `delivery.timezone`; the worker's
  `MWP_TIMEZONE` only when it names none): the owner's midnight, not UTC's; in the spring DST gap the run
  starts when the clock jumps past it; in the autumn repeat it runs once.
  A missed slot runs later the same day, never on a later day. A run cut
  off mid-way is settled "interrupted" after 30 minutes and not re-run
  that day.

**Handoff for RoseDen and MetaMuse.**

- Before the proof: the owner's PIN is set on the pilot (MetaMuse checks).
  Routines follow the business's `delivery.timezone`; the daily loop
  follows `MWP_TIMEZONE`. RoseDen checks the two agree on the pilot before
  setting `MWP_ROUTINES=1`.
- Deploy: the worker, then the web service, both with the flag off.
  Then RoseDen sets `MWP_ROUTINES=1` on railway-worker and railway-web.
  No other variables. No new secrets.
- Proof on the pilot:
  1. On Everyday jobs, set up a daily routine due 5 minutes ahead. The
     read-back matches the line above.
  2. When it runs: the card shows the last run, and each overdue invoice
     with an email has one draft in the queue. With Slack connected, one DM.
  3. Restart the worker after the run. No second run that day, no second
     set of drafts.
  4. Turn down one draft on day 1. The day-2 run does not draft that
     invoice again.
  5. Pause it: the next day nothing runs. Resume it. Then Remove it and
     set up a weekly one (there is no edit; change is remove and set up).
  6. "Send all": the PIN once, then MetaMuse checks Sent mail for exactly
     the drafts named, and nothing else.
  7. A second business in the registry: its card and queue show nothing
     from the pilot's routine. With no second business, report this step
     not proven, not passed.
  8. Unset the flag: the card hides, and the waiting drafts can still be
     approved one by one.
- Rollback: unset `MWP_ROUTINES` on both services. Routines stop running
  and the card hides. `routines.json` stays; drafts already in the queue
  stay and can still be approved or rejected one by one.

Until the proof runs, report WP79e-1 as built, not proven.

**Gaps:**

| Gap | WP | Date |
|---|---|---|
| Setting up, pausing and removing a routine on a call (the voice read-back) | WP79e-1b-1 | built, not proven; see below. Live after PRs #50 and #53 merge |
| The batch yes on a call: each reminder read by its exact address, subject and amount, then "Type your PIN on your keypad, then press # to send all three." (today: one by one on a call) | WP79e-1b-2 | built, not proven; see below. Live after PRs #50, #53 and #59 merge |
| Setting up a routine in Slack with a typed yes (needs the typed-yes hold from WP79g-3a, PR #50) | WP79e-1b-1 | built, not proven; see below. Live after PRs #50 and #53 merge |
| A Slack notice for a business other than the one this worker serves, in registry mode (the Slack token is the worker's own; today: the card and the next call carry it) | WP79e-1b-3 | the week of 2026-12-28 |
| Changing a routine's schedule in place (today: remove it and set up a new one) | WP79e-1b-1 | built on a call and in Slack; see below. The app card's own edit stays remove-and-add until WP79e-1b-3, the week of 2026-12-28 |
| Drafts waiting from a run shown on Home (today: they are in Approvals with every other item, on the Everyday jobs card, and on the next call) | WP79e-1b-3 | the week of 2026-12-28 |
| Question routines on the same engine | WP79e-2 | the week of 2027-01-04 |
| Routines that start on an event ("when an invoice goes overdue"). Lindy has these; we are behind until then | WP79e-3 | the week of 2027-01-11 |
| After the owner turns down the same invoice's reminder twice, stop drafting it and say "You've turned down Bloom's reminder twice, so I'll leave it unless you ask." (today: redrafted a week later) | WP79e-1b-3 | the week of 2026-12-28 |
| A Slack DM for a run when Slack is connected but the DM fails (today: logged; the card and the next call still carry it) | WP79e-1b-3 | the week of 2026-12-28 |

### WP79e-1b-1: set up, change, pause and remove a routine on a call and in Slack (built 2026-12-12)

The owner can say "chase my invoices every Monday at 9" on a call, or type
it to WorkPal in Slack. WorkPal reads it back in the app's own words and
asks first:

> Every Monday at 9 in the morning, I'll find unpaid invoices and draft a
> reminder for each. Nothing goes out until you say yes. Set that up?

In Slack the question ends with "Reply yes to confirm."

- **Set up, change and remove ask first.** Each is done only on the owner's
  own clear yes, heard after the question. On a call, the question must have
  played to the end without being cut off; a yes said over it does nothing.
  In Slack, the yes must come in a later message; a question and its yes in
  the same message are refused. The question lapses after 10 minutes. A no
  drops it. The call and Slack each keep their own question, in their own
  file, apart from switch questions (WP79g-3a).
- **Pause and resume happen at once**, like the card's switch. Pausing says
  how many reminders from that routine are still waiting.
- **Change keeps the same routine**: same id, same paused state, same last
  run. "Move your invoice chase from Mondays at 9 to Tuesdays at 10 in the
  morning?" A paused routine stays paused.
- **Remove asks first** and keeps the drafts: "Remove your Monday 9 AM
  invoice chase? Reminders it already drafted stay in your approvals."
- **Nothing is guessed.** No day, no time, a time off the quarter hour, the
  31st, or "every other week" each gets one short question back, and
  nothing is held until the answer is clear. For hours 1 to 6 WorkPal is told
  to ask "Morning or evening?". That is an instruction, not a code check; the
  read-back always says "in the morning" or "in the evening", so the owner's
  yes covers it.
- **A typed yes in Slack confirms a routine, never a send.** A routine only
  drafts. Asked to send from Slack, WorkPal says: "I can't send from Slack.
  Open Approvals in the WorkPal app, or say yes on your next call."
- Every change goes through the same store and the same limits as the app
  (10 routines, no two on the same schedule).
- An unverified caller can change nothing.

**Flag:** `MWP_ROUTINES_VOICE=1`, which needs `MWP_ROUTINES=1`. Without it
the call and Slack say "I can't set up routines here yet. You can do it in
the WorkPal app, on Everyday jobs."

**Deploy order:** PR #50, then PR #53. `MWP_ROUTINES=1` must already be on
and proven (WP79e-1's own proof) on the web and worker services. Then this
PR. Then set `MWP_ROUTINES_VOICE=1` on the web and worker services. With the
flag off nothing changes for the pilot: the prompt has no routine line and
the tools give the off line.

**Proof** (MetaMuse, on Railway, after the deploy above). Until it runs,
report WP79e-1b-1 as built, not proven.
1. On a call, say "chase my invoices every Monday at 9". Hear the read-back.
   Say yes over it before it ends: nothing is set up. Let it finish, say yes:
   the card shows "Mondays, 9:00 AM".
2. Say "pause it": the card shows paused at once. Say "move it to Tuesdays
   at 10", then yes: the card shows Tuesdays, still paused, same row.
3. Say "remove it", then yes: the card is empty, and any drafts it made are
   still in Approvals. This needs a routine that has already drafted
   something; if none has, report the drafts part not proven.
4. In Slack, type "chase my invoices every day at 8". Type yes in the next
   message: the card shows it. Repeat, and type yes after 10 minutes: nothing
   happens. Ask on a call and type yes in Slack: nothing happens. With a
   reminder waiting in Approvals, set up a routine in Slack and type yes:
   Sent mail is unchanged and the reminder still waits. Type "send all":
   the reply is "I can't send from Slack. Open Approvals in the WorkPal app,
   or say yes on your next call."
5. Unset `MWP_ROUTINES_VOICE`: the call and Slack both say "I can't change
   routines here yet. In the WorkPal app, go to Everyday jobs." The card
   still works.

**Rollback:** unset `MWP_ROUTINES_VOICE`. Routines already made stay, and the
app keeps working. A question left waiting can't act: `apply_routine` checks
the flag first, and the question lapses after 10 minutes.

**Gaps:**

| Gap | WP | Date |
|---|---|---|
| The batch yes on a call, PIN typed on the keypad (never spoken; refused on an in-app call) | WP79e-1b-2 | built, not proven; see below |
| A Slack notice for another business in registry mode (including the PIN-pause heads-up), Home waiting drafts, stop after two turn-downs, Slack DM retry | WP79e-1b-3 | the week of 2026-12-28 |
| Every other week ("I can't do every other week yet. Every Monday at 9 instead?") | WP79e-1c | the week of 2027-01-04 |
| Days 29 to 31 of the month (today: "The 28th instead?") | WP79e-1c | the week of 2027-01-04 |
| More than 10 routines per business (today: "You have ten routines, the most I can keep. Remove one first, then ask me again.") | WP79e-2 | the week of 2027-01-04 |

### WP79e-1b-2: send one run's reminders on a call with one yes and the keypad PIN (built 2026-12-13)

After a routine run drafts reminders, the owner can send them all from a
call, instead of one by one:

> Your Monday invoice chase drafted three reminders. First, Acme: $1,200.00,
> to dana@acme.com, subject Invoice INV-1042 payment reminder. Second, ...
> Send all three?
> Owner: "Send all three."
> Type your PIN on your keypad, then press # to send all three. Don't say
> anything until you press #. Anything you say counts as a wrong try.
> Sent all three. Your invoice chase runs again Monday the 28th.

- **Every reminder is read by its exact address, its exact subject and its
  amount**, as queued. The list counts as heard only when one turn that
  played to the end carried the whole read-back word for word, so each
  address, subject and amount sits on its own line, in order. A yes said over
  it, before it, or after a paraphrase does nothing. "Are you still
  there?" makes it unheard again.
- **Only an exact yes counts**: "yes", "yeah", "yep", "go ahead", "send
  them", "send it", "send both", "send all three". "Yes but skip Cole" gets
  "I can send all three, or go one by one. Which?" and the list stays open.
- **The PIN is always needed, typed on the keypad.** A spoken PIN never
  counts. Anything said during the PIN step counts as a wrong try, as for
  one item ("That counts as a try, because I heard you speak. Type your PIN,
  then press #. You have 2 tries left."). Saying no cancels and costs no try:
  "Okay. Nothing has gone out." A wrong try counts against every reminder in
  the list, so a
  batch never buys extra guesses. Three wrong: every reminder is held, the
  batch never reopens on that call, and the next call refuses it. The app
  can still approve each one.
- **The call is stricter than the app on purpose.** The app's Send all asks
  for the PIN only for a critical reminder, because the owner is signed in
  there. The call always asks. Don't "fix" this.
- **Only what the chase made is offered**: still waiting, an email, from
  this run, the text still the chase's own for that invoice (the customer's
  name, the amount and the invoice's due date; only the days-overdue figure
  is as written when it was drafted), the invoice still overdue. An edited
  reminder is left out and said: "Cole's reminder was changed, so it isn't
  in this batch. I'll ask about it on its own." A reminder whose invoice is
  no longer overdue is left out and said: "Acme's invoice isn't overdue
  anymore, so I left that reminder out."
- **Five at most on a call.** More: "Your invoice chase drafted seven
  reminders. That's too many to read out on a call. Tap Send all seven in
  the app, or we can go one by one."
- **After the PIN the list is read again under the routines lock.** If any
  reminder was approved, changed, cancelled or added since the read-back,
  nothing is approved: "The list changed since I read it, so nothing went
  out. Want me to read it again?" Each reminder then gets the gateway's
  signed yes, with the reason naming the run, the count and the keypad
  PIN. If one is refused or anything fails, no more are approved; the ones
  already approved (the owner said yes to them) are still sent, and the
  rest are said plainly: "Sent one of three. Bloom's and Cole's didn't go
  out: I couldn't approve them. Check them in the app."
- **The call's own code sends**, one by one through the same guarded send
  as one item, and says what happened from each recorded outcome. A failed
  send is final and never retried: "Sent two of three. Cole's may not have
  gone: the email service didn't confirm it. Check your Sent mail before
  trying again." Sending starts as soon as the PIN is accepted and carries
  on if the call drops: each reminder ends up sent, or approved and unsent,
  never sent twice, and Approvals shows its true state. The PIN, approve
  and send run off the call's audio thread.
- **Refused, with no read-back**: an unverified caller; no PIN set ("Sending
  these needs your call PIN, and you haven't set one. Set it in the app's
  Settings. Nothing has gone out."); PIN approvals locked; a reminder held
  from wrong PINs; an in-app call ("Sending all three needs your PIN, and
  this call has no keypad. Tap Send all three in the app. Nothing goes out
  until you do."); this call can't take a PIN ("I can't send these
  together on this call. Nothing has gone out. We can go one by one, or tap
  Send all in the app."); a PIN step already open ("First, let's finish this
  one. Type your PIN, then press #.").
- Free mode only. Slack never sends.

**Flag:** `MWP_ROUTINES_BATCH_CALL=1`, which needs `MWP_ROUTINES_VOICE=1`
and `MWP_ROUTINES=1`. Off: "I can go through them one by one, or you can
send them all at once in the app." One by one is unchanged.

**Deploy order:** PRs #50, #53, #59, then this PR, with the flag unset.
Prove WP79e-1b-1. Then deploy and prove WP79e-1b-2b (the PIN record fails closed), then set `MWP_ROUTINES_BATCH_CALL=1` on the worker.
RoseDen confirms which service reads the routine flags and the PIN stores.

**Proof** (MetaMuse, on Railway, test addresses only). Until it runs,
report WP79e-1b-2 as built, not proven.
1. Let the routine draft two or three reminders to test addresses, one
   with an address like dana@acme-billing.test. Confirm the voice says
   "at", "dot" and "dash" in it.
2. Call in: "send my invoice reminders". Hear each by address, subject and
   amount. Say yes over it: nothing. Let it finish, say "send all three",
   type the PIN: each sends; Sent mail shows them; Approvals is empty; the
   audit shows pin_verified, a yes naming the batch, and an execution on
   each reminder.
3. Again, with a wrong PIN three times: nothing sent. The next call refuses
   the batch; the app still approves each one.
4. Approve one reminder in the app between the read-back and the PIN:
   nothing approved, and the "list changed" line.
5. Hang up right after the PIN: each reminder is sent, or approved and
   unsent, never sent twice; Approvals shows its true state.
6. With PIN approvals locked: refused with no read-back. In-app call:
   refused with the line.
7. Unset the flag: the off line; one by one still works.

**Rollback:** unset `MWP_ROUTINES_BATCH_CALL` and restart the worker.
Reminders already approved stay approved and show in Approvals; cancel any
there that should not go. RoseDen checks the PIN attempt store survives a
restart (a held batch depends on it) and whether anything sends approved
actions in the background.

**Gaps:**

| Gap | WP | Date |
|---|---|---|
| "All but Cole" on a call (today: "I can send all three, or go one by one. Which?") | WP79e-2 | the week of 2027-01-04 |
| Sending six to ten at once on a call (today: the app's Send all; Lindy and MyCo have no batch on a call) | WP79e-2 | the week of 2027-01-04 |
| Sending a batch from Slack | Never: Slack carries no PIN. By design | |
| A missing or corrupt PIN attempt record reads as clean (fails open); must be fixed before the batch flag is switched on | WP79e-1b-2b | built, not proven; see below |

### WP79e-1b-2b: the PIN attempt record fails closed (built 2026-12-13)

Security fix for every PIN approval, not just the batch. No flag: it only
refuses more. Lands before `MWP_ROUTINES_BATCH_CALL` is switched on.

- **Before:** `pin_attempts.json` (per-item wrong tries) and
  `pin_account.json` (the account-wide lock) read a missing or corrupt
  file as clean. A torn disk, a bad deploy or a volume restore silently
  lifted holds and the lock and gave fresh guesses.
- **Now unreadable:** a file that can't be read or parsed, or isn't the
  exact shape (counts must be whole numbers of 0 or more; failure times
  and the lock end must be finite numbers or, for the lock end, null (no
  lock); NaN and Infinity are refused; counts are per action id), and
  any missing file once the record is sealed. The seal,
  `pin_store.json`, is written on the first save after this change; from
  then on both files are written together and the seal last. A new
  workspace, or one not yet written since this change, has no seal, so
  a missing file there still reads as clean.
- **While unreadable:** nothing is judged and nothing is written, on a
  call, in the app, for a batch, or for a PIN change. Every save
  re-reads the files under the lock first, so a gate built before the
  damage (a call already running) can't write a clean file over it. On
  the record once per call or app request: `pin_store_unreadable`
  (counts only, never digits). If an operator repairs the file, approvals
  resume on the next read; a later breakage goes on the record again.
- **What the owner hears and sees** (product manager): "PIN approvals
  are paused to keep your account safe. It's not something you did.
  This one stays in your queue, unsent. To turn approvals back on, open
  Settings in the app and tap Forgot your PIN." In the app, where a
  Reset PIN button sits beside the line (the approval card and Send
  all): "... Nothing was sent. Tap Reset PIN to turn them back on." The
  morning brief says "call PIN approvals are paused for safety until you
  reset your PIN in the app", and its panel "Open Settings and tap Forgot
  your PIN to turn them back on.", every day until the reset. Never the
  lock's "clears on its own" or "30 minutes".
- **The way back:** the existing reset after signing in again (WP56).
  It replaces only the file that was unreadable, so a readable
  attempts file keeps its per-item holds; it rewrites a bad seal; on
  the record as `pin_store_reset`. The reset itself approves nothing.
  A reset that can't rewrite the record (say, a read-only volume) saves
  the new PIN, keeps approvals paused, and goes on the record as
  `pin_store_reset_failed`; never a crash.

**Deploy order:** #53, #59, #60 with `MWP_ROUTINES_BATCH_CALL` unset, then
this PR (worker and web), then MetaMuse's proof, then RoseDen sets
`MWP_ROUTINES_BATCH_CALL=1`. No new variables. Before deploying, RoseDen
checks the pilot's `pin_attempts.json` and `pin_account.json` parse: one
that is already corrupt pauses PIN approvals on upgrade (correctly, but
the owner should hear it from us first). RoseDen also confirms whether
web and worker share the workspace volume, and that it survives a
redeploy. RoseDen also confirms `MWP_OWNER_PIN_HASH` is unset on the
pilot: if it is set, the app's reset is refused, so every paused line
would tell the owner to do something that fails. Then do not deploy
until WP79e-1b-2d, or RoseDen is the named recovery and the owner is
told so.

**Proof** (MetaMuse, staging; RoseDen edits the staging volume; until it
runs, report WP79e-1b-2b as built, not proven):
1. Set a PIN, enter a wrong PIN once on a call: both files and
   `pin_store.json` appear.
2. Corrupt `pin_attempts.json`: the next PIN approval on a call is
   refused with the paused line; the app refuses too, with the Reset PIN
   line; the morning brief shows the paused line.
3. Restore it, then delete `pin_account.json` instead: same.
4. Reset the PIN after signing in again: PIN approvals work; an item
   that was held stays held until rejected; `pin_store.json` is present
   and valid after the reset.
5. With the file corrupt, the next call still connects and the morning
   brief still arrives.
6. A single critical item (not a batch) is refused on the call and in
   the app while the record is unreadable; the audit shows
   `pin_store_unreadable` on each refusal (never digits), then
   `pin_store_reset` after the reset.

**Rollback:** unset `MWP_ROUTINES_BATCH_CALL` first (a revert brings the
fail-open behaviour back), then revert and redeploy worker and web. Old
code ignores the seal and reads the same file shapes.

**Gaps:**

| Gap | WP | Date |
|---|---|---|
| Deleting the seal and both files together resets the counts. Whoever can do that can also replace the PIN hash in the workspace, except when `MWP_OWNER_PIN_HASH` holds it outside: then deleting the files gives fresh guesses. Signed (tamper-evident) counts | WP79e-1b-2d (signed PIN record) | the week of 2027-01-11 |
| With `MWP_OWNER_PIN_HASH` set, the app's reset is refused, so the owner can't lift the pause; the operator recovers by fixing or removing the bad file on the volume after checking it, then the next call re-seals | WP79e-1b-2d | the week of 2027-01-11 |
| A reset after an unreadable attempts file starts it empty, which lifts per-item holds (the readable case keeps them) | WP79e-1b-2d | the week of 2027-01-11 |
| A one-time Slack heads-up when PIN approvals pause, and an internal alert to RoseDen on `pin_store_unreadable` (today: the morning brief and the refusal itself carry it) | WP79e-1b-2c | built 2026-12-13, not proven; see WP79e-1b-2c below |
| The app's Send all judges the PIN on the first critical draft only (charged to one item, not each, unlike the call's batch) | WP79e-1b-2c | built 2026-12-13, not proven; see WP79e-1b-2c below |

### WP79e-1b-2c: a heads-up when PIN approvals pause; Send all charges every draft (built 2026-12-13)

Two commits, so either can be reverted alone. No new flag and no new
variables. Worker for the judging and the daily loop (the web service
forwards Send all to the worker's `/internal/routines/approve-run`);
web for the Send all box text (`ui/app/index.html` is served by the web
service). Deploy the worker first, then web; either order is safe
because old pages ignore `attempts_left` and `count`.

- **Commit 1, Send all (security):** the app's Send all now judges the
  PIN with the call's batch judge. One entry is checked once for every
  critical draft; a wrong one is charged to each draft's own counter and
  once to the account, so three wrong tries hold them all and Send all
  never buys extra guesses. Refusals keep their shapes (`pin_not_set`,
  `pin_required`, `pin_locked` with `store`, `account` or `item`,
  `pin_incorrect` with `attempts_left`), plus `count`, the drafts the PIN
  guards, so the box never says "all five" when two need it. The batch box now says so (product
  manager): "That PIN did not match, so nothing was sent. 2 tries left." /
  "... One more wrong try puts both on hold." and "Too many wrong PINs, so
  both are on hold. Nothing was sent. Reject them in Approvals, then ask
  WorkPal again if you still want them." The audit is saved before it
  says verified, and says "in the app".
- **Commit 2, the heads-up:** every daily-loop tick (default every 5
  minutes, whether or not the daily run is due or switched on) reads the
  PIN record's state, read-only and under its lock. After two unreadable
  reads in a row:
  - the owner gets one Slack DM (product manager): "Heads up: PIN
    approvals are paused to keep your account safe. It's not something
    you did, and nothing went out that needs your PIN. To turn them back
    on, open Settings in the app and tap Forgot your PIN." No link. Held
    until 7 AM in the business's zone (`delivery.timezone`) during 9 PM
    to 7 AM; waiting never uses a try. Not sent when no PIN is set, or
    when `MWP_OWNER_PIN_HASH` is set (the app's reset is refused there);
  - support gets one email through the WP58 sender (`RESEND_API_KEY`,
    `MWP_ALERT_FROM`, `MWP_SUPPORT_EMAIL`): business, workspace, when,
    whether the owner was told, what to check, and "operator recovery
    needed" when `MWP_OWNER_PIN_HASH` is set. Never the PIN, its hash,
    counts, a phone number, file contents or error text;
  - a stretch lasts until the record has read cleanly for 24 hours. In
    one stretch the owner gets at most one DM (3 tries, each counted
    before the send), and support gets one email each time the pause
    starts or comes back, at most 3. So a flickering volume isn't
    re-announced to the owner, and support learns it keeps coming back;
  - once read, the worker's memory is the truth: a volume that can't
    write or remove `pin_pause_notice.json` can't cause a message every
    5 minutes. A worker restart reads the file again, so a crash loop on
    a broken volume could repeat a message once per restart. The store
    lock is per process; two reads in a row plus atomic writes are what
    keep a read during a save from paging anyone.

**Deploy:** #53, #59, #60, #63 (worker and web), MetaMuse proves #63,
then this on the worker, then web. It does not depend on
`MWP_ROUTINES_BATCH_CALL`.
RoseDen confirms on the pilot: `MWP_DAILY_LOOP` on; `MWP_WORKSPACE_DIR`
set (not registry mode); whether `MWP_ROUTINES` is on (Send all only
changes behaviour if it is); `MWP_OWNER_PIN_HASH` unset; whether
`RESEND_API_KEY` is set.

**Proof** (MetaMuse, staging, test addresses and numbers only):

1. Healthy pilot after deploy: no Slack DM and no support email for 24
   hours.
2. Corrupt `pin_attempts.json` on a test workspace in the daytime: one
   Slack DM within 10 minutes, one email to the test inbox with no PIN,
   counts or phone number that says `Owner told on Slack: yes`, and
   nothing more over the next 3 ticks. Afterwards restore the test
   workspace's PIN files, or reset the PIN in the app.
2b. The same with the test workspace's `delivery.timezone` set so it is
   night there: the email goes out at once, the DM waits until 7 AM
   local time, and no try is used.
3. The owner resets their PIN in the app: approvals work again and no
   new message is sent.
4. Needs `MWP_ROUTINES` on in staging. Send all on a 2-reminder run with one wrong PIN: the box says 2 tries
   left. Approving the second reminder alone then also says 2 tries left
   (both were charged). Two more wrong tries on Send all: both reminders
   are held in Approvals. The audit says "in the app".

**Rollback:** revert the commit that misbehaves and redeploy the worker.
#63 stays, so the fail-closed record stays. `pin_pause_notice.json` can
be left on the volume.

**Gaps:**

| Gap | WP | Date |
|---|---|---|
| PIN-pause heads-up and support email for businesses other than the worker's own in registry mode (the daily loop serves one workspace; today: the refusal and the brief carry it, and nothing is sent) | WP79e-1b-3 | the week of 2026-12-28 |
| A new pause within 24 hours of the last one clearing is not announced to the owner on Slack again (support is emailed, up to 3 per stretch; the refusal and the morning brief still tell the owner) | WP79e-1b-2d (signed PIN record, and pause-notice follow-ups) | the week of 2027-01-11 |
| The owner DM waits for a tick: up to 5 minutes, or one more tick when a long daily run holds the driver | WP79e-1b-2d (signed PIN record, and pause-notice follow-ups) | the week of 2027-01-11 |

## WP82: one account, several businesses; then the phone guard, gated on verification

Owner decision 2026-12-13 (Ibrahim, RoseDen, ChatGPT): one sign-in holds
several businesses, each a sealed workspace (its own data, connections,
books and approvals); the account is only the identity. Build-only: no
production switch is set, and the real pilot workspace and the owner's
second account are not touched. Tests use two dummy businesses.

Order (product, program and security reviews of the plan, 2026-12-13):

| Part | What | Flag | Date |
|---|---|---|---|
| WP82a-1 | The account store holds several businesses. No behaviour change | none (store only) | built 2026-12-13 |
| WP82a-2 | The worker serves each business from its own workspace; a business-scoped request without its business is refused, never answered from the pilot | `MWP_MULTI_BUSINESS` | built 2026-12-13 |
| WP82a-3a | The app: every request bound to one business, the stale-page refusal, the safety checks, add and switch, a plain switcher, the owner's A/B release test over real HTTP | `MWP_MULTI_BUSINESS` | built 2026-12-13 |
| WP82a-3b | The polished switcher, business labels on approval cards, the prefilled wizard and the "same PIN" choice | `MWP_MULTI_BUSINESS` | the week of 2026-12-21 |
| WP82d | Daily brief, Slack, meeting chat and the meeting bot per business | `MWP_MULTI_BUSINESS` | the week of 2027-01-04 |
| WP82b | Calls pick the business: the business is known from the number called (owner decision 2026-12-14: one number per business); an ambiguous number is never guessed; one app voice room per business | `MWP_MULTI_BUSINESS` | the week of 2027-01-11 |
| WP82c | To be re-planned under the owner's simplicity rule (2026-12-14): the duplicate guard applies to business numbers (one number, one business); phone verification by code shrinks to what that rule needs | `MWP_PHONE_VERIFY`, `MWP_PHONE_GUARD` | the week of 2027-01-18 |

`MWP_MULTI_BUSINESS` stays unset in production until WP82c-carrier (each
business's own number, now the critical path) and until WP82a, WP82d and
WP82b have all landed and the owner has answered whether each added
business gets its own trial; it may be set on staging only.

### WP82a-1: the account store holds several businesses (built 2026-12-13)

- The account's first business stays in `businesses` (one row per
  owner), the store of record it always was. Further businesses go in a
  new `extra_businesses` table (`business_id` primary key, `owner_id`,
  `record`, `created_at`). Owners gain a nullable `active_business_id`.
- New store calls: every business of an account (first, then in the
  order added), one business by id for this account only, add a
  business (ids of the exact `biz_` + 32 hex shape, unique across both
  tables and every account, checked on sign-up too; at most 5
  businesses per account), switch, and the active business (the first
  when unset; a stale one falls back to the first and is cleared).
- A save is written where the business lives, by business id and owner
  together; a record for a business the account doesn't hold is refused,
  never written over the first. The Stripe lookup searches both tables.
- Nothing routes to these calls yet: `get_business` still returns the
  first business, so the app, the worker and calls behave exactly as
  today.

**Deploy:** web only; no env var, no worker deploy. Order: (1) deploy
to staging; (2) MetaMuse runs the proof below; (3) RoseDen backs up the
production accounts SQLite file (`MWP_ACCOUNTS_DB`) on the volume; (4)
RoseDen merges to `railway-web`. The new table and column are added on
open; old code ignores them. RoseDen confirms staging has its own
accounts file, separate from production.

**Rollback:** revert and redeploy the web. Code from before WP82 reads
and writes `businesses` unchanged. Further businesses (none exist until
WP82a-3 is on) would be hidden but kept, and come back on a redeploy.
The added table and column stay and are harmless. Restore the backup
only if the accounts file is damaged: that loses any sign-ups and
settings saved since the backup.

**Proof** (MetaMuse on staging, then production after merge): the
pilot signs in and sees its own business; one approval, one settings
save and the billing page work as before. RoseDen confirms on the volume
that the accounts file has an empty `extra_businesses` table, a new
`active_business_id` column on owners, and the same number of
`businesses` rows as the backup.

**Gaps:**

| Gap | WP | Date |
|---|---|---|
| A second business can't be added, switched to or used yet | WP82a-3a | built 2026-12-13 |
| Billing per business: each business has its own flat plan (no per-seat or usage pricing) and starts on Free (product); the trial is once per account until the owner decides whether a second business gets its own 14-day trial; the production flag stays unset until then | owner | open |
| At most 5 businesses per account | WP82e (more per account, on request) | the week of 2027-02-01 |
| Moving a business between accounts (needs a transfer plan for connected apps, pending approvals and scheduled calls) | WP83 | not scheduled; owner's instruction |

### WP82a-2: the worker serves each business from its own workspace (built 2026-12-13)

Worker only. Off by default, and off unless all three are set on the
worker: `MWP_MULTI_BUSINESS=1`, `MWP_PILOT_BUSINESS_ID` (the id of the
business this worker serves) and `MWP_BUSINESS_REGISTRY`. Set without the
other two, it stays off and logs that once. `MWP_PILOT_BUSINESS_ID` on
the worker must equal the web's. `MWP_BUSINESS_REGISTRY` must name the
file the provisioner already writes (default `business-registry.json`
beside the workspace). Setting it also turns on WP23 call routing, so
staging only. RoseDen confirms whether the production worker has it set
today. The registry must list the served business with its own
workspace: at start-up the worker checks that `MWP_PILOT_BUSINESS_ID`
names its own workspace there, and stays off (logged) if not. With the
flag off and no `MWP_PILOT_BUSINESS_ID`, any header is refused, the
pilot's own id included. Switching on: the web flag first (WP82a-3),
then the worker; the other way round every app request from the pilot
is refused until the web sends the business.

- **Off (today):** a request without `X-MWP-Business-Id` is the served
  business, exactly as before. A header naming any other business is
  refused (404 `unknown_business`). The web sends no header until
  WP82a-3, so nothing changes.
- **On:** every business-scoped request (queue, scan, approve, reject,
  revise, options, save email, routines, Send all, settings, PIN, PIN
  reset, jobs, usage, brief questions, meetings, support reconnect,
  voice session) must name its business: 400 `business_required`
  otherwise. The served business's id is served as today; any other id
  is looked up in the registry and gets its own service over its own
  workspace and state.db, built once and reused. Unknown is 404, a
  workspace that fails to open is 503, and a registry entry pointing at
  the served workspace is refused. Never a fallback to the served
  workspace, so an action id from business A asked through business B is
  looked up in B's state.db and refused before any PIN check.
- **Another business never sees the served business's own settings:**
  its service runs without `MWP_OWNER_PIN_HASH`, `MWP_WORKSPACE_DIR`,
  `MWP_BUSINESS_NAME`, `MWP_OWNER_NAME`, `MWP_ASSISTANT_NAME`,
  `MWP_OWNER_PHONE`, `MWP_VOICE`, `MWP_TTS_VOICE`,
  `MWP_GOOGLE_TOKEN_PATH` and `MWP_CALL_LOG_PATH`. Its PIN is its own workspace's, and
  its app voice session is stamped with its own workspace id.
- **Routes that name their business in the body** (provisioning,
  Composio connections, Google token import) keep doing so; a header that
  disagrees with the body, or names another business while the body names
  none, is refused (400 `business_mismatch`). A token
  import now clears the connection-health record of the business it was
  for, not the served one.
- **Slack and meeting chat** still serve the served business only; a
  header naming another business is refused (WP82d).

**Deploy:** worker only, flag off. Order: #65 merged first; this worker
on `railway-worker` before any WP82a-3 web deploy. WP82a-3 sends no
header while the web flag is off. An old worker ignores the header and
would answer from the pilot. Turning it on happens only on staging,
together with WP82a-3.

**Rollback:** unset `MWP_MULTI_BUSINESS` on the worker (a restart); a
revert is also safe (nothing is stored). After WP82a-3 is live, turn the
web flag off first, then unset or revert on the worker.

**Proof:** now (production, flag off): MetaMuse runs approve, settings,
Send all, app voice and a Google token relay on the pilot, and the app's
reconnect row clears. Staging before WP82a-3: RoseDen calls the internal
API with the header for two dummy businesses. Staging after WP82a-3, two
dummy businesses: with the flag
on, a request without the header is refused; each business's queue
shows only its own items; approving business A's item with business B's
header is refused and A's item stays waiting.

**Gaps:**

| Gap | WP | Date |
|---|---|---|
| The web doesn't send the business yet, so only the served business is reachable | WP82a-3a | built 2026-12-13 |
| A call for a second business, and its app voice session, are not answered for that business's workspace yet (refused, never routed to the pilot) | WP82b | the week of 2027-01-11 |
| Slack, meeting chat, the daily loop and the meeting bot serve only the served business | WP82d | the week of 2027-01-04 |
| Each extra business's worker service is opened once and kept until restart, with no cap | WP82d | the week of 2027-01-04 |

### WP82a-3a: the app acts for one business per request (built 2026-12-13)

Web only. Program split WP82a-3 in two: this part (the binding, the
safety checks, the owner's release test and a plain switcher) and
WP82a-3b (the polished switcher, business labels on approval cards, the
prefilled wizard and the "same PIN" choice). Off by default:
`MWP_MULTI_BUSINESS=1` on the web turns it on. Off, the web behaves
exactly as today, apart from two always-on additions that change nothing
for the pilot: no page may be shown inside another site's frame
(`X-Frame-Options: DENY`, `frame-ancestors 'none'`), and the app's own
calls now say they are JSON.

- **One business per request.** On, each signed-in request is pinned to
  the account's active business at its start and unpinned in a finally,
  so every read and write in that request (wizard, settings, billing,
  the worker calls, and page loads such as the onboarding gate) acts for
  that one business, and a switch in another tab can't move it. The pin
  answers only for its own account. The web serves one request per
  connection, so a pin never carries into the next request (a test holds
  this).
- **Every page names its business.** The app and the wizard send the
  business each page was loaded for on every `/api` call. A page whose
  business is no longer the active one gets 409 `business_changed`
  before anything is read or written, and is blocked by one notice:
  "You're now in Bella Salon. You switched to Bella Salon in another
  tab, so nothing happened here." with one button, "Show Bella Salon".
  With two or more businesses, a change from a page that names no
  business (an old cached page) is refused the same way. Links that start
  a Google or app connection or a PIN reset carry the business (`?b=`)
  and are refused for any other, so a stale tab can't connect QuickBooks
  to the wrong business.
- **The worker hears the business from the server, never the browser.**
  The web's worker client carries the business id on every call it
  makes, set once when the client is built (a test calls every method).
  Another business of the account reaches the deployment's worker once
  its setup is done. A worker that does not serve a business (its
  switch off, or the business not on it yet) answers "not connected",
  never a 502. The pilot falls back to today's call while the worker is
  not switched on, so either switching order works.
- **Adding a business:** `POST /api/businesses`. The server makes the id;
  nothing is taken from the request. The new business has its own fresh
  workspace, starts on Free as "New business", and carries from the
  business the owner is in only the owner's name and time zone: never
  its billing (a shared Stripe customer would send one business's
  payments to the other), PIN, setup state, number or worker setup.
  Three adds an hour, five businesses per account. The owner goes
  straight to the wizard, which offers "← Back to Bella Salon" on every
  step.
- **Switching:** `POST /api/businesses/active`, to one of the account's
  own businesses only (404 otherwise). The plain switcher: "Your
  businesses" on a computer (a button above the account), and the
  business name in the phone's top bar once there are two.
- **The trial is once per account** until the owner decides (one
  constant). Once a trial has started it stays used, even after the
  subscription is cancelled. A second business of an account whose trial was used is
  never refused a plan: its billing page says "Your free trial was used
  on Bella Salon. Choose a plan to start Tony's Plumbing." and Checkout
  opens with no trial. The production flag stays unset until the owner
  answers.
- **What a second business does today:** approvals in the app. Its home
  says so: "Tony's Plumbing works for approvals in the app. Calls, the
  daily brief, Slack and the meeting bot still cover Bella Salon only."
  In-app voice answers "not ready" for it.
- **Safety checks, on with the flag:** a state-changing `/api` call must
  be JSON, and its `Origin`, when sent, must be the app's public address
  (`MWP_PUBLIC_BASE_URL`); a missing `Origin` is allowed. The boot log
  warns when that address is a local one. The Stripe
  webhook and the operator's token relay skip these checks.
- **PIN reset** grants are for the business the reset ended in; one
  issued in A never resets B's PIN.
- **Sign-in** retries worker setup for every business of the account,
  not only the first.

**Release test (the owner's, exactly), over real HTTP, real web service
to real worker, two dummy businesses each with its own QuickBooks
connection:** a QuickBooks invoice email is drafted in A; the owner
switches to B; approving A's item from B's page is refused, A's item
stays waiting and nothing is sent; the same from a stale page still on A
is 409 and A's PIN files are unchanged; back in A, the approval runs once
with A's QuickBooks connection, and B is untouched. Passed 2026-12-13.
QuickBooks (Composio) answers are faked in the test; MetaMuse proves it
on staging against the QuickBooks sandboxes.

**Deploy:** web only, flag off. Order: #53, #59, #60, #63, #64, #65 and
#66 merged, and #66's worker live on `railway-worker` first. RoseDen
backs up the accounts file before merging. Staging only, two dummy
businesses: RoseDen checks that `MWP_PUBLIC_BASE_URL` on staging is the
app's exact origin (otherwise every app change gets 403 `bad_origin`),
then sets the web flag, then the worker's three variables (WP82a-2).
RoseDen also confirms no page of the app is shown inside another site's
frame (none in `ui/`).

**Rollback:** unset `MWP_MULTI_BUSINESS` on the web (a restart). Extra
businesses stay in the store, hidden, and come back when it is set
again. A revert is also safe. The two always-on parts (frame headers,
the JSON content type on the app's own calls) are undone only by a
revert. RoseDen restores the accounts-file backup if the store is
damaged.

**Proof (MetaMuse):** production, flag off: the pilot signs in, the app
loads (fresh, and from a page cached before the deploy), one approval,
one settings save, "Disconnect Google" and the billing page work as
before; a signed-out visitor loads the landing page, and a brand-new
signup completes the wizard (both pages now run the new call wrapper even
with the flag off). Staging, flag on, two dummy businesses with QuickBooks sandboxes:
the release test above by hand in two tabs; adding a third business;
the 409 notice after switching in another tab.

**Gaps:**

| Gap | WP | Date |
|---|---|---|
| The switcher is plain; approval cards don't name their business; the wizard isn't prefilled from the account; the PIN step for a new business offers "Set a new PIN" only. "Use the same PIN as Bella Salon" waits until it checks against Bella Salon's own PIN gate and lockout (security) | WP82a-3b (built 2026-12-14, not proven) | the week of 2026-12-21 |
| A business started but never finished can't be removed | WP82e | the week of 2027-02-01 |
| Each added business gets its own trial, if the owner chooses it (one constant, built and tested both ways; ships the day the owner answers) | WP82a-3b | owner's answer asked by 2026-12-21 |
| A second business's calls and in-app voice aren't served yet ("not ready") | WP82b | the week of 2027-01-11 |
| The daily brief, Slack, meeting chat and the meeting bot cover the first business only | WP82d | the week of 2027-01-04 |
| The three-adds-an-hour limit is kept in memory and resets on a deploy (the cap of five is stored) | WP82e | the week of 2027-02-01 |
| A switch in another tab during a PIN reset or app connection round trip (after the start link): the reset lands on the business active when it finished; an app connection fails closed at the worker | WP82a-3b (built 2026-12-14, not proven) | the week of 2026-12-21 |
| Two trial checkouts started for two businesses before Stripe's first webhook lands can both include a trial | WP82a-3b (built 2026-12-14, not proven) | the week of 2026-12-21 |

### WP82a-3b: the polished switcher, card labels, a prefilled setup and "same PIN" (built 2026-12-14)

**Owner outcome:** with two or more businesses, every approval card and
PIN prompt names its business ("Enter your PIN for Bella Salon"). Adding a
business starts its setup from the first one: name, assistant name,
voice, mobile and time zone are filled in ("Filled in from Bella Salon.
Change anything."). Business details, email, connections and PIN are
never copied. At the PIN step the owner can choose "Use the same PIN as
Bella Salon": WorkPal checks it with Bella Salon's own PIN lock, so every
wrong try counts against Bella Salon's lockout, and only then gives Tony's
Plumbing its own copy. Changing one PIN later never changes the other. On
a phone the switcher opens from the bottom, and Settings has "+ Add another
business".

**Flag:** `MWP_MULTI_BUSINESS` (web), off by default. Off, nothing changes
except one always-on fix: the PIN box on an approval card now takes 6 to
12 digits, the same rule Settings already used to set a PIN. Before this,
an owner with an 8-digit PIN couldn't approve a critical item in the app.

**What it closes from WP82a-3a:**
- A connection to Google or an app, or a PIN reset, started in one
  business and finished after a switch to another is refused with a plain
  line ("You switched business while connecting, so nothing was connected.").
- Two trial checkouts started at once for two businesses give one trial:
  the offer is held for 24 hours under a lock, and the Checkout expires
  before the hold does. An abandoned or failed Checkout frees it.

**The PIN check (security):**
- A new worker route, `POST /internal/pin/verify`, business-scoped like
  every other. It judges the PIN with that workspace's PinGate and writes
  nothing: no hash, no `company.yaml`. Its audit says `pin_copy_verified`
  or `pin_copy_failed`, never the digits.
- Refused when the first business has no PIN, or its PIN is set by
  support (`MWP_OWNER_PIN_HASH`).
- When the first business is served by a worker that can't be reached,
  the answer is "Couldn't check your Bella Salon PIN just now". It never
  falls back to a weaker check.
- A finished business changes its PIN in Settings, never in setup.
- Accepted risk: a shared PIN can be guessed against each business's own
  lockout: 5 wrong tries per business before each 30-minute pause, so up
  to 25 for an account with five businesses that share it.

**Tests:** 27 new (the suite goes from 5534 to 5561). They cover the same PIN
over the real worker and without one, the lockout counting against the
first business, the refusals, prefill exclusions, round trips switched
midway, the trial race, and the page words.

**Deploy:** the worker first (it adds `/internal/pin/verify`), then the web,
and only after #67. Back up the accounts database file before the web
deploy. No new variables. The switch stays off in production. RoseDen: add
`checkout.session.expired` to the Stripe webhook events (staging and
production); without it an abandoned Checkout's hold simply lapses after 24
hours.

**Rollback:** revert the web, then the worker. A held trial offer
(`trial_offered_at`) left on a record is harmless and lapses after 24 hours.

**Proof:** production, flag off, on a dummy account with an 8-digit PIN (never
the owner's pilot or second account): an approval card accepts the 8-digit
PIN; nothing else changes. Staging, flag on, two dummy businesses: add a business
and see the prefilled setup; "Use the same PIN as Bella Salon" with a wrong
PIN, then the right one; five wrong tries lock Bella Salon's Settings PIN
change too; start a Google connect in A, switch to B in another tab, finish,
and see the "switched" line; Tony's Plumbing's own PIN approves a Tony card,
and changing it in Settings leaves Bella's PIN working; Bella's audit shows
`pin_copy_failed`/`pin_copy_verified` with no digits; two Stripe test-mode
checkouts for A and B started back to back: only one offers a trial, and
abandoning it frees the hold (`checkout.session.expired`). It stays "built, not proven" until MetaMuse
runs these.

**Gaps:**

| Gap | WP | Date |
|---|---|---|
| A connection or PIN reset in flight during a deploy or one left open more than 15 minutes is refused for an account with two or more businesses (the record of where it started is kept in memory); the owner starts it again | WP82e | the week of 2027-02-01 |
| A business started but never finished can't be removed | WP82e | the week of 2027-02-01 |
| The three-adds-an-hour limit is kept in memory and resets on a deploy | WP82e | the week of 2027-02-01 |
| Each added business gets its own trial, if the owner chooses it (one constant, built and tested both ways; ships the day the owner answers) | WP82a-3b | owner's answer asked by 2026-12-21 |
| Businesses that share a PIN each keep their own lockout (up to 5 × 5 wrong tries); one shared count is next | WP82e | the week of 2027-02-01 |
| A second business's calls and in-app voice aren't served yet | WP82b (WP82b-1 built 2026-12-14, not proven) | the week of 2027-01-11 |
| The daily brief, Slack, meeting chat and the meeting bot cover the first business only | WP82d | the week of 2027-01-04 |


### WP82b-1: voice serves the right business and never guesses (built 2026-12-14)

**Owner outcome:** with two or more businesses, the in-app call works in
each one, with that business's assistant and names and its own PIN, and
the call screen says "Call for Tony's Plumbing". A phone call says which
business it is for ("Good morning, Tony. This is your Tony's Plumbing
brief."). WorkPal never guesses a business from the owner's phone number.

**Flag:** `MWP_MULTI_BUSINESS` on the worker and the web, off by default.
Off: exactly as today, except one always-on fix (below).

**What changed:**
- **No guessing (flag on).** An owner's one mobile is their own contact for
  each of their businesses (the business itself is known from its own number,
  owner decision 2026-12-14), so the owner's phone alone can't say which
  business an outbound call is for. An outbound job with
  no business id to a shared phone opens nothing, logs `outbound_unrouted`
  and hangs up. It never falls back to the worker's own workspace (the
  pilot). A business id that names no business is refused, not re-guessed
  from the phone. "Shared" has one definition: the registry's
  `owners_sharing` (the registry has no account id, so the phone is the tie).
- **Each business's own PIN on its calls.** On the call path, a business
  other than this deployment's own never sees the served business's settings
  (`MWP_OWNER_PIN_HASH` first of all), so B's calls judge B's PIN. Before
  this, a scheduled call for B with the support override set was judged by
  the pilot's PIN. "Own" means its workspace is `MWP_WORKSPACE_DIR` (so a
  mistyped `MWP_PILOT_BUSINESS_ID` never strips the pilot's override), or,
  with no workspace dir, its id is the served id. Always on whenever
  `MWP_PILOT_BUSINESS_ID` is set (a deliberate change with the flag off: it
  fails closed); with the flag on, also when it is unset.
- **The routing log holds no phone numbers (always on),** only the last two
  digits to tell attempts apart.
- **In-app voice for every business the worker serves (flag on).** The web
  no longer refuses business B. A business the worker doesn't serve still
  gets "not ready". The session is stamped with B's own workspace, and a
  session for A can't open B or the reverse (WP82a-2 checks, unchanged).
- **The call says which business** when two or more share the owner's
  phone: the morning line, the free-mode prompt that quotes it, and the
  in-app opening. One business: unchanged.

**Tests:** 16 new (the suite goes from 5561 to 5577).

**Deploy:** the worker first, then the web, after #68. No new variables.
`MWP_MULTI_BUSINESS` stays off in production. RoseDen, before deploy: check
the production registry for owner phones shared by two records (for example
the pilot and the owner's second account), and whether any outbound dispatch
(scheduler, manual `dial.py`) goes out without `business_id`. With the flag
off neither changes, but both decide what happens when it goes on.
RoseDen, on the worker, before deploy: confirm whether `MWP_BUSINESS_REGISTRY`
is set, and that `MWP_PILOT_BUSINESS_ID` is either unset or exactly the
pilot's `business_id` in the registry. (A mistyped id can't strip the pilot's
own PIN override: the business whose workspace is `MWP_WORKSPACE_DIR` keeps
it.) The always-on changes ship with the worker; the web has none.

**Rollback:** flag-on parts: unset `MWP_MULTI_BUSINESS` on the web, then the
worker. Always-on parts (each business's own PIN, numbers kept out of the
log): redeploy the previous `railway-worker` commit. Lines already in
`routing-log.jsonl` keep full numbers until RoseDen purges or trims them.

**Proof (staging, two dummy businesses, fictional numbers):** an in-app call
in B hears B's names, and B's PIN approves a B card; from B, A's card is not
visible or approvable; a tab still on A gets the 409; an outbound test
dispatch without `business_id` to the phone both share opens nothing and the
log has no number; with the flag off, the pilot-style business behaves
exactly as today. Always on, flag off, with `MWP_PILOT_BUSINESS_ID` and
`MWP_OWNER_PIN_HASH` set: a scheduled call for B refuses the pilot's PIN and
accepts B's, and a pilot call still accepts the pilot's PIN; an inbound call
to an unregistered fictional number leaves only "…NN" in the routing log; a
one-business account's morning line is word for word as today. It stays
"built, not proven" until MetaMuse runs these.

**Gaps:**

| Gap | WP | Date |
|---|---|---|
| Calling in on a shared line still trusts caller ID; the keypad PIN before anything private (`MWP_SHARED_LINE_PIN`, own security review) | WP82b-2b built (PR #71), kept off by the owner's decision of 2026-12-14 | safety net only |
| Picking or switching business on a call ("switch to Bella Salon") | cut by the owner's decision of 2026-12-14: each business has its own number | not scheduled |
| The number called says which business, not who is calling: a caller who fakes the owner's caller ID can hear the brief (approvals still need the PIN) | accepted by the owner 2026-12-14: calls stay natural | owner decision |
| An added business has no phone line of its own; its calls show the pilot's number, so a callback reaches the pilot (the owner's one-number-per-business rule depends on this) | WP82c-carrier built 2026-12-14 (number pool); proven when MetaMuse runs its proof | see WP82c-carrier |
| A second business's calls speak in the deployment's voice (`MWP_TTS_VOICE`), not its own choice | WP82b-2a (built 2026-12-14, not proven) | the week of 2027-01-18 |
| With the flag off, an outbound job with no business id still takes the first business that matches the phone | WP82b-2 (production switch-on, RoseDen) | the week of 2027-01-18 |
| Routing-log lines written before WP82b-1 still hold full phone numbers | RoseDen purge on the volume | the week of 2026-12-21 |
| The in-app voice rate limit is per owner, across all their businesses | WP82e | the week of 2027-02-01 |
| An outbound job that names no single business rings the owner, then hangs up (only a manual dispatch can; the scheduler always names its business). Refusing before dialling | WP82b-2a (built 2026-12-14, not proven) | the week of 2027-01-18 |
| An inbound call whose dispatch names an unknown business still routes by the dialled number (the phone system's own signal) | WP82b-2a (built 2026-12-14, not proven) | the week of 2027-01-18 |

### WP82b-2a: a second business's own voice; calls that don't add up are refused (built 2026-12-14)

**Owner outcome:** a call for Tony's Plumbing speaks in Tony's Plumbing's
chosen voice, never the pilot's. A call that doesn't name exactly one business
is refused before the owner's phone rings, and an incoming call whose details
disagree opens nothing.

**Flag:** `MWP_MULTI_BUSINESS` (worker), off by default. Off: exactly as
today. No new variables.

**What changed (worker only):**
- **Each business's own call voice.** The session's voice is chosen from the
  deployment's environment before a call is routed. A business other than
  this deployment's own now passes its own voice to the call's agent: its
  configured `assistant.voice`, else the product default, never the pilot's
  `MWP_TTS_VOICE` or a voice carried in `MWP_TTS_MODEL`. A voice setting that can't be resolved falls back to the product default
  rather than ending the call. The pilot's
  voice is unchanged.
- **Refused before dialling.** With a registry, an outbound call with no
  business id to a phone two or more businesses share, a business id that
  names no business, or a registry that can't be read is refused before
  anything reaches LiveKit, so nothing rings. The worker's hang-up from
  WP82b-1 stays as the backstop.
- **Inbound dispatches that don't add up open nothing:** a business id that
  names no business (not re-routed by the dialled number), or one that names
  a different business than the dialled number. Both are logged without a
  number.

**Tests:** 10 new (the suite goes from 5577 to 5587).

**Deploy:** the worker only, after #69 is merged and deployed. The switch
stays off in production.

**Rollback:** unset `MWP_MULTI_BUSINESS` (which also turns off WP82b-1), or
redeploy the previous `railway-worker` commit. Nothing is stored.

**Proof (staging, dummy businesses, fictional numbers):** an in-app call for
B speaks in B's voice, with `MWP_TTS_MODEL` set as on `railway-worker` (RoseDen confirms whether it is set); `dial.py` to the phone both share is refused and
LiveKit shows no outbound SIP call; the pilot-style business sounds exactly
as today (same voice id in the LiveKit session log before and after). The two inbound checks need a staging SIP number (Telnyx parked),
so they stay "built, not proven" until then.

**Gaps:**

| Gap | WP | Date |
|---|---|---|
| Calling in on a shared line still trusts caller ID; the keypad unlock (`MWP_SHARED_LINE_PIN`) has its own security review | WP82b-2b (PR #71), dark safety net by the owner's decision of 2026-12-14 | not scheduled |
| A business with no call PIN can't call in on a shared line once the unlock is on (the app card ships with it) | WP82b-2b (PR #71), dark safety net by the owner's decision of 2026-12-14 | not scheduled |
| A stranger with a spoofed caller ID could pause calling in for a while (bounded by the security review's ceiling) | WP82b-2b (PR #71), only if switched on | not scheduled |
| Keypad unlock and the inbound checks can't be proven on a real call until there's a staging number | WP82c-carrier / RoseDen staging number | the week of 2027-02-01, confirm with RoseDen |
| With the switch on, an operator can't place a manual `dial.py` call to a phone two businesses share (no `--business-id` option yet) | WP82b-3 (built 2026-12-14) | done |
| A scheduled call refused before dialling is logged as `dial_failed` and retried each window instead of `dial_refused` once | WP82b-3 (built 2026-12-14) | done |

### WP82b-2b: calling in on a shared line needs the keypad PIN (built 2026-12-14, not proven; dark safety net)

**Owner decision, 2026-12-14:** every business has its own phone number. The
system knows the business from the number called, and the owner calls and
talks naturally. One number shared by two businesses is an owner-choice edge
case, not a design center. So this WP (PR #71) stays built and **off** as a
safety net only; nothing more is built on it. Its two open questions (keypad
PIN on every account; whether talking counts as a wrong try) are closed as
moot.

**Owner outcome:** when one mobile belongs to two or more businesses on the
same account and the owner calls in, the call opens locked: "Hello, this is
Mia from Tony's Plumbing. If you're the owner, type your call PIN, then press
pound. Otherwise, I can take a message." Nothing private is shared until that
business's PIN is typed on the keypad; then "Thanks, Ada. This is your Tony's
Plumbing brief." and the brief. Speech, a transcript or a model tool can never
unlock a call.

**Switch:** `MWP_SHARED_LINE_PIN=1` on the worker (enforces) and the web
(shows the "Set call PIN" card only). The worker ignores it, with one startup
warning, unless `MWP_MULTI_BUSINESS=1` and `MWP_BUSINESS_REGISTRY` are set.
The switch stays off (owner decision above). Built as
`UNLOCK_TALK_COUNTS = False` and `SHARED_LINE_SCOPE = "shared"`.

**Limits:** 5 wrong tries in 30 minutes pause calling in for 30 minutes; the
third pause within 24 hours holds it until the owner resets their PIN in the
app. One call also stops after 5 tries. Tries persist across calls and live in
`call-unlock.json` beside the business registry, one record per phone and
account (a hash of the phone, never the number). They never count against app
approvals, and a correct unlock never clears an approval's held tries. A
record that can't be read refuses every unlock. A pause shows in the brief of
every business on that account's phone. A PIN said aloud on a locked call is
removed from the message before it's saved.

**Account scoping (security review blocker, fixed):** each registered
business now carries an opaque account tag (a hash, never the account id),
sent by the web at provisioning. A phone typed into another account never
makes this line shared, never pauses it, and that account's PIN reset never
clears it. A business registered before this WP has no tag and stands alone
(today's behaviour) until its next provisioning. **That backfill (WP82b-3) is
a precondition for switching `MWP_SHARED_LINE_PIN` on**, so a business never
shows the "Set call PIN" card while its calls still open on caller ID.

**Deploy:** the worker first, after #70; then the web. Either order is safe
with the switch off. **Switch-on order is the opposite:** web first (owners see
"Set call PIN" before calls lock), then the worker. RoseDen confirms the
folder holding `MWP_BUSINESS_REGISTRY` (where `call-unlock.json` goes) is on
the persistent Railway volume; otherwise tries reset on every redeploy.

**Rollback:** unset `MWP_SHARED_LINE_PIN` on the worker (calls open as
today), then on the web; or redeploy the previous commits. `call-unlock.json`
can stay.

**Proof (staging, dummy businesses, 555-01xx numbers only):** (a) with the
switch on and `MWP_MULTI_BUSINESS` off, the worker log shows the "ignored"
warning; (b) the "Set call PIN" card shows only for a business with no PIN
whose mobile another business on the same account shares; (c) after a PIN
reset in the app, the brief's calling-in line is gone. The keypad unlock
itself needs a staging SIP number, so it stays "built, not proven" until
WP82c-carrier.

**Gaps:**

| Gap | WP | Date |
|---|---|---|
| The keypad unlock can't be proven on a real call until there's a staging SIP number | only if the switch is ever turned on | not scheduled (owner decision 2026-12-14) |

Not built on purpose, by the owner's decision of 2026-12-14 (one number per
business): the account-tag backfill, spoken-word PIN scrubbing, a keyed phone
hash, mid-call lock changes, the override-PIN card case, and switching
business partway through a call. They come back only if the owner ever
switches `MWP_SHARED_LINE_PIN` on.

### WP82b-3: two small call leftovers (built 2026-12-14)

**Owner outcome:** an operator can ring an owner by hand for a named business
even when the owner's mobile serves two businesses, and the call log no longer
fills with a failed dial every window when a scheduled call is refused before
anything rings.

**What changed (worker only, no switch):**
- `dial.py --business-id <id>`: a manual call names its business. Without it,
  behaviour is exactly as before.
- **A named business only rings its own owner phone** (code review blocker,
  fixed): with a registry, switch on or off, a call that names a business
  must go to that business's owner phone, or it's refused before anything
  rings. A wrong id or a wrong number never opens one business's brief for
  another person.
- A scheduled call refused before dialling (an unknown business id, an
  unreadable registry, or a phone two businesses share with no business named)
  is logged as `driver` / `dial_refused` once a day per call kind, never as
  `dial_failed` each window. The planner's own attempt limits still apply, as
  for any unanswered call. A real dial failure is still `dial_failed`.
- `OutboundRefused` moved to `business_registry.py` so the scheduler can tell a
  refusal from a failure without importing LiveKit; the worker re-exports it.

**Cut by the owner's decision of 2026-12-14:** switching business partway
through a call. Each business has its own number, so the owner calls that
number.

**Critical path (program review):** under the one-number rule, WP82c-carrier
comes next: one number provisioned per business at sign-up and stored in the
registry; inbound dispatch maps that number to its business (routing by the
dialled number already exists); outbound calls use that business's number as
caller ID; a number belongs to one business and reuse is refused; the number
is released on cancel; its cost sits inside the flat price. The carrier
(Telnyx is parked) is RoseDen's to confirm. Target the week of 2027-02-01.

**Deploy:** the worker only, after #71 (`railway-worker`); no variables.
**Rollback:** redeploy the previous worker commit; nothing is stored beyond
log lines.

**Proof (staging, dummy businesses, 555-01xx numbers):** `dial.py <owner
phone> --business-id <B>` rings for B (LiveKit shows the SIP call with B's
caller ID); with a business id that names nothing, the scheduler's log shows
one `dial_refused` line for the day and no `dial_failed` lines. On
`railway-worker` after deploy, the pilot's morning call still rings and its
log shows no `dial_refused` (MetaMuse checks).

### WP82c-carrier: each business gets its own phone number, from a pool (built 2026-12-14, not proven)

**Owner decisions, 2026-12-14.** Every business has its own phone number; the
business is known from the number called. Opening the system (signup makes a
business voice-ready by itself) is the priority. A number goes only to a
business on a trial or a paid plan; Free keeps in-app voice. Calls stay natural:
caller ID is trusted (the caller-ID row above is accepted, not a gap). Build on
#72 without waiting for the stack to merge.

**What shipped.**
- **Pool.** The operator buys numbers in the LiveKit project and lists them in a
  pool file named by `MWP_NUMBER_POOL` (worker). The LiveKit SDK has no number
  search or purchase API, so buying stays manual for now.
- **Claim at provisioning.** When the web sends `number_wanted` (billing
  `trialing` or `active`) and the worker has `MWP_MULTI_BUSINESS=1`,
  `MWP_BUSINESS_REGISTRY` and `MWP_NUMBER_POOL`, the worker reserves a number
  under a file lock (free → claiming → carrier claim → registry write → held),
  wires it (one trunk and one rule per business; replace, never add), and writes
  it as the business's number and caller ID. A crash retries the same number; a
  claiming number is never handed to anyone else; a number already on a business
  (any written form) is skipped; at most 5 numbers per account; the LiveKit claim
  gives up after 20 seconds and waits for the next try.
- **Never touched.** The worker's own business (`MWP_PILOT_BUSINESS_ID`) and any
  line set up by hand keep their number. A claim is refused if another trunk
  carries the number, or a catch-all trunk or dispatch rule exists.
- **Routing.** With multi-business on, a call whose dispatch names a business
  opens only on that business's own number. A pool number the business doesn't
  hold (for example one it gave up) opens nothing.
- **Empty or unreadable pool.** Signup still succeeds; the app says the number
  is on its way. Support gets at most one "number pool low" email a day (existing
  `RESEND_API_KEY`, `MWP_ALERT_FROM`, `MWP_SUPPORT_EMAIL`; counts only).
- **Web.** Stores the worker's answer as the business's phone line. Retries at
  every sign-in and as soon as a plan goes `trialing` or `active` while the
  number is on its way; asks once for businesses set up before this package.
  A failed line-only retry never turns a finished business back to "pending".
  Provisioning gets a 30-second wait.
- **App and wizard.** Signed in, the sample number is gone: the owner sees
  their own number, "On its way", or "Your own number comes with a trial or a
  paid plan". The wizard's sample number picker is gone. Honesty: no more
  "WorkPal can call your phone instead"; "WorkPal calls your phone: Coming
  soon"; the Urgent calls routine is marked Coming and can't be switched on.
- **Operator command** (on the worker):
  `python -m mwp_voice.number_pool list | add <number>... | release <business_id>`.
  Release unwires the rule and trunk first, then clears the business's number and
  caller ID, then cools the number for 90 days (its own account can have it back).
  If unwiring fails, the number stays held.
- **Logs** carry the business id and the last two digits only.

**RoseDen pre-checks (before setting `MWP_NUMBER_POOL` anywhere).**
1. Stack #55..#72 merged first.
2. The pilot's number is not in the pool.
3. The pilot's hand-made trunk lists the pilot's number explicitly (a trunk with
   no numbers is a catch-all and every claim is refused), and no dispatch rule
   has empty trunk ids.
4. Whether the pilot's dispatch carries `business_id` metadata. If it does, put
   the pilot's number on its registry record before turning multi-business on.
5. No number appears on two registry records.
6. One worker replica; the pool file sits on the worker's volume beside the
   registry.
7. Run `release` only when nothing else is provisioning (the registry write in
   that separate process isn't under the worker's lock; see gap row).

**Deploy order.** Worker first, with `MWP_NUMBER_POOL` unset (older webs ignore
the new answer). Then web (with no pool the app shows no line). Then staging:
add staging-only numbers, set `MWP_NUMBER_POOL`, run the proof. Production last.
Public signup also waits for WP82's typed-chat honesty fix.

**Rollback.** Unset `MWP_NUMBER_POOL`: no new claims; numbers already claimed
stay wired and keep answering. To undo a business's number, run `release
<business_id>` on the worker before unsetting. Code: revert the worker and web
deploys (the routing change reverts with the worker).

**Proof (MetaMuse, staging, staging-only numbers).** Two trial signups each show
a different real number in Settings; a phone call to each reaches the right
business's assistant; a Free signup shows "comes with a trial or a paid plan";
signing in again keeps the same number; an empty pool shows "On its way" and
sends exactly one support email; `release` makes the old number stop answering;
the pilot still answers on its own number; logs show only the last two digits.
Until then: built, not proven.

**Gaps (match-or-beat).**

| Gap | WP | Date |
|---|---|---|
| Release a number on cancel or when a trial ends unpaid (a secured worker release route) | WP82c-2 built 2026-12-14 | see WP82c-2 |
| Owner email "Your WorkPal number is ready" when a waiting number arrives; retry when the pool is refilled, not only at sign-in | WP82c-2 built 2026-12-14 | see WP82c-2 |
| Registry writes across processes under one lock; LiveKit list pagination | WP82c-2 built 2026-12-14 | see WP82c-2 |
| Numbers bought automatically instead of by the operator | WP82c-4a, built 2026-12-14, not proven (split on 2026-12-14; LiveKit's PhoneNumberService with the existing LiveKit key; total cap 0 until RoseDen gives price and quota) | target 2027-01-15, the owner to confirm the date |
| WorkPal calling the owner (scheduled brief call, urgent calls); MyCo does this today | WP82c-4b built (calling line, rescan); live after the Telnyx upgrade (owner, by ~2026-12-29) and the 4b proof | target 2027-01-15, the owner to confirm the date |
| The owner picks an area code | WP82c-6 (renumbered from WP82c-4 on 2026-12-14) | target 2027-01-31 |
| What a number costs inside the flat price | pricing decision, no WP | before public launch |

### WP82c-2: a business number's whole life (built 2026-12-14, not proven)

Built on #73, in three commits that can be reverted from the top down.

1. **One writer at a time; lists read to the end.** The business list and
   the number pool are written under one cross-process file lock (pool
   first, then the list). LiveKit's trunk and rule lists are read page by
   page; a list that never ends refuses instead of deciding on part of it.
2. **The number goes back when a plan ends.** A cancelled subscription
   (Stripe `customer.subscription.deleted`, or status canceled) asks the
   worker (`POST /internal/phone-line/release`) to give the number back.
   - Before asking, the web checks with Stripe that no trialing or active
     subscription remains. Late or out-of-order Stripe events for an ended,
     superseded or other business's subscription change nothing.
   - The worker unwires the rule then the trunk, clears the number and
     caller ID, and holds the number 90 days for that account. It never
     releases the worker's own business, a line set up by hand, another
     account's number, or a release older than the plan's last ask. A claim
     and a release of one business never run at once.
   - The owner sees "Your plan ended. We're holding … for you until
     March 14. Restart your plan and it's yours again. You can still call
     WorkPal from the app." (cards show the short "Held for you until
     March 14. Restart your plan to keep it.", with a Restart your plan
     button), and gets one email with the same words,
     "Your WorkPal number is on hold". Restarting the plan within 90 days
     brings the same number back.
   - A release that can't reach the worker is retried at sign-in, on the
     app (at most every 5 minutes) and by a 30-minute sweep on the web. A
     final refusal stops the retries.
   - Phone-line writes on the web change only their own keys on the latest
     record, so a slow request can't write a stale plan back.
   - Fix found on the way: a later Stripe update no longer drops the
     record's "trial already used" mark.
3. **Waiting businesses get their number when numbers arrive.** A trial or
   paid business that found the pool empty is put on a waiting list. Every 5
   minutes the worker gives newly added numbers to waiting businesses,
   oldest first, and emails each owner once: "Your WorkPal number is ready".
   A wait older than 30 days, or a plan that ended, drops off the list.

**No new switch.** Everything sits behind `MWP_NUMBER_POOL` and
`MWP_MULTI_BUSINESS`, as in WP82c-carrier. Emails use the existing
`RESEND_API_KEY` and `MWP_ALERT_FROM` on the worker.

**RoseDen pre-checks (on top of WP82c-carrier's).**
1. Stripe's webhook endpoint sends `customer.subscription.deleted` (and
   `checkout.session.expired`).
2. Stripe's failed-payment setting ends in **cancel the subscription**
   (docs/WEB_ACCOUNTS.md). Otherwise a non-payer keeps the number (gap row).
3. The sender domain in `MWP_ALERT_FROM` is verified in Resend.
4. One worker replica; one web replica (the release sweep runs in the web).
5. The installed livekit-api accepts `page=` on SIP list requests (every
   claim fails loudly if not).

**Deploy order.** Worker first (an older worker answers the release with 404;
the web keeps it due and retries). Then web. Keep `MWP_NUMBER_POOL` unset in
production until the WP82c-carrier proof passes.

**Rollback.** Revert the web first (stops new releases), then the worker,
newest commit first, on the deploy branch. The old web never re-claims a
number for a business marked `on_hold` and never retries one marked
`release_due`, so before reverting RoseDen lists those business records,
runs the operator `release` for each one still due, and after the revert
re-claims a number by hand for any plan that restarts. Numbers already
released stay held for their accounts until then.

**Proof (MetaMuse, staging, staging-only numbers).** Cancel a trial in the
Stripe portal: the old number stops answering, Settings shows the on-hold
line with a date, and one on-hold email arrives. Restart within the hold:
the same number comes back. With an empty pool, sign up on a trial, then
`add` a number: within 5 minutes the app shows it and exactly one "ready"
email arrives. A Stripe test clock with a declining card ends with the
number on hold. Stripe's dashboard shows a 2xx answer for
`customer.subscription.deleted`. Restart the worker in the middle of a
release, then restart the plan, and note what happens (see the gap row).
Releasing the pilot is refused, and after both production deploys MetaMuse
calls the pilot number and it still answers.
Logs show only the last two digits. Until then: built, not proven.

**Gaps (match-or-beat).**

| Gap | WP | Date |
|---|---|---|
| A heads-up before a trial ends that mentions the number | WP82c-3 built 2026-12-14 | see WP82c-3 |
| Release after a long past-due, if Stripe can't be set to cancel | Cut in WP82c-3: covered once RoseDen confirms Stripe cancels the subscription on failed payment; stays open until then | RoseDen pre-check on #74 |
| Removing a business gives its number back | WP82e (removing a business) | 2027-02-01 |
| Owner told when a number is taking longer than a week | WP82c-3 built 2026-12-14 | see WP82c-3 |
| A worker crash during a release leaves the number mid-release | WP82c-3 built 2026-12-14 | see WP82c-3 |
| "The same number comes back" matches by account, not business | WP82c-3 built 2026-12-14 | see WP82c-3 |
| Move the release off the Stripe webhook path into the background | WP82c-3 built 2026-12-14 | see WP82c-3 |

### WP82c-3: a business number's loose ends (built 2026-12-14, not proven)

Built on #74. Behind `MWP_NUMBER_POOL` and `MWP_MULTI_BUSINESS`; no new switch.

1. **The release leaves the Stripe webhook.** On a plan end the web marks the
   line `release_due` (only a line that is held, pending, refused or already
   due; the newest end time wins) and gives the number back in a background
   thread. The webhook answers at once; the sweep and sign-in retry back it up.
   One release per business at a time in a process. Every later mark is
   compare-and-set, a "stale" answer (the plan restarted) leaves the line
   alone, and the webhook writes only billing and plan keys, never a stale
   phone line.
2. **A release left half-done heals.** Only a claim for a plan the web sees as
   live (the provision path) may take back this business's `releasing` entry:
   it re-wires the same number and holds it. The waiting-list fill never
   does, and it fences by the day the wait began, not the fill time. A
   failed restore after a failed unwire is logged ("left releasing").
3. **A held number comes back only to the business that had it** (and its
   account). A sister business gets a fresh number. After 90 days it is free
   for anyone. Numbers cooling for the account's other businesses count
   toward the 5-number cap, so cycling businesses can't drain the pool.
4. **After a week of waiting** Settings says "Your number is taking longer than
   usual. Nothing to do on your side. Until it comes, call WorkPal from the
   app." Cards say "Taking longer than usual." The pill and sidebar keep "On
   its way". The day the wait began survives retries. Lines already waiting
   at deploy have no start day yet; theirs starts at the next claim retry,
   so the first notices come at least 7 days after deploy.
5. **A trial ending within 3 days** with a number held: "Your trial ends March
   14. While your plan runs, this number stays yours." (product's line: true
   whether or not the owner already cancelled, which the web can't see). App
   only; Stripe's own trial-ending email covers the inbox.
6. **Cut:** release after a long past-due. Stripe must be set to *cancel the
   subscription* on failed payment ("mark as unpaid" or "leave past due" keep
   the plan live, so the number would stay held). The row stays open until
   RoseDen confirms.

**Deploy.** After #74 is deployed. Worker first, then web; neither needs the
other. RoseDen confirms whether `MWP_NUMBER_POOL` and `MWP_MULTI_BUSINESS` are
on; the pilot's hand-made line is never claimed or released either way.

**Rollback.** Revert the web, then the worker. Nothing to migrate: `since`,
per-business cooling and the cap are read-only additions. After a worker
rollback a cooling number falls back to the account rule.

**Proof (MetaMuse, staging, staging-only numbers).** Cancel a trial: Stripe's
dashboard shows the webhook answered fast, and the number goes on hold within
a minute. With the worker stopped, end a plan: the webhook still answers 200
at once, Settings shows the on-hold line pending, and the sweep releases the
number once the worker is back. Set a business's pool entry to `releasing`
by hand (a repeatable stand-in for a crash mid-release), restart the plan:
the same number answers again; end the plan again: it releases cleanly. Two businesses on one
account: cancel A, B signs up and gets a different number, A restarts and
gets its old one. Set a pending line's `since` back 8 days: Settings shows the
"taking longer" line. A trial ending within 3 days shows the heads-up. After
both deploys the pilot number still answers. Until then: built, not proven.

**Gaps.**

| Gap | WP | Date |
|---|---|---|
| Mention the trial end on the scheduled call, where the owner is | WP82c-4c (moved from WP82c-4 on 2026-12-14; needs the 4b proof) | target 2027-01-22, the owner to confirm the 2027-01-15 base date |
| Our own trial-ending email | Cut in WP82c-5: Stripe's own reminder covers it; stays open until RoseDen confirms it is on in live mode and the portal allows Renew | RoseDen pre-check, by 2027-01-04 |
| A cap refusal that lifts once a sister business's held number frees up | WP82c-5 built 2026-12-14 | see WP82c-5 |
| The week-long wait clock restarts after a refused-to-pending change | WP82c-5 built 2026-12-14 (a "live after all" bounce from a released line starts a new wait, which is correct) | see WP82c-5 |
| A plan set to cancel shows the reassuring line | WP82c-5 built 2026-12-14 (a Home line and the Settings hint, not a Needs you item) | see WP82c-5 |

### WP82c-4b: WorkPal calls the owner from a number that can dial out (built 2026-12-14, not proven)

WP82c-4 was split on 2026-12-14 after the plan reviews: 4b (this) first,
because the Telnyx upgrade has a deadline; 4a (buying numbers
automatically) next, with security's two plan blockers designed in.

**Why:** pool numbers are LiveKit numbers. They take calls in but can't
dial out, and Telnyx won't send from a number it doesn't own. Before
4b, a pool business would have called its owner from its pool number
(confirm() writes it into caller_id), and a business with no number yet
would have called from the pilot's line, so a callback reached the
pilot's business.

**What it does (worker only, no switch, no UI):**
- The from-number for a business's calls (scheduler_driver.outbound_caller_id):
  the caller ID on record unless it is a pool number; else the business's
  own non-pool number; else, for this deployment's own business only (the
  pilot, matched on MWP_WORKSPACE_DIR or MWP_PILOT_BUSINESS_ID), the trunk's
  number; else the calling line, `MWP_CALLING_LINE_NUMBER`, a dedicated
  Telnyx number. With no calling line, that business isn't called, and the
  log names the business id only. A calling line equal to MWP_CALLER_ID is
  ignored with a warning.
- The same rule applies to every outbound call that names a business
  (dial.py --business-id, urgent and batch calls), not only the scheduler.
- Businesses added after the worker started get their driver within 5
  minutes (a rescan). A running driver's workspace isn't reopened, and one
  half-set-up business never stops the others' drivers.
- Calling the calling line back: "This is WorkPal's calling line. To talk
  to your assistant, call your business number." No business opens,
  whatever dispatch rule the call came in on; the routing log keeps the
  caller's last two digits only.
- Every rescan reads the whole registry; fine at pilot scale.

**Deploy (railway-worker only; the old code ignores the new variable):**
1. RoseDen buys a dedicated Telnyx number for the calling line, on the
   outbound trunk's SIP connection (and on the trunk's allowed numbers if
   it lists them).
2. RoseDen creates a LiveKit inbound trunk and dispatch rule for that
   number, with no business_id metadata, to the worker's agent.
3. Set `MWP_CALLING_LINE_NUMBER` on the worker (not equal to
   `MWP_CALLER_ID`). Check `MWP_OUTBOUND_TRUNK_ID` or the `MWP_SIP_*` set,
   `MWP_OWNER_PHONE`, that `MWP_PILOT_BUSINESS_ID` (or `MWP_WORKSPACE_DIR`) is set
   (without either, with multi-business on, no business calls from the trunk
   number, the pilot included), and that
   `MWP_SCHEDULER_DRIVER` is not off.
4. Deploy; check "Scheduler drivers: running for N" and no "can't be
   called" warning for the pilot.
5. Before ~2026-12-29: the owner upgrades Telnyx; RoseDen confirms the
   account allows the second number, sending from it, and the destination
   countries on the outbound voice profile.

**Rollback:** redeploy the previous worker commit. Not
`MWP_SCHEDULER_DRIVER=off`, which also stops the pilot's calls.

**Proof (MetaMuse, staging, test numbers only):**
1. Sign up a test business that gets a pool number; without a restart, its
   driver starts within 5 minutes.
2. At its set call time the owner phone rings and shows the calling line.
3. On the call, say no to one item and approve another by voice with the
   PIN: the approved item clears in the app, the declined one stays, and
   nothing else went out (check Sent mail).
4. Call the calling line back: the calling-line message, no business opens;
   the routing log shows calling_line with the last two digits only.
5. The pilot's own line and its scheduled call still work.

Until then: built, not proven.

**Gaps:**

| Gap | WP | Date |
|---|---|---|
| A running driver doesn't notice a changed owner phone or a removed business | WP82c-4c-1, built 2026-12-14 | target 2027-01-22, the owner to confirm the 2027-01-15 base date |
| A business whose plan ended still gets a driver (no plan-status gate in the worker); check before the 4b proof | WP82c-4c-1, built 2026-12-14 | check before the 4b proof; fix by 2027-01-22 |
| A bridge opened before a workspace finished setting up is cached for the worker's life | WP82c-4c-1, built 2026-12-14 (dropped on removal or a moved workspace; config edits already reach it) | target 2027-01-22 |
| Save-contact button, the "calls you from" line on the Phone card, and lifting "Coming" off the call-me switch after the proof | WP82c-4c-2 | target 2027-01-22, the owner to confirm the 2027-01-15 base date |
| Caller ID is the shared calling line, not the business's own number | WP82c-8: the owner's own number, verified by code (built 2026-12-15; owner decision of that day) | target ~2027-01-29, the owner to confirm the 2027-01-15 base date |
| Buying numbers automatically | WP82c-4a, built, not proven | target 2027-01-15, the owner to confirm the date |

### WP82c-4a: buying pool numbers automatically (built 2026-12-14, dark, not proven)

**What it does (worker only):** when a business on a trial or paid plan is
waiting for a number and the pool has none free, the worker's five-minute
fill buys one US number from LiveKit (`PhoneNumberService` over Twirp,
signed with the existing `LIVEKIT_API_KEY`/`LIVEKIT_API_SECRET`: SIP admin
grant only, 60-second token), adds it to the pool, and the same pass hands
it to the oldest waiting business.

**Off unless** `MWP_NUMBER_AUTOBUY=1`, with `MWP_NUMBER_POOL` and
`MWP_MULTI_BUSINESS` on.

**Caps** (a bad or negative value is 0):
- `MWP_NUMBER_AUTOBUY_TOTAL`, numbers it has ever bought: **default 0**, so
  nothing is bought until RoseDen sets it from the price and the quota;
- `MWP_NUMBER_AUTOBUY_PER_DAY`, default 5, per UTC day;
- `MWP_NUMBER_AUTOBUY_PROJECT_MAX`, default 10, counted at LiveKit, so a lost
  state file can't overspend past it. Released numbers aren't counted, though
  LiveKit bills their month.
- The need is re-checked under the state lock just before ordering. A
  waiting business that already has a number on the way (a claim in flight
  or one that failed) isn't counted, so a failing hand-over never buys a
  number every pass. The fill runs in one worker process today.
- One number per pass. Support hears at 80% of the total cap, at the cap, at
  the project cap, and on any LiveKit error (one email a day per kind,
  counts only).

**Fails closed (security's plan blockers):**
- Search, then the exact number goes in the order record, then the buy.
  After a crash only that number is adopted, and only if LiveKit lists it;
  an unknown project number (the pilot's line, one bought by hand) is never
  adopted. If LiveKit can't be listed, nothing is adopted or bought.
- Its state lives in `<pool>.autobuy` with its own lock, never in the pool
  file. A missing pool file or an unreadable state file buys nothing.
- No lock is held during a LiveKit call. Any LiveKit error pauses buying
  for an hour. Never a retry inside a pass. A failed buy still uses its cap
  slot.
- Logs carry at most the last two digits; never the token or a body.
- Operator: `python -m mwp_voice.number_pool autobuy --dry-run` prints what
  one pass would do. It reads local state only and calls nothing.

**Unverified until the proof:** the Twirp field names (taken from LiveKit's
docs) and whether the API key's grant may buy. LiveKit bills a number for
the whole month even if it's released early.

**Deploy:** worker after #77, switch off. RoseDen confirms:
- the LiveKit key's project Write role for phone numbers;
- the plan's number quota and monthly price, to set
  `MWP_NUMBER_AUTOBUY_TOTAL` and `MWP_NUMBER_AUTOBUY_PROJECT_MAX`;
- that `RESEND_API_KEY` and `MWP_ALERT_FROM` work from the worker;
- spend approval for one test buy.

**Rollback:** unset `MWP_NUMBER_AUTOBUY`. Numbers already bought stay in the
pool and keep costing. `MWP_NUMBER_AUTOBUY_TOTAL` counts every number ever
bought, the proof's test number included, so the production value must allow
for it. To clean up after the proof, release the test business so its
number goes back to the free pool; releasing it at LiveKit still bills the
whole month.

**Proof (MetaMuse, the staging railway-worker, one test business on a trial
plan, test numbers only):**
1. In a Railway shell on the staging worker, with the variables set on that
   one command only (the service's variables stay as they are):
   `MWP_NUMBER_AUTOBUY=1 MWP_NUMBER_AUTOBUY_TOTAL=1 python -m mwp_voice.number_pool autobuy --dry-run`
   shows `would_buy: 1` and `waiting: 1`.
2. Set `MWP_NUMBER_AUTOBUY=1` and `MWP_NUMBER_AUTOBUY_TOTAL=1` on the service.
   Within 5 minutes, all four of these hold:
   - `number_pool list` shows the new entry with `source: autobuy`, held by the
     test business (check the last two digits);
   - the number shows in LiveKit's console;
   - the test business's app shows its number;
   - an inbound test call reaches WorkPal for that business. This also proves
     that a LiveKit-bought number accepts the claim's trunk and dispatch-rule
     wiring.
   Also check that LiveKit's `total_count` from ListPhoneNumbers leaves out
   released numbers. If it doesn't, the request must name active, pending and
   offline statuses, or released numbers would hold the project cap shut.
3. A second waiting test business gets no number. Support gets two emails: the
   80% warning when the first number is bought, then the cap email.

Built, not proven, until these pass.

**Gaps:**

| Gap | WP | Date |
|---|---|---|
| Idle pool numbers released at LiveKit to save cost | WP82c-7 | target 2027-02-15 |
| A number in the business's own area code | WP82c-6 | target 2027-01-31 |
| Monthly cost of bought numbers shown to the operator | WP82c-7 | target 2027-02-15 |
| Signups past 5 a day wait for the next UTC day (or a hand-bought number); before launch RoseDen stocks the pool by hand for the expected signups | WP82c-7 (raise the cap from real signup rates) | target 2027-02-15 |
| More than one auto-buying worker process: the state lock is per volume | WP82c-7 | target 2027-02-15 |

### WP82c-4c-1: calls follow the plan, drivers follow the registry (built 2026-12-14, not proven)

The worker half of WP82c-4c, split after the plan reviews. The app half
(Save contact, the "calls you from" line, lifting "Coming") is WP82c-4c-2,
dark behind `MWP_OWNER_CALLS_LIVE`.

**What it does:**
- **Calls follow the plan.** Each business carries two stamps: when its plan
  last went live (calls on) and when it last ended (calls off). The newer
  stamp wins, so a late plan-end never undoes a re-subscribe.
  - The web sends the word on every plan start and end (a new worker route,
    `/internal/calls-gate`, with the web's worker token).
  - The pilot is never gated, however the worker recognises it
    (`MWP_PILOT_BUSINESS_ID`, `MWP_WORKSPACE_DIR`, or a one-business worker).
  - The web also sends it right after setting a business up, so a Free signup
    never gets calls while it waits for the sweep.
  - The web's sweep sends any word the worker hasn't had, and resends every
    word once a day. Its first run after deploy brings every older business
    in line. A business the worker hasn't registered yet counts as not told.
  - Trial and paid are on; Free and ended plans are off. The worker's own
    business (the pilot) is never touched. Another account's business is
    refused.
  - A business with calls off gets no driver, and any call naming it (dial.py,
    urgent) is refused before dialling.
- **Drivers follow the registry.** Every 5 minutes the worker:
  - stops the driver of a business that was removed, whose calls are off, or
    whose owner phone, caller ID, names, time zone or call rules changed;
  - starts the replacement only after the old driver has finished, so one
    business never has two;
  - restarts a driver that died;
  - leaves a business alone when the pool can't be read.
  - A stopped driver checks its stop before every dial and between the steps
    of a tick, so it never rings again, not even later in the same tick. A
    replacement reads the same call log, so it never makes a second morning
    call.
- A removed business's cached bridge is dropped, never closed, so a live call
  keeps its own.

**Deploy:** worker first (no new variables), then the web. An older web is
fine with the new worker: calls stay allowed until the web's first word. A
newer web with an older worker gets a 404, and the sweep resends after the
worker lands. Deploy this before the 4b proof, and run that proof once on
4b + 4c-1 together.

**Before deploy:** RoseDen or MetaMuse lists the live registry's non-pilot
records and their plans, and confirms the worker has `MWP_PILOT_BUSINESS_ID`
(or `MWP_WORKSPACE_DIR`) set for the pilot. The web's first sweep turns calls
off for Free and ended plans: those owners stop getting calls.

**Rollback:** redeploy the previous worker commit. Older code ignores and then
drops the stamps, so Free and ended plans get drivers again. When this worker
is redeployed, the web's once-a-day resend restores every business's word
within 24 hours; nothing needs clearing by hand. Never roll the web back
alone: an older web sends no "calls on", so an owner who re-subscribes would
stay off. Roll back web and worker together, or the worker only. Don't use
`MWP_SCHEDULER_DRIVER=off`, which stops the pilot's calls too.

**Proof (MetaMuse, staging, test numbers), added to the 4b proof:**
1. Change a test business's owner phone in the app. Within 5 minutes the next
   call rings the new phone, and there is exactly one morning call that day.
2. Cancel the test plan. Within 5 minutes no driver runs for it, and a dial.py
   or urgent call naming it is refused.
3. Restart the plan: calls come back.
4. After the first sweep, every listed non-pilot record's calls match its plan.
5. A Free test business gets no morning call, and a dial.py call naming it is
   refused.
6. A plan-end delivered after a re-subscribe leaves calls on.
7. Removing a test business stops its driver within 5 minutes.
8. The pilot's call works through all of it.

**Gaps:**

| Gap | WP | Date |
|---|---|---|
| Free's first-week morning calls (decided 2026-11-29); Free calls are off until the worker knows the plan dates | WP82c-4d | target 2027-01-22, the owner to confirm the 2027-01-15 base date |
| Trial end mentioned on the scheduled call | WP82c-4d | target 2027-01-22, the owner to confirm the 2027-01-15 base date |
| Save contact, the "calls you from" line, the plan-stop lines, lifting "Coming" (dark until the proof) | WP82c-4c-2 | target 2027-01-22, the owner to confirm the 2027-01-15 base date |
| An urgent call actually rings, proven before "Coming" is lifted | WP82c-4c-2 proof | after the Telnyx upgrade (owner, by ~2026-12-29) |
| Whether the owner's own "call me now" requests also follow the gate (product decision) | WP82c-4c-2 | decide by 2027-01-08 |

### WP82c-8: the owner's own number as the number WorkPal calls from (built 2026-12-15, not proven)

Owner decision, 2026-12-15: "Any business owner can use their number." Built
on #79, dark behind `MWP_OWN_CALLER_ID`.

**What the owner gets** (Settings > Business, trial and paid plans):
"WorkPal calls you from" with three choices: WorkPal's line (default), your
business number, and "Move your number to WorkPal — Coming". Choosing your
business number: WorkPal calls that number with a code (text only once
`MWP_OWN_CALLER_ID_SMS=1`), the owner types it in, and from then on WorkPal
calls them from it. The page says plainly that customers who call that number
still reach the owner as today. Free plans see "Your own number comes with the
trial and paid plans."

**How it stays honest:**
- The worker holds `TELNYX_API_KEY` and alone records "verified", only after its
  own successful check of the code for the number this business started. Never
  from the request, never from "Telnyx says verified" (verified numbers belong
  to the whole shared Telnyx account).
- The number is stored in its own field (`own_caller_id`), never in
  `caller_id`, and used only while checked at Telnyx within 36 hours (re-read
  every 12 hours), with the switch on and the business on
  `MWP_OWN_CALLER_ID_BUSINESSES` (comma ids, or `*`). Otherwise the calling line,
  or no call (as #77). The pilot never changes: it keeps the trunk's number.
- Refused before any send, with one generic answer: numbers outside the US
  mainland (Canada, the Caribbean, territories), toll-free, 900, N11, the 976
  exchange; the pilot's line; the calling line; any pool number; the owner's own
  phone; numbers the Telnyx account owns; another account's number.
- Limits, kept in a file beside the registry: 3 sends an hour and 10 a day per
  business, 5 a day per number, 15 a day per account, `MWP_OWN_CALLER_ID_DAILY_MAX`
  a day overall (default 20; support is emailed once, then sends stop); 5 wrong
  codes per business or per number hold it for an hour; a code lasts 15 minutes.
- Removed, or the plan ended: the number is dropped and forgotten at Telnyx
  unless another business on the account uses it.
- The shared outbound trunk is only ever created with the deployment's own
  number, never one business's caller ID. This applies with the switch off
  too; it only matters when the trunk is first created.
- No lock is held across a Telnyx call, and the pool is never read under the
  registry lock. Every send attempt counts toward the caps, refusals
  included. A code counts only when Telnyx answers with a verified time; a bad
  key or a Telnyx error is never booked as the owner's wrong code. A limits
  file that can't be read stops sends (fails closed). Removing works on any
  plan.
- Logs carry the last two digits only; codes are never stored or logged.

**Deploy:** worker first, then web, both with the switch off. RoseDen sets
`TELNYX_API_KEY` on the worker only. After the paid Telnyx upgrade, RoseDen makes
one manual call through the same LiveKit outbound trunk, with a verified (not
owned) number as caller ID, and checks it rings and how it shows on the phone.
Whether LiveKit and Telnyx accept a caller ID outside the trunk's number list
is unproven until then. Only then: `MWP_OWN_CALLER_ID=1` on both (the worker
restarts to start the twice-daily recheck; a Railway variable change redeploys),
with `MWP_OWN_CALLER_ID_BUSINESSES` naming staging test businesses. Until the
upgrade, keep the allowlist empty: a trial allows one verified number and 15
attempts in its lifetime.

**Rollback:** unset `MWP_OWN_CALLER_ID` on the worker: every business calls from
the calling line at once. Unset it on the web to hide the choice. Full undo:
redeploy the previous commits. Older worker code drops `own_caller_id` the next
time a record is saved, so owners verify again after a roll-forward. Numbers
verified at Telnyx stay on the shared account; if the feature is abandoned,
RoseDen deletes them in the Telnyx portal. The about $0.03 per verification is absorbed; no
per-use charge to the owner.

**Proof (MetaMuse, staging, test numbers, after the upgrade):**
1. Verify a test number in the app; the next scheduled call rings showing that number.
2. A number started but never verified still calls from the calling line.
3. Calling that number back reaches its own carrier, not WorkPal.
4. Remove the verification at Telnyx; after the next recheck the app shows
   "needs checking again" and calls come from the calling line.
5. The pilot's scheduled call is unchanged throughout, including right after
   the worker deploy (the trunk change).
6. Unset `MWP_OWN_CALLER_ID` on the worker only: the next call comes from the
   calling line.
7. A Free staging account sees "Your own number comes with the trial and paid
   plans." and the worker gets no request.

**Gaps:**

| Gap | WP | Date |
|---|---|---|
| Move your number to WorkPal (port in), or forward it, so WorkPal answers it | WP82c-9 | target 2027-02-28, the owner to confirm the 2027-01-15 base date |
| One email to the owner when their number lapses (the app shows it today) | WP82c-8b | built 2026-12-15 |
| Re-verify yearly, and when the owner's phone changes | WP82c-8b | built 2026-12-15 |
| Text-message codes (needs US texting registration confirmed by RoseDen) | WP82c-8b | when RoseDen confirms registration |
| Calls to the business's customers go out from the business's own WorkPal number (owner decision 2026-12-15). Pool numbers are LiveKit numbers that can't dial out today, so this needs numbers hosted on Telnyx, or LiveKit outbound on them | WP82c-10 | target 2027-02-28, the owner to confirm the 2027-01-15 base date; after the paid Telnyx upgrade |
| The owner's own verified number is never used for high-volume calls to customers, so a spam flag can't land on it (owner decision 2026-12-15) | WP82c-10 (a rule in the customer-calling path) | with WP82c-10 |

### WP82c-8b: confirming the owner's own number again (built 2026-12-15, not proven)

Built on #80, behind the same `MWP_OWN_CALLER_ID` switch. Worker, plus the web
passing two things it already knows; no screen change.

- **When it needs verifying again:** Telnyx no longer lists it (the twice-daily
  check), a year has passed since it was verified, or the owner's phone changed
  since. A year or a phone change is also checked at every call. Never because
  Telnyx couldn't be reached (after 36 hours unchecked it just stops being
  used, with no email).
- **What happens:** the number stops being used, the app shows "Your number
  needs checking again", and the owner gets one email. It names the number
  WorkPal really calls from now (worked out by the same rule calls use), or says
  plainly that WorkPal won't call from it:
  - Telnyx: "WorkPal is calling from its own line for now" — "We couldn't
    confirm (number) is still yours to call from, so WorkPal switched back to
    (line). Your calls haven't stopped. Verify it again in Settings > Business."
  - A year on: "Confirm your number for WorkPal" — "It's been a year since you
    confirmed (number) for WorkPal, so we need to check it's still yours. Until
    then, WorkPal calls you from (line). Your calls haven't stopped. Verify it
    again in Settings > Business."
  - A phone change: "You changed your phone: confirm your number again" — "You
    changed your phone in WorkPal, so we need to check (number) again before
    calling you from it. Until then, WorkPal calls you from (line). Verify it
    again in Settings > Business. Didn't change your phone? Email (support)."
  - No number to call from: subject "Your number needs checking again", ending
    "WorkPal won't call you from it until you verify it again in Settings >
    Business."
- For a year or a phone change the number is also removed at Telnyx (unless
  another business on the account still uses it), so it can be verified again.
- **A phone change in the app now reaches the worker.** Before this, a finished
  business was never sent again, so a new mobile stayed on the worker's old
  record (this also blocked #79's "change the owner's phone" proof step). The
  web now re-sends a finished business when its mobile changes; businesses
  set up earlier take today's phone as the baseline, so nothing is re-sent on
  upgrade.
- The web passes the owner's email with the code check and on every page load,
  so the address stays current. Numbers verified before this change carry no
  phone or email: they keep working, and get no email.

**Deploy:** after #80 is merged and proven: worker, then web. No new variables.
RoseDen confirms `RESEND_API_KEY` and `MWP_ALERT_FROM` are set on the worker.
The switch stays off for the pilot.
**Rollback:** redeploy the previous commits, or unset `MWP_OWN_CALLER_ID`. A
number already lapsed for a year or a phone change stays removed at Telnyx;
the owner verifies it again.
**Proof (MetaMuse, staging, after #80's proof):** change the test owner's phone
in Settings; within 30 minutes the app shows "needs checking again", exactly
one email arrives naming the right fallback number, and a real call comes from
that number. Verify again: the call comes from the owner's own number. The year
case is shown only with a backdated test record.

| Gap | WP | Date |
|---|---|---|
| Text-message codes | WP82c-8b follow-up | when RoseDen confirms US texting registration |
| The app says why (a year, a new phone), and the phone-change screen warns "Your business number will need verifying again." | WP82c-8c | built 2026-12-15 (below) |
| An owner who changes their login email and never opens Settings gets the lapse email at the old address | WP82c-8c | closed 2026-12-15: the app never changes the login email (Google or Microsoft sign-in; written once at first sign-in). The remaining case is a number verified before WP82c-8b with no stored address; it falls back to `user.email` in the business's company.yaml, which the web's provisioning writes from the owner's sign-in email. MetaMuse confirms no such record is left without an address |
| The 2026-12-15 test call's brief said it could not reach the owner's email (reading Gmail, not sending) | WP84 | built 2026-12-15 (see the WP84 section); proven when MetaMuse's call in that section reads the real brief |

### WP82c-8c: the app says which number and why (built 2026-12-15, not proven)

- Settings names the number and the reason: "It's been a year since you
  verified (609) 555-0131, so it needs verifying again.", "You changed your
  mobile number, so …", or "The phone company WorkPal uses can no longer
  confirm … is yours, …". The reason now comes before the "Verify again"
  button.
- Then what happens until it's verified, from the worker's own call-routing
  rule: "Until then, WorkPal calls you from its own line, (609) 555-0148." or,
  when there is no number to call from, "Until then, WorkPal won't call you."
  The old line claimed "WorkPal's line" even when there was none.
- The setup screen warns under the mobile field once a full, different number
  is typed: "Changing your mobile means verifying your business number again
  in Settings before WorkPal calls you from it." The
  web keeps only a yes/no on the business (never the number), set by a
  successful code check, a status read or a removal.
- A number verified before WP82c-8b (no stored address) now gets its lapse
  email at the owner's address from the business's own workspace.

**Deploy:** after #81: worker, then web (a new web on an old worker would
say "won't call" wrongly). No new variables; same `MWP_OWN_CALLER_ID` switch.
RoseDen confirms the pilot never shows the own-number card.
**Rollback:** web first, then worker; or unset `MWP_OWN_CALLER_ID`.
**Proof (MetaMuse, staging, with #81's proof):** after the phone change,
Settings names the number, says "You changed your mobile number" and names
the fallback number; typing a new mobile in setup shows the warning before
saving. Unset `MWP_CALLING_LINE_NUMBER` on staging for one check: the line
says WorkPal won't call. Then set `MWP_CALLING_LINE_NUMBER` back (staging
only, never railway-worker). MetaMuse lists any number verified before
WP82c-8b and whether its company.yaml has `user.email`.

### WP85: voice choice per business (built 2026-12-15, not proven)

Owner ask 2026-12-15: he doesn't like how WorkPal sounds (Jacqueline); each
business picks its voice from a short menu, like the assistant's name, and
the next call uses it. Cartesia stays the default; the provider sits behind
the menu.

- One catalogue (`voice_config.VOICES`) drives Settings, the setup wizard
  and the worker, so the app never offers a voice the worker can't speak.
  Each voice names its provider's model string.
- Menu (PM decided): Amanda, Allie (female, American), Charlotte (female,
  British), Alistair (male, British), Aarti (female, Indian), Krishna (male,
  Indian), Anele (female, South African), Pieter (male, South African).
  Default: Amanda. Jacqueline shows only for a business that already has her.
- Two honesty fixes: Settings offered "Female, Nigerian" (it was always
  Anele, South African), and "Allen, male, American" / the wizard's "Male ·
  American" had no voice behind them, so a woman spoke. Old choices now show
  as Anele, or as Amanda with "We don't have a male American voice yet. Your
  calls use Amanda. Pick another voice any time."
- A choice is stored as the bare voice id, which an older worker also speaks
  (rollback-safe), and the web mirrors that id. An unoffered voice is
  refused; re-sending the voice already shown (an open older tab) is ignored,
  so it never fails a save.
- When `MWP_TTS_VOICE` or `MWP_TTS_MODEL` is set on the worker, the
  deployment's own business is pinned and Settings says "WorkPal support set
  this voice for you. Ask us to change it." with the list greyed out.
- Fix: in registry mode the deployment's own business ignored its Settings
  voice (the session voice came from the environment alone). Its calls now
  speak its own choice unless the environment pins one.
- Setup wizard: three cards (Amanda, Alistair, Anele) and "More voices in
  Settings". Clips kept only where the code recorded them as that voice
  (Alistair, Anele), renamed; the Jacqueline and male American clips removed.

**Deploy:** after #82: worker, then web (the web keeps its own menu when an
older worker sends none). RoseDen first reads, on railway-worker,
`MWP_TTS_VOICE`, `MWP_TTS_MODEL` and `MWP_BUSINESS_REGISTRY`. Only a voice
pins: `MWP_TTS_VOICE`, or a model carrying one (`model:voice`). The image's
own bare `MWP_TTS_MODEL=cartesia/sonic-3` (Dockerfile) does not pin. If the
pilot is not pinned and has made no Settings choice, its calls move from
Jacqueline to Amanda on this deploy, as the owner asked; he then picks in
Settings. If it is pinned, Settings says so and RoseDen removes the setting
when the owner is ready. RoseDen and MetaMuse listen to `voice-alistair.mp3` and
`voice-anele.mp3` and confirm each is that voice.
**Rollback:** revert worker and web; stored ids still speak on the old
worker. Staging drill: pick Amanda, roll the worker back, place a call, a
voice speaks.
**Proof (MetaMuse, staging):** pick Allie in Settings; the worker log shows
`cartesia/sonic-3:<Allie's id>` on the next call and a listener confirms. A
second business keeps its own voice. A stored "female-nigerian" shows as
Anele with its note; a stored "allen" shows the male American note. Pilot:
after RoseDen's env check, the owner picks Amanda or Allie and his next real
call speaks it, log line attached.

| Gap | WP | Date |
|---|---|---|
| A male American voice (a Cartesia id listed by LiveKit) | WP85b | built 2026-12-15 (below): Blake; a listener confirms on staging |
| Preview clips for every voice in the menu; Lindy likely offers a bigger library with previews | WP85b-2 | target 2026-12-22 once the owner approves a few dollars of Cartesia render credit; nothing recorded before his yes |
| A Nigerian-accented voice: only ElevenLabs has one (ids in docs/voice-options.md), through LiveKit or our own ElevenLabs key; never promised on Cartesia | WP85c | owner's spend decision by 2027-01-05; no build or promise before his yes |

### WP85b: a male American voice (built 2026-12-15, not proven)

- Blake joins the menu after Allie: "Blake, male, American". His id comes
  from LiveKit's own Cartesia page ("Energetic American adult male",
  `cartesia/sonic-3:a167e0f3-df7e-4d52-a9c3-f949145efdab`), checked
  2026-12-15; recorded in docs/voice-options.md.
- Owners who picked "Allen, male, American" or setup's "Male · American"
  asked for a man and, since WP85, heard Amanda. They now hear Blake, and
  Settings says, until they pick again: "Your calls now use Blake, our
  male American voice. Pick another voice any time."
- Setup gets a Blake card (no clip yet; clips are WP85b-2).

**Deploy:** after #83: worker, then web. Run the staging listen test before
the pilot deploy. **Rollback:** revert; stored Blake ids still speak on the
WP85 worker (a bare id), and an older worker too, but #83's Settings can't
name him and shows Amanda while Blake speaks: tell those owners, or reset
their choice. **Proof (MetaMuse, staging):** pick Blake; the worker log shows
`cartesia/sonic-3:a167e0f3-…` on the next call and a listener confirms a
male American voice. A stored "allen" shows the Blake note.

### WP82c-5: a plan set to cancel, and two retry fixes (built 2026-12-14, not proven)

Built on #75. Web only; no worker change, no new switch.

1. **A plan set to cancel warns the owner.** The web now reads Stripe's
   `cancel_at_period_end` and `cancel_at`. An update older than the last one
   applied for the same subscription changes nothing, so a cancel and a renew
   delivered in reverse order can't leave the wrong state; a delete always
   applies. The period end is also read from the subscription item (newer Stripe
   API versions). While a plan with a number is set to cancel:
   - Home: "Your plan ends March 14. Then your number goes on hold." with a
     "Keep your plan" button that only opens Settings > Plan. Plain, no dismiss.
   - Settings hint (in place of the trial heads-up): "Your plan ends March 14.
     After that we hold this number for 90 days, then it can go to someone else.
     Keep your plan to keep it."
   - Settings > Plan: "Your trial ends March 14. You won't be charged." or "Your
     plan ends March 14. You won't be charged again.", the row label "Ends", and
     the Stripe button reads "Keep your plan".
   With no date known the lines say "Your plan is set to end."
2. **Cut:** our own trial-ending email (Stripe's covers it).
3. **A cap refusal is retried once a day** (sign-in, /api/me, and the sweep after
   its releases). Every refused try, and a try the worker didn't answer, restamps
   the day; a line refused before this is due at once.
4. **The week-long wait clock** survives pending -> refused -> pending.

**Deploy.** After #75. Web only. RoseDen checks the webhook still subscribes to
`customer.subscription.updated`, Stripe's trial reminder is on in live mode, and
the portal allows renewing a cancelled plan (and cancels at the period end).
MetaMuse confirms the pilot record has neither state.

**Rollback.** Revert the web. Older code's billing rebuild drops the new keys on
the next Stripe event; after a re-deploy the warning shows again from the next
subscription event.

**Proof (MetaMuse, staging).** A staging trial with a held number. Cancel in the
portal (set to cancel at the period end): the Home line appears, the button
opens Settings > Plan, and the Plan row reads "Ends <date>". Renew in the
portal: the line is gone. Advance a Stripe test clock past the trial end: the
number shows on hold (create the staging customer on a Stripe test clock
first, or the clock can't be advanced). Known edge: a cancel and a renew
stamped in the same second and delivered in reverse leave the wrong state
until the next event. Items 3 and 4 can't be shown on real data within a week;
they are proven by tests only. Until then: built, not proven.


### WP84: the brief reads the owner's email on a call, and never claims a clear plate after a failed read (built 2026-12-15)

**Cause, from the code.** The call's Gmail read runs `google_api.py` in a child process. Unless `--config` or `MWP_CONNECTIONS_CONFIG` is given (the worker gives neither), that child looks for the Google sign-in file only at `MWP_GOOGLE_TOKEN_PATH`, then at a fixed default in the home folder. The app's "connected" check looks further: `connections.yaml`, `company.yaml`, then `<workspace>/google-token.json`. The go-live checklist seeds `google-token.json` on the volume but never sets `MWP_GOOGLE_TOKEN_PATH`. So the app said "connected" while the call's read could fail. Then the brief, with no mail to report, said "Nothing needs you today. Enjoy it." That second part is a false claim on its own, whatever the cause.

**What changed (worker only, no switch).**
- Every `google_api.py` call now passes `--token-path` for the business's own sign-in file, found the same way the app finds it, from that business's own config (`paths.project_root`), never from a process-wide variable. An explicit `MWP_GOOGLE_TOKEN_PATH` or `MWP_CONNECTIONS_CONFIG` still wins.
- Side effect, on purpose: approved sends, drafts and calendar writes use the same file, so they act from the account the app shows as connected.
- A read that failed says "I couldn't reach your email...". A read that partly failed says "I could only read part of your email...". Either way the brief ends with "Nothing else I could see needs you today." instead of "Nothing needs you today. Enjoy it."
- The go-live checklist now names the secret the code reads, `MWP_GOOGLE_OAUTH_CLIENT_SECRET`.

**Deploy.** Worker only, with PR #84 (WP85b), which waits behind the whole chain (#55 to #83). No new variables, so it is safe before RoseDen's Railway step. If `MWP_GOOGLE_TOKEN_PATH` is already set on the worker, the token choice does not change. Rollback: RoseDen redeploys the last good `railway-worker` commit.

**Before deploy (MetaMuse).** Check whether both `~/.myworkpal/jobos/google-token.json` and `<pilot volume>/google-token.json` exist on the worker. If both do, confirm they are signed in to the same Google account and neither is expired. Otherwise this change could switch the pilot to a different or expired sign-in. Confirm `MWP_MULTI_BUSINESS` is off in production.

**Diagnosis for MetaMuse (names only, no values, no message content).**
1. In the worker log around the 2026-12-15 call, find `mail_search failed:` and copy its prefix exactly: `NOT_AUTHENTICATED: no stored Google token`, `... is unreadable`, or a Google error such as `invalid_grant`. The line's `expected a token at <path>` shows which file the read used.
2. If there is no such line, run one read in the worker shell with its output thrown away, keeping only the exit code: 0 worked, 2 not signed in, 1 Google error.
3. If the log shows `owner brief: collect failed`, the brief failed as a whole and this fix does not touch that cause; report it as a new gap.
4. Read the email entry in the pilot's `connection_health.json`, and confirm whether `MWP_GOOGLE_TOKEN_PATH` is set on the worker.
If the cause is an expired or revoked sign-in, this fix does not cure it: the owner reconnects Google, and WP84 still stops the false clear plate.

**Proof.**
- On the pilot line, the brief names one sender or subject the owner confirms was unread in their inbox at call time, and the worker log shows no `mail_search failed` for that call.
- Negative: on a non-pilot staging test business with no sign-in file, the brief says it couldn't read email and never says "Nothing needs you today. Enjoy it."
Until both run: built, not proven.

**Gaps found by the trace.**

| Gap | WP | Date |
|---|---|---|
| The inbox scan job's token choice could follow a process-wide setting | WP84 | fixed in this package (the token comes from each business's own config) |
| Two calls refreshing the Google sign-in at once can overwrite each other's file (fixed temporary name) | WP84b | built 2026-12-15 (see the WP84b section) |
| With several businesses on one worker, a process-wide `MWP_GOOGLE_TOKEN_PATH` would let another business's call use the pilot's Gmail | WP84b | built 2026-12-15 (see the WP84b section); no longer blocks `MWP_MULTI_BUSINESS` once WP84b is deployed and its staging proof and the pilot-brief check pass. Other open blockers on `MWP_MULTI_BUSINESS` still apply |
| The scope check accepts any Gmail scope, so a sign-in without read access shows "connected" | WP84c | built 2026-12-15 (see the WP84c section) |

### WP84b: each business reads Google with its own sign-in, and a refresh never corrupts the file (built 2026-12-15)

**What changed (worker only, no new switch).**
- **With several businesses on one worker (`MWP_MULTI_BUSINESS=1`), another business never falls back to the served business's sign-in.** For a business whose workspace is not the worker's own (`MWP_WORKSPACE_DIR`), the Google helper ignores the worker's `MWP_GOOGLE_TOKEN_PATH` and `MWP_CONNECTIONS_CONFIG` for the token, always names that business's own sign-in file, and starts the Google child process without `MWP_GOOGLE_TOKEN_PATH`. With no sign-in of its own, the read fails as "not signed in" and the brief says it couldn't reach email; it never reads the pilot's inbox.
- **The pilot can't lose its own sign-in over how its path is written.** A workspace counts as the worker's own if its root resolves to `MWP_WORKSPACE_DIR`, or if the worker's `MWP_GOOGLE_TOKEN_PATH` file sits inside it.
- **With multi-business off (production today), nothing changes.**
- **Saving a refreshed sign-in uses a unique temporary file per writer**, then one atomic rename. Two calls refreshing at once can no longer rename each other's half-written file into place. A failed write leaves the old file whole and no temporary file behind. This part applies everywhere.

**Deploy.** Worker only, after #85 is on the worker. No new variables. Rollback: redeploy the last good `railway-worker` commit; no state changes. Before `MWP_MULTI_BUSINESS` ever goes on, RoseDen or MetaMuse confirms on the live worker that the pilot's `paths.project_root` (company.yaml) resolves to `MWP_WORKSPACE_DIR`, or that `MWP_GOOGLE_TOKEN_PATH` points inside the pilot workspace.

**Proof (MetaMuse).**
- Staging worker with `MWP_MULTI_BUSINESS=1` and `MWP_GOOGLE_TOKEN_PATH` set to business A's absolute sign-in path, the way production sets it (RoseDen confirms). A stands in for the pilot.
- B with no sign-in: B's brief says it couldn't reach email, and the log's `expected a token at` names B's workspace. B with its own dummy Google sign-in: B's brief shows B's test email and none of A's.
- A's brief still reads A's inbox.
- With A's access token forced to expire, two calls to A at the same moment both finish. The sign-in file is valid JSON, and no `*.tmp` files remain in its folder.
- After the production worker deploy: the pilot's next real brief reads the owner's email (MetaMuse checks the call or the log).
Until these run: built, not proven.

**Gaps.**

| Gap | WP | Date |
|---|---|---|
| The calendar-manager skill's own scan (`calendar_scan.py`) starts `google_api.py` without the per-business rule. It is not on the worker's call or brief path today | WP84c | built 2026-12-15 (see the WP84c section) |
| Another business's Google child process still inherits the worker's `MWP_CONNECTIONS_CONFIG` (only the OAuth client names are read from it; the sign-in path is overridden) | WP84c | built 2026-12-15 (see the WP84c section) |
| Service-account writes (`GOOGLE_SERVICE_ACCOUNT_JSON` / `GOOGLE_SERVICE_ACCOUNT_PATH`: drafts, calendar with Meet, contacts) are worker-wide. A non-served business whose config names a `delegate_email` would act through the served business's delegation. `MWP_MULTI_BUSINESS` stays off until this closes | WP84d | built 2026-12-15 (see the WP84d section) |

### WP84c: Google counts as connected for email only when the brief can read the inbox (built 2026-12-15)

**What changed (worker and web, no switch).**
- **One rule for "can read email":** the grant must include `gmail.readonly`, `gmail.modify` or full mail access (`https://mail.google.com/`), written in full or short form, separated by spaces or commas. A sign-in with only `gmail.send`, `gmail.compose`, `gmail.metadata` or `gmail.labels` used to show "connected" while every read failed. Now the worker's check (`voice_config.gmail_read_granted`, including Composio-held connections whenever Composio reported the grant) and the app's Composio callback ("partial") both say no. A test keeps the app's and worker's scope lists the same.
- **Tomorrow's prep checks the calendar grant, not the mail grant**, so a grant that can read the calendar but not mail no longer hears "Calendar is not connected".
- **The "partial" connect result now says:** "Google is connected, but WorkPal can't read your email yet. Choose Connect again and tick every box Google shows."
- **The calendar-manager scan** (`calendar_scan.py`) uses the same per-business sign-in rule as the brief. On a single-business install with neither `MWP_GOOGLE_TOKEN_PATH` nor `MWP_CONNECTIONS_CONFIG` set, it now reads the workspace's own sign-in, the same file the brief reads.
- **With multi-business on, another business's Google child process** no longer inherits the worker's `MWP_CONNECTIONS_CONFIG`. It gets `--config <its root>/connections.yaml` when that file exists, so its own OAuth client names are used. Otherwise it uses the default names, which `connection_health` already requires.

**Deploy.** Web and worker, both after #86, in either order. No new variables. Rollback: redeploy the last good `railway-web` and `railway-worker` commits; nothing is migrated.

**Before deploy (MetaMuse).** Confirm that the `scope` line in the pilot's sign-in file lists `gmail.readonly`, `gmail.modify` or `https://mail.google.com/`, and a calendar scope. Read the scope names only, never the tokens. If the pilot is on Composio, check the stored `scope` list the same way. If a scope is missing, the pilot shows "not connected" after deploy, which is the truth: the owner reconnects Google.

**Proof (MetaMuse, staging).**
- Connect a dummy business through our own Google sign-in and untick "read your email" on Google's consent screen. The app and the call both show email as not connected. Reconnect with it ticked, and both show connected.
- The pilot shows email connected before and after deploy, and its next brief names at least one real inbox item.
- If MetaMuse can't narrow a Composio grant, record the Composio half as not proven; never use a hand-edited token.
Until these run: built, not proven.

**Gaps.**

| Gap | WP | Date |
|---|---|---|
| A send-only Google grant shows a "Connect your email" row while the Google section and Gmail card still say Connected. Needs one "connected but can't read mail" flag and a "Let WorkPal read your email" row (Reconnect for Composio, Email support for the owner's own sign-in) | WP84e | built 2026-12-15 (see the WP84e section) |
| On the call, a grant that never had mail access hears "The connection has stopped working". Accurate in what to do, loose in why | WP84e | built 2026-12-15 (see the WP84e section) |

### WP84d: another business never writes through the served business's Google service account (built 2026-12-15)

**What changed (worker only, no new switch).**
- **With several businesses on one worker (`MWP_MULTI_BUSINESS=1`), only the served business uses the worker's service-account key** (`GOOGLE_SERVICE_ACCOUNT_JSON` or `GOOGLE_SERVICE_ACCOUNT_PATH`), which carries that business's domain-wide delegation. Another business gets a key only if its own config names a key file inside its own workspace and not inside the served one. Without one, Gmail drafts and Drive untrash fail plainly, even after the owner's yes ("gmail.draft requires google.service_account_path ..."). Calendar invites with Meet and contacts writes use that business's own Google sign-in instead. None act through the served business's domain.
- **If multi-business is on but the worker's own workspace (`MWP_WORKSPACE_DIR`) or a business's root is unknown, no business uses the key.**
- **Another business's Google child process and engine environment drop `GOOGLE_SERVICE_ACCOUNT_JSON` and `GOOGLE_SERVICE_ACCOUNT_PATH`** (`_child_env`, `SERVED_ONLY_VARS`).
- **The "which business is this" rule now lives in one module** (`shared/scripts/providers/workspace_scope.py`), shared by the sign-in (WP84b/c) and the service account.
- **With multi-business off (production today), nothing changes.**

**Deploy.** Worker only, after #87. No new variables. Rollback: redeploy the last good `railway-worker` commit; no state changes. RoseDen confirms `MWP_MULTI_BUSINESS` is off on the live worker, and whether `GOOGLE_SERVICE_ACCOUNT_JSON` or `GOOGLE_SERVICE_ACCOUNT_PATH` is set there at all (if neither is, this WP is purely defensive).

**Proof (MetaMuse, staging, `MWP_MULTI_BUSINESS=1`, two dummy businesses A (served) and B).** The A step needs a service account with domain-wide delegation for a test Workspace domain; MetaMuse confirms staging has one, or records that step as not proven.
- Approve a Gmail draft for B: B's approval card and audit show it failed with "requires google.service_account_path"; A's Drafts are unchanged.
- Approve a calendar invite with Meet for B (B signed in with its own Google): the event is in B's calendar, nothing in A's.
- Approve a draft for A: it's created in A's Drafts as before.
- Production (flag off): one pilot brief and one approved pilot write behave as before.
Until these run: built, not proven.

**What this means for multi-business.** With WP84b, WP84c and WP84d deployed and proven, the Google rows that block `MWP_MULTI_BUSINESS` are closed. Still open before it goes on: WP82c-carrier, WP82a-3b, WP82d, WP82b, and WP84b's pilot-brief and `project_root` checks.

After WP84b/c/d, another business couldn't make Gmail drafts or restore Drive files. WP84f (its own key) and WP84h (drafts and restore through its own sign-in, when no delegate is set) close that; WP84d's refusal still applies to a business set up for a key that it doesn't have.

**Gaps.**

| Gap | WP | Date |
|---|---|---|
| Another business can't create Gmail drafts or untrash Drive files until it has its own key; per-business keys need a provisioning step | WP84f | built 2026-12-15 (see the WP84f section) |
| For another business, the draft and untrash refusal text still tells the operator to set `GOOGLE_SERVICE_ACCOUNT_PATH`, which can't help it | WP84f | built 2026-12-15 |

### WP84f: support installs a business's own Google service-account key (built 2026-12-15)

**Why an operator step.** A key with domain-wide delegation is made by the business's own Google Workspace admin in their Admin console; WorkPal can't make one. Support installs the key file the admin hands over.

**What changed (worker only, no switch).**
- **`python -m mwp_voice.business_sa_key install | status | remove --business-id B`.** Install takes `--key-file <path>` (or `-` for stdin, so no copy stays on disk) and `--delegate <email>`.
  - The key goes to `<root>/secrets/google-service-account.json`, 0600 (folder 0700), through a fresh temp file; the `company.yaml` edit (`google.service_account_path`, `google.delegate_email`) lands as direct keys of the `google` section, is checked to load before it's written (or nothing changes), and holds the file's lock, which provisioning now takes too. Owner Settings saves don't take that lock yet (gap row below).
  - Refused: an unknown business; the served business (its key stays in the worker's secret) or a workspace inside/containing it; a malformed key (checked by loading it, no network); any of the worker's own keys (secret, path and config are all compared), and fail closed if a named one can't be read (if none is visible, it installs with a warning, and the check on every use still applies); a key already installed for another business; a delegate that isn't a plain address, is on gmail.com, is on the served business's domains or another business's delegate domain, or (without `--allow-other-domain`) isn't on this business's own email domain; a different key or delegate already set (without `--replace`); a linked `secrets/` folder or key path.
  - Output and the workspace audit line (`service-account-audit.jsonl`) name domains and a short hash of the key id only, never key material or the full service-account address.
  - `status` reports `installed` and `usable` (whether the check on every use accepts the key right now).
  - If `status` shows `installed: true, usable: false`, check the worker's own key first: a worker key that can't be read here (for example one mounted through a link) makes every other business's key fail closed.
  - Remove clears the config first, then deletes only the fixed key file (never a path read from config) and leftover temp files. It says plainly that this doesn't revoke the key: the business's admin must delete it or revoke delegation in Google.
- **Checked on every use, not only at install:** another business's key counts only if it's the fixed file, readable, not any of the worker's keys (so a later rotation can't reopen the hole), and delegated outside the served business's domains. Its key settings are read from its `company.yaml` on disk each time, so an install or remove takes effect without restarting the worker.
- Under Hermes the served business still prefers the secret; this voice-worker step has no reliable "running under Hermes" signal, and `MWP_MULTI_BUSINESS` exists only on the voice worker, so no Hermes refusal was added.
- **Refusal text:** for another business, drafts, Drive restore and contacts now say "no service-account key for this business: support installs one with python -m mwp_voice.business_sa_key install". The served business keeps today's text. (WP84h then sends drafts and Drive restore through the business's own sign-in when it has no key, so only contacts keep this text.)
- **Data sync never commits a key:** `secrets/` is in the data repo's ignore list, and `sync push` refuses if a key is already tracked.

**Deploy.** Worker only, after #90; no new variables. RoseDen confirms business workspaces are on a persistent volume (or installed keys vanish on redeploy), that approved actions run on the worker, and that a key can be piped to the command's stdin over Railway's shell. If it can't, the key file lands on the container: delete it right after the install. Rollback: redeploy the last good `railway-worker` commit, run `remove` for each installed business, and delete the admin's source key file from wherever it was staged.

**Proof (MetaMuse, staging, `MWP_MULTI_BUSINESS=1`, dummy business B with its own test Workspace domain and admin).**
1. `status` for B: not installed. With B's `delegate_email` set, a draft for B (after the owner's yes) fails, and its card and audit show the new text. (Without a delegate, WP84h sends it through B's own sign-in instead; check contacts, which keep this text.)
2. `install` B's test key and delegate (key on stdin). `status`: installed; file 0600 inside B's workspace.
3. A draft for B (after yes) lands in B's domain mailbox, never the pilot's; calendar and contacts for B go through B's key.
4. Installing the pilot's key for B, and a pilot-domain delegate, are both refused.
5. `remove`: B is back to the refusal (a contact for B, or a draft while B's delegate is still set).
6. Worker logs hold no `private_key`.
Without a second Workspace domain, steps 2, 3 and 5 stay "built, not proven"; unit tests don't count as proof.

**Gaps.**

| Gap | WP | Date |
|---|---|---|
| Most small businesses have no Workspace admin (many use gmail.com) and can never make a delegation key. Gmail drafts and Drive restore for another business should go through its own Google sign-in (the `gmail.compose` scope is already granted), as calendar and contacts already do | WP84h | built 2026-12-15, not proven (see the WP84h section) |
| Owners can't upload their own key in the app; it's support-run | WP84i | target 2027-04-01 |
| The key-reuse check across businesses runs at install only (two installs at the same moment can both pass it); at use time only the worker's keys are checked | WP84i | target 2027-04-01 |
| Owner Settings saves rewrite `company.yaml` without the lock the key install takes, so a save at the same moment as an install could undo it | WP84i | target 2027-04-01 |

### WP84h: drafts and Drive restore through the owner's own Google sign-in (built 2026-12-15)

**Why.** Most small businesses have no Google Workspace admin (many use gmail.com), so they can never make the service-account key WP84f installs. Their drafts and Drive restores failed. Lindy drafts through the user's own sign-in, and our calendar invites already fall back that way.

**What changed (worker only, no switch).**
- **With no service-account key, a Gmail draft goes through the business's own Google sign-in** (`google_api.py gmail draft`, which now checks for `gmail.compose`, `gmail.modify` or full mail) and lands in the owner's own Drafts. With a key (the pilot today), the service-account path is unchanged.
- **Drive restore the same way:** a new `google_api.py drive untrash` (needs the `drive` scope, already asked for at sign-in).
- **Still only after the owner's yes:** both run inside the existing guarded actions; nothing new is guarded or unguarded.
- **Another business uses only its own sign-in,** never the served business's token (WP84b) or key (WP84d).
- **When the sign-in route is never used** (it refuses instead, and nothing is created):
  - a delegate is configured (`google.delegate_email`) but the key is missing. The sign-in may be a different mailbox from the one approved, so the pilot never switches route silently if its key goes missing; it gets today's error plus a warning. Another business set up for a key gets WP84f's "support installs one" text.
  - `MWP_MULTI_BUSINESS` is on and the worker can't tell which business's folder this is (no project root, or no `MWP_WORKSPACE_DIR`).
- **Failures say why:** a missing scope gives `SCOPE_NOT_GRANTED` (which the reconnect check already reads); an older external `google_api.py` without the command says so plainly; an unreadable reply says the draft may have been made and to check Google before retrying.
- Drive file ids go after `--`, so an id starting with a dash can't be read as an option.
- The result carries `via: sign_in`, so the audit shows which route ran.

**Deploy.** Worker only, after #91; no new variables. RoseDen first confirms the pilot's service-account key is set on the worker (so the pilot keeps its route) and `MWP_MULTI_BUSINESS` is off in production. Rollback: redeploy the last good `railway-worker` commit (drafts for a business without a key fail again, as before).

**Proof (MetaMuse, staging).**
1. A dummy business on a gmail.com sign-in, no key and no delegate: approve a draft. It appears in the Drafts of the account that signed in; the audit shows `via: sign_in`.
2. Trash a test file in that account's Drive, approve the restore: it's back.
3. With `MWP_MULTI_BUSINESS=1` and that business not the served one: the draft lands in its own Drafts, never the pilot's.
4. The pilot's draft still goes through its service account (audit shows no `via: sign_in`).
5. Reconnect the dummy business with Gmail drafts and Drive unticked, approve a draft: it fails with the reconnect reason (`SCOPE_NOT_GRANTED`), not a raw error dump, and Home asks for a reconnect.
6. On staging only, unset the pilot's key: a pilot draft is refused with the delegate error and nothing lands anywhere. Restore the key.
Until these run: built, not proven.

**Gaps.**

| Gap | WP | Date |
|---|---|---|
| `gmail.compose` and `drive` are restricted Google scopes. Before many outside owners sign in, Google must verify the WorkPal OAuth app (a security assessment); until then sign-in is capped at 100 test users and shows an "unverified app" screen | WP84j (RoseDen and the owner) | runbook built 2026-12-15 (docs/GOOGLE_VERIFICATION.md); approval target 2027-03-01 |
| Restoring a file from a shared drive through the owner's sign-in doesn't pass `supportsAllDrives`, so shared-drive files can't be restored that way (My Drive works) | WP84j | built 2026-12-15 |

### WP84j: ready for Google's app verification (built 2026-12-15)

**Why.** WorkPal's own Google sign-in asks for restricted scopes (`gmail.readonly` for the brief, `gmail.compose`, `drive`). Until Google verifies the app, outside owners see an "unverified app" screen and new sign-ins stop at 100 users. Verification is a Console process for RoseDen and the owner; this WP makes the code and pages ready for it.

**What changed.**
- **Public addresses:** `/privacy` and `/terms` (web) send (302) to the existing privacy and terms pages, so the consent screen has plain links. The page text is in the static HTML, so a crawler that doesn't run scripts still reads it.
- **"Your Google data" on the privacy page:** everything WorkPal reads (email, calendar, contacts, Drive files, sheets) and that it acts only after a yes; the services that see data to do the work (Anthropic's Claude, LiveKit and Cartesia, Composio when used); never used to train AI models; no one at My Work Pal reads it unless the owner asks about something specific, for abuse or security, or by law; the Limited Use statement; how to disconnect.
- **Shared-drive restore** through the owner's sign-in (`supportsAllDrives`), closing WP84h's gap.
- **Runbook:** `docs/GOOGLE_VERIFICATION.md`: each scope and its justification, the steps in order, the demo video, the security assessment (CASA: about $500-$4,500 to the assessor, renewed yearly), dates.

**Plainly, for launch:** until Google approves, a public launch on WorkPal's own Google sign-in is capped at 100 Google owners, for good, counting the pilot and test accounts. Microsoft and Composio-held connections aren't affected (RoseDen confirms Composio's Google app is verified for these scopes).

**Deploy.** Web first (pages), then the worker (restore), after #92; no new variables and no scope change, so nobody signs in again. Rollback: redeploy the last good commits (the addresses 404 again).

**Proof (MetaMuse).**
1. On `myworkpal.jobos.us`, signed out, `/privacy` shows "Your Google data" and `/terms` shows the terms.
2. Google's consent screen shows the WorkPal name and the privacy and terms links.
3. Trash a file in a test Workspace shared drive, approve the restore through the owner's sign-in: it's back.
Verification itself is proven only when Google approves the app.

**Gaps.**

| Gap | WP | Date |
|---|---|---|
| Production answers on a Railway address we don't own: serve the web app on `myworkpal.jobos.us`, move `MWP_PUBLIC_BASE_URL`, the Google and Microsoft return addresses and the Stripe webhook; check whether the Google app is still in Testing (sign-ins expire every 7 days) | WP84j step 0 (RoseDen, then MetaMuse) | 2027-01-08 |
| Branding, demo video and submission in the Google Console | WP84j (RoseDen and the owner) | 2027-01-22 |
| Security assessment (CASA) booked and passed; then yearly renewal | WP84j (RoseDen) | target 2027-03-01, fallback 2027-04-15 |
| Stop asking for `drive.readonly` (covered by `drive`; PM decided 2026-12-15 to keep `drive`, `drive.file` only as a fallback if Google refuses it): **built in WP84k 2026-12-15**; RoseDen removes it from the Console's Data Access page before the video | WP84k (RoseDen for the Console) | 2027-01-12 |
| The privacy page doesn't say how long data is kept; needs the owner's retention decision. WP84k's inventory (2026-12-15): nothing that holds Google-derived content is deleted automatically. Meeting notes with full transcripts, wiki pages, the review queue, the audit log and run logs are kept until support deletes the workspace by hand; the 30-day clean-ups exist only as manual commands | WP84k (owner decides the promise) | 2027-01-12 |
| Build the retention the owner picks: scheduled clean-up of old queue items, events and run logs; a time limit on meeting notes, transcripts and daily caches; meeting-bot media deleted at the provider after capture | WP84l | 2027-01-26 |
| Account and workspace deletion is manual (support, by hand); no delete code exists, and disconnecting Google removes only a Composio sign-in, never WorkPal's own Google sign-in or any stored content | WP84l | 2027-01-26 |
| Meeting titles appear in the worker's platform logs (meeting bot driver) | WP84l | 2027-01-26 |
| Privacy page named Anthropic's Claude as today's model, but the code's default is Google's Gemma through LiveKit: WP84k names Gemma; RoseDen confirms which runs in production (`MWP_LLM_MODEL`) and that its no-training terms hold | WP84k (RoseDen) | 2027-01-12 |
| Microsoft publisher verification for outside companies' sign-ins | WP69b | as tracked there |

### WP84e: Google connected but can't read mail gets one plain row and an honest line (built 2026-12-15)

**What changed (worker and web app, no switch).**
- **Settings sends `email_read_missing`:** true only when the workspace holds a live Google connection whose reported scopes are known and include no mail-read scope (a send-only grant). Unknown scopes or no connection give false, so nothing shows on a guess.
- **Home's setup card shows one row instead of "Connect your email"** beside a Google card that says Connected. The card title becomes "Needs your attention". The row: **"Let WorkPal read your email"** (or "email or calendar"), "Google is connected, but WorkPal can't read your inbox, so your brief leaves it out."
  - With the Composio bridge: "Tap Reconnect and tick every box Google shows." and **Reconnect**.
  - On the owner's own sign-in: "Email support@jobos.us and we'll reconnect it within one business day." and **Email support**. The ask is recorded in the workspace for the operator (the support route accepts this case).
  - Once support has been told, the row reads "We're letting WorkPal read your email".
- **The brief and the call say why:** a Google read refused with `SCOPE_NOT_GRANTED` is a new state, `no_access`, not "reconnect".
  - Spoken: "WorkPal doesn't have permission to read your email yet, so I've left it out. Open the app to let me in." The in-call line points to "the first item on Home". It's never "The connection has stopped working".
  - Support gets the same once-only alert as for a reconnect, so a send-only grant on the owner's own sign-in is never left waiting.
  - Google only: a Microsoft 365 permission gap stays "reconnect" (it's an admin-consent problem, and the row speaks of Google). A revoked or expired Google sign-in still says reconnect.

**Deploy.** Worker first, then web, after #88. No new variables. Rollback: redeploy the last good `railway-web` and `railway-worker` commits; an older app ignores the new field.

**Proof (MetaMuse, staging).**
- Connect a dummy business through our own Google sign-in with "read your email" unticked. Home shows "Let WorkPal read your email" and no "Connect your email" row; Email support records the ask in the workspace.
- That business's next brief, on the call, says WorkPal doesn't have permission to read email yet, and never "stopped working".
- Reconnect with it ticked: the row is gone and the next brief reads the inbox.
Until these run: built, not proven.

**Gaps left (WP84g, target 2027-01-19): built 2026-12-15, see the WP84g section.**

### WP84g: the tiles and Settings agree with Home's "can't read" row (built 2026-12-15)

**What changed (web app only, no switch).**
- The Gmail and Calendar tiles read the same signal as Home's row: the last run's `no_access`, or the settings flag `email_read_missing` before any run. Their pill names what can't be read: **"Can't read inbox"** or **"Can't read calendar"** (a dead sign-in still reads "Reconnect needed"). The record and the settings load together, so no tile flashes "Connected" first.
- The tile's dialog says "Google is connected, but WorkPal can't read your inbox, so your brief leaves it out.", then "Tap Reconnect and tick every box Google shows." (Composio) or the Email support line (our own sign-in), with the matching button.
- Settings' Google section says the same ("Tap Reconnect Google and tick every box Google shows." to match its button), never "The connection to Google stopped working".
- Once support has been told, the dialog and Settings say "Our support team has been told and will fix it within one business day. Nothing to do on your side." and hide Email support, as Home does.
- A passing failure (`retry`, `partial`) still marks nothing.

**Deploy.** Web only, after #89. Rollback: redeploy the last good `railway-web` commit.

**Proof (MetaMuse, staging).** With the WP84e dummy business (send-only grant): Connected apps shows Gmail as "Can't read inbox", its dialog and Settings say WorkPal can't read the inbox, and none say "stopped working". Reconnect with read ticked: all three return to Connected after the next brief. Until then: built, not proven.

## Deliberately later

- The text channel (SMS, iMessage, WhatsApp), by the owner's decision on
  2026-12-04.
- Purchases on the owner's behalf (MyCo Pay).
- Computer use and browser sign-ins.

## Order and dependencies

```
Before launch:  Telnyx account sitting · live retest call · WP66a (done) · WP70 (owner only) · WP72 (direct) · [WP71 if proven]

WP66a (done: MCP) ─► operator sitting ─► WP66b ─► WP67 ─► WP68 ─► WP74, WP75
                                                     └─► WP69a (operator-assisted) ─► WP69b ◄── Enterprise or own OAuth; Google verification (started 2026-12-04)
WP70, WP71, WP72, WP73, WP76, WP77: direct paths, alongside Phase A
```

## What Ibrahim decides or provides (names only, never values)

| For | What |
|---|---|
| Outbound calls | Done 2026-12-15: the Telnyx account is paid, and a test call rang the owner's handset from the 732 number. Open from that call: the brief could not read the owner's email (gap row, WP84) |
| Composio bridge | A Composio account owned by JobOS; `COMPOSIO_API_KEY` on railway-worker; Composio's retention and training terms confirmed; privacy policy names Composio as a processor |
| WP66a | Done |
| WP66b | Operator sitting: MCP on for "JobOS Pilot"; `MWP_ACTIVEPIECES_MCP_TOKEN` on railway-worker; Google secret re-entered in the hub, then the old Nov 27 secret deleted; decide whether to upgrade 0.82.0 |
| WP69a | Agree that onboarding is operator-assisted at launch |
| WP69b | Enterprise budget, or our own OAuth per app; which accounts own the Slack, Intuit and Microsoft apps. Google verification started 2026-12-04 (`myworkpal.jobos.us`) |
| WP70 | Slack event subscriptions turned on; `MWP_SLACK_SIGNING_SECRET` on the service that receives events (web service, unless RoseDen finds worker ingress); `owner_user_id` in the pilot's connections |
| WP71 | Which meetings WorkPal joins (`meetings.auto_join`); confirm `RECALL_API_KEY` is set; which service receives Recall webhooks, if webhooks are used |
| WP72 | Whether the pilot's Google token has the Drive, Sheets and Docs scopes; owner re-consent only if it doesn't |
| WP73 | A Microsoft app registration; a test tenant; `M365_REFRESH_TOKEN` and the tenant id from the one-time consent |
| WP74 | An Intuit sandbox company now; later a real QuickBooks Online company, Intuit's production review, and the terms and privacy URL fix |
| WP75 | Which CRM; then the env name of its API credential |
| WP79a | A paid Composio plan with zero retention (it covers our own OAuth apps on paid plans; Composio's managed apps only on Enterprise); Composio's callback added as a redirect on the Intuit app; the QuickBooks auth config on our Intuit app (sandbox now, production keys for real owners); `MWP_COMPOSIO_AUTH_QUICKBOOKS` on the worker |
| WP79a-2 | Composio's callback on the Microsoft app; a HubSpot auth config; for HubSpot on Composio's own app, zero retention needs Enterprise, so decide: Enterprise, our own HubSpot app first, or the disclosure without the "keeps no copy" line |
| WP79b-2 | The HubSpot auth config created and `MWP_COMPOSIO_AUTH_HUBSPOT` set (not set in production today); write scopes on the HubSpot auth config (contacts, deals, notes, tasks); owners reconnect if they are added later; argument shapes for the create tools and the default association confirmed in the sandbox |
| WP79b | Composio's argument shapes for `HUBSPOT_UPDATE_DEAL` and `QUICKBOOKS_SEND_INVOICE` confirmed in the sandbox; a team inbox MetaMuse controls for the invoice proof; Intuit production keys before real owners' invoices go out |
