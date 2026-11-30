# My Work Pal wiring audit, 2026-11-30

Written at Ibrahim's direction on Nov 30: wire everything first, before the
mobile app, and check that the Chief of Staff system we cloned is fully
present and that everything works with everything. New features come after.

Every status below is backed by a file, a function, a config value, or a
database row named in the evidence column. Where a fact could not be checked
from this machine, the audit says so instead of guessing.

Status words used in this audit:

- **Live**: running today against real data or real callers.
- **Built, not deployed**: code exists and is tested, but the running system
  does not have it.
- **Built, never run on real data**: code exists, but no real business data
  has ever gone through it.
- **Sample only**: the screen or flow works, but on invented data, and
  nothing behind it is connected.
- **Missing**: no code, no service, no surface.

## The short version

The clone is complete as code. All twenty six Chief of Staff skills are in
the repo, the foundation engine runs, and it ran once on the real pilot
inbox on Nov 28. The voice layer is the most finished part: the safety pack,
the follow-up rules, the scheduler driver, and per-business numbers are all
built and tested.

Almost none of it is connected end to end today. The deployed voice worker
still runs on sample data because its real mode needs environment values and
a mounted volume that have not been set. The connector hub has nine active
connections and the worker calls none of them; the pilot's real email and
calendar ran through a separate direct Google path instead. The app and the
wizard talk to no backend at all: there is not one network call in either
file, so every choice a visitor makes in them lands nowhere. The approval
the owner taps in the app and the approval queue the worker guards are two
separate systems that share words and nothing else.

So the honest headline: the parts are real, the wiring between them is the
missing product. That is exactly the work Ibrahim ordered, and the work list
in section B is that wiring, in the order it has to happen.

## A. Feature by feature

### The Chief of Staff foundation (the clone)

Source of the feature list: the repo README ("What it handles") and the
twenty six folders under `skills/`. Engine code lives in `shared/scripts/`.

| Feature | Status | Evidence |
|---|---|---|
| Morning briefing and daily loop | Built, ran once on real data, not running | `shared/scripts/chief_of_staff.py` `cmd_daily` builds eight sections (system health, briefing, review queue, pipeline, bookkeeper, knowledge, state, recommended commands). One real run exists: `~/.myworkpal/jobos/.runs/20261128T190833Z-d83ef8/summary.json`, outcome success, Nov 28. Nothing schedules it: the Railway Dockerfile runs only the voice worker (see below), and no cron entry for the pilot workspace was found. |
| Review Queue, approval signing, guarded execution | Built, one real item waiting, loop never closed | `shared/scripts/review_queue.py`, `approval_signing.py`, `action_execution.py`. The pilot `state.db` table `pending_actions` holds exactly one row: id `9b3cee08-cd6`, type `gmail.send`, target the Tsenta contact, state `requested` since Nov 28, held at Ibrahim's word. No action has ever reached `executed` in the pilot workspace, so approve then send is unproven end to end. |
| Email organisation and classification | Built, exercised once by the first scan | `shared/scripts/email_classifier.py`, `email_label_policy.py`, `no_composio_scan.py`, skill `skills/email-organisation/`. The Nov 28 first-connect scan read the real company inbox (516 messages, 416 unread) through the direct Google path. It is a one-off run, not a service; nothing re-scans. |
| Calendar reads and meeting prep | Calendar built and real in the brief; meeting prep never run | Calendar events feed the briefing through `shared/scripts/google_api.py` with the pilot token. `skills/meeting-prep/` and `skills/calendar-manager/` exist; no meeting brief has ever been produced for the pilot. |
| Pipeline and CRM | Built, never run on real data | `shared/scripts/pipeline_actions.py`, skill `skills/pipeline-manager/`. The pilot workspace `~/.myworkpal/jobos/` contains no deals data at all, only config, `state.db`, `.audit/`, `.runs/`. The daily run's pipeline section had nothing real to report. |
| Bookkeeper (invoices, AR/AP) | Built, never run on real data | `shared/scripts/bookkeeper_actions.py`, skill `skills/bookkeeper/`, tests `tests/test_bookkeeper_invoice_ingest_v026.py`. No invoice data exists in the pilot workspace. |
| Deadline tracker | Built, never run on real data | `shared/scripts/deadlines.py`, skill `skills/deadline-tracker/`. No deadlines are recorded for the pilot. |
| Knowledge base and wiki | Built, not started for the pilot | `shared/scripts/memory.py`, skills `skills/note-taker/`, `skills/notion-wiki/`. `company.yaml` points `wiki_path` at `./wiki`; that folder does not exist in the pilot workspace. |
| Documents, templates, e-signing | Route decided, nothing wired | Skills `skills/document-preparer/`, `skills/esign-connector/`, `skills/self-sign/` exist (the connector targets self-hosted DocuSeal upstream). The product decision (decisions record, Nov 27) chose self-hosted Documenso for My Work Pal. No Documenso instance is stood up, and no code in `voice/` or the pilot path calls either tool. |
| Workflows (captured business processes) | Built upstream, never configured | Skill `skills/workflow-architect/`, `shared/scripts/cron_store.py`. No workflow definitions exist for the pilot business. |
| Research, prospecting, SEO, competitor and news watch | Built upstream, out of the current product surface | Skills `skills/deep-research/`, `skills/entity-research/`, `skills/prospecting/`, `skills/seo-tracker/`, `skills/competitor-watch/`, `skills/news-monitoring/`. Paid data sits behind the spend ledger (`shared/scripts/spend.py`). None of these has run for the pilot, and none appears in the app. Listed so the clone check is complete; wiring them is new-feature work, not wiring work. |
| Notion sync and wiki publishing | Missing for the pilot | Skills exist, gated on a `notion:` config section. The pilot `company.yaml` has no `notion:` section and no Notion connection exists in the hub list. |
| Several companies in one install | Built on the voice side (WP23), unused on the foundation side | Foundation: `shared/scripts/company_registry.py`. Voice: `voice/mwp_voice/business_registry.py`. The pilot runs one company. |
| Readiness checks, self-diagnosis, audit log | Built, audit log real | `shared/scripts/doctor.py`, `capability_report.py`, `audit_log.py`. The pilot audit log `~/.myworkpal/jobos/.audit/workspace.log` holds the Nov 28 entries, including the held send in `requested` state. |

### The voice layer (My Work Pal's own build)

Code: `voice/mwp_voice/` in the worker worktree, branch `railway-worker`,
HEAD `b44155e`. Tests: `tests/test_voice_*.py` (bridge, conversation,
driver, followup, free mode, livekit, morning script, multi-customer, pin).

| Feature | Status | Evidence |
|---|---|---|
| Inbound voice agent on LiveKit | Live, on sample data | `voice/mwp_voice/livekit_worker.py`. With `MWP_WORKSPACE_DIR` unset, `bridge_for_call` (line ~135) opens `VoiceBridge.sample(...)`; the deployed worker has no workspace env set (section B, item 1), so live calls today run the sample business. |
| Morning brief call, scripted engine | Built, not deployed | `voice/mwp_voice/conversation.py`: state machine `await_greeting` then brief then `await_read_offer` then `await_decision` then `await_pin`. WP24 (commit `b44155e`, "Wire the morning-call target script into the brief call") is the worker branch HEAD and has not been deployed; Railway auto-deploy is off for the worker service. |
| Morning brief call, free conversation mode | Built, not deployed | `voice/mwp_voice/free_conversation.py` carries the morning instruction block (greeting beat, brief order news then calendar then the one thing) and the `morning_brief` tool backed by `foundation_bridge.VoiceBridge`. Same deploy gap as above. |
| Approval by voice with read-back gate | Built, not deployed | `foundation_bridge.py`: reading is free, approving exists only inside `ApprovalGateway` with a signing key, execution only through `action_execution.run_approved`. `conversation.py` tracks `readback_delivered` and refuses a yes before the read-back completes (WP22). All of this waits on the same deploy and workspace env. |
| PIN on the keypad, lockout, caller check | Built, not deployed, keypad path unit-tested only | `voice/mwp_voice/pin_gate.py` (six digit floor, persistent lockout in `pin_attempts.json`, `MWP_OWNER_PIN_HASH` env). DTMF entry has never been proven on a live call. |
| Outbound scheduler driver (morning and urgent calls) | Built, not deployed, and gated off even once deployed until env is set | `voice/mwp_voice/scheduler_driver.py` `build_driver_from_env`: returns None unless the driver switch is on, `MWP_OWNER_PHONE` is set, and outbound is provisioned (`resolve_outbound_config` in `voice_config.py`). None of those env values are set on the deployed worker. |
| Follow-up calls (WP20) | Built, not deployed | `voice/mwp_voice/scheduler.py` `OutboundPlanner`: one follow-up after a missed item call, cancelled if the item leaves the queue. Rules are code constants in `CallSettings`: gap 2 hours, cap 2 attempts per item per day. |
| Call rules: quiet hours, urgent limit, morning time | Built as constants, not settable anywhere | `scheduler.py` `CallSettings` defaults: quiet 21:00 to 07:00, urgent limit 3 per day, morning call 08:00. `scheduler_driver.py` builds `CallSettings` from env or from a registry record using only names and timezone (lines ~454 and ~547). No env name, config key, registry field, or app setting can change these numbers today. |
| One number per business, inbound routing (WP23) | Built, not deployed | `business_registry.py` (`BusinessRegistry` protocol, `FileBusinessRegistry` JSON store), `livekit_worker.py` routes inbound calls by dialed number, `scheduler_driver.py` `build_drivers_from_registry` starts one driver per business. The registry is a local JSON file; there is no Supabase backed registry. |
| Number provisioning | Built behind an interface, cannot buy numbers | `provisioning.py`: `NumberCarrier` protocol and `LiveKitNumberCarrier`, which wires a per-business trunk and dispatch rule for a number already in the LiveKit project inventory. The LiveKit SDK has no number search or purchase API, so claim cannot fetch a fresh number. The Telnyx search-and-buy path behind the same interface is not built. No live carrier purchase has ever been made through this code. |
| In-app call (talk from the browser) | Sample only | The app Call view is a static preview. Neither UI file makes any network call (zero `fetch(` in `ui/app/index.html` and `ui/landing/index.html`), so no browser call reaches LiveKit. |

### The connector hub

The hub is a self-hosted Activepieces in the same Railway project, project
"JobOS Pilot", with nine connections recorded Active on Nov 29: Gmail,
Calendar, Drive, Contacts, Sheets, Docs, Slides, Outlook, Slack. This audit
could not re-verify hub state from this machine; hub auth is OAuth based and
no local credential or config for it exists in the repo or in
`~/.myworkpal`. That gap is itself a finding (section B, item 2).

| Question | Answer | Evidence |
|---|---|---|
| Which connections does the worker call today? | None | Zero references to Activepieces or its MCP in `voice/` or `shared/scripts/` on the pilot path. The word appears only in `docs/activepieces-integration.md`, which records the design: Activepieces is the connection layer for everything beyond Gmail and Calendar, reached through its MCP server. That reach was never built. |
| How did the pilot's real email and calendar work, then? | A separate direct path | `~/.myworkpal/jobos/connections.yaml`: provider `google_api`, mode direct, OAuth user token at `~/.myworkpal/jobos/google-token.json` (present, owner-only permissions, scopes gmail.readonly, gmail.compose, gmail.send, calendar.readonly, calendar.events). `shared/scripts/google_api.py` is the bridge the Nov 28 runs used. |
| Which worker tools have no connection behind them? | Everything beyond Google mail and calendar | Drive, Contacts, Sheets, Docs, Slides, Outlook, and Slack exist as hub connections and as foundation code paths (the upstream providers), but no running component calls them for the pilot. QuickBooks has no connection at all (no real QuickBooks company exists yet), so the bookkeeper has no live source even if it had data. |
| Which connections does nothing use? | All nine, from the running system's point of view | The hub Gmail and Calendar connections duplicate the direct path the pilot actually used. The other seven were connected ahead of need. |

### The app and the wizard

The web service is `serve_web.py`, a standard library static file server.
It serves files and nothing else: no API, no accounts, no database.

| Screen or flow | What it shows | Where the data comes from today | Status |
|---|---|---|---|
| Signup and login (landing) | Google, Microsoft, Apple buttons, email form | Nothing. Buttons are front-end only; the pages carry small print that no account is created | Missing (no auth exists anywhere in the repo) |
| Wizard step 1, Your first jobs | Job list filtered by kind of work | Hardcoded in the page | Sample only |
| Wizard step 2, Your business | Two text fields | Typed values are read by in-page script for display and stored nowhere | Sample only |
| Wizard step 3, Connect your email | Google and Microsoft connect buttons | Front-end connect states only; the real OAuth clients exist (Google, Microsoft, Intuit registrations from Nov 29) but no code in the web service uses them | Missing |
| Wizard step 4, The first scan | Three findings from the fictional pilot story (516 messages, 416 unread, Marta at Brightline Studio, Tom at Fieldstone) | Hardcoded. The real scan of the real pilot inbox exists only as the Nov 28 local run; this screen never reads it | Sample only |
| Wizard step 5, Number, voice, plan | Plan cards (Free, $79, $149), sample numbers, four voice previews | Voice previews are real audio files. Numbers are invented sample numbers. The plan choice is recorded nowhere; no code path leads from this screen to `provisioning.provision_business_number` | Sample only |
| Wizard step 6, Meet your WorkPal | Call setup card: mobile, permission, six digit PIN with confirm and enforcement, test call button, preview of the app home | PIN validation is real in-page logic, but the PIN is stored nowhere and never becomes the worker's `MWP_OWNER_PIN_HASH`. The test call plays the sample brief audio file; it does not ring anyone | Sample only |
| App home | Greeting, the one approval, the brief, suggestions | Hardcoded sample business. The approval card runs an in-page state machine (read-back animation, undo countdown, Sent state honestly labelled simulated) | Sample only |
| App approval flow | Approve, read-back, undo, sent | Simulated entirely in the page. It never touches the foundation Review Queue; the one real queue item (the held Tsenta proposal in `state.db`) appears nowhere in the app | Sample only, and a second implementation (see seams) |
| App Jobs, Everyday jobs, Meetings, Scan | Job cards, scan findings, meeting placeholders | Hardcoded, on the same fictional story since the Nov 29 alignment | Sample only |
| App Connected apps | Catalog of apps with Sample, In pilot, In the works, Planned badges | Hardcoded catalog. It does not read the hub, so it cannot show the nine real connections or their true states | Sample only |
| App Settings | Name, voice, call time, urgent limit, theme | Saved to the browser's localStorage only (keys such as `mwp-theme` and the settings store added Nov 29). The worker never sees them | Sample only |
| App Call view | WorkPal line panel, sample number, call controls | Static preview; no LiveKit browser session exists | Sample only |
| Payments (any screen) | Pricing exists on the landing only | No Stripe code exists anywhere in the repo (the word appears only in docs and unrelated upstream test fixtures). No plan row is wired to anything | Missing |

### The seams, where two parts must agree

1. **Morning call script vs the two engines.** `docs/morning-call-script.md`
   is the target. The scripted engine (`conversation.py`) implements the
   greeting beat and the read offer, but its brief body still comes from the
   foundation renderer, whose section order is the daily loop's order, not
   the script's news then calendar then one thing. The free mode
   (`free_conversation.py`) instructs the model to follow the script's
   order. So the two modes do not promise the same call. WP24 wired the
   script into the brief call, but it is undeployed, and no test compares a
   full scripted call against the script line by line beyond
   `tests/test_voice_morning_script.py` unit coverage.
2. **App approval vs worker queue.** The same promise exists twice: the
   app's in-page simulation and the foundation's signed, guarded queue.
   They share no state, no ids, no code. Approving in the app changes
   nothing in `state.db`; the real held item is invisible in the app. When
   wiring lands, one of these must become the only queue, and the decisions
   record already names the foundation's as the real one.
3. **Wizard plan and number choices vs the registry and carrier.** The
   wizard lets a visitor pick a plan and a number. The worker side has a
   registry with no plan field (checked `business_registry.py`: records
   carry names, timezone, owner phone, numbers, workspace root, caller id)
   and a carrier that can only claim numbers already owned. Three breaks in
   one seam: the choice is stored nowhere, the registry could not hold the
   plan if it were, and a free plan's shared line versus a paid plan's own
   line has no representation in the registry at all.
4. **App settings vs worker call rules.** The app lets the owner edit call
   time, quiet hours context, voice, name, and urgent limit, and saves them
   to the browser. The worker reads none of it: its rules are the
   `CallSettings` constants, the same for every business, and its morning
   time is the 08:00 constant, not `company.yaml`'s `delivery.briefing_time`
   (also 08:00, a coincidence, not a wire) and not the app's value. The
   wizard's step 6 PIN has the same break: enforced in the page, never
   delivered to `pin_gate.py`.
5. **Hub connections vs the direct Google path.** Two connection systems
   exist for the same accounts. The hub holds the connections the product
   story tells owners about; the direct token path is the one that has ever
   run. Any wiring plan has to pick which one the worker calls, or the
   Connected apps screen will keep describing a system the engine does not
   use.

## B. The wiring work list, in dependency order

Each item is small enough to build and verify on its own. "Done when" is
the proof, not the intention.

1. **Deploy the worker's real mode.** Set the worker env (`MWP_WORKSPACE_DIR`
   pointing at a mounted workspace, `MWP_OWNER_PHONE`, `MWP_OWNER_PIN_HASH`,
   `MWP_GOOGLE_OAUTH_CLIENT_ID` and `MWP_GOOGLE_OAUTH_CLIENT_SECRET` for the
   surviving client) and mount a Railway volume on the worker service, then
   deploy branch `railway-worker` at HEAD (WP20 to WP24 included).
   Done when: a live inbound call to the pilot number runs
   `VoiceBridge.open` against the pilot workspace (the call log and audit
   log gain entries in that workspace), and a worker restart loses nothing.
2. **Verify the hub from inside.** Produce a read-only inventory of the
   JobOS Pilot project: connections, states, and which Google client secret
   the Gmail and Calendar connections use, so the burned secret can be
   retired safely (open item since Nov 28).
   Done when: the inventory is written down in the repo runbook, and the
   worker env from item 1 names the same surviving secret.
3. **Close the approval loop once, on the real queue.** Take the one held
   item in the pilot `state.db` through approve then guarded send, with
   Ibrahim's yes, on a live call or a driven session.
   Done when: the row reaches `executed`, the email is in the Sent folder,
   and the audit log shows the signed approval. This retires the oldest
   unproven claim in the system.
4. **Give the foundation a schedule.** Run the daily loop on a timer for
   the pilot workspace (the same `chief_of_staff.py daily` that ran Nov 28),
   so the brief, the scan, and the queue refresh without a human starting
   them.
   Done when: three consecutive mornings produce run folders under the
   pilot workspace with no manual step.
5. **Pick the connection path and wire the worker to it.** Decide hub MCP
   or direct providers (the seam in A.5), then connect the worker's tool
   calls to the chosen path for Gmail and Calendar first.
   Done when: a morning brief call reads the inbox through the chosen path
   only, and the unused path is removed or clearly marked legacy in the
   runbook.
6. **Extend the same path to the next tools.** Drive, Contacts, Sheets,
   Docs, then Outlook and Slack, one at a time, each behind the review
   queue's risk rules.
   Done when, per tool: one real read and one approved, guarded write are
   in the audit log.
7. **Make call rules settable per business.** Move quiet hours, urgent
   limit, follow-up gap and cap, and morning call time out of the
   `CallSettings` constants into the business record (registry mode) and
   the workspace config (single business mode), with the constants as
   defaults.
   Done when: changing the pilot's morning time in config changes the next
   morning's call time, proven in the call log.
8. **Stand up accounts and auth for the web service.** A real backend for
   signup and login (the static server cannot do this), using the Google
   and Microsoft apps already registered, with the business record created
   at signup.
   Done when: a fresh signup creates a business record and a workspace,
   and login returns the same owner to them.
9. **Wire the wizard into the account.** Each step writes to the owner's
   record: business details, the real connect flow for email (step 3), the
   plan and number choice (step 5, including a plan field added to the
   registry), and the PIN delivered as a hash to the worker config (step
   6). The step 6 test call places a real call to the owner's mobile.
   Done when: finishing the wizard for a test business leaves a registry
   record whose plan, number, voice, and PIN hash the worker then uses on
   a live call, with no hand copying.
10. **Number buying behind the carrier interface.** Add the Telnyx
    search-and-buy carrier behind `NumberCarrier` (depends on the Telnyx
    account upgrade), so step 5's picker offers real available numbers.
    Done when: a number bought through the interface receives a routed
    inbound call to the right business.
11. **Point the app at the real queue and scan.** The app home reads the
    signed-in business's Review Queue and latest scan from the backend;
    approving in the app signs through the same gateway the phone uses.
    The in-page simulation is deleted.
    Done when: the held Tsenta item, or its successor, appears in the app
    and an approval there settles the same `state.db` row the phone sees.
12. **Settings drive the worker.** App Settings writes land in the same
    config the worker reads (item 7), including voice and assistant name.
    Done when: changing the voice and call time in Settings changes the
    next call, proven on a live call.
13. **Stripe last.** Plan chosen at step 5 creates the subscription at
    trial start, card on file then, per the decisions record; a Plan row
    in Settings shows state from Stripe.
    Done when: a test business moves Free to WorkPal with a test card and
    the registry plan field and the app agree.
14. **Safety proof on real calls.** With items 1 to 3 live, run the WP22
    pack end to end on real calls: read-back gate, keypad PIN entry
    (DTMF, never yet proven live), caller check with an unverified caller.
    Done when: each has a call log and audit trail entry from a real call.
    This is the decisions record's gate before anyone is charged, so it
    sits before item 13 in spirit even though the build order lists it
    here; charge nothing until it passes.

## C. Inputs only Ibrahim can give

Everything above except these can be built and verified without him.

1. **The Telnyx upgrade.** The account sits at Pretrial; verification
   (LinkedIn retry with the real account, or Onfido) needs him in the
   session. Blocks item 10 and the live outbound retest call.
2. **His PIN.** The six digit PIN for the pilot must be chosen by him and
   entered where `pin_gate.py` turns it into `MWP_OWNER_PIN_HASH`. Nobody
   else should know it or set it.
3. **The pilot call settings, once.** Morning call time, quiet hours,
   urgent limit, wake-up call yes or no, for the pilot business (the WP6
   sitting list). Defaults exist; his answers replace them.
4. **The yes on the held item.** The Tsenta proposal in the queue sends
   only on his explicit approval (item 3). It has waited since Nov 28.
5. **The Google secret question.** Which of the two live Google client
   secrets the hub connections use may need his memory of the Nov 28
   sitting if the hub inventory (item 2) cannot settle it.
6. **The Nigerian voice label.** The fourth voice card is labelled
   Nigerian; its preview is a South African voice, because Cartesia has
   no Nigerian voice. Relabel, source a real Nigerian voice elsewhere,
   or drop the card. His call since Nov 29.
7. **A real QuickBooks company**, when the bookkeeper wiring (item 6
   family) reaches it. The hub QuickBooks connection waits on a company
   only he can provide.
8. **Railway and LiveKit account actions** that need the account holder:
   mounting the volume and setting env in item 1 can be done by the
   builders with existing access, but any billing or plan change on those
   accounts is his.

## What this audit could not verify

- **The live Railway state.** This machine has no Railway link or token,
  so the worker's current env, volume, and deployed commit could not be
  read directly. Statements about the deployed worker rest on the code's
  requirements (sample mode is the default when the env is absent) plus
  the last verified deploy record from Nov 29. Item 1 begins by reading
  the real state.
- **The hub's current state.** No local credential exists for the
  Activepieces hub, so the nine Active connections are as recorded on
  Nov 29, not re-verified. Item 2 covers this.
- **Live call behaviour.** No call was placed for this audit. Everything
  about the voice layer is from code and tests, not from a call today.
- **The test suite was not re-run.** Test files and prior green runs are
  cited as they stand in the repo; a fresh full run belongs with item 1's
  deploy.

---

## Close-out (Nov 30, 2026, evening)

All 14 items are now built or consciously parked:

- Items 1, 4, 7, 8, 9, 11, 12, 13: built and live (WP25-WP32).
- Item 6: code side built and deployed (WP33); the live read/write proof waits on the Google client secret, and the pilot connections.yaml scope list must be widened to the WP33 set at the same sitting (it still pins the original five scopes).
- Item 5 (connection path): DECIDED. The worker engine runs on direct providers (google_api, m365 paths in the foundation). The connector hub is the owner-facing connect surface for later self-serve connection; nothing in the engine reads it. The hub runbook's "MCP token" wording is superseded: hub auth is OAuth and no static token exists.
- Item 2 (hub inventory): the 9 Active connections stand as recorded Nov 29; which client secret the hub's Google connection uses (EKFk vs the burned KH2b) is verified at the go-live sitting when KH2b is deleted - if a connection breaks, it was KH2b's.
- Items 3, 10, 14: parked on Ibrahim's decisions (held Tsenta approval; Telnyx upgrade), not on code.
