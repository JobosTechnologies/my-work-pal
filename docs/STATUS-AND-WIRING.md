# My Work Pal — status and wiring inventory

Written 2026-12-03, at commit `21b85da` (WP49), so another agent (Grokbot,
Claude Code, or a future RoseDen) can take over or review this repo knowing
exactly what is done, what is not, and what blocks launch. Ibrahim wants the
product out the week of 2026-12-07. Section 4 is the list that decides
whether that happens.

## How to read the statuses

Every capability in section 2 carries exactly one status:

- **WIRED AND PROVEN LIVE** — observed working on the real pilot workspace
  (JobOS Technologies, on the worker volume at `/data/jobos`), on real
  data, by a person or a production log. Tests alone do not earn this.
- **WIRED, NOT YET PROVEN** — the code path is connected end to end and
  deployed, but the owner-visible outcome has never been observed on real
  data.
- **BUILT, NOT WIRED** — code exists (often tested) but nothing in the
  running system reaches it: no caller in the daily loop, the call path,
  or the web app.
- **NOT BUILT** — no code, no surface, or only a decision/copy promise.

This document exists because earlier reporting overstated wiring (calling
things "live" that were connected but unused). When in doubt, this doc
understates. Each row names its evidence: a file, a test file, a doc
section, or a dated live observation.

## 1. What WorkPal is

My Work Pal is a voice-first AI chief of staff for a small business owner,
built under JobOS Labs. It scans the owner's email and calendar every day,
builds a morning brief, phones the owner with what matters, keeps one
approval queue shared by the phone and the app, and does approved work
through the business's own tools. The web app is at
`my-work-pal-web-production.up.railway.app` (landing at `/`, app at
`/app/`); the voice worker runs on Railway in the same project.

### Hard rules (do not break these)

1. **Nothing leaves the business without the owner's yes.** Every send,
   post, or external action goes through the approval gateway
   (`voice/mwp_voice/foundation_bridge.py`, `ApprovalGateway`) with
   read-back first. Drafts and read-only work are free; sends are not.
2. **Voice stays on LiveKit.** Never Retell, never Twilio. Telnyx is the
   PSTN carrier behind the LiveKit SIP trunk, as a utility only.
3. **Open source end to end.** The repo is public
   (github.com/JobosTechnologies/my-work-pal). Never commit a secret, a
   real phone number, or a credential to it.
4. **No compliance claims we cannot back.** No SOC 2 / GDPR / HIPAA
   badges, no trust-logo walls (see the teardown doc, section 4).
5. **Pricing is published and flat:** Free / $79 WorkPal / $149 WorkPal
   Team. Per-seat pricing was considered and rejected
   (`docs/decisions-2026-11-29.md`).
6. **The pilot's real phone numbers are never published** — not in this
   repo, not in screenshots, not in docs. (A design-system sample in this
   very commit had to be sanitised to a 555 placeholder; see section 6.)
7. **Never print secret values** in chat, logs, docs, or commits. Railway
   variable *names* are fine; values move console-to-console only.
8. **Proof before "done".** A capability counts as done only with live
   proof on real data. A green test suite is necessary, not sufficient.

## 2. Capability inventory

### 2.1 Voice and phone calls

| Capability | Status | Evidence |
|---|---|---|
| Inbound voice agent (LiveKit, agent `my-work-pal`, Cartesia Sonic 3 voice) | WIRED AND PROVEN LIVE | `voice/mwp_voice/livekit_worker.py`; inbound calls to the pilot number are answered and run `VoiceBridge.open` against `/data/jobos` |
| Morning brief call (scripted + free-conversation modes) | WIRED AND PROVEN LIVE | `voice/mwp_voice/conversation.py`, `free_conversation.py`; script in `docs/morning-call-script.md`; brief delivered on real calls |
| Scheduler (morning + follow-up calls placed on its own) | WIRED AND PROVEN LIVE | `voice/mwp_voice/scheduler_driver.py`; 2026-12-01 09:01 ET worker logs show the scheduler placed a follow-up call unprompted (carrier refused it, see below) |
| Follow-up call rules (one follow-up, gap, caps, quiet hours, urgent limit) | WIRED AND PROVEN LIVE | `voice/mwp_voice/scheduler.py`, WP27 rules resolved from `company.yaml` per tick (WP31); owner's Nov 29 values are the defaults in `voice_config.resolve_call_rules` |
| Call brain: urgency scoring, batching, spacing, urgent triggers | WIRED, NOT YET PROVEN | `voice/mwp_voice/call_brain.py`; runs as the daily loop's urgent step (WP39); `tests/test_call_brain_wp39.py`; no urgent call has yet been answered by the owner end to end |
| Voicemail detection (AMD) and voicemail outcome handling | WIRED, NOT YET PROVEN | `voice/mwp_voice/amd.py` seam over livekit-agents 1.9; the first-ever test call (2026-11-29) reached the owner's voicemail and was billed as answered; AMD's own verdict has never settled a real call |
| Approval by voice with read-back gate | WIRED, NOT YET PROVEN | `foundation_bridge.py` `ApprovalGateway.confirm` + `VoiceBridge.execute`; 409 order (not_requested, readback_required, pin_required, approval_refused) shared with the app; no action has ever reached `executed` on the pilot |
| Call PIN: keypad-only (DTMF) verification, lockout, account-wide failure limit | WIRED, NOT YET PROVEN | `voice/mwp_voice/pin_gate.py` (WP19/WP40); spoken PIN is refused by design; DTMF entry has never been proven on a live call, and the pilot owner has not set a PIN yet |
| Outbound calling via Telnyx SIP trunk | WIRED, NOT YET PROVEN — **blocked at the carrier** | `voice/mwp_voice/dial.py`, `provisioning.py`; first outbound call answered 2026-11-29; every later call refused SIP 403 since the Telnyx trial allowance ran out. Launch blocker 1 |
| In-app call (an internet call to WorkPal from the app, no number) | WIRED, NOT YET PROVEN (WP61) | Signed in, the call view places a real LiveKit call. The web's `POST /api/voice/session` calls the worker's `POST /internal/voice-session`, which mints a one-room owner token with the agent dispatched, stamped with the workspace's own id (`voice/mwp_voice/app_voice.py`). The app uses the vendored `livekit-client` 2.26.2 in `ui/app/vendor/`. The line is open, with mute. A critical yes is refused by voice and approved on the card with the PIN. 30-minute safety cap. Never run against the live LiveKit project yet. Survives switching to another app only where the browser keeps the mic (not iPhone Safari) |
| Idle / silence handling on calls (reminder, then wrap up) | WIRED, NOT YET PROVEN (WP61) | `voice/mwp_voice/idle_watch.py`, every call: "Are you still there?" after 20 s of silence; after 15 s more, a goodbye, hang-up, and a `call.ended` / `no_response_after_reminder` audit entry. Lengths via `MWP_IDLE_REMINDER_SECONDS` / `MWP_IDLE_WRAPUP_SECONDS`; owner settings later |
| Per-business phone numbers and inbound routing | BUILT, NOT WIRED | `voice/mwp_voice/business_registry.py`, `provisioning.py` (`LiveKitNumberCarrier` can only claim numbers already in the LiveKit inventory; no Telnyx search-and-buy carrier exists); only the pilot business exists, no second number has ever been provisioned |

### 2.2 Engine: daily loop, queue, core five

| Capability | Status | Evidence |
|---|---|---|
| Daily loop on a schedule inside the worker (scan, brief, queue refresh) | WIRED AND PROVEN LIVE | `voice/mwp_voice/daily_loop.py` (WP26); runs daily against `/data/jobos` and writes run folders; WP49 switches can disable individual steps |
| Inbox scan + email classification | WIRED AND PROVEN LIVE | `shared/scripts/chief_of_staff.py` briefing panel, `shared/scripts/email_classifier.py`; first real scan 2026-11-28 (516 messages) via the direct Google path; runs daily since |
| Morning brief composition (8 sections, template order) | WIRED AND PROVEN LIVE | `shared/scripts/chief_of_staff.py` `build_daily_payload`; the same payload renders on the call and in the app's scan view (`GET /internal/scan` carries a `brief` field, WP38) |
| Approval queue — reading it (one queue for phone and app) | WIRED AND PROVEN LIVE | `voice/mwp_voice/workspace_api.py` `GET /internal/queue`; `serve_web.py` `/api/queue`; app Needs-you section renders the same items the phone reads (WP30/WP46) |
| Approval execution end to end (approve → guarded send → audit) | WIRED, NOT YET PROVEN | `shared/scripts/action_execution.py`, `approval_signing.py`; the pilot `state.db` has never had a row reach `executed`; the only queued item is a draft held since 2026-11-28 at the owner's word. Launch blocker 2 |
| Core five in the brief: deadlines step | WIRED AND PROVEN LIVE | `voice/mwp_voice/core_five.py` `collect_deadlines_detail` over `shared/scripts/deadlines.py`; runs in every daily run and feeds the brief and the call brain's urgency tally (WP38/WP39) |
| Core five: queue candidates + one-thing ordering | WIRED AND PROVEN LIVE | `core_five.py` `collect_queue_candidates`, `ONE_THING_RULE`; part of the delivered brief |
| Core five: pipeline (stale deals by name) | WIRED, NOT YET PROVEN | `core_five.py` `collect_pipeline_detail` over `skills/pipeline-manager` logic; the pilot has no `sales_stages` and no deals, so the brief honestly renders "Pipeline unavailable" — no real stale-deal output has ever been produced |
| Core five: bookkeeper (overdue invoices by name/amount) | WIRED, NOT YET PROVEN | `core_five.py` `collect_bookkeeper_detail` over the bookkeeper records; no real invoice has been chased end to end; the WP47 `invoice_chase` job queues drafts only |
| Core five: todos in the brief | WIRED, NOT YET PROVEN | `core_five.py` todo collection over `skills/todo-list` store; composed into the brief daily, no standalone owner-visible todo outcome separately verified |
| Knowledge maintenance (note-taker wiki upkeep) | WIRED, NOT YET PROVEN | `core_five.py` `run_knowledge_maintenance` (WP38), gated by the WP49 `notes_upkeep` switch; runs silently; the brief surfaces only "Notes updated", and no wiki outcome has been inspected on the pilot |
| Urgent step (threshold crossers handed to the scheduler) | WIRED, NOT YET PROVEN | `daily_loop.py` WP39 step → `scheduler_driver.request_urgent`; depends on outbound calling, which is carrier-blocked |
| Starter jobs from the app (inbox triage, day brief, invoice chase, tomorrow prep) | WIRED, NOT YET PROVEN | `voice/mwp_voice/jobs.py` (WP47), `POST /internal/jobs`, app "Start a job" chips; endpoints live (anonymous calls get 401), but no signed-in owner job run has been observed on the pilot |
| Usage accounting (scans, calls, jobs, approvals, spend) | WIRED, NOT YET PROVEN | `voice/mwp_voice/usage.py` (WP48), `GET /internal/usage`; reads real records only; **no call minutes exist anywhere — no record carries a duration, so minutes are never shown or estimated** |
| Audit log and spend ledger | WIRED AND PROVEN LIVE | `shared/scripts/audit_log.py`, `spend.py`, pilot `state.db`; the held queue item and its history are recorded there |
| Multi-business serving (registry, per-business workspaces) | BUILT, NOT WIRED | `voice/mwp_voice/business_registry.py` (WP23), `workspace_provision.py` (WP44); only the pilot business exists; no second business has ever been served |
| Readiness checks / self-diagnosis ("doctor") | BUILT, NOT WIRED | `shared/scripts/doctor.py`, `capability_report.py`; not scheduled, not surfaced in the app |

### 2.3 The 26 skills

The repo ships 26 skills under `skills/`. Reachability was checked against
the daily loop, `core_five.py`, the call path, `workspace_api.py`, and the
web app. Only the first group is reached by the running system.

| Skill | Status | Evidence |
|---|---|---|
| daily-briefing | WIRED AND PROVEN LIVE | `daily_loop.py` loads `skills/daily-briefing/scripts`; its output is the delivered morning brief |
| email-organisation | WIRED AND PROVEN LIVE | `shared/scripts/email_classifier.py` + `email_label_policy.py` run in the daily scan on the real inbox |
| calendar-manager | WIRED AND PROVEN LIVE (reads) | Calendar events feed the brief through `shared/scripts/google_api.py`; calendar *writes* go through the approval queue (`calendar.create` from meeting intake, WP34) and are unproven |
| deadline-tracker | WIRED AND PROVEN LIVE | Engine is `shared/scripts/deadlines.py`, driven daily by `core_five.py` (WP38) |
| bookkeeper | WIRED, NOT YET PROVEN | Records read by `core_five.py`; see pipeline/bookkeeper rows in 2.2 |
| pipeline-manager | WIRED, NOT YET PROVEN | Logic imported by `core_five.py`; pilot has no pipeline configured |
| todo-list | WIRED, NOT YET PROVEN | Store read by `core_five.py` for the brief |
| note-taker | WIRED, NOT YET PROVEN | `wiki_curator` driven by `core_five.run_knowledge_maintenance` (WP38) |
| backup | BUILT, NOT WIRED | No caller in the daily loop, call path, or web app |
| competitor-watch | BUILT, NOT WIRED | Zero references from running code (`shared/scripts/competitor_watch.py` is not invoked by the loop) |
| deep-research | BUILT, NOT WIRED | No caller in the running paths |
| document-preparer | BUILT, NOT WIRED | The WP33 `docs.create` queued write exists in `google_api.py`, but the skill's template preparation is never invoked |
| drive-filer | BUILT, NOT WIRED | Drive *tools* are wired (section 2.4); the filing/organising skill is never invoked |
| entity-research | BUILT, NOT WIRED | No caller in the running paths |
| esign-connector | BUILT, NOT WIRED | Targets self-hosted DocuSeal upstream; the product decision chose Documenso; neither is stood up or called |
| self-sign | BUILT, NOT WIRED | No caller; no signing service is deployed |
| meeting-prep | BUILT, NOT WIRED | Meeting *notes* are wired (WP34, section 2.4); a pre-meeting brief has never been produced |
| news-monitoring | BUILT, NOT WIRED | Zero references from running code |
| notion-sync | BUILT, NOT WIRED | Gated on a `notion:` config section the pilot does not have |
| notion-wiki | BUILT, NOT WIRED | Same gate as notion-sync; one of the two known failing tests lives here (`test_notion_inputs.py`) |
| prospecting | BUILT, NOT WIRED | No caller in the running paths; paid data would sit behind the spend ledger |
| seo-tracker | BUILT, NOT WIRED | Zero references from running code |
| task-brief | BUILT, NOT WIRED | Zero references from running code (unrelated to the WP47 starter briefs) |
| travel-itinerary | BUILT, NOT WIRED | No caller in the running paths |
| weekly-review | BUILT, NOT WIRED | `shared/scripts/weekly_summary.py` helpers are reused by the bookkeeper panel, but the skill's weekly review is never run or delivered |
| workflow-architect | BUILT, NOT WIRED | No workflow definitions exist for the pilot; `shared/scripts/cron_store.py` is unused by the running system |

**Summary of the skills gap:** 4 skills genuinely run end to end, 4 more are
wired into the brief but unproven on real data, and 18 are code the running
system never reaches. Any demo or sales claim must be built only on the
first two groups.

### 2.4 Integrations and providers

| Integration | Status | Evidence |
|---|---|---|
| Google Workspace — Gmail + Calendar (direct provider) | WIRED AND PROVEN LIVE | `shared/scripts/google_api.py`, `google_oauth.py`; pilot token on the worker volume carries 15 granted scopes (the WP33 10-scope set plus bundled); daily scan and brief run on it |
| Google tools beyond mail/calendar: Drive, Contacts, Sheets, Docs | WIRED, NOT YET PROVEN | WP33: `google_api.py` `TOOL_SCOPES` map fails a call *before* the API when the token lacks the scope (`SCOPE_NOT_GRANTED`); `tests/test_google_tools_wp33.py`; no real read/write through these tools is in the pilot audit log |
| Slack (digest in the brief; one guarded write `slack.post`) | WIRED, NOT YET PROVEN | `shared/scripts/providers/slack_workspace.py` (WP35), `slack` is a named brief source in `chief_of_staff.py`; bot token set on the worker and verified 2026-12-01; **the pilot `connections.yaml` still lacks `owner_user_id`**, so mention/DM targeting is incomplete; `tests/test_slack_wp35.py` |
| Meeting transcript intake → notes + queue action items | WIRED, NOT YET PROVEN | WP34: `shared/scripts/meeting_notes.py`, daily-loop intake step, idempotent via `meetings/.intake-state.json`; `tests/test_meetings_wp34.py`; no real transcript has been observed flowing through on the pilot |
| Meeting bot joins Zoom / Teams / Google Meet (Recall.ai) | WIRED, NOT YET PROVEN | WP37/WP42: `shared/scripts/providers/meeting_bot.py`, `voice/mwp_voice/meeting_bot_driver.py` started from `livekit_worker.py`; API key set on the worker, region us-west-2; **`meetings.auto_join` defaults to false** and the bot has never joined a real call |
| Microsoft sign-in (OAuth) | WIRED, NOT YET PROVEN | `web_auth.py`, `GET /auth/microsoft/start` answers 302 to login.microsoftonline.com (verified 2026-11-30); no completed Microsoft sign-in has been observed |
| Outlook / Microsoft 365 data path | BUILT, NOT WIRED | WP36: `shared/scripts/providers/m365_graph.py` refresh-token mode, `tests/test_outlook_wp36.py`; the one-time consent that produces a refresh token has never been done; the pilot is a Google workspace |
| Zoom recordings provider | BUILT, NOT WIRED | `shared/scripts/providers/zoom_recordings.py` exists; the WP34 Zoom path is a config-gated stub |
| Connector hub (self-hosted Activepieces, "JobOS Pilot") | BUILT, NOT WIRED | 9 connections recorded Active 2026-11-29 (Gmail, Calendar, Drive, Contacts, Sheets, Docs, Slides, Outlook, Slack); **the engine never calls the hub** — decided 2026-11-30: the hub is the owner-facing connect surface for later, the engine runs on direct providers. `docs/activepieces-integration.md` is partly superseded by that decision |
| QuickBooks (Intuit) | BUILT, NOT WIRED | Intuit app registered, production keys unlocked (2026-11-29); the hub QuickBooks connection waits for a real QuickBooks Online company that does not exist yet |
| Stripe billing | BUILT, NOT WIRED | WP32: `web_billing.py` — checkout, portal, webhook with signature verification, all tested against a faked Stripe; **no prices, portal activation, webhook registration, or env keys exist yet**; the surface answers 503 with no keys set. Sitting steps: `docs/WEB_ACCOUNTS.md` WP32 section |
| Documenso / any e-sign service | NOT BUILT | Decision recorded (self-hosted Documenso) in `docs/wiring-audit-2026-11-30.md`; no instance, no integration code on the running paths |
| SMS / text channel (owner texts WorkPal) | NOT BUILT | No SMS provider in `shared/scripts/providers/`; the owner reaches WorkPal by phone call or the app only |

### 2.5 Web, accounts, onboarding, app

| Capability | Status | Evidence |
|---|---|---|
| Landing page (public front door, pricing, wizard host) | WIRED AND PROVEN LIVE | `ui/landing/index.html` served at `/`; the setup wizard lives here (steps `page-welcome-1…6`, hash-routed `/#/welcome/N`) |
| Google sign-in + accounts backend | WIRED AND PROVEN LIVE | `web_auth.py` (WP28): OAuth start/callback, signed session cookies, SQLite accounts store; the owner has signed in on the live site |
| Sign out | WIRED AND PROVEN LIVE | WP43: app Settings → Account and landing header; owner confirmed live 2026-11-30 |
| Onboarding gate (incomplete owners are bounced to the wizard) | WIRED AND PROVEN LIVE | WP41: document gate in `serve_web.py`; observed live 2026-11-30 when a fresh sign-in landed on sample data — the defect this fixed |
| Setup wizard → worker provisioning bridge | WIRED, NOT YET PROVEN | WP44: `POST /internal/provision`, `POST /internal/google-token`, PIN unification (`voice_config.resolve_effective_pin_hash`); only the hand-seeded pilot workspace exists; no new owner has completed the full path |
| Email connection for a new owner | BUILT, NOT WIRED | Wizard step 3 records the choice only; the real connect (hub connect + first scan) is deferred to Connected Apps and is not part of the wizard (see `docs/onboarding-audit-2026-11-30.md`) |
| App home: Needs-you section | WIRED, NOT YET PROVEN | WP46: `#needs-you-section` renders the real queue through the same card path as Jobs; deployed and markup verified live; a signed-in owner session on the pilot has not been observed using it |
| App home: finish-setup checklist | WIRED, NOT YET PROVEN | WP46 + WP47's `email_connected` signal in `GET /internal/settings`; rows light up from real payloads; same signed-in caveat |
| Settings that drive the worker (call rules, daily_jobs) | WIRED, NOT YET PROVEN | WP31 `GET/POST /internal/settings`, WP49 `GET/PUT /api/everyday-jobs`; the worker re-resolves rules every tick; no owner-changed value has been observed changing a live call |
| Call PIN set/change in Settings | WIRED, NOT YET PROVEN | WP45: `PUT /api/settings/pin` → `POST /internal/pin`, hash only, raw PIN never stored or logged; endpoint live (anonymous → 401); **the pilot owner has not set a PIN** |
| Usage page in Settings | WIRED, NOT YET PROVEN | WP48 (section 2.2); hidden until sign-in; signed-in view on live numbers unobserved |
| Apple sign-in | NOT BUILT | WP44 replaced the dead buttons with disabled "Apple — coming soon" controls |
| App home declutter (one main action, rest behind sections) | NOT BUILT | Owner flagged 2026-12-02 after comparing with Lindy's home: WorkPal's home stacks Needs-you, checklist, Start a job, and the queue. Not yet rebuilt |
| Mobile app | NOT BUILT | Last in the build order by the owner's decision (2026-11-30); the web app is the only client |
| Referral / invite loop | NOT BUILT | No referral surface exists in `ui/app` or the web backend (a gap named in the teardown doc, section 3) |
| Team members / seats | NOT BUILT | Accounts are single-owner; the $149 Team price exists but no member, role, or invite code exists |

## 3. Competitor grading

Facts about Lindy and MyCo are from `docs/competitor-teardown-lindy-myco-2026-12-01.md`
(firsthand trial-account evidence plus their published pricing). Wajo AI
facts are from the owner's screenshots of its Facebook ad and comments,
2026-12-02. Nomadian, Meta Muse and Grok were added 2026-12-03 from
their official sites and cited coverage. The full competitor write-up,
one section per rival with sources, is `docs/COMPETITORS.md`. The "$20
assistant" column means the general chat assistants people already pay
~$20/month for (Meta AI / Muse class), which commenters on the Wajo ad
named as the alternative.

| Capability area | WorkPal vs the field | Why (one line) |
|---|---|---|
| Voice calls with a real phone number | BEHIND | Lindy shipped a phone line on paid plans in Oct 2026; WorkPal's inbound is proven but outbound is carrier-blocked today (blocker 1) |
| Morning brief | MATCH | MyCo and Lindy sell the same headline; WorkPal's brief runs daily on real inbox/calendar data |
| Approval before anything is sent | AHEAD | MyCo promises draft-first as policy; WorkPal enforces it in the execution path — signed gateway, read-back, keypad PIN, audit trail |
| Activation speed | BEHIND | MyCo activates by one text ("say hi", live in under a minute); WorkPal onboarding is a 6-step wizard and email connect happens after setup |
| Text / chat channel | BEHIND | Lindy, MyCo and Wajo are all reachable by text; a $20 assistant lives in chat; WorkPal has no text channel and no chat composer in the app |
| General question answering | BEHIND | A $20 assistant answers anything; WorkPal's free conversation exists on calls, but the app has no general ask-anything surface |
| Home screen simplicity | BEHIND | Lindy's home is a greeting, one composer, and a setup list; WorkPal's home stacks four sections (owner-flagged, not yet fixed) |
| Meeting coverage | BEHIND | Lindy records meetings today (desktop app, Fathom import); WorkPal's joining bot is built but off by default and never proven on a real call |
| Integrations breadth | BEHIND | Lindy offers a searchable directory plus MCP/API/browser doors; WorkPal proves Google, wires Slack unproven, and leaves the hub's 9 connections unused by the engine |
| Usage visibility | MATCH | Lindy shows credits and usage on their own pages; WorkPal's usage page shows real work counts — but no minutes, because none are recorded |
| Pricing transparency | AHEAD | WorkPal publishes Free / $79 / $149; Wajo publishes no price (its own commenters complain), and Lindy/MyCo price in opaque credit bands |
| Free tier you can actually start | BEHIND | MyCo's free tier is live with no card; WorkPal's free plan is copy and policy — billing is not wired, so a free user cannot be onboarded end to end today |
| Business memory / knowledge | MATCH | Lindy keeps plain markdown memory files; WorkPal's wiki upkeep runs on the same bet, silently in the daily loop |
| Data practices | AHEAD | WorkPal is open source and shares nothing with advertising partners; Wajo's privacy notice shares data with ad partners (per its own notice, via the Dec 2 screenshots) |
| Team / multi-user | BEHIND | Lindy has members, roles, and per-seat plans today; WorkPal is single-owner |
| Mobile | BEHIND | MyCo works by text on any phone today; WorkPal's mobile app is not built |
| AI teammates as the product story | BEHIND | Nomadian sells twelve named role specialists led by a team lead who checks their work; WorkPal presents one assistant whose skills an owner cannot see as a team |
| Finished documents as deliverables | BEHIND | Nomadian results open as editable docs, sheets and slides; WorkPal delivers briefs, drafts and queued actions, mostly as text |
| Live web and social awareness | BEHIND | Grok answers from live web and X search with citations; WorkPal answers from the owner's own data, with no live lookup wired for owner questions |
| Acting in a visible browser | BEHIND | Meta Muse completes web tasks in a browser window the user watches; WorkPal acts through APIs and its approval gateway, with no user-watched browser surface |
| Launch demand engine | BEHIND | Nomadian is filling 30,000 beta seats behind a $500K prize leaderboard before launch; WorkPal has no waitlist campaign, and the referral loop is not built |

Net read: WorkPal is ahead exactly where its design says it should be
(enforced approvals, published price, open code) and behind on reach and
polish (text channel, activation, meetings, breadth). The behind list is
mostly wiring and proof, not missing invention.

## 4. Launch blockers for next week, in priority order

1. **Outbound calls refused by Telnyx (SIP 403).**
   Unblocks: **Ibrahim** — account upgrade in the Telnyx portal (identity
   verification, then phone verification and a payment method; the
   account sits at Pretrial and its trial allowance is exhausted).
   Proof it is closed: a live outbound morning or urgent call completes,
   appears in the worker call log, and is billed in Telnyx.
   Deadline pressure: the free Telnyx number is reclaimed if the account
   is not upgraded by about **2026-12-29**.
2. **No approval has ever been executed end to end.**
   Unblocks: **Ibrahim** — set the call PIN in the app (sign in with the
   JobOS Google account → Settings → Call PIN; the WP45 path exists and
   only he can set it), then say yes to one real item.
   Proof: a `state.db` row reaches `executed`, the message is in Sent,
   and the audit log shows the signed approval. Note: the pilot's only
   queued item is a draft held at the owner's word since 2026-11-28 — it
   must not be used for this proof without his explicit yes on that item;
   a fresh real item is the clean proof.
3. **Billing is not switched on, so nobody can pay or start a real trial.**
   Unblocks: **Ibrahim** for the Stripe dashboard steps (create the $79
   and $149 prices in test mode, activate the Billing Portal, register
   the webhook), then **RoseDen/successor** for the Railway env values
   and the proof run. Steps: `docs/WEB_ACCOUNTS.md`, WP32 section.
   Proof: a test-card trial moves `GET /api/billing` to
   `plan: "workpal"`, `billing_status: "trialing"`. Live-mode keys are a
   second, later step, gated on blocker 2's safety proof.
4. **A new owner cannot get from signup to a working WorkPal.**
   Unblocks: **successor agent** (build/prove) with **Ibrahim** for one
   test signup. The wizard provisions the workspace (WP44), but email
   connection is not part of the wizard and no new owner has ever
   completed the path.
   Proof: a fresh test business signs up, connects email, and receives a
   first brief built from its own inbox — no hand-seeding.
5. **The app home is crowded.**
   Unblocks: **successor agent / RoseDen**. Rebuild home to the owner's
   2026-12-02 direction: greeting + one main action on top, the rest
   behind clear sections.
   Proof: the owner approves the live home on his own signed-in session.
6. **The meeting bot has never joined a real call.**
   Unblocks: **successor agent** with **Ibrahim** present for one real
   Zoom/Teams/Meet call; `meetings.auto_join` stays off until this proof
   exists.
   Proof: the bot joins, posts its recording-consent line, leaves, and
   the transcript becomes meeting notes through the WP34 intake.
7. **Slack digest cannot target the owner.**
   Unblocks: **Ibrahim** — Slack profile → ⋯ → Copy member ID, so
   `owner_user_id` can be set in the pilot `connections.yaml`.
   Proof: a daily brief names the owner's own mentions and unanswered
   DMs correctly.
8. **Pilot call settings were never chosen.**
   Unblocks: **Ibrahim** — one short sitting: morning call time, quiet
   hours, urgent limit, wake-up call yes/no (defaults exist and are in
   force until he replaces them).
   Proof: the values in `company.yaml` differ from defaults by his
   choice and the next morning call honors them.
9. **The in-app call button cannot reach the agent.** Built in WP61;
   waits on its live proof.
   Unblocks: **RoseDen** — deploy WP61 (worker, then web) and run its
   proof with the owner.
   Proof: press-and-talk in the app completes a real conversation with
   the agent. This matters for launch because the free plan has no
   number of its own; the in-app call is its voice door.
10. **Voice-card label that does not match its audio.**
    Unblocks: **Ibrahim** — the "Female · Nigerian" wizard voice card
    plays a South African voice (Cartesia has no Nigerian voice):
    relabel, source a real Nigerian voice, or drop the card
    (`docs/decisions-2026-11-29.md`).
    Proof: the card's label and audio agree.
11. **Two Railway projects share the name "my-work-pal".**
    Unblocks: **Ibrahim's** word to delete the duplicate (1 service,
    crash-looping); the live project is the one with 5 services.
    Proof: the project list shows one `my-work-pal`. Risk until then:
    a deploy or env edit lands on the wrong project.

Not blockers, but known: the local preview mirrors
(`~/workspace/mwp-landing/`, `~/workspace/mwp-preview/`) have diverged
from the repo's `ui/` files — re-sync or delete them so nobody edits a
mirror thinking it is the product. The Intuit app's terms/privacy URLs
should be switched to the Railway address at the next Intuit sitting.

## 5. How to run, test, and deploy

### Layout

- `voice/mwp_voice/` — the LiveKit worker (Railway service `my-work-pal`,
  branch `railway-worker`). The root `Dockerfile` is the worker's.
- `serve_web.py` + `web_auth.py` + `web_billing.py` + `ui/` — the web
  service (Railway service `my-work-pal-web`, branch `railway-web`).
- `shared/scripts/` — the foundation engine (daily loop payload, Google/
  Slack/M365/Recall providers, approval machinery).
- `skills/` — the 26 skills (section 2.3 says which ones run).
- `tests/` — 204 test files.

### Tests

From the repo root, with the repo venv:

```
.venv/bin/python -m pytest tests/
```

Baseline at `21b85da`: about **4,088 passing**, with exactly two known
pre-existing failures —
`tests/test_config_loader.py::test_config_dir_is_under_plugin` and
`tests/test_notion_inputs.py::test_daily_briefing_has_a_notion_section` —
plus one known flake,
`tests/test_voice_pin.py::test_hash_is_salted_and_never_the_pin`
(probabilistic; passes on isolated re-run). Anything beyond those three
is a regression you introduced.

### Deploy (read this before touching Railway)

- The **web** service auto-deploys on pushes to branch `railway-web`.
- The **worker does NOT auto-deploy.** Ship it with `railway up` from a
  worktree of branch `railway-worker`.
- **A fresh git worktree has NO Railway link of its own.** `railway up`
  from one silently resolves an ancestor link, exits 0, and deploys
  nothing. Always run `railway link` inside the new worktree first, and
  verify the deployment actually registered (deployment list / status)
  after every `railway up`. Exit 0 alone is not proof.
- **`railway redeploy` re-runs the OLD commit.** Never use it to ship new
  code.
- The CLI lives at `~/workspace/tools/bin/railway` (v5.x), signed in as
  the JobOS Technologies workspace. Live project: the `my-work-pal`
  project with 5 services (worker, web, connector-hub, Postgres, Redis).
- Branch discipline: branch from `origin/unified-main` (local branch
  refs in older worktrees are stale — `git fetch` first). Land finished
  work on `unified-main`, then push the same commit to `railway-web`
  and/or `railway-worker` as the change requires. Commits are authored
  `Ibrahim Denis Fofanah <if57774n@pace.edu>`.
- Environment values live on the Railway services, never in the repo.
  The variable *names* each WP needs are listed in `docs/WEB_ACCOUNTS.md`
  and `docs/go-live-checklist.md`. `railway variables --json` prints raw
  values — never paste its output anywhere.
- Dashboard edits stage as "Apply N change" and are **not live until
  Deploy is clicked**; verify via the CLI afterwards.

### Running pieces locally

- Foundation engine: `./run.sh` wraps the repo venv for
  `shared/scripts/` entry points (e.g. `chief_of_staff.py daily`).
- Worker and web entry points, env contracts, and the internal
  web↔worker API are documented in `voice/README.md` and
  `docs/WEB_ACCOUNTS.md`.

## 6. Repo hygiene notes (this commit)

- `docs/idle-call-handling.md` and `ui/design-system/` were found
  untracked in the main checkout and are committed here: both are real
  work (an owner requirement from 2026-11-27, and the design system that
  `ui/app/README.md` already references as if it were in the repo).
  Before committing, the design system's sample phone number was
  replaced with a 555 placeholder — the samples carried a real pilot
  number, which must never be published (hard rule 6).
- Two untracked files were deliberately **left out** of the repo:
  `voice/scripts_wire_routing.py` (a working WP6 ops script, but it
  hardcodes a real phone number — parameterise it before it can ever be
  committed to this public repo) and `voice/mwp-worker.service` (a
  systemd unit full of one machine's absolute paths — local ops scratch,
  not product). Both still exist in the main checkout; nothing was
  deleted.

## 7. Pointers to the other docs

- `docs/decisions-2026-11-29.md` — settled product decisions (pricing,
  plans, onboarding shape, safety gate). Read before any build.
- `docs/wiring-audit-2026-11-30.md` — the original wiring audit and its
  14-item work list, with an evening close-out mapping items to WP25–32.
  Its per-item statuses predate WP33–49; this inventory supersedes it
  where they disagree.
- `docs/WEB_ACCOUNTS.md` — the web/accounts contract, WP28 through WP49,
  including the Stripe sitting steps and every env variable name.
- `voice/README.md` — the voice layer: approval separation, PIN, call
  rules, WP33–WP49 sections, licences, and what remains for real
  telephony.
- `docs/onboarding-audit-2026-11-30.md` — the wizard data trace and the
  provisioning gap WP44 was built to close.
- `docs/competitor-teardown-lindy-myco-2026-12-01.md` — the competitor
  evidence behind section 3, including what not to copy.
- `docs/COMPETITORS.md`: the full competitive field in one document:
  Lindy, MyCo, Wajo AI, Nomadian, Meta Muse and Grok, each with pricing,
  channels, strongest moves, and what WorkPal must match or can beat.
  It also carries a condensed wider field and a claims discipline
  section, both from the review below.
- `docs/COMPETITORS-CLAUDE-REVIEW-2026-12-03.md`: Claude Code's
  competitor review of 2026-12-03, preserved in full. It analyses the
  Chief of Staff engine layer, not the shipped product, and its first
  section is a reconciliation note naming where My Work Pal differs
  (Composio and Hermes removed, own ApprovalGateway, voice-first on
  LiveKit). Read the note before quoting it; this inventory remains
  the product truth.
- `docs/go-live-checklist.md` — the worker go-live sitting, step by step
  with proof lines.
- `docs/morning-call-script.md` — the target script for the morning call.
- `docs/idle-call-handling.md` — the owner's idle-call requirement
  (section 2.1).
- `CLAUDE.md` and `docs/CLAUDE_CODE.md` — repo orientation for coding
  agents.
