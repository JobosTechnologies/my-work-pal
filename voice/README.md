# My Work Pal — voice layer (WP2, first stage)

The phone call, on top of the Chief of Staff foundation. An owner calls (or
is called), hears the morning brief, walks the Review Queue by voice, hears
a read-back of recipient and subject, and approves out loud — and nothing
sends, ever, without that read-back and a clear yes, signed through the
foundation's own approval path.

This stage is the first ring plus the machinery around it, proven locally
with a mock provider. No phone number, SIP trunk, or paid service is
provisioned yet; see "What remains for real telephony" below.

## Layout

| File | What it is |
|---|---|
| `mwp_voice/foundation_bridge.py` | The only door to the foundation: brief, queue previews, audit, cancellation, guarded execution. Holds the `ApprovalGateway`, the one place a spoken decision becomes a *signed* approval. |
| `mwp_voice/conversation.py` | The conversation engine: turn-taking state, intent, the repair set ("say that again", "the other one", "stop the task", "why did you do that?"), and the ask-again ladder when it does not understand. It can ask for a decision; it cannot approve. |
| `mwp_voice/speech.py` | The latency dial as an interface: `mock`, `local` (faster-whisper + Kokoro), `cloud` (inside the LiveKit session). |
| `mwp_voice/mock_provider.py` | A full call with no phone: scripted owner lines drive the real engine, gateway, and execution path; the record is transcript + events + audit. |
| `mwp_voice/scheduler.py` | Outbound logic on the foundation's cron store: owner-set morning call time, quiet hours (held and logged, wake-up exception), the 10/30-minute retry pattern, the urgent-call daily limit, bad-time notes, and the WP20 per-item follow-up (one spaced follow-up, cancelled if the item is handled in the app first). Every decision is logged. It decides; it does not dial. |
| `mwp_voice/scheduler_driver.py` | The scheduler's driver (WP21): on a tick it consumes the planner's due decisions (morning brief, per-item first calls, due follow-ups re-checked against the Review Queue at fire time; urgent calls via its `request_urgent` entry point), dials each "place" through the worker's async dial path, and records outcomes back through the planner. Idles quietly when outbound is unprovisioned or no owner phone is set; never overrides a hold. WP23: one driver per business in registry mode, each ringing that business's owner from that business's own number. WP31: the single-business (workspace-mode) driver re-resolves its WP27 call rules from the workspace config on every tick, so an app settings write applies to the next planning cycle with no restart. |
| `mwp_voice/business_registry.py` | The business registry (WP23): the central map from each business's own phone number to its workspace root, owner phone, assistant name and outbound caller ID, behind a small interface. Ships file-backed (one JSON document under a central root) plus the central routing log for calls that reach no business; a Supabase-backed implementation can replace it behind the same interface. |
| `mwp_voice/provisioning.py` | Number provisioning (WP23): the carrier seam and the claim-then-register orchestration. The shipped carrier is LiveKit's: a claim wires the business's number in as a per-business inbound trunk plus a dispatch rule to the agent. No live purchase is made anywhere in the tests. |
| `mwp_voice/livekit_worker.py` | The LiveKit Agents worker (written against livekit-agents 1.9): session, barge-in, and speech around the same engine the mock suite proves. |
| `mwp_voice/workspace_api.py` | The internal workspace API (WP30): a small token-gated HTTP server inside the worker serving its own workspace to the web service over Railway's private network — the queue (`GET /internal/queue`), the latest daily run (`GET /internal/scan`), and approvals/rejections that settle rows through the same `ApprovalGateway` + guarded execution as a call's. The phone's read-back and PIN gates become 409s (`readback_required`, `pin_required`), never weakened. WP31 adds the settings routes (`GET` / `POST /internal/settings`): the resolved call rules, assistant name and voice, and the write road back into the workspace `company.yaml` (validated before anything is written, applied atomically, mirrored into the live config). Exists only when `MWP_WORKSPACE_API_TOKEN` is set and a real workspace is configured; settings in `voice_config.resolve_workspace_api_settings`. WP44 adds two routes: `POST /internal/provision` (the onboarding bridge — registers the business and creates/updates its workspace from the wizard record, idempotently; `mwp_voice/workspace_provision.py`) and `POST /internal/google-token` (validates a Google token record and writes it atomically at 0600 to the target workspace's `google-token.json`, answering with scope names only). WP44 also unifies the approval PIN: the effective hash resolves `MWP_OWNER_PIN_HASH` first, then the workspace config's `owner.pin_hash` (`voice_config.resolve_effective_pin_hash`), and an app approval may carry the PIN in its body — a wrong one answers 409 `pin_incorrect`. WP45 adds `POST /internal/pin`: the Settings Call PIN write road — the body carries a `pin_hash` in pin_gate's stored format (validated strictly; a plaintext PIN or any other shape is a 400 `invalid_pin_hash`), written to the served workspace's `company.yaml` `owner.pin_hash` through the WP31 settings writer, mirrored into the live config and re-resolved as the effective hash so both approval doors judge the new PIN at once; the answer is `{"pin_configured": true}` only, and `GET /internal/settings` reports `pin_configured` from the same live resolution. WP47 adds the starter-job routes (`POST` / `GET /internal/jobs`, recording and listing the workspace's jobs for `mwp_voice/jobs.py`; a duplicate start of an active kind returns the existing job, an unknown kind is a 400) and the settings payload's `email_connected` signal (`voice_config.resolve_email_connected`: a Google token record granting a gmail scope, or a configured M365 refresh token). WP48 adds `GET /internal/usage`: the usage summary `mwp_voice/usage.py` builds from the workspace's own records (daily run records, call-log outcomes, settled jobs, the `pending_actions` table, the spend ledger) for the current month, the last 30 days and the last 7 days — counts only, with recorded cost per currency where the ledger recorded it and no call minutes, since no record carries a duration. WP49 adds the settings payload's `daily_jobs` object: the four everyday-jobs switches (`voice_config.resolve_daily_jobs` over the config's `daily_jobs` section, every switch defaulting to on), which `POST /internal/settings` also accepts — validated by `voice_config.daily_jobs_errors` in the same all-or-nothing style, written to the `daily_jobs` section through the settings writer and mirrored into the live config; the daily loop resolves the persisted switches from the file on every tick and gates the standing work with them (see the WP49 section below). The web side of the contract is documented in `docs/WEB_ACCOUNTS.md` (railway-web branch). |
| `mwp_voice/free_conversation.py` | Free conversation mode: a real LLM talks, with the bridge as tools. Approval still reaches the gateway only through worker code classifying the owner's transcribed words — never through a tool. |
| `mwp_voice/pin_gate.py` | The call PIN gate (WP19): for a critical approval (foundation risk `high`), a clear yes must be followed by the owner's spoken PIN before the decision reaches the gateway. Holds only a salted hash; three failed attempts hold the item, audit-logged. |
| `mwp_voice/voice_config.py` | The settings, resolved in one place: `MWP_TTS_MODEL` / `MWP_TTS_VOICE` (which hosted voice speaks), `MWP_CONVERSATION_MODE` (`scripted` / `free`), `MWP_LLM_MODEL`, `MWP_OWNER_PIN_HASH`, the WP21 driver settings (`MWP_OWNER_PHONE`, `MWP_SCHEDULER_DRIVER`, `MWP_SCHEDULER_TICK_SECONDS`), the WP22 workspace (`MWP_WORKSPACE_DIR`), the WP23 registry (`MWP_BUSINESS_REGISTRY`), the WP27 call rules (the workspace `call_rules` section / registry record fields, resolved by `resolve_call_rules`; `call_rules_errors` validates a candidate section for the WP31 settings write), the WP30 workspace API (`MWP_WORKSPACE_API_TOKEN`, `MWP_WORKSPACE_API_PORT`, resolved by `resolve_workspace_api_settings`), and the WP31 assistant name and voice (`MWP_ASSISTANT_NAME` / the workspace config's `assistant.name`; `MWP_TTS_*` / `assistant.voice`, resolved by `resolve_assistant_name` / `resolve_tts` / `resolve_voice_choice` — environment first, config second). |
| `mwp_voice/jobs.py` | Starter jobs (WP47): the workspace's `jobs.json` store and the four runners (inbox triage, day brief, invoice chase, tomorrow prep), each mapped to an existing engine capability, read-only or draft-only, failing honestly with a plain reason when its capability is not configured. The daily loop processes pending jobs on every tick; the workspace API creates and lists them. |
| `mwp_voice/usage.py` | Usage (WP48): the read-only summary behind `GET /internal/usage` — counts of the work the workspace's own records show (daily runs, call-log outcomes, settled starter jobs, `pending_actions` approvals, the spend ledger's recorded paid data calls and cost), for the current month, the last 30 days and the last 7 days. Every source read is contained; nothing is estimated and no call minutes are reported, because no record carries a duration. |
| `mwp_voice/demo_call.py` | Two scripted calls, printed with checks: the full loop, and stop-the-task. |
| `mwp_voice/local_speech_check.py` | Exercises the local speech setting once: Kokoro speaks a line, faster-whisper transcribes it back, timings printed. |

## The approval separation (why the engine cannot approve)

The foundation's rule is that the agent's own tools are read-only and only
the human approves, with a signed decision. The voice layer keeps that
shape exactly:

1. The engine hears a clear yes and emits a `decision_made` event. It holds
   no signing key and has no method that approves.
2. The call driver (the worker's human-channel side; the mock driver in
   tests) hands the decision to `ApprovalGateway.confirm`, which signs only
   a clear yes, only for an action still waiting in `requested`.
3. Execution runs only on the gateway-approved action, through the
   foundation's guarded path (claim → account check → capability check →
   single-use grant → record). A second yes finds the work done and
   creates nothing; "stop the task" kills a pending item so it can never
   run later; an unclear reply is asked again, then held open — never
   guessed into an approval.

## The call PIN for critical approvals (WP19)

One more proof sits inside that separation for the items that matter
most. A **critical** approval — foundation risk level `high`, the
actions whose execution sends something outside the business or changes
external state (sending email is the pilot case) — needs the owner's
call PIN as well as the clear yes, in both conversation modes:

1. The owner says yes to the read-back, as always.
2. The assistant asks for the PIN. The owner says the digits (figures
   or number words; "oh" works for zero).
3. Only when the PIN verifies does the decision reach the gateway.
   Three failed attempts hold the approval instead: the item stays in
   the queue, unsent, and the hold is in the audit log. A clear no at
   the PIN step declines the item, same as a no at the decision step.

The PIN is a spoken shared secret, not a signature: the gateway still
signs, the engine still cannot approve, and the gate can only delay or
hold a decision, never create one.

**Setting a PIN.** Run `python -m mwp_voice.pin_gate` (with
`PYTHONPATH=voice`): it prompts without echo, twice, and prints one
line, `MWP_OWNER_PIN_HASH=<salted hash>`, for the worker's environment.
Only the salted hash (PBKDF2-HMAC-SHA256) is ever stored. The PIN
itself is never stored, logged, or printed — not even a wrong guess is
written down; the audit records carry attempt counts and outcomes only
(`pin_requested`, `pin_verified`, `pin_failed`, `pin_hold`).

**No PIN set.** The pilot is not blocked: critical approvals proceed on
the clear yes alone, and the audit log records `pin_not_configured` for
each one, so the gap is visible rather than silent. Set a PIN before
any real owner's money or mail depends on a call.

## Conversation modes and the speaking voice

`MWP_CONVERSATION_MODE` picks how a call talks. `scripted` (the WP2
engine above) is the fallback and stays intact. `free` — the default
since 2026-11-27, after its mock end-to-end run and the full suite
passed — hands the conversation to a real LLM (`MWP_LLM_MODEL`, default
`google/gemma-4-31b-it`, LiveKit Inference's recommended voice-agent
model) with the bridge as tools and the conduct in its system prompt.
The approval separation above holds in both modes: in free mode the
gateway is reached only from the worker's transcription hook, which
classifies the owner's actual words with the same decision vocabulary
as the scripted engine. There is no approve tool.

The speaking voice is a setting, not a constant: LiveKit Inference
takes it inside the TTS model string (`cartesia/sonic-3:{voice_id}`),
resolved from `MWP_TTS_MODEL` / `MWP_TTS_VOICE`. WP31 adds the
owner's own choice underneath the environment: with no `MWP_TTS_*`
set, the workspace config's `assistant.voice` speaks — a named voice
from the app (Jacqueline, Alistair, the Nigerian choice), a bare
Cartesia voice id, or a full model string — and the assistant's name
resolves the same way (`MWP_ASSISTANT_NAME`, then the config's
`assistant.name`, then "Pal"). The app's Settings write both through
the workspace API, so the next call uses them. The pilot default is
Cartesia's Jacqueline (American female, warm and natural), after the
owner rejected the model-default heavy male voice on the first live
calls. The researched shortlist — Cartesia, ElevenLabs (the Nigerian
voices), Deepgram Aura-2, and the open-source options with their
licenses — is in `docs/voice-options.md`.

## Call timing (WP19)

The live-test complaint was feel: the assistant paused a beat too long
before replying, and kept talking a beat too long when the owner jumped
in. Both are session values, and they now live in one place —
`voice_config.resolve_turn_timing`, resolved into the AgentSession's
`turn_handling` by the worker:

| Value | Tuned | Framework default | What it does |
|---|---|---|---|
| `min_endpointing_delay` | 0.3s | 0.5s | Silence after the owner stops before the turn counts as ended and the assistant answers. |
| `max_endpointing_delay` | 2.0s | 3.0s | The cap when endpointing is unsure the owner finished — the robotic gap, shortened. |
| `min_interruption_duration` | 0.3s | 0.5s | How much owner speech stops the assistant mid-line and hands them the floor. |
| `min_interruption_words` | 0 | 0 | No word-count gate on top of the duration; waiting for transcribed words would re-add the recognition lag. |

`resume_false_interruption` stays on: a cough that produces no words
lets the assistant pick its sentence back up instead of losing it.
Each value has an `MWP_*` environment override (see voice_config.py);
a bad value falls back to the tuned default rather than changing how a
live call feels. Endpointing stays VAD-based (silero): the LiveKit
turn-detection model remains a separate licensing decision, and if it
is adopted it plugs into the same `turn_handling` shape. Verified by
the config tests and a real-session acceptance test in
`tests/test_voice_livekit.py`; a live call's feel can only be judged on
a real call.

## When the owner does not pick up (WP20)

A call about one waiting Review Queue item behaves the way a person
would, and the rules are the owner's (set 2026-11-29), in
`scheduler.py` — deterministic, no LLM anywhere near them:

1. **No answer, or a mailbox:** exactly one follow-up is scheduled,
   `followup_gap` later (default two hours). When a mailbox answers,
   the agent leaves the short message from
   `OutboundPlanner.voicemail_message` and ends the call.
2. **Handled in the app means no call.** When the follow-up comes due,
   the driver re-reads the item's state from the Review Queue and
   passes it in; if the owner has approved, dismissed, or otherwise
   resolved the item, the follow-up is cancelled silently and never
   placed. A call goes out only for something still pending.
3. **Never constant calling.** Attempts per item are capped per day
   (default two, the first call included), and item calls count
   against the same daily urgent-call limit as urgent calls.
4. **Quiet hours hold.** A follow-up that would land in quiet hours is
   deferred to the moment quiet hours end, at schedule time and again
   if the driver reaches it late.

Every step — place, hold, cancel, the voicemail outcome — is written
to the call log with the item id, so the day's calling can be audited
item by item. The gap and the cap are `CallSettings` fields
(`followup_gap`, `followup_daily_cap`), beside the quiet hours and the
urgent limit they interact with.

**The voicemail limit, stated plainly (updated by WP39).** When
this section was written, the LiveKit/Telnyx path had no
answering-machine detection: the `voicemail` outcome was recorded
when a call connected but no human conversation happened, and a
mailbox pickup could look exactly like a human answer. WP39 closes
that gap — the installed LiveKit Agents SDK (1.9.0) ships real AMD,
and the worker now screens every outbound call with it; see "The
call brain (WP39)" below. The no-conversation signal above remains
as the honest fallback for calls the screen cannot judge.

## The scheduler driver (WP21)

Until WP21 the planner decided and a person dialled: `dial.py` was
the only consumer of a "place". `mwp_voice/scheduler_driver.py` is
the automated consumer. On a tick (default every 60 seconds,
`MWP_SCHEDULER_TICK_SECONDS`) it asks the planner what is due and
dials each "place" through the worker's async dial path, recording
every outcome back through the planner so the retry rule, the one
follow-up, the caps and the call log stay exactly as WP20 left them:

- **Morning brief.** Due-ness is derived from the call log each tick
  (first attempt at the owner's set time, retries at the planner's
  10/30-minute delays), so a restarted driver resumes the day from
  the log instead of ringing twice. A planner hold ends the morning.
- **Follow-ups.** When a scheduled follow-up's time arrives, the
  driver re-reads the item's state from the Review Queue at that
  moment and hands it to `plan_followup`: handled in the app means
  cancelled, never dialled.
- **First calls.** A waiting queue item with no call activity today
  is offered to `plan_item_call` once; a hold is remembered until its
  condition passes instead of being re-logged every tick.
- **Urgent calls** stay event-driven: a trigger calls the driver's
  `request_urgent`, which dials immediately on a "place" and logs
  the outcome under the kind the daily limit counts.

The guards are structural. The driver dials only when outbound is
provisioned **and** `MWP_OWNER_PHONE` is set; otherwise each tick is
a quiet no-op (no planner calls, no log entries, no error loop), and
`MWP_SCHEDULER_DRIVER=off` stops it entirely. It never overrides a
hold. Outcomes at this layer are the SIP layer's truth — the dial
waits for an answer, so a returned dial is "answered" and a raised
one is "no answer", with the technical error also logged as a
`driver` / `dial_failed` entry; the `voicemail` outcome remains the
conversation layer's to record, for the reason given above. The
worker starts the driver from `main()` on its own thread with its
own event loop, behind a guard that logs and swallows any start
failure: a driver bug can never take down a live call.

## Call rules (WP27)

When the scheduler may ring the owner used to be constants in
`scheduler.py`'s `CallSettings`. They are now the business's own
settings, resolved by `voice_config.resolve_call_rules` and applied
by the driver in both modes:

- **Single-business mode:** the `call_rules` section of the
  workspace `company.yaml`. The morning time may instead come from
  the config's existing `delivery.briefing_time`; an explicit
  `call_rules.morning_time` wins over it.
- **Registry mode:** the matching optional fields on the business's
  registry record (`morning_time`, `quiet_start`, `quiet_end`,
  `urgent_limit`, `followup_gap_hours`, `followup_cap`).

```yaml
call_rules:
  morning_time: "08:00"      # the morning brief call
  quiet_start: "21:00"       # no calls from here...
  quiet_end: "07:00"         # ...until here (may wrap midnight)
  urgent_limit: 3            # urgent/attention calls per day, max
  followup_gap_hours: 2      # the one follow-up, this long after a miss
  followup_cap: 2            # attempts per item per day, first included
```

Every field is optional. The defaults above are the owner's design
(Nov 29, 2026) and are exactly what an unconfigured deployment has
always done, so adding the section changes nothing until a field is
set. A value that cannot be used (a bad time format, a negative
number) falls back to its default with a logged warning naming the
field; it never crashes the driver and never silently changes when
a phone rings.

## The safety pack (WP22)

An external review of the worker found five gaps between what the
voice layer claimed and what the code did. WP22 closes them; each
item below names its honest limit too.

- **Real workspace on the worker.** Live calls used to run on a
  throwaway sample workspace, so approvals and the audit log died
  with each call. With `MWP_WORKSPACE_DIR` set, the worker builds
  one bridge over that root (`VoiceBridge.open`: the real company
  config, state.db and audit log under one path, the same layout
  the local pilot uses) and reuses it for every call in the
  process; an invalid workspace fails the worker at startup rather
  than silently falling back to the sample. Unset, calls keep the
  sample behaviour for demos. The Google provider code
  (`shared/scripts/google_api.py`) is on this branch, so a
  workspace whose config names the Google provider gets the real
  mailbox client, exactly as the pilot does. **Limit:** the code
  supports the stable path; the deploy must mount persistent
  storage at `MWP_WORKSPACE_DIR` or the state still dies with the
  container.
- **Read-back completion gate.** A read-back used to register when
  it was generated, so a "yes" barged in mid-read-back could
  approve something the owner had not finished hearing. Both
  conversation layers now track read-back pending versus delivered:
  a yes before delivery is dropped (not executed, not consumed —
  the item is simply re-read), and delivery is proven by the
  assistant's own read-back turn completing uninterrupted, never
  by anything the caller says. **Limit:** in free mode the delivery
  check matches the spoken turn against the read-back's recipient
  and subject; if the model's spoken summary omits them, delivery
  never registers and approvals fail closed (the owner hears the
  item again) rather than open.
- **PIN hardening.** Three parts. (a) Failed-attempt counts now
  persist with the workspace (`pin_attempts.json`, counts only —
  never the PIN), so three failures hold the item across calls,
  not just within one; a call that arrives to a held item will not
  even judge a PIN for it, and the hold clears when the item
  leaves the queue's requested state (handled in the app) or the
  owner clears it in code. Holds are audit-logged. (b) Setting a
  PIN now requires at least 6 digits; the CLI rejects shorter with
  a clear message. (c) Keypad entry is real: the LiveKit stack in
  this repo emits `sip_dtmf_received` with the pressed digit, so
  the worker buffers `#`-terminated keypad digits while a PIN step
  is open and judges them without the PIN ever entering the speech
  transcript (the transcript records only "(PIN entered on the
  keypad)"). Spoken entry remains as the fallback, and a spoken
  PIN is still classified worker-side and never echoed.
- **Inbound caller check.** The public inbound number used to
  reach the assistant on the strength of a prompt line. The worker
  now reads the SIP caller's number from the participant's
  `sip.phoneNumber` attribute and compares it with
  `MWP_OWNER_PHONE`; outbound calls are verified by construction.
  An unverified caller — a stranger, or a call with no number at
  all — gets limited mode, enforced in the conversation layers:
  no brief, no queue, no business data, no approvals, and the
  global intents cannot confirm queue state. The one capability
  left is leaving a message, recorded in the workspace audit log
  for the owner. **Limit:** caller ID can be spoofed on real
  networks; this check stops casual impersonation, and the PIN
  still guards critical approvals on verified calls.
- **Calendar risk re-rate.** `calendar.create` and
  `calendar.update` notify attendees, so they moved from medium to
  high risk in `action_risk.py`: like other outside-facing
  actions, they now need the PIN.
- **Number scrub.** The owner's real mobile number was committed
  as a test fixture and a dial example; every occurrence in the
  working tree is replaced with a reserved-range fictional number
  (+1 555-010-1010). **Limit:** this is a working-tree fix only —
  git history was deliberately not rewritten, so the number still
  exists in earlier commits.

Proof: `tests/test_voice_safety.py` (27 tests) covers each fix —
state surviving across bridges on a real workspace, a yes before
delivery executing nothing in either conversation layer, attempts
persisting across gate instances, the lock clearing when the queue
state moves, keypad entry approving without a transcript trace,
and fake participants for owner, stranger and missing-number
calls. The full voice suite plus the Google provider tests: 196
passed.

## One number per business (WP23)

Until WP23 the worker served exactly one business: one workspace,
one owner phone, one caller ID — a pilot shape, not the product.
The product design was settled on 2026-11-27: **every business gets
its own number**, bought inside the system at signup (the owner
picks it in the app and pays through the platform; the system
provisions it under JobOS Labs; owners never visit a carrier site).
WP23 builds the phone layer that design needs, switched on by
`MWP_BUSINESS_REGISTRY` naming the registry file. Without it,
nothing changes: the single-business behaviour of WP20–WP22 runs
exactly as before.

- **The registry** (`business_registry.py`) maps a phone number to
  a `BusinessRecord`: workspace root, business name, owner phone,
  assistant name, outbound caller ID. It sits behind a small
  interface (`by_number`, `by_id`, `by_owner_phone`, `all`,
  `register`, `remove`) and ships file-backed — one JSON document
  under a central root, rewritten atomically. The architecture
  decision for central hosting data is Supabase (2026-11-26); a
  Supabase-backed registry can replace this one behind the same
  interface without the worker, the drivers, or provisioning
  changing. That swap is a deploy step, not a rewrite.
- **Routing by dialled number.** An inbound job is routed before
  any workspace opens: the dialled number is read from the SIP
  participant's `sip.trunkPhoneNumber` attribute (the dispatch
  metadata's business id, stamped by provisioning, is a second
  signal), the registry names the business, and the worker opens
  THAT business's workspace (`VoiceBridge.open`, one bridge per
  business per process) with that business's names and owner phone
  feeding the WP22 caller check. An unknown dialled number fails
  politely and reaches nothing: no workspace opens, the attempt is
  written to the central routing log (`routing-log.jsonl` beside
  the registry), and the caller hears one neutral "this number is
  not in service" line before the call ends.
- **Provisioning** (`provisioning.py`) is split at the carrier
  seam. The orchestration claims a number through the carrier,
  then registers the business with the number as both its line and
  its outbound caller ID — a failed claim leaves no record
  pointing at a number nobody owns. The shipped carrier is
  LiveKit's (the pilot's inbound number came through LiveKit): a
  claim creates or reuses a per-business inbound trunk
  (`mwp-inbound-<business_id>`) carrying the number, plus a
  dispatch rule (`mwp-route-<business_id>`) that puts its calls in
  their own rooms and dispatches the `my-work-pal` agent with the
  business id in the metadata. Release unwires both.
- **Outbound per business.** In registry mode the scheduler runs
  one driver per business (`build_drivers_from_registry`): that
  business's planner, its call log inside its own workspace, its
  owner phone as the destination, and its own number as the caller
  ID presented on the wire (the dial path's `sip_number`), with
  the business id stamped into the dispatch metadata so the
  answering worker opens the same business's workspace. The global
  `MWP_OWNER_PHONE` / `MWP_CALLER_ID` behaviour remains the
  single-business fallback.

**The honest limits.** No live carrier purchase was made building
this, and the tests fake the carrier completely. The LiveKit SDK
in this repo exposes the SIP trunk and dispatch APIs but no number
inventory or purchase API, so the LiveKit carrier's claim requires
the picked number itself, already in the project's inventory;
search-and-purchase inside the claim is what a carrier with a
numbers API (Telnyx's) adds behind the same seam later. The
Supabase-backed registry and the in-app pick-and-pay flow are
deploy and product steps that sit on top of this layer — the
interfaces they plug into are what WP23 builds. One operational
note: the outbound trunk must be allowed by the carrier account to
send from each business's number, or the per-business caller ID is
rejected at the carrier, loudly, on that business's calls only.

Proof: `tests/test_voice_multi_customer.py` (18 tests) — registry
mapping and persistence, routing resolution and the central log,
provisioning against fake and LiveKit-shaped carriers, and the
isolation proofs with two real workspaces: a call to A's number
opens only A's workspace, the caller check uses A's owner phone,
provisioning B leaves A's record and files untouched, an approval
executed on A's line writes only A's audit log and state.db, and
A's driver rings A's owner from A's number while writing nothing
into B's workspace. Full suite: 211 passed.

## The Google tools beyond mail and calendar (WP33)

Audit item 6, code side: the worker's direct `google_api` path now
covers Drive, Contacts, Sheets and Docs the same way it covers Gmail
and Calendar — the provider client (`providers/google_workspace.py`)
shells out to `google_api.py`, reads flow into the daily loop, and
writes exist ONLY as queued actions through the approval gateway.
Outlook and Slack are not here; they ride the connector-hub path later.
(Update: WP35 later wired Slack as a direct provider instead — see
the Slack section below. Outlook still rides the hub path.)

Reads (no queue, same surfaces as the Gmail/Calendar reads):

| Tool | Client method | CLI | Used by |
| --- | --- | --- | --- |
| Drive search | `files_search` | `drive search` | the brief's Drive source |
| Drive metadata | `files_get` | `drive get` | skills needing one file's facts |
| Contacts search | `contacts_search` | `contacts search` | brief/skills (list was already there) |
| Sheets values | `sheets_read` | `sheets get` | skills reading a named sheet |
| Docs text | `docs_read` | `docs get` | skills reading a named doc |

The daily loop gained a `drive` source (recent files, recent-first):
`daily_briefing.collect_drive`, rendered in the text brief and the
chief-of-staff daily summary next to gmail/calendar. When the provider
cannot read files, the source is an "unavailable" envelope carrying
the reason instead of a silent empty section.

Queued writes (medium risk in `action_risk.py`, approval-gated in
`workspace_guardrails.py` — they change only the owner's own workspace,
reach nobody outside, and undo by hand; NOT high like `gmail.send`,
which reaches other people):

| Action | Client method | CLI | Prepare with |
| --- | --- | --- | --- |
| `sheets.append` | `sheets_append_row` | `sheets append` | `sheets_docs_actions.py prepare-append` |
| `docs.create` | `docs_create` | `docs create` | `sheets_docs_actions.py prepare-doc` |

`docs.create` is the one Drive write path for new documents: the CLI
uploads the approved text through Drive with a Google-Doc conversion
metadata, so there is no second file-creation route. Contacts has no
writes in this build. Execution goes prepare → approve
(`review_queue.py`) → execute (`webhook_events.py` →
`action_execution.run_approved` → the @guarded provider method), and
lands in the workspace audit log like every other write.

Scopes: `google_api.py`'s `TOOL_SCOPES` declares what each command
needs; `google_oauth.REQUIRED_SCOPES` and the connections template ask
for the union at consent (added in WP33: `drive.readonly`, `drive`,
`contacts.readonly`, `spreadsheets.readonly`, `spreadsheets`). A token
granted earlier carries only its original scopes: a tool whose scope
is absent fails with a `SCOPE_NOT_GRANTED` error naming the missing
scope — before any API call when the token record names its scopes,
and translated from Google's insufficient-scopes 403 otherwise. The
brief and the queue show that outcome; a raw 403 never leaks through.

Live proof, once `MWP_GOOGLE_OAUTH_CLIENT_SECRET` lands on the worker
(the pending sitting item): the owner re-runs the one-time Google
sign-in so the token picks up the WP33 scopes, then one real read and
one approved write per tool — `drive search`/`drive get` in the
morning brief, one `contacts search`, one `sheets get`, and one
approved `sheets.append` + one approved `docs.create` executed from
the queue — each confirmed in `.audit/workspace.log`. That is the
audit's "done when" for item 6. Tests (all seams faked):
`tests/test_google_tools_wp33.py` (22 tests).

## Meetings (WP34)

The product was always supposed to know about Zoom, Teams, Google
Meet and Slack; the meeting platforms are the part of that list the
worker can now see. WP34 wires meetings in WITHOUT a join-bot:

**Detection** — `shared/scripts/meeting_links.py` reads every
calendar event for a join link: Google `conferenceData` entry points
and `hangoutLink` (google_api's `shape_event` now passes both
through), the m365 provider's `conference_link`, and Zoom/Teams URLs
scanned out of the location and description. Platforms: `zoom`,
`google_meet`, `teams`, `other`. An event with no link is not a
meeting for this layer.

**Prep** — the daily loop gained a `meetings` source
(`daily_briefing.collect_meetings`, rendered in the text brief and
the chief-of-staff summary): today's and tomorrow's detected
meetings, each enriched through the existing `meeting.gather`
workflow (calendar.list + mail.search + files.search) — recent mail
threads with the attendees and Drive files matched by meeting title
or attendee. Read-only; prep never messages an attendee.

**Post-meeting intake** — `shared/scripts/meeting_notes.py`, run by
the worker's daily loop after each successful daily run (and
directly: `meeting_notes.py intake`). Three transcript sources:

1. Google Meet transcripts, which land in the organizer's Drive as
   Google Docs: a Doc created after a detected meeting ended whose
   title matches the meeting, or which follows the Meet transcript
   naming pattern within a day of the meeting's end. Read with
   WP33's `docs_read`.
2. The workspace drop folder: any `.txt`/`.vtt`/`.srt`/`.md`
   transcript dropped into the workspace `meetings/` directory.
3. Zoom cloud recordings: a config-gated seam only
   (`providers/zoom_recordings.py` + the `connections.zoom` section
   in the connections template, declaring the account id and the
   OAuth app's env-var names). It yields nothing and reports
   "not connected" honestly until that connection exists.

Each new transcript becomes a note in `meetings/notes/` (summary,
decisions, action items, full transcript preserved). Summarization
is an injectable seam; the shipped default is a deterministic
extractive summarizer, because the foundation's brief builders are
renderers, not an LLM. Action items that imply an outbound action
become review-queue pending actions (`mail.send` /
`calendar.create`, state `requested`) — nothing sends from the
intake. Informational items stay in the note. Intake is idempotent
via `meetings/.intake-state.json`: a second run processes nothing.

**The open join-bot decision (Ibrahim's, NOT made by WP34):** a live
bot that joins Zoom/Teams/Meet as a participant — the Fireflies
shape — needs either platform bot registrations of our own (an
Azure bot for Teams, a Zoom Meeting SDK app, Google Meet's own
partner path) or a meeting-bot service, which is a paid utility in
the same category as the phone carrier. WP34 deliberately covers
everything that does not need that choice: detection, prep, and
transcript intake from where transcripts already land. Slack is the
remaining platform on the list; it was wired as a direct provider in
WP35 — see the Slack section below.

**Update (WP37): the decision is made.** On Nov 30, 2026 Ibrahim
chose the meeting-bot service: the agent joins calls live through
Recall.ai behind a provider seam — see "The meeting bot joins
calls (WP37)" below. WP34's intake gained a fourth source for it
(the `bot:<bot id>` candidate), exactly as this section's design
anticipated.

Tests (all seams faked): `tests/test_meetings_wp34.py` (20 tests).

## Slack (WP35)

Slack was the remaining platform on Ibrahim's list, and it existed
only as an Active connection in the connector hub, which the engine
never reads. WP35 wires it the WP33 way: a direct provider in the
foundation (`shared/scripts/providers/slack_workspace.py`), reads in
the daily loop, and one write that exists ONLY as a queued action
through the approval gateway. The connection is the "My Work Pal"
Slack app (workspace "JobOS Technologies", app A0CMY2CUL6Q).

**The token is a sitting step, and the code is honest without it.**
The bot token lives in exactly one place: the environment variable
the config names — `connections.slack.token_env`, default
`SLACK_BOT_TOKEN` — following the WP34 Zoom seam's env-var-name-only
pattern; config never carries a token value. To connect:

1. api.slack.com → the "My Work Pal" app → OAuth & Permissions →
   copy the Bot User OAuth Token (`xoxb-…`).
2. Set it on the Railway worker service as `SLACK_BOT_TOKEN`
   (console-to-Railway paste, like the other secrets).
3. In the workspace `connections.yaml`, under `connections.slack`,
   set `owner_user_id` to the owner's own Slack user id (`U…`) —
   config, not a secret — so the brief knows whose mentions matter.

Until step 2 lands, the provider reports "not connected" with that
reason, the brief's Slack section shows it as unavailable, and a
queued `slack.post` refuses before any API call and stays approved
(retryable) — nothing fabricates Slack data or a successful post.

Reads (bot-token Web API, one injectable HTTP seam; no queue):

| Surface | Provider method | Slack call | Brief use |
| --- | --- | --- | --- |
| Health / identity | `auth_test`, `health_check` | `auth.test` | connection checks |
| Channels | `list_channels` | `conversations.list` (member only) | digest population |
| History | `channel_history` | `conversations.history` | DMs + digest |
| DMs | `list_dm_channels` | `conversations.list` (`im`) | unanswered-DM detection |
| Mentions | `mentions_of`, `search_messages` | `search.messages` | owner mentions |
| Names | `user_name` | `users.info` | best-effort display names |

The daily loop gained a `slack` source
(`daily_briefing.collect_slack`, rendered in the text brief and the
chief-of-staff summary next to drive/meetings). The digest decides
what matters by order, not by volume: (1) mentions of the owner
(owner's own posts excluded), newest first; (2) DMs to the assistant
whose latest message is still the human's — unanswered — newest
first; (3) a compact per-channel digest: message count over 48h plus
the busiest thread, busiest channel first. It is counts and top
threads, never a message dump.

Scope honesty mirrors WP33: Slack answers a missing bot scope with
`missing_scope`; the provider translates it into a
`SCOPE_NOT_GRANTED` outcome naming the needed scope (the fix: add
the scope in the app config and reinstall). One surface losing its
scope degrades the digest with a note; if nothing could be read at
all, the source is unavailable with that error — never a raw Slack
error in the brief, never a silent empty section.

The one write:

| Action | Provider method | Slack call | Prepare with |
| --- | --- | --- | --- |
| `slack.post` | `post_message` | `chat.postMessage` | `slack_actions.py prepare-post` |

`slack.post` is HIGH risk (`action_risk.py`) and destructive-gated
(`workspace_guardrails.py`), calibrated exactly against
`mail.send`: a channel post reaches other people and cannot be
reliably unsent, so auto-approve alone cannot run it, and a post
that fails after the API call is final (`state_db` treats it as
non-idempotent — a retry is a new action and a new approval).
Execution goes prepare → approve (`review_queue.py`) → execute
(`webhook_events.py` → `action_execution.run_approved` → the
@guarded provider method, with the Slack client — not the workspace
client — behind the gateway's pre-flight and capability gates), and
lands in the workspace audit log like every other write. The
capability matrix carries a `slack` provider entry: the four Slack
actions true, every mail/calendar/files/contacts action false with
reasons pointing at google_api/m365.

Live proof, once the token lands: the morning brief shows a real
Slack section (mentions/DMs/digest from the JobOS Technologies
workspace), and one approved `slack.post` prepared with
`slack_actions.py prepare-post`, approved in the queue and executed,
confirmed in `.audit/workspace.log`. Tests (all seams faked):
`tests/test_slack_wp35.py` (18 tests).

## Outlook / Microsoft 365 (WP36)

A business whose mail lives in Outlook now runs the identical loop
the Google pilot runs. The foundation's m365 provider
(`providers/m365_graph.py`, Microsoft Graph) existed already; WP36
wires it into the engine as a workspace-level choice and gives it the
worker-side token story.

**How a workspace chooses its provider.** One declaration, read the
same way everywhere: `integrations.workspace.provider` in the
workspace's `connections.yaml` wins; otherwise the loaded company
config's own `integrations.workspace.provider` (what
`workspace_client.get_workspace_client` reads) and its provider
sections decide — a `google:` section means `google_api`, an `m365:`
section means `m365` (the bridge's fallbacks in
`foundation_bridge._workspace_provider`). The daily loop, WP34
meeting detection and queue execution all build their client from
that declaration; nothing downstream names Google. The spots that
did are fixed: the bridge builds an `M365GraphClient` for an m365
workspace (before WP36 it refused), queued email from the bridge is
typed with the neutral `mail.send` on non-Google providers, the
brief's operator identity falls back to the m365 UPN, query
templates fill `{delegate_email}` with the operator identity, and
the Drive source + meeting prep read both file shapes (Google's
`modifiedTime`/`webViewLink` and m365's `modified`/`link`). An
unknown provider fails at load — the factory raises `ValueError`,
bridge open raises `RuntimeError` — never mid-loop. The pilot
workspace is untouched and stays Google.

**Env / config shape.** The company config carries the flat `m365:`
section (template: `shared/config/connections.m365.yaml.example`):

```yaml
integrations:
  workspace: {provider: m365, mode: direct}
m365:
  tenant_id: "<entra tenant guid>"
  client_id: "<'My Work Pal' app registration client id>"
  auth: "refresh_token"          # the worker's mode
  refresh_token_env: "M365_REFRESH_TOKEN"   # env var NAME only
  client_secret_env: "M365_CLIENT_SECRET"   # only for a confidential client
  user_principal: "owner@yourbusiness.example"
  scopes: ["offline_access", "User.Read", "Mail.ReadWrite",
           "Mail.Send", "Calendars.ReadWrite", "Files.ReadWrite.All"]
```

Values never live in config: the refresh token (and the client
secret, when the registration has one) are read from the env vars
the config names, through `plugin_secrets`. The provider exchanges
the refresh token at the Entra token endpoint through its own seam
(`_token_request`), caches the access token to its expiry, and
keeps a rotated refresh token in memory only. The app registration
is the real one made Nov 29, 2026 ("My Work Pal", 7 delegated Graph
permissions). With no token configured the provider is honestly not
connected: token acquisition raises `M365NotConfiguredError` with a
plain reason, reads return nothing, `health_check` is False. A
Graph 403 with an access-denied code is a scope gap and surfaces as
`SCOPE_NOT_GRANTED` (the WP33/WP35 outcome), never a raw Graph
error in the brief. The foundation's other auth modes
(`client_credentials`, `device_code`) are unchanged.

**The consent sitting (one time, Ibrahim present).** Sign in as the
owner at the Microsoft consent URL for the "My Work Pal" app
(client id above, the scopes above, redirect to the JobOS Labs
callback), approve the delegated permissions, and take the resulting
refresh token from the callback exchange. Paste it — console to
Railway only, never through chat — as `M365_REFRESH_TOKEN` on the
worker service (`my-work-pal`), alongside `M365_CLIENT_SECRET` if
the registration is confidential. No restart of anything else is
needed; the worker's next daily run picks it up.

**Live proof, once the token lands:** point a workspace at m365
(provider declaration + the `m365:` section), and the morning brief
shows the Outlook inbox in the mail section, the Outlook calendar,
Teams meetings detected in the Meetings section, and OneDrive files
in the Drive section; then one `mail.send` prepared, approved in
the queue and executed, confirmed in `.audit/workspace.log`.
Tests (Graph seam faked throughout): `tests/test_outlook_wp36.py`
— provider selection, the refresh-token exchange/rotation/
not-configured story, the scope-gap outcome, Teams detection, full
daily collect + render parity with the Google-shaped path, and a
queued send executed over a real on-disk m365 workspace.

**Follow-up, noted not built:** the business registry
(`business_registry.BusinessRecord`) carries no provider field, so
registry mode (WP23) cannot yet route a business to its own
provider — each registry business would need the provider added to
its record and honoured where the registry builds bridges. The
single-workspace path above does not depend on it.

## The meeting bot joins calls (WP37)

**The decision (Ibrahim's, Nov 30, 2026): "let have our agent join
calls."** The WP34 join-bot question is answered: the agent joins
Zoom, Teams and Google Meet calls live, through a meeting-bot
service used as a utility — the same category as the phone carrier.
The service only joins, records and transcribes; our code, brain,
notes and review queue stay ours. The first provider is Recall.ai,
behind a seam (`shared/scripts/providers/meeting_bot.py`) that keeps
every provider-specific fact in one file, so the service can be
swapped — or replaced later by our own platform bot registrations
(an Azure bot for Teams, a Zoom Meeting SDK app) — without the
driver, the intake or the brief changing.

**The seam.** `MeetingBotProvider`: `create_bot(meeting_url,
bot_name, metadata)` → bot id; `get_bot(bot_id)` → a normalized
status (`scheduled` / `joining` / `in_call` / `processing` /
`done` / `failed`, with the provider's own code and message kept);
`get_transcript(bot_id)` → `"Speaker: words"` lines, or "" when
there is none; `send_chat_message` where the service supports it.
The Recall mapping (regional base URL, `Token` auth, the
`/api/v1/bot/` endpoints, the status-change codes) lives entirely
in `RecallMeetingBotProvider`, over one injectable HTTP seam.
Configuration is the house pattern: `connections.meeting_bot`
names the provider, the API key's environment variable (default
`RECALL_API_KEY`) and optionally the base URL — never a key value.
No key: the provider reports not connected with the reason, and
nothing fabricates a bot, a status or a transcript.

**Env fallback (WP42).** A workspace whose config file cannot be
edited from outside — the pilot's lives on the worker's data
volume — can be wired from the worker's environment instead.
Where the `connections.meeting_bot` section is silent, the
environment speaks, field by field: `RECALL_API_KEY` is already
the default key variable, and `RECALL_API_BASE_URL` names the
region endpoint. Explicit workspace config always wins (its
`api_base_url` beats the env value; its `api_key_env` name is the
variable read). The pilot's Recall workspace is in US West
(Oregon), so the pilot uses
`RECALL_API_BASE_URL=https://us-west-2.recall.ai` alongside
`RECALL_API_KEY` on the worker — no `connections.yaml` edit
needed. The fallback configures the provider only; it never
turns `meetings.auto_join` on.

**The driver** (`voice/mwp_voice/meeting_bot_driver.py`, started by
the worker next to the other drivers; `MWP_MEETING_BOT=off` or
sample mode keeps it off). On each tick it re-reads the workspace
config, follows the bots already out, and dispatches new ones for
meetings WP34's detection finds starting within the join window —
2 minutes before the start, until the meeting's end. A dispatch
needs the shared join decision (`meeting_bot.join_decision`, the
same answer the daily brief prints): provider configured,
`meetings.auto_join` on, platform enabled, join link present.
State lives in `meetings/.bot-state.json` — one entry per meeting
with its bot id, status, attempts and outcome — so restarts never
double-dispatch and a bot already out is picked up where it stands.

**Consent.** The bot's display name is the assistant's resolved
name (WP31) plus " · WorkPal Notes". The first time it is in the
call, it posts in the meeting chat: "Hi, I'm <name>, joining to
take notes for <business>. I'm recording this meeting; let the
host know if you'd like me to leave." One post per bot, recorded
in the state.

**Completion → notes.** Polling, not webhooks: the worker exposes
no webhook endpoint for this, and the driver's tick already polls
bot statuses — a webhook is a later option if one is ever hosted.
When a bot reaches `done`, its transcript enters WP34's intake as
a `bot:<bot id>` candidate (`meeting_notes.run_intake(...,
extra_candidates=...)`), so the note, the summary and the queue
items are produced by the same code path as Drive and drop-folder
transcripts, idempotent by the same state file. A bot that ends
with no transcript (meeting cancelled, bot removed, nobody joined)
records that plainly in the meeting state — the service's own
message where it gives one — and produces no note. A failed bot is
retried once while its meeting is still joinable; a failed
dispatch gets the same one-retry budget; then the failure stands,
recorded. No retry loops.

**Owner control.** `meetings.auto_join` in company.yaml defaults
to FALSE — off is the standing behaviour, and the driver gates
dispatch on it every tick, so flipping it takes effect with no
restart. `meetings.join_platforms` optionally limits which
platforms get a bot. A bot already in a call when the owner
switches auto-join off is still followed to completion: the switch
gates dispatch, not abandonment. The brief's meetings section now
ends each meeting's line with whether a bot will join ("bot will
join to take notes" / "no bot (reason)"), from the same join
decision — the owner is never surprised. The WP31 settings surface
is NOT extended in this build: exposing auto-join in the app's
Settings is the follow-up, and company.yaml is the switch until
then.

**The sitting steps (not yet done).**

1. Create a Recall.ai account (recall.ai) and an API key. Note the
   region the account lives in — Recall keys work only against
   their own region's endpoint (`us-east-1.recall.ai`,
   `us-west-2.recall.ai`, `eu-central-1.recall.ai`,
   `ap-northeast-1.recall.ai`).
2. Set the key on the Railway worker service as `RECALL_API_KEY`
   (console-to-Railway paste, like the other secrets), and
   `RECALL_API_BASE_URL` beside it when the account's region is
   not US East (WP42 env fallback — the pilot's is
   `https://us-west-2.recall.ai`).
3. In the workspace `connections.yaml`, under
   `connections.meeting_bot`, confirm `provider: "recall"`,
   `api_key_env: "RECALL_API_KEY"` and the `api_base_url` for the
   account's region. (Optional where step 2's env vars carry it —
   workspace config wins field by field when both exist.)
4. In the workspace `company.yaml`, set `meetings.auto_join: true`
   (optionally with `join_platforms`).

**The live-proof script.** With the sitting done: schedule a short
Google Meet with a test attendee, starting a few minutes out. In
the morning brief, the meeting's line reads "bot will join to take
notes". At the start time, watch the bot appear in the meeting as
"<Assistant name> · WorkPal Notes" and post the consent line in
the chat. Say a few lines, including one decision and one "I will
email …" commitment, then end the meeting. Within a tick or two,
`meetings/notes/` holds the meeting note with the transcript, and
the review queue holds the follow-up as a pending `mail.send` —
nothing sent. `meetings/.bot-state.json` shows the meeting `done`
with its note.

Tests (all seams faked): `tests/test_meeting_bot_wp37.py`
(24 tests); the WP42 env fallback is covered by
`tests/test_meeting_bot_wp42.py` (10 tests).

**Meeting notes for the owner (WP71).** One switch, `MWP_MEETING_NOTES=1`
on the worker, starts OFF. Off, everything above behaves as before.
On:

- The owner picks meetings by voice, in Slack or in the app ("take
  notes in my 2pm", "skip that one"), and sets a scope in the app:
  only meetings I pick (default), outside meetings, team meetings, or
  all. Choices and scope live in `meetings/.join-choices.json` (0600)
  and replace `meetings.auto_join`.
- The call model writes the notes in one structure: type, summary,
  decisions, action items (owner and the line they came from), open
  questions, risks. `MWP_MEETING_SUMMARIZER=extractive` rolls back.
- The owner sees them on the app's Meetings card, at the top of the
  next brief, and in a Slack DM when Slack is on. A meeting the bot
  could not capture (lobby, blocked, recording refused) shows as "No
  notes" with the reason.
- Consent: a host who removes the bot gets its recording deleted
  (`delete_media`) and no note is written. With the chat hook set, any
  participant can type "WorkPal stop": the bot leaves at once, the
  recording is deleted, no transcript is fetched.

Chat hook (optional): `MWP_RECALL_WEBHOOK_TOKEN` on the web service (a
long random value) and, on the worker,
`MWP_RECALL_CHAT_WEBHOOK_URL=https://<web host>/recall/chat?token=<same
value>`. Prove one bot on a test meeting before setting it for an
owner: the hook adds a `recording_config` to bot creation. Tests:
`tests/test_meetings_wp71.py`.

- Daily offer: when the provider is connected, the brief offers once a
  day to take notes in one meeting ahead that has a link and no choice
  yet ("Want me to take notes in your 2 PM meeting, Acme sync?"). The
  app card gets Take notes / Not this one; the free-mode call model can
  act on a yes. The scripted call never hears it. Three ignored offers
  pause it for a week.

**Ask about past meetings (WP71b).** Same switch, no new variables.
"What did Dana say about pricing?" on a call (`search_meetings`), in
Slack, or in the app's "Ask about your meetings" box
(`POST /api/meetings/ask` → worker `/internal/meetings/ask`). The
answer names the meeting and the date (the owner's timezone) and
never guesses. `voice/mwp_voice/meeting_memory.py` ranks passages of
the notes already in `meetings/notes/` with BM25 over word stems, in
memory, per business, for the newest 400 notes. Keyword-based: it
finds "price" for "pricing" but not "cost"; the call model is told to
retry once with other words. Tests: `tests/test_meeting_memory_wp71b.py`.

## The core five, reconnected (WP38)

**The gap this closes.** The template ships 26 skills, but the call
and the app reached only two of them — daily-briefing, and
bookkeeper as counts. WP38 reconnects the CORE FIVE Ibrahim settled
on (briefing, review queue, pipeline, bookkeeper, notes/knowledge)
so the template's daily value actually reaches the owner. All of it
lives in `voice/mwp_voice/core_five.py`, composing the template's
own code — nothing re-implemented.

**Pipeline.** The brief's section 4 now names stale deals, from the
pipeline manager's own logic (`pipeline.py`'s `is_stale_deal` over
its store). A workspace is *configured* when company.yaml defines
`sales_stages` (the pipeline manager's own requirement) or the
store already holds deals; anything else renders **unavailable**,
never an invented "none". A configured pipeline with nothing stale
renders "none". The foundation's pipeline panel carries the same
names (`stale_deal_details`, from `collect_pipeline_stats`, whose
count and detail come from one loop so they always agree; the panel
keeps its historical staleness rule — a deal needs a last-activity
date — while the core-five collector uses the skill's rule, which
also flags a missing date).

**Bookkeeper.** Section 5 names overdue invoices with amounts and
the money-due total (every unpaid sent invoice, per currency), read
from the same invoice records the foundation's panel counts
(`weekly_summary._load_records`: invoices.yaml first, the store as
fallback), so the names and `overdue_count` always agree. Paid and
cancelled/void/written-off invoices are out; drafts count.

**Deadlines and todos.** The deadline engine
(`shared/scripts/deadlines.py` — statutory when a jurisdiction is
configured, custom always) runs in the daily loop as an injectable
core step. This matters because the live briefing's own deadlines
source drops overdue dates (its `--within` window starts at
today): WP38's overdue deadlines appear in the brief by name
(section 2) and **count toward the loop's urgency tally**. Open
todos (the todo store, in the todo skill's own order, overdue
flagged) feed the one-thing computation.

**Knowledge maintenance.** The note-taker's silent run is a step of
the daily loop, after the WP34 intake: the wiki curator curates the
last 48 hours of memory items and workspace events, and the intake's
new meeting notes plus the day's Drive changes are folded into the
wiki's daily page. When material changed, one entry lands in the
wiki's `change-log.md`. The curator's own catalog/overview refreshes
are bookkeeping, not updates — they never trigger the line. The
brief surfaces all of it as exactly one line, section 6: "Notes
updated". No meeting content, no file names, nothing else.

**The 8 sections, both doors.** The template's daily order —
1 system health, 2 briefing, 3 needs review, 4 pipeline, 5
bookkeeper, 6 knowledge, 7 state safety, 8 recommended next — is
now what both doors show. On the call, the bridge's morning brief
is the foundation's payload enriched by `core_five.enrich_payload`
(deadlines section, one-thing section, the knowledge flag) and
rendered by the foundation's own `render_daily_summary`; any
failure falls back to the per-source render, so a brief always
reaches the call. The free-mode morning instructions speak the same
order. In the app, `GET /internal/scan` gains a sibling `brief`
field — the 8 lines as structured fields (`health`, `today`,
`needs_review`, `pipeline`, `money`, `notes`, `backup`,
`one_thing`) from `core_five.build_section_lines`, built from local
records only (no provider call on an API read); the `scan` field
is unchanged and the web service passes `brief` through.

**The one thing (section 8).** A pure, deterministic pick —
`core_five.choose_one_thing`, rule in `ONE_THING_RULE`: 1 overdue
deadline · 2 high-risk queue item · 3 overdue invoice · 4
medium-risk queue item · 5 overdue then high-priority todo · 6
stale deal · 7 low-risk queue item · 8 deadline due within 7 days.
Every tier sorts on a total key, so the same inputs always pick
the same item, on the call and in the app. Never an LLM choice.

**Readiness honesty.** Nothing in WP38 claims live proof: these
are reads over the workspace's own records, exercised by tests.
Per-capability proof status (proven live / catalog-checked /
tests-only) stays where the wiring audit put it —
`docs/wiring-audit-2026-11-30.md` — and moves only at the go-live
sitting, when the first real approval executes end to end.

Tests: `tests/test_core_five_wp38.py` (22 tests) — per-source
names/none/unavailable, panel count–detail agreement, deadlines in
the loop's urgency tally, the knowledge change log and its silence
in the brief, the 8-section order on both renders and in the API
payload, and the one-thing ordering (determinism, deadline over
routine queue item, high-risk queue over money).

## The call brain (WP39)

Step 4 of the Nov 30 build order: the scheduler stops ringing once
per waiting item and starts deciding like a person would — is this
worth a call, can it ride with other items, did we just call? The
brain is `mwp_voice/call_brain.py` (the scorer) plus the batch
planner in `scheduler.py`; the driver consumes both. Everything is
deterministic: same inputs, same score, same decision, and every
decision is written down.

**The score (0–100, `call_brain.score_candidate`).** Five parts,
each capped, summed and clamped:

| Part | Points | Rule |
| --- | --- | --- |
| Deadline proximity | 0–40 | overdue: 34 + 1 per day overdue (cap 40); due today 30; ≤3 days 22; ≤7 days 12; ≤30 days 5; no date 0 |
| Action risk | 0 / 4 / 12 / 25 | the queue item's risk level: none / low / medium / high |
| Who is waiting | 0 / 8 / 15 | nobody named / a named person / a person in the workspace's `people` (or `contacts`) records |
| Age | 0–10 | 1 point per 6 hours the item has been waiting (from its creation time); undated items earn 0 |
| Owner rules | −10 / 0 / +10 | the action type is in `call_rules.muted_types` / neither list / `call_rules.urgent_types` |

An LLM may one day adjust the score by at most ±10: the seam is
`score_candidate(..., llm_nudge=...)`, clamped, recorded as its own
part — and passed by no caller. WP39 makes no LLM call.

**Thresholds and spacing (call_rules, WP27/WP31 surface).** Three
new fields resolve through `resolve_call_rules` with the same
validation as the rest, and the WP31 settings API carries them:

- `urgent_threshold` (default 40): an item at or above it may ring
  on its own, and the daily loop fires it as an urgent trigger.
- `batch_threshold` (default 20): an item at or above it joins a
  batched call.
- `min_gap_minutes` (default 20): the minimum spacing between
  attention calls, read back from the persisted call log, so a
  restarted driver still respects it.

**Batching.** The driver's attention tick scores the whole queue
and asks `plan_attention_batch` for ONE decision. A call is
warranted when at least one item is urgent-scored, or at least two
are batch-eligible; a lone item between the thresholds waits for
the morning call, and items below the batch threshold always wait.
A placed batch covers every eligible item, ordered by score (ties:
oldest first); the call presents the top 3 in detail and the rest
as a count ("and N more in the app" — `BatchDecision.detail_items`
/ `more_count`). Dedup runs first: candidates sharing a thread key,
a deadline name, or an action type are ONE call reason — the
highest score speaks, the rest are logged as deduped. Items already
called about today, items with a follow-up pending, and items at
their daily attempt cap are skipped. Quiet hours, the daily
attention limit, and the spacing gap hold the whole batch. An
unchanged queue is not re-planned every tick (the driver keeps a
fingerprint of the last plan until its hold expires), so the log
gains each decision once, not once a minute.

**The decision log.** Every scored item in every batch plan earns
a `call_decision` entry in the workspace's call log
(`call-log.jsonl` — the same store as WP20's): action `call` or
`no_call`, the score, the full `score_parts`, the dedup key, and
the reason in words ("called in the batch", "below the batch
threshold; waits for the morning call", "spacing: minimum gap
between attention calls (20 minutes) not yet met", "quiet hours:
held for the morning call", "dedup: …"). Urgent triggers that carry
a score log the same entry. That is the record a future "why did
you call / not call" view reads. The morning brief is unchanged:
call decisions are log content, not brief content.

**Urgent triggers, wired.** The daily loop (WP26/WP38) now ends
each run with an urgent step: it scores the review queue's waiting
items plus the deadlines detail's overdue entries, and passes every
candidate at or above `urgent_threshold` to `request_urgent`
through the scheduler driver's thread-safe registry
(`scheduler_driver.fire_urgent`; the single-business driver
registers itself at start, and `main()` starts the drivers before
the loop so the first run can reach it). With the trigger wired,
the run's `urgent` count is the number of items actually passed;
without one (a hand-composed run), the WP38 tally stands. The
planner then applies the usual judgement — daily limit, quiet
hours, spacing — and logs the decision with the score and parts.

**Voicemail: real detection, a fixed message, one follow-up.** The
installed LiveKit Agents SDK is 1.9.0, and it ships answering-
machine detection (`livekit.agents.AMD`) — verified in the pinned
version, not assumed. `mwp_voice/amd.py` isolates it behind a
detector seam (tests fake the seam): after `session.start`, an
outbound job runs AMD for the SIP participant before the
conversation proceeds. The detector is constructed with every
instruction slot `None`, so on a machine prediction the SDK
composes NOTHING — our own code speaks the planner's
`voicemail_message()`, which since WP39 is a fixed generic text
("Hello {owner}, this is {assistant} from {business}. WorkPal has
something for you; please open the app or call back when you can.
I will try you again later if it is still waiting.") with NO task
details: no item, no amount, no sender — a mailbox is not a
private channel. The worker then records the attempt as
`voicemail` through the planner, under the same room `call_ref`
the driver recorded its SIP-layer outcome with, so the pair counts
as ONE attempt (`CallLog.count_item_attempts` counts distinct
refs) and the WP20 rule schedules exactly one follow-up. For the
morning call the voicemail outcome supersedes the driver's
"answered" in the retry derivation (the driver reads the LAST
morning outcome in the log). If the SDK is ever unavailable, the
seam's detector reports `available=False`, detection answers
"unknown", and the call behaves exactly as it did before WP39 —
nothing fakes a verdict, and a detection error is an "unknown",
never a broken call.

**Failed dials clean up after themselves.** The dial path
(`place_outbound_call_async`) dispatches the agent first and dials
second; a decline, busy signal, or carrier error used to leave
that dispatch waiting for a participant who would never join. The
failed dial now deletes its dispatch (best-effort — the dial's own
error always propagates) before reporting failure, and the call
context (`call_kind`, item ids, morning attempt) rides in the
dispatch metadata, stamped by the driver, so the answering worker
records outcomes against the right planner entries. The job side
gained the matching bound: `_await_callee` waits at most
`OUTBOUND_WAIT_TIMEOUT_SECONDS` (90s) for the callee to join and
ends the job on timeout instead of speaking into an empty room.

**Readiness honesty.** WP39 is proven by unit tests against fakes
— the same standard as WP34–WP38. Live proof (a real mailbox
answering a real call, a real batch ringing once) waits on the
same gates as everything else: the go-live sitting (the Google
secret) and the parked Telnyx upgrade. Nothing here claims a live
call has happened.

Tests: `tests/test_call_brain_wp39.py` (22 tests) — scoring parts
and sums, the nudge seam, config defaults/validation, five copies
of one email deduping to one call reason, two urgent items in one
batched call, the top-3-plus-count split, the lone sub-urgent item
waiting, the 22:30 quiet-hours hold becoming the morning's first
item, spacing held and logged across a restart, the generic
voicemail text and the one-attempt/one-follow-up accounting, the
handled-in-app cancellation on the batch path, urgent triggers
carrying their score into the log, the daily loop passing only
threshold-crossers (and counting honestly), and a failed dial
deleting its dispatch.

## The PIN leftovers (WP40)

WP40 closes the three PIN gaps left over from the WP19/WP22 gate,
in both conversation modes (the scripted engine and free mode run
the same rules).

**Keypad only: a spoken PIN never counts.** Until WP40 the gate
accepted the PIN from speech as a fallback, which put the digits
in the transcript and the call recording and let a recording, or
anyone who overheard one, replay them. Now the spoken judge
(`PinGate.check`) refuses without ever comparing the digits: the
outcome is identical whether the spoken digits were right or
wrong, so speech cannot confirm a guess either. A spoken attempt
still counts as a failed attempt (per action and account-wide).
Only keypad entry (`check_digits`, fed by the room's DTMF events)
can verify. The worker works out whether the call has a keypad:
outbound calls are dialled to a phone, so they do; an inbound SIP
participant carries `sip.*` attributes, so it does; an in-app
(WebRTC) participant carries neither, so that call has no keypad,
and a critical approval on it is refused with "approve in the
app" guidance (audit status `pin_no_keypad`). The per-action
rules are unchanged: three failed attempts hold the item, the
hold persists across calls, and handling the item in the queue
clears it.

**An account-wide failure limit, with the owner told.** Failed
PIN attempts also count across the whole workspace now, not just
per item. The defaults are 5 failures inside a rolling 1-hour
window; hitting the limit locks PIN approvals for a 30-minute
cooldown, during which even the correct keypad PIN is not judged.
Both values and the limit itself are call rules, set in
company.yaml's `call_rules` section like the WP27/WP39 rules
(`pin_failure_limit`, `pin_failure_window_minutes`,
`pin_lockout_minutes`) and adjustable from the app's settings
(the WP31 vocabulary carries the three new keys). A successful
entry resets the counter, and failures older than the window
stop counting. The state lives in `pin_account.json` in the
workspace (timestamps only, never digits) and survives restarts.
The owner alert uses the roads that already exist: when the
limit trips, the gate writes one `pin_account_locked` record per
lock episode through its audit callable into the foundation
audit log, and the morning brief's system-health line reports an
active lock by name (the enriched payload also gains the warning
and a `warn` status), so the owner hears about it on the next
brief without any new notification system.

**No PIN set means "approve in the app only".** Until WP40, with
no PIN configured a critical item passed on the spoken yes alone
(the gap was audit-logged, but the item still went out). Now a
call refuses a critical approval outright when no PIN is set:
the agent says plainly that this one needs approval in the app,
the refusal is recorded (`pin_not_configured_refused`), and the
item stays in the queue. Non-critical items keep the read-back
plus yes flow. The app door is the mirror image, and it is the
fallback the call points at: in the WP30 workspace API, with no
PIN set, an app approval of a critical item still proceeds after
the read-back attestation (the owner is signed in there), with
the gap on the audit record (`pin_not_configured`, unchanged).
With a PIN set, the app still answers 409 `pin_required` for
critical items, unchanged.

Tests: `tests/test_voice_pin_wp40.py` (17 tests) — the spoken
judge refusing right and wrong digits alike, spoken attempts
counting as failures, the account limit tripping across
different items, the single alert record per lock episode, the
lock surviving a fresh gate over the same store, success
resetting the counter, window expiry, cooldown expiry, the
config defaults and tuning, no-keypad and account-lock refusals
in both conversation modes, non-critical items unaffected, the
app door approving with no PIN set and still demanding the call
with one set, and the brief's health line naming an active lock
(and staying quiet without one). Updated alongside:
`tests/test_voice_pin.py`, `tests/test_voice_safety.py` and
`tests/test_voice_morning_script.py` now drive approvals through
the keypad, and `tests/test_core_five_wp38.py`'s template-order
test seeds its stale deal relative to the real date instead of a
hard-coded calendar day.

## Starter jobs (WP47)

The app home's four starter chips start real read-only jobs on
the worker. `mwp_voice/jobs.py` holds the store and the runners:
a job is a record in the served workspace's `jobs.json` (kind,
status, created/started/finished times, result summary and
detail), created through the workspace API and processed by the
daily loop.

Endpoints (workspace API, Bearer-gated like the rest):

* `POST /internal/jobs` — body `{"kind": ...}`, one of
  `inbox_triage`, `day_brief`, `invoice_chase`, `tomorrow_prep`.
  Records the job pending and answers `{"job": ..., "created":
  bool}`. A start while the same kind is pending or running
  returns the existing job with `created` false, never a second
  run. An unknown kind is a 400 `unknown_job_kind` and nothing
  is recorded.
* `GET /internal/jobs` — the most recent jobs, newest first,
  with kind, status, times and, once settled, the result summary
  and detail the app shows.

The daily loop's driver processes pending jobs on every tick,
due day or not (an injectable step, `job_step`, beside the daily
runner), under the same single-flight lock and containment. Each
kind runs a capability the engine already has: `inbox_triage`
runs the briefing's inbox scan (`daily_briefing.collect_gmail`)
and reports the scan count and the queue's waiting count;
`day_brief` builds the brief now with
`core_five.build_section_lines` and stores the rendered text
with the job; `invoice_chase` runs
`core_five.collect_bookkeeper_detail`, lists the overdue sent
invoices in the result, and queues a follow-up draft as a
pending action for each one with an email address on file
(never sent, never drafted twice); `tomorrow_prep` reads the
WP34 meetings source and the deadlines due tomorrow into a
short prep note stored with the job. Jobs are read-only or
draft-only; a job whose capability is not configured fails with
a plain reason ("Email is not connected yet."), and a job left
`running` by a stopped worker is settled as interrupted once
stale.

`GET /internal/settings` also gains `email_connected`
(`voice_config.resolve_email_connected`): true when the
workspace's Google token record (resolved path: the
`MWP_GOOGLE_TOKEN_PATH` env var, then the
`google.auth.oauth.token_path` the connections file or company
config names, then `google-token.json` in the workspace root)
carries a token and a granted gmail scope, or when an `m365`
section selects `refresh_token` auth and the env var it names
holds a value. It is the signal the app's WP46 finish-setup
checklist reads for its "Connect your email" row, and the same
check gates the triage and prep jobs. The web side of the
contract is documented in `docs/WEB_ACCOUNTS.md`.

Tests: `tests/test_voice_jobs_wp47.py` — the store's create,
dedup and settle cycle, processing with injected runners (done,
honest failure, a raising runner, a stale running job), the
email_connected resolutions (Google scopes, the connections
file's token path, the M365 env), the API's create/list/dedup,
the unknown kind, auth, the settings signal, and the loop tick
processing jobs on a settled day. `tests/test_web_jobs_wp47.py`
— the web routes' session gating, forwarding, kind validation,
unmapped and unreachable answers, and the app document's
starter section.

## Usage (WP48)

`GET /internal/usage` (workspace API, Bearer-gated like the
rest) answers `{"usage": ...}`: the counts of work the served
workspace's own records show, for the current calendar month,
the last 30 days, and each of the last 7 days, plus an
`any_records` flag. `mwp_voice/usage.py` builds it from the
workspace's records and nothing else: the daily loop's run
records under `.runs` (scans), the outcome entries in
`call-log.jsonl` (calls placed and answered; entries sharing a
`call_ref` are one call and a voicemail verdict settles it as
not answered; no record carries a call duration, so no minutes
are reported), the WP47 `jobs.json` store (jobs settled done
or failed, by kind), the `state.db` `pending_actions` table
(approvals in state `executed`, items in `cancelled` or
`dismissed`; spend envelopes excluded), and the spend
ledger's `recorded` reservations (paid data calls, with each
reservation's recorded `actual` summed per currency as its
envelope names it). Each source read is contained: a damaged
or missing store contributes zeros for its categories, never
an error. The web side (`GET /api/usage` and the Settings
Usage section) is documented in `docs/WEB_ACCOUNTS.md`.

Tests: `tests/test_voice_usage_wp48.py` — the aggregation over
fixture stores across all three windows (the shared-ref call,
the envelope exclusion, the October records outside the
windows), the empty workspace, damaged stores, and the API's
auth and serving. `tests/test_web_usage_wp48.py` — the web
route's session gating, forwarding, unmapped and unreachable
answers, and the app document's Usage section.

## Everyday jobs: the `daily_jobs` settings contract (WP49)

The owner's switches over the daily loop's standing work live
in the workspace `company.yaml`'s `daily_jobs` section — four
booleans, every one defaulting to `true` when the section or
the key is absent, so a workspace that never heard of WP49
behaves exactly as it did before it:

| Key | Gates |
|---|---|
| `daily_run` | The daily run itself (the engine scan and brief). Off, the driver's tick settles without running and reports the distinct status `disabled` — not a failure; the day stays due, and switching back on runs it on a later tick. |
| `meeting_notes` | The WP34 meeting transcript intake step of a run. Off, no transcripts are read. |
| `notes_upkeep` | The WP38 knowledge maintenance step of a run. |
| `urgent_calls` | The WP39 urgent step of a run. Off, nothing is scored and nothing is passed to the scheduler's urgent road; the run reports the WP38 tally. |

Resolution is `voice_config.resolve_daily_jobs(section)` (a
non-boolean value resolves to on, like an absent key), and the
loop resolves the persisted values through
`voice_config.resolve_daily_jobs_for_workspace(root)` — a fresh
read of `company.yaml` on every tick, so a settings write is
honoured on the next tick with no restart; an unreadable file
resolves to the defaults (all on), never to off. The driver
checks `daily_run` itself; the production runner passes the
same resolved switches into `run_daily_once`, which skips
exactly the gated steps. A hand-composed run (no switches
passed) runs every step, as before. The WP47 starter jobs are
owner-initiated work and are never gated by these switches:
the loop processes them on every tick regardless.

The settings contract, over the WP31 routes:

* `GET /internal/settings` reports the resolved switches
  under `settings.daily_jobs` (all four keys, always).
* `POST /internal/settings` accepts a `daily_jobs` member: an
  object carrying any of the four keys with boolean values.
  Validation is `voice_config.daily_jobs_errors`, in WP31's
  all-or-nothing style — an unknown key or a non-boolean value
  refuses the whole update with a 400 naming the fields, and
  nothing is written. A good write lands in the `daily_jobs`
  section through the settings writer (every other line of the
  file preserved) and is mirrored into the bridge's live
  config, so the settings GET reports it at once; the loop's
  own per-tick file read makes it effective on the next tick.

The web side (`GET` / `PUT /api/everyday-jobs` and the
Settings Everyday jobs section) is documented in
`docs/WEB_ACCOUNTS.md`.

Tests: `tests/test_everyday_jobs_wp49.py` — resolution
defaults and overrides, the workspace-file resolver and its
fallbacks, validation, the writer, the loop honouring each
switch (the disabled tick, the per-step skips, the ungated
hand-composed run, the ungated WP47 job step), the settings
round trip and rejection over HTTP, the web routes' gating,
validation, forwarding, unmapped and unreachable answers, and
the app document's Everyday jobs section.

## The owner brief (WP57a)

The morning call speaks the owner's brief in plain sentences, built by
`mwp_voice/owner_brief.py` from one `daily_briefing.collect` at call
time plus the workspace's own records: today's meetings (in the
owner's timezone; a reply owed to someone you meet today rides that
meeting's line), emails that need a reply (people, not newsletters), money owed both ways, quiet leads, deadlines, tasks
due today and the one thing. Fixed templates only; nothing invented;
already-answered, automated and the owner's own mail are left out;
email bodies are never read. About 110 words spoken; the rest is "in
your app". The scripted call offers waiting approvals itself right
after, so its brief does not repeat them; the free-mode call (the
default) gives the model the full brief without the greeting, waiting
count and one thing included (`morning_brief_for_model`). The full brief is stored in the
workspace as `brief_today.json` for the app (WP57b). If the brief
cannot be built, the call says one plain sentence; it never falls back
to the engine report (which carries paths and raw errors).

| Worker variable | Required | Meaning |
|---|---|---|
| `MWP_OWNER_BRIEF` | no | `off` switches the call back to the engine report without a redeploy. Default on. |
| `MWP_TIMEZONE` | no | The owner's timezone (also the scheduler's). Should match `delivery.timezone` in company.yaml. |
| `MWP_OWNER_NAME` | no | First word is used in "Good morning, Sam." |

## Connection alerts (WP53) and support alerts (WP58)

When the daily run cannot read the owner's email or calendar, the brief
and the call say so ("I couldn't read your email today…") instead of
reporting "0 mail". An expired, revoked or under-scoped token is
**reconnect**; a timeout or outage is **retry** ("I'll try again
tomorrow"). The run is marked degraded and the statuses (never the
provider's error text) land in `connection_health.json` in the
workspace; `/internal/scan` → `/api/scan` carries them as
`connections`, and the app shows a row on the home card. A successful
Google token import (`/internal/google-token`) clears the record.

WP58: the first time a connection needs reconnecting, the worker emails
support through Resend, once per break, and the owner hears "Our
support team has been told and will reconnect it within one business
day." The mail carries the business name, workspace folder, which
connection and when — nothing from the owner's mail, no error text.
It is WorkPal's own operational mail, not mail on the owner's behalf.

| Worker variable | Required | Meaning |
|---|---|---|
| `RESEND_API_KEY` | no (secret) | Turns support alerts on. Unset: no alert; the owner is asked to email support instead. |
| `MWP_ALERT_FROM` | no | Sender, default `WorkPal <notifications@jobos.us>`. Its domain must be verified in Resend (SPF/DKIM DNS records on jobos.us). |
| `MWP_SUPPORT_EMAIL` | no | Recipient, default `support@jobos.us`. |

## Calling WorkPal from the app (WP61)

An in-app call is an internet call to WorkPal from the app, with no
phone number. The owner taps once and the line stays open until either
side hangs up, like a phone call. It is the same agent, data and tools
as the phone line. It matters at launch because Telnyx blocks outbound
calls and the free plan has no number of its own.

**The road.** The app's first tap posts `/api/voice/session` to the
web service. The web service needs a signed-in session and a mapped
worker. It forwards to the worker's `POST /internal/voice-session`,
behind the shared token. The worker mints the call in
`mwp_voice/app_voice.py`:

- one fresh room (`mwp-app-<hex>`);
- a token for the identity `owner` only, valid 2 minutes to join;
- grants: join that room, publish the microphone only, and subscribe.
  No data publishing, admin, record, create, list or hidden grants;
- the token's own room configuration dispatches the `my-work-pal`
  agent, with metadata `{"channel": "app", "participant": "owner",
  "workspace": <id>}`;
- at most two participants, and the room closes shortly after the
  owner leaves.

`workspace` is the served workspace's own id, kept in
`.mwp-workspace-id` at the workspace root. The id names the workspace,
not its path.

The LiveKit secret stays on the worker. The web service holds none and
never logs the token; every JSON answer is `no-store`.

A new call closes the worker's previous app room, so one owner never
runs two agents. The web service allows 6 starts per owner in 10
minutes (429 `voice_rate_limited`). A worker without LiveKit, an
unmapped owner, or a worker older than this route all give one soft
503 `voice_not_ready`, so deploying in the wrong order fails
gracefully.

**Who may be answered.** A worker accepts an app call only when all of
these hold (`app_session_refusal`):

- the metadata says `app`;
- its `workspace` id is the id of the workspace this worker opens for
  the call;
- the room's single `owner` participant is not a SIP leg.

The workspace check matters when several workers share one LiveKit
project and the agent name. Without it, one business's owner could be
answered, verified, from another business's workspace. Any refusal
closes the room, with no limited-mode fallback.

An accepted app call:

- is verified, because the sign-in proved who the owner is;
- is not outbound, so there is no answering-machine check and no
  morning script;
- has no keypad. A critical item's yes is refused by voice with the
  in-app line ("…It's on your screen now. Tap Approve and enter your
  PIN…"). The call view renders the queue's own cards under the orb, so
  that line is true.

Turns work exactly as on the phone: voice activity detection, and the
owner can talk over WorkPal. The read-back gate is unchanged.

The call ends when:

- the owner leaves (End call, a closed tab);
- the quiet-call wrap-up below fires;
- the 30-minute safety cap is reached (a spoken warning at 29 minutes).

The worker logs `call opened: channel=app verified=True keypad=False`,
and never the token.

**Quiet calls (all calls; `mwp_voice/idle_watch.py`).** This follows the
owner's requirement in `docs/idle-call-handling.md`.

1. After 20 seconds in which neither side spoke (LiveKit's
   `user_away_timeout`), WorkPal asks "Are you still there?".
2. If the caller still says nothing for 15 more seconds, WorkPal says
   goodbye and hangs up.
3. The workspace audit log records `call.ended` with the reason
   `no_response_after_reminder`.

Any speech cancels the wrap-up. While WorkPal is speaking or working,
the caller is never "away". The lengths are `MWP_IDLE_REMINDER_SECONDS`
and `MWP_IDLE_WRAPUP_SECONDS` (optional; 5–600 seconds, otherwise the
default). The requirement asks for them to become owner settings later.

**The app.** A signed-in owner taps the orb to call. During the call the
orb, and the floating mini call, mute and unmute. Captions come from the
agent's `lk.transcription` text streams. The call keeps going while the
owner moves around the app: the mini call floats, as the sample always
showed. The screen is kept awake during a call where the browser allows
it.

The client is the vendored `ui/app/vendor/livekit-client-2.26.2.umd.js`
(Apache-2.0). It loads with Subresource Integrity when a signed-in owner
opens the call view, so the tap itself can unlock audio on iPhone.
Signed out, the sample call stands and nothing is fetched.

**Limits, stated plainly.**

- No live LiveKit call was run while building this; the tests fake
  LiveKit. The proof is the owner's first real call.
- A browser call cannot be promised to survive leaving the browser for
  another app. iPhone Safari pauses the microphone when the page goes
  to the background; Android Chrome usually keeps it. A call that
  floats over the phone's home screen, like a native calling app,
  needs a native app (CallKit / picture-in-picture).
- App minutes are not yet in the usage summary (WP48 has no call
  durations for phone calls either).

Proof: `tests/test_app_voice_wp61.py`.

## The hub client (WP66b)

`voice/mwp_voice/hub_client.py` connects the worker to one Activepieces
project's MCP server (docs/WP66A-HUB-CHECK-2026-12-03.md) and lists the
tools that project offers. It reads nothing from the owner's apps and
runs no tool: WP67 adds reads behind a read-only allowlist, and WP68
adds writes behind the approval gate.

Worker variables (names only):

- `MWP_HUB_READS=1`: the switch. Off by default.
- `MWP_ACTIVEPIECES_MCP_URL`: the project's MCP address, for example
  `https://<hub host>/mcp`. Plain http only on `*.railway.internal`.
- `MWP_ACTIVEPIECES_MCP_TOKEN`: the project's MCP token. Never logged,
  never printed, never sent through a redirect.

Proof, on the worker: `python -m mwp_voice.hub_client tools` prints the
project's tool names, or one plain line saying what is wrong (wrong
token, no MCP server at that address, hub down, too slow). Tests:
`tests/test_hub_client_wp66b.py`, against a fake MCP server.

## Reads through the hub (WP67)

"What's in the Q4 sheet?" or "find Dana in the CRM", answered on a call
or in Slack from the owner's own apps through the hub
(`voice/mwp_voice/hub_reads.py`, on WP66b's client). The model has two
tools: `hub_sources` (what can be looked up) and `hub_lookup(source,
query)`. On a call they run off the voice loop (`asyncio.to_thread`).

How the hub serves a read (Activepieces 0.82.0): its MCP server offers
one tool per enabled flow that starts with the **MCP trigger**, named
`<name>_<4 characters of the flow id>`. So each read is a small flow an
operator builds in the hub, for example MCP trigger (input `query`) →
Google Sheets "find rows" → Return response. The same server also
offers Activepieces' own `ap_*` admin tools; WorkPal never calls them.

Default-deny: only flows listed in the business's config under
`connections.activepieces.reads` (in `company.yaml`, or in the
workspace's `connections.yaml`; see
`shared/config/connections.google.yaml.example`) run, and only if the
hub offers them now. `ap_*` is refused even if listed. Listing a flow is
the operator's word that it only reads. The answer is fenced as data,
never instructions, and cut to 3,000 characters. Writes are WP68's.

One token, one business: the hub token belongs to one hub project. A
worker serving one business reads for it. A worker serving many
(`MWP_BUSINESS_REGISTRY`) reads only for the business named in
`MWP_ACTIVEPIECES_BUSINESS_ID`, matched by its workspace folder; unset,
no business reads. A flow that answers `{}` or 204 (no "Return
response", or timed out) is a setup fault, logged for the operator; only
`[]` means nothing matched.

The WP66b worker variables, plus `MWP_ACTIVEPIECES_BUSINESS_ID` when a
registry is set. With `MWP_HUB_READS` off,
the call and Slack prompts are exactly as before; the two tools load and
say nothing can be looked up. A lookup that finds nothing says so; a
broken setup is logged (tool name only) and the owner hears only that
it couldn't be opened. Brief sources are WP67b. Tests:
`tests/test_hub_reads_wp67.py`.

## Hub sources in the brief (WP67b)

A read can also put one line in the morning brief. Add `brief:` (the
question, in the owner's words) and, if the flow needs words,
`brief_query:` to its entry in `connections.activepieces.reads`. At most
three such reads run, in parallel, started as the brief begins and
given 8 seconds in all (`voice/mwp_voice/hub_brief.py`). One model turn,
with no tools, turns each answer into one sentence of at most 20 words.
A line is spoken only if every number in it (digits) is in what the app
returned and it names a number or a name from that data. Names and
number words are not otherwise checked, so the line is never called
verified. "Nothing to report" (an empty answer, or NONE) is shown in the
app only. A read that fails, runs late, doesn't answer (UNKNOWN) or
doesn't pass the check shows in the app only ("I couldn't get a clear
answer from … today") and is logged for the operator. The lines come
after the inbox's replies and money, before quiet leads, so they never
push those off the call. A morning where every source answered is kept
in `.hub-brief.json` (0600) for 3 hours; a failure is tried again on the
next brief. On a call the brief is built off the voice loop.

Don't point a brief read at money the inbox already covers (for example
overdue invoices): the owner would hear two figures for one thing. Same switches as WP67; no
new variables. Tests: `tests/test_hub_brief_wp67b.py`.

## Connected apps: QuickBooks (WP79a)

Owners connect QuickBooks themselves from Connected apps. A notice
names Composio first (`ui/app/index.html`, WP79a script), and Intuit's
screen shows our own Intuit app through a Composio custom auth config.
The web service holds no Composio key. It forwards to the worker's
`/internal/composio-apps/<step>`, always with the signed-in owner's own
business id (`shared/scripts/composio_apps.py`). The record holds no
token, only the connected account id, in
`<root>/connected-apps/quickbooks.json` (0600).

What WorkPal may read is a reviewed list in
`shared/scripts/composio_reads.py`:

- Each read names one Composio tool, at a pinned toolkit version, with
  exact arguments.
- The model picks a read id (`app:quickbooks.owed` and so on) through
  the same `hub_sources` and `hub_lookup` tools as the hub flows. It
  never picks a tool.
- Totals, counts and days late are computed in code from the rows, and
  currencies are never added together.
- A shape we don't recognise is a failure, never a guess.
- Nothing here writes. Writes come in WP79b, behind the owner's yes.

The morning brief gets one QuickBooks line ("From QuickBooks: 2 overdue
invoices, $3,200.50 in all. The oldest: …"). It is built in code, and
nothing overdue or a failed read shows in the app only.

Switch: `MWP_COMPOSIO_APPS=1` on the worker and the web service. On the
worker it also needs `COMPOSIO_API_KEY` and
`MWP_COMPOSIO_AUTH_QUICKBOOKS`. Off, nothing reaches Composio, and a
connected app can still be disconnected.

**WP79a-2: HubSpot and Outlook.**

- They connect on the same road.
- HubSpot reads open deals (the ones nobody has contacted for more than
  the business's `stale_threshold_days`, 14 by default, are flagged) and finds a contact.
  "Contacted" is the last contact, then the last logged activity, never
  the last edit. A deal with neither is counted from its creation and
  said as "no contact logged" (WP79b-2). Outlook finds an email (subject, sender
  and date; never the body) and reads today's calendar.
- The brief adds HubSpot's quiet deals.
- The notice says "It will show WorkPal's name" only when
  `MWP_COMPOSIO_OWN_APP_<APP>=1`. The operator sets it after checking
  that the auth config is built on our own app; otherwise the notice
  says the screen will say "Composio".
- A reply in a shape WorkPal doesn't read fails, and the log shows only
  its key names.

**Gaps, each with a package and a date** (`docs/PARITY-PLAN-2026-12.md`,
Phase C):

- Writes: WP79b, below.
- Owner-added brief questions: WP79c, the week of 2026-12-14.

**WP79b: changes in connected apps, after the owner's yes.**

- There are three writes (`shared/scripts/composio_writes.py`). The call side's
  handle is `mwp_voice/app_writes.py`:
  - save an Outlook draft;
  - change one open HubSpot deal's stage, amount or close date;
  - have QuickBooks email an unpaid invoice to the customer again. This
    is high risk and needs the PIN.
- The deal and the invoice are found in code from the owner's words.
  Each write is read back in full and runs only after the yes, through
  `run_approved` and the guardrail's grant.
- Before anything is claimed, the item is checked against the app again:
  the same connection, the deal unchanged, the invoice still unpaid and
  still going to the same address.
- A failure once Composio was called says "check" and never runs again.
- Switch: `MWP_COMPOSIO_WRITES=outlook,hubspot,quickbooks` on the
  worker, one app at a time.

**WP79b-2: more in HubSpot.**

- Four more writes, each medium risk and inside the business: a note or a
  follow-up task on one open deal, a new contact, a new deal.
- A note or task is two calls (make it, then link it to the deal) under
  one approval. Once the first ran, a failure says "check" and is final.
- A contact already in HubSpot (by email) or an open deal with the same
  name is refused, before queueing and again before the claim.
- Deal stages come from the owner's own pipelines.
- After an invoice email is approved, WorkPal offers once to add a short
  note from the owner's mailbox, approved on its own.
- Switch: add `hubspot_records` to `MWP_COMPOSIO_WRITES` (with `hubspot`).

**WP79b-3a: trust fixes.**

- The invoice amount is checked again before QuickBooks emails it.
- Same-name deals are told apart by amount, stage and close date, and
  picked by number or amount.
- Stage names are the owner's own: fresh for writes, cached 10 minutes
  for the quiet-deals answer (built-in names if that read fails).
- On a call, "draft" is said only for Outlook.

**WP79b-3b: edit in the app before the yes.**

- Waiting connected-app cards (not the invoice email) have an Edit form.
- Saving plans the change in code with the same checks, cancels the old
  item only while it is still waiting (never an approved one), and
  queues the new one for its own read-back and yes. Nothing runs.
- Worker `POST /internal/queue/<id>/revise`; web `POST /api/queue/<id>/revise`.

**WP79c-1: the owner's own brief questions (app).**

- Settings → "Morning brief questions": up to three, each answered from
  a read WorkPal has for the business (a connected app, or a hub flow).
- Add runs the read now and checks the sentence (WP67b's checks); a
  question that can't be answered is not kept, and the request is noted.
- The brief says them after QuickBooks' line, inside the three spoken
  lines. Store: `brief-questions.json` (0600) in the workspace.
- Switch: `MWP_BRIEF_QUESTIONS=1` on the worker and the web.

**WP79c-2: brief questions on a call and in Slack.**

- Tools: `brief_questions`, `check_brief_question`, `add_brief_question`,
  `remove_brief_question`. Check runs the read now and holds the question
  for ten minutes while it is read back; add takes no words and adds
  exactly that, after the owner's yes.
- The prompt line appears only with the switch on and a read available.

**WP79d-1a: a new QuickBooks invoice, and a payment on one.**

- Tools: `propose_invoice` (customer, amount, due date, what it's for,
  the owner's note) and `propose_payment` (customer, amount, invoice
  number, day, how they paid). Both only queue; the read-back and the
  yes are the same as every app write.
- A new invoice sends nothing (medium risk). The customer and item are
  found in code; stock items are never billed. One for the same customer
  and amount made after the read-back stops it before the claim.
- A payment is money already paid (high risk, the PIN):
  `process_payment` is always false, it is never more than the balance,
  and the balance is checked again before the claim.
- Switch: add `quickbooks_records` to `MWP_COMPOSIO_WRITES` (with
  `quickbooks`).

**WP79d-1b-1: a new QuickBooks customer; edit waiting QuickBooks items.**

- Tool: `propose_customer` (name, email, company, phone). A name already
  in QuickBooks, active or inactive, is refused before queueing and before
  the claim. QuickBooks refusing a vendor's or employee's name is said
  plainly ("Nothing was added").
- A waiting invoice, payment or new customer has an Edit form in the app.
  An invoice stays on its customer and a payment on its invoice (by id).
- Unpaid-invoice reads take up to 1,000 (QuickBooks' most in one read).
- Same switch: `quickbooks_records`.

**WP79d-1b-2: another invoice or address on the invoice email card.**

- The waiting invoice email has an Edit form: a pick list of the same
  customer's unpaid invoices, and Send to (addresses on their record, or
  one the owner types). The lists are read fresh when Edit opens
  (`POST /internal/queue/<id>/options`, read only).
- Whether the address is on the record is decided on the server. A typed
  one adds `on_record: false`, says so in the read-back and on the card,
  and needs the PIN like every invoice email. The call and Slack can't
  type an address.
- Switch: the invoice email's own, `quickbooks`.

**WP79d-1c-1: one payment over several invoices; invoices by number.**

- `propose_payment`'s `invoice_number` may name several ("1050, 1051").
  The money goes oldest due first, each paid in full until it runs out.
  The payload carries `splits` (one row per invoice). The one-invoice
  shape is unchanged and still runs.
- A named invoice is read by its number for that customer, never searched
  in a list. The invoice email's Edit form takes an invoice number
  (`invoice_number`) for one past the pick list.
- Every invoice is read again before the claim; any change stops it all.
- A typed invoice address is for that invoice only; the customer record
  is never written.
- Switch: `quickbooks_records` (payments), as before. Nothing is turned on.

**WP79d-1c-2a: an invoice with more than one line.**

- `propose_invoice` takes `more_lines`: one "amount | item | what it's
  for" per extra line, up to 10 lines in all. `amount` is the first
  line's, not the total. Each item is matched like the first.
- Every line is read back, then the total. One line keeps the old payload
  shape; two or more carry `lines` (item id, item, amount, description)
  and `amount` is the total.
- The app's Edit form is a line list; items come from
  `POST /internal/queue/<id>/options` (read fresh) and are checked again
  by id. An older page can't edit a several-line invoice.
- The phone yes counts only if each line's item and amount were spoken
  together ("Consulting, $1,200").
- Switch: `quickbooks_records`, as before. Nothing is turned on.

**WP79d-1d-1: offer to save a typed invoice address (dark).**

- After an invoice email to a typed address goes out, the "Sent." line
  offers once to save it as the customer's billing email. Nothing is
  queued unasked.
- `propose_billing_email(action_id)` takes only the sent item's id. The
  item (`quickbooks.customer_email`, PIN) shows the customer, the current
  and the new email. The app's button posts
  `/internal/queue/<id>/save_email`.
- The customer is read again before the claim (same SyncToken and email).
- Dark: no Composio tool is wired (`TOOLS` has no entry), so it is never
  offered or run. The save is WP79d-1d-2, through the QuickBooks batch
  tool. Its switch name will be `quickbooks_customers`.
- No switch; nothing is turned on.

**WP79d-1c-3a: the owner's message on an invoice.**

- `propose_invoice_message(customer, message, invoice_number)` queues
  `quickbooks.invoice_message` (PIN): the message the customer sees on one
  unpaid invoice (QuickBooks invoices have no private note). The read-back
  speaks the whole message, what it replaces, and whether the invoice was
  already emailed. Nothing is emailed.
- Before the claim the invoice is read again: unpaid, the same SyncToken
  and the same message. The call is `QUICKBOOKS_UPDATE_SPARSE_INVOICE`,
  sparse, `CustomerMemo` only.
- Switch: `quickbooks_messages` in `MWP_COMPOSIO_WRITES`, with
  `quickbooks`. Off until RoseDen adds it.

**WP79g-1: the owner's own on/off for each kind of change (dark).**

- Two layers. `MWP_COMPOSIO_WRITES` is WorkPal's ceiling: the kinds built
  and checked here, and the emergency stop. The owner's choice per business
  (`connected-apps/switches.json` under the workspace root, versioned,
  atomic) says which of those WorkPal offers. Both must say yes
  (`composio_writes.type_on(t, env, root)`).
- "On" only means "may be proposed". Every change still waits for the
  owner's yes, and the PIN for high-risk ones.
- A kind with no stored choice is on. An unreadable file counts as
  everything off.
- Switched off: not offered, left out of the call and Slack prompts, and
  refused before the claim if already approved. The worker's `switch` step
  cancels that business's waiting items of that kind. Each change goes to
  `.audit/app-switches.log` with the owner's id.
- Dark until `MWP_COMPOSIO_OWNER_SWITCHES=1`, set with WP79g-2's card on
  **every** service that runs worker code (LiveKit agent, Slack chat,
  workspace API); set on only one, the call and the app disagree. Before
  setting it, run `python shared/scripts/app_switches.py migrate --registry
  … --root …` in the worker's shell (with `--dry-run` first): it records
  today's kinds as on, so the switch itself changes nothing.

**WP79g-2: the owner's switch card.**

- Settings → Connected apps shows "What WorkPal can change" under each
  connected app: one switch per kind, "2 of 4 on", locked rows for kinds
  not ready (with the week) or paused by WorkPal. The Apps dialog shows one
  line with a link to Settings.
- Turning off with items waiting asks once, naming the count; the worker's
  status step counts them from the business's `state.db`.
- The switches file is written under a lock file as well as a thread lock,
  so separate processes never lose each other's writes.

**WP79g-3a: switching a kind on or off on a call or in Slack (dark).**

- `switch_app_change(app, change, on)`: on is done at once; off with
  nothing waiting is done at once; off with items waiting asks once, and
  `apply_app_switch()` acts only on the owner's own clear yes heard after
  the question (ten minutes; one file per channel, kept on disk for Slack).
  On a call the question must finish playing first; a clear no drops it.
- One save path for the app, calls and Slack: `composio_writes.switch_kind`.
  Audited as "call" / "slack", never a number or user id.
- Dark until `MWP_SWITCH_BY_VOICE=1` (with `MWP_COMPOSIO_OWNER_SWITCHES=1`).

**WP79g-3b: the "New" tag and the waiting items in the confirm.**

- `switches.json` records when each kind was first offered
  (`offered`). The first status read writes a quiet baseline; a kind the
  ceiling allows later is "New" for 7 days or until the owner switches it.
- Status adds up to three `waiting_items` per kind (the queue's title,
  plain text, near 60 characters, never a body). The card's confirm lists
  them and sends back the count and a fingerprint of which items it showed
  (`expect_waiting`, `expect_key`); if the list changed, the worker answers
  409 `waiting_changed` with the fresh list and nothing is saved. Otherwise
  only the items shown are cancelled.
- Behind `MWP_COMPOSIO_OWNER_SWITCHES` (live once WP79g-2 is on).

**WP79g-3c: the Settings Disconnect confirm inline (web only).**

- The apps and Google rows confirm under the row, not with the browser:
  "Keep connected" first and focused, "Disconnect" in the danger style,
  Escape keeps it; a failure keeps the box open with the reason. One source
  for the words, shared with the app dialog; the way back to Google depends
  on the connect road (Connected apps when open, support when off).

## Run the proof

From the repo root, with the foundation venv:

```sh
PYTHONPATH=voice .venv/bin/python -m mwp_voice.demo_call
PYTHONPATH=voice .venv/bin/python -m pytest tests/test_voice_bridge.py \
    tests/test_voice_conversation.py tests/test_voice_scheduler.py \
    tests/test_voice_speech.py tests/test_voice_livekit.py \
    tests/test_voice_free_mode.py tests/test_voice_pin.py \
    tests/test_voice_followup.py tests/test_voice_driver.py \
    tests/test_voice_safety.py tests/test_voice_multi_customer.py \
    tests/test_google_api_cli.py tests/test_google_tools_wp33.py
```

`tests/test_voice_livekit.py` additionally drives the engine through a real
LiveKit `AgentSession` using the framework's built-in test run
(`session.run`); it skips unless livekit-agents is installed.

Local speech check, in an environment with the voice extras:

```sh
PYTHONPATH=voice python -m mwp_voice.local_speech_check
```

### Local speech exercise — WP2 result (Nov 26, 2026)

Exercised once, as the plan requires, on this machine (small shared CPU):

* **faster-whisper** (tiny model, CPU, int8): installed and ran; a 2.84s
  clip transcribed in **1.12s**, words intact.
* **Kokoro**: the official `kokoro` package pulls in torch plus its CUDA
  library tree (multiple GB); in this environment the install ran 25
  minutes without a single package landing and was stopped. The exercise
  was completed with the same Kokoro-82M model through its ONNX runtime
  port (`kokoro-onnx`, Apache-2.0): synthesis of the check line took
  **3.52s for 2.84s of audio (RTF 1.24)** — slower than real time on this
  small VM, a hardware note for the dial, not a model verdict. Round trip:
  spoke "This is My Work Pal. Your morning brief is ready.", heard back
  "This is my workpal, your morning brief is ready." — **PASS**.
* One environment trap found and pinned in `requirements-voice.txt`:
  faster-whisper 1.2 passes `metadata_errors` to PyAV's `av.open()`, which
  PyAV 15+ removed; unpinned installs resolve to that broken pairing.

## Licences

| Component | Licence |
|---|---|
| This package, the foundation | Apache-2.0 |
| LiveKit Agents / LiveKit Server | Apache-2.0 |
| faster-whisper | MIT |
| Kokoro (model and `kokoro` package) | Apache-2.0 |
| Silero VAD (via `livekit-plugins-silero`) | MIT |

**Footnote — LiveKit turn-detection models:** the LiveKit Agents core is
Apache-2.0, but LiveKit's pre-trained turn-detection models (the
multilingual turn detector plugin) are distributed under the separate
**LiveKit Model License**, not Apache-2.0. The worker treats the turn
detector as an optional attachment for exactly this reason: the session
runs without it, and adopting the model is a licensing decision to record
before the pilot, not a default smuggled in by a dependency.

## What remains for real telephony

* A LiveKit account (or a self-hosted LiveKit Server) and its URL/API
  credentials in managed secrets — needed from Ibrahim.
* A phone number and SIP trunk provisioned in that account (the plan
  stages the pilot on LiveKit's free Build tier: first US number free,
  1,000 agent minutes as the test budget).
* Wiring `scheduler.py` decisions to LiveKit SIP outbound
  (`place_outbound_call` in the worker raises until this exists), and the
  inbound dispatch rule that routes the number to this worker.
* Owner verification on real calls (known owner number plus the spoken
  check) switched from the pilot profile into the worker's opening.
* The WP6 acceptance runs: six spoken scenarios, three consecutive passes
  each, on real calls — including exercising the local speech setting once
  on Scenario 2 with its latency recorded beside the cloud setting's.
