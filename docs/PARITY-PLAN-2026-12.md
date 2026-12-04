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

## Where we start (facts, not hopes)

- **What works today.** WorkPal's tools run through direct providers:
  Google mail and calendar, the phone line, the in-app call, and the
  brief. Slack, Drive, Sheets and Docs are wired directly but not proven
  live. The pilot's Google token is recorded with 15 scopes, including
  Drive, Sheets and Docs (`STATUS-AND-WIRING.md` §2.4). This is to be
  checked before WP72.
- **The hub.** It is a self-hosted Activepieces in the same Railway
  project. Nine connections were recorded Active on 2026-11-29, and the
  catalog holds about 780 apps.
- **Nothing calls the hub.** On 2026-11-30 the team decided the engine
  stays on direct providers (`docs/wiring-audit-2026-11-30.md`, item 5).
  **This plan reverses that decision on the owner's word.**
- **Unknown: how WorkPal can reach the hub.** The audit records "hub
  auth is OAuth and no static token exists". The design in
  `docs/activepieces-integration.md` assumes an MCP server for each
  project, reached with a token. Neither is verified, and neither is
  whether projects can be created per business on the free community
  edition. WP66a settles all three before anything is built on the hub.

## Launch cut (launch week of 2026-12-07)

**Before launch:**

1. The Telnyx 403 fix (outbound calls).
2. The live retest call (an approval runs end to end).
3. WP66a (hub check and decision).
4. WP70, owner only (Slack).
5. WP72 (Docs, Sheets and Drive on the direct path).
6. WP71, only if a real meeting proves it in time.

**After launch:** WP66b–69, WP73–77.

**Self-serve sign-up for any business that uses Gmail cannot launch until
Google verifies the app** (restricted scopes: a security assessment that
takes weeks). Until then, launch is open to test users only. Start the
verification now, in parallel.

## Phase A: WorkPal works through the hub

### WP66a: Hub check and decision memo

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

### WP66b: `hub_client` (only if WP66a says yes)

**Do:**

- Build a small MCP client: tool discovery, timeouts, and errors in plain
  words.
- Test it against a fake MCP server.
- Ship it behind the flag `MWP_HUB_READS`.

**Proof:** the worker lists the real tools of the "JobOS Pilot" project.

### WP67: Reads through the hub, on calls and in the brief

**Do:**

- An allowlist of read actions (search, list, get) from connected apps.
- "What's in the Q4 sheet" and "find Dana in the CRM" work on a call.
- The brief can include hub sources.
- Writes are refused.

**Edge:** answers come from the owner's own tools, spoken on a call.

**Proof:** on a live call, WorkPal reads a real Sheet through the hub.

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

**Do:**

- Create a hub project for each business when it signs up.
- Keep each business's hub token in a per-business store, referenced by
  env name. One shared `MWP_ACTIVEPIECES_MCP_TOKEN` cannot serve many
  businesses.
- Connected Apps reads the real state from the hub.

**Proof:** a second test business sees its own connections, and only
its own.

### WP69b: A real Connect button, under the My Work Pal name

**Do:**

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

## Deliberately later

- The text channel (SMS, iMessage, WhatsApp), by the owner's decision on
  2026-12-04.
- Purchases on the owner's behalf (MyCo Pay).
- Computer use and browser sign-ins.

## Order and dependencies

```
Before launch:  Telnyx 403 fix · live retest call · WP66a · WP70 (owner only) · WP72 (direct) · [WP71 if proven]

WP66a ─► WP66b ─► WP67 ─► WP68 ─► WP74, WP75   (no MCP? WP74/75 go direct instead)
                     └─► WP69a ─► WP69b ◄── Google verification (start now, takes weeks)
WP70, WP71, WP72, WP73, WP76, WP77: direct paths, alongside Phase A
```

## What Ibrahim decides or provides (names only, never values)

| For | What |
|---|---|
| WP66a | Hub URL; operator access for RoseDen. RoseDen or MetaMuse check: hub version, MCP availability, whether the hub's Google connection still uses the exposed KH2b secret |
| WP66b | A project MCP token, if WP66a finds one exists: `MWP_ACTIVEPIECES_MCP_TOKEN` on railway-worker |
| WP69b | Go/no-go on starting Google verification **now**; which accounts own the Slack, Intuit and Microsoft apps |
| WP70 | Slack event subscriptions turned on; `MWP_SLACK_SIGNING_SECRET` on the service that receives events (web service, unless RoseDen finds worker ingress); `owner_user_id` in the pilot's connections |
| WP71 | Which meetings WorkPal joins (`meetings.auto_join`); confirm `RECALL_API_KEY` is set; which service receives Recall webhooks, if webhooks are used |
| WP72 | Whether the pilot's Google token has the Drive, Sheets and Docs scopes; owner re-consent only if it doesn't |
| WP73 | A Microsoft app registration; a test tenant; `M365_REFRESH_TOKEN` and the tenant id from the one-time consent |
| WP74 | An Intuit sandbox company now; later a real QuickBooks Online company, Intuit's production review, and the terms and privacy URL fix |
| WP75 | Which CRM; then the env name of its API credential |
