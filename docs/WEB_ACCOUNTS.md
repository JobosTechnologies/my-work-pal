# Web accounts and sign-in (WP28)

Audit item 8 (docs/wiring-audit-2026-11-30.md): the web service stops
being a static file server with decorative buttons and gains real
accounts. Code: `web_auth.py` (the flow and the store) wired into
`serve_web.py` (the routes). Standard library only.

## Routes

| Route | What it does |
| --- | --- |
| `GET /auth/google/start` | 302 to Google's authorize URL, with a random single-use `state` (10-minute life, kept server-side). 503 when Google sign-in is not configured. |
| `GET /auth/microsoft/start` | Same, for Microsoft. |
| `GET /auth/google/callback` | Verifies `state`, exchanges the code, reads the profile, finds-or-creates the owner, sets the session cookie, 302 to `/app/`. |
| `GET /auth/microsoft/callback` | Same, for Microsoft (profile from Microsoft Graph `/me`). |
| `GET /api/me` | The signed-in owner's `email`, `name`, `provider`, `business_id`, `business_name`, `plan` as JSON; 401 when there is no valid session. |
| `POST /auth/logout` | Clears the session cookie (`Max-Age=0`). |
| `GET /api/wizard` | The signed-in owner's wizard state (WP29); 401 without a session. Never carries the PIN or its hash — only `pin_set`. |
| `PUT /api/wizard` | Merges one wizard update into the owner's business record (WP29); 401 without a session, 400 on a validation failure, in which case nothing is stored. |
| `GET /api/queue` | The real Review Queue for the mapped business (WP30): `{wired, reachable, items, counts, scan}`; `{"wired": false, ...}` when the owner has no worker mapping; 502 with `reachable: false` when the worker does not answer. 401 without a session. |
| `GET /api/scan` | The latest daily run for the mapped business (WP30): `{wired, reachable, scan}`; same not-wired and 502 rules as `/api/queue`. |
| `POST /api/queue/<id>/approve` | Approves one real queue item through the worker (WP30). Body: `{"readback_confirmed": true}` once the app has shown the read-back. The worker's verdict passes through: 200 with the settled state, or 409 with its reason (`readback_required`, `pin_required`, `not_requested`, `approval_refused`). 409 `not_wired` for an unmapped owner; 502 when the worker is silent. |
| `POST /api/queue/<id>/reject` | Settles one real queue item as rejected through the worker (WP30); 200 with the new state, 409 `not_actionable` / `not_wired`, 502 when the worker is silent. |
| `GET /api/settings` | The settings the app's panel shows (WP31): for a mapped owner, the worker's currently resolved values read through (`{wired: true, reachable: true, settings}`); for an unmapped owner, the business record's values with `{"wired": false}`; 502 with `reachable: false` when a mapped owner's worker does not answer. 401 without a session. |
| `PUT /api/settings` | Saves settings (WP31): local validation first (400, nothing stored, the worker never called); a mapped owner's cleaned fields go to the worker, whose verdict is final — its 200 mirrors the accepted values into the record, its 400 passes through with nothing mirrored, an unreachable worker is a 502 with nothing mirrored; an unmapped owner stores in the record only, `{"wired": false}`. 401 without a session. |
| `GET /api/billing` | The signed-in owner's billing state (WP32): `{plan, billing_status, trial_end, current_period_end, configured}` from the business record. 401 without a session. |
| `POST /api/billing/start-trial` | Body `{plan: "workpal" \| "team"}`: creates the Stripe customer on first use, then a Checkout Session (subscription mode, the plan's price, 14-day trial, card collected at trial start) and answers `{url}`. 400 on any other plan; 409 when a subscription is already live; 503 `billing_not_configured` when Stripe is not set up. The record's plan does not change here — only the webhook moves it. |
| `POST /api/billing/portal` | A Stripe Billing Portal session `{url}` for the owner's customer (manage or cancel). 409 `no_billing_account` before any trial has created the customer; 503 when Stripe is not set up. |
| `POST /api/billing/webhook` | Stripe's events, no session: the `Stripe-Signature` header over the raw body is the credential (HMAC-SHA256, 5-minute tolerance; a bad or stale signature is a 400 and nothing is stored). Handles `checkout.session.completed`, `customer.subscription.created` / `updated` / `deleted`, and `invoice.payment_failed`. An event for an unknown customer is a 200 `ignored`, never a 500. |

Everything else is served exactly as before: the landing at `/`, the
app under `/app/`. The landing's Google and Microsoft buttons (signup
and login) point at the real start routes; the Apple button is
unchanged — no Apple app is registered, and nothing fakes it. The
email forms on those pages are still previews. The app asks `/api/me`
on load: with a session, the account chip shows the owner's name and
email; on 401 it keeps the pilot preview labeling.

## What a signup creates

Sign-in is find-or-create on (provider, provider subject id), so a
second login returns the same owner and the same business — never a
duplicate.

* An `owners` row: id (`own_…`), provider, provider subject, email,
  name, created_at.
* A `businesses` row: one JSON record in the worker registry's
  `BusinessRecord` shape (see `voice/mwp_voice/business_registry.py`)
  plus one extra field, **`plan`, default `"free"`**. The worker-side
  `BusinessRecord` gained the same `plan` field in WP29, so the
  worker reads it natively (records written before that load as
  `"free"`). The business name starts as a placeholder ("<owner
  name>'s business"); the setup wizard collects the real one
  (audit item 9, WP29 below).
* A workspace directory `<MWP_WORKSPACES_DIR>/<business_id>/` with a
  `company.yaml` seeded from `examples/company.yaml` with the business
  name filled in. The remaining values are the example defaults the
  wizard overwrites.

Note the two stores: this SQLite database is the web service's account
store. The worker's file registry is a separate store today; making
the wizard write through one path is audit item 9, not this one.

## The setup wizard (WP29)

Audit item 9: the landing wizard's six steps stop being page-local
state. Signed in, each step's Continue PUTs that step's fields to
`/api/wizard`, the wizard opens prefilled from `GET /api/wizard`, and
Finish PUTs everything — step 6 and its PIN included — before going
to `/app/`. Not signed in, the wizard behaves exactly as the preview
it was, and step 6 says plainly that signing in is what saves the
setup.

What a PUT accepts (all fields optional; unknown keys are ignored):

| Field | From | Rule |
| --- | --- | --- |
| `kind_of_work`, `jobs` | step 1 | `jobs` is a list of job names |
| `business_name`, `business_does`, `business_based` | step 2 (the name itself comes from the signup) | text |
| `email_provider`, `email_address` | step 3 | the mailbox the owner picked — recorded as a choice; connecting it stays the connector hub's job, and nothing here pretends otherwise |
| `plan` | step 5 | one of `free`, `workpal`, `team` |
| `number_choice` | step 5 | the number picked from the list, recorded as data — buying it from a carrier is audit item 10, not this one |
| `voice`, `assistant_name` | step 5 / the app | text |
| `owner_mobile`, `call_permission` | step 6 | when `call_permission` is true, the (merged) mobile must carry at least 7 digits |
| `pin` | step 6 | exactly 6 digits; see below |

Validation is all-or-nothing: one bad field fails the whole PUT with
a 400 and nothing is stored. The choices live in the business record
under `wizard`; the fields the worker's record shape already names
are mirrored onto it (`business_name`, `plan`, `assistant_name`,
`owner_phone` from `owner_mobile`, `number` from `number_choice`,
`pin_hash`). `wizard_complete` turns true when steps 2, 5 and 6 have
all landed. Each accepted PUT also rewrites the workspace
`company.yaml` from the record — the business name under `company:`,
plus the assistant name and voice when the file has an `assistant:`
section carrying those keys; every other line is preserved.

The PIN deserves its own paragraph. It is accepted only over the
authenticated PUT, hashed on arrival, and never stored, logged, or
echoed — responses carry `pin_set: true/false` and nothing more. The
hash is the worker's exact scheme (`voice/mwp_voice/pin_gate.py`:
PBKDF2-HMAC-SHA256, 200,000 iterations, 16-byte salt, stored as
`pbkdf2_sha256$200000$<salt hex>$<digest hex>`), so the hash the
wizard writes is the hash the worker's gate verifies on a call; the
WP29 tests judge web-written hashes with the worker's own verify.

Deliberately still preview: the step 6 "test call" button plays the
sample brief and is labelled that way on the page — a real test call
waits on the carrier work (audit item 10). Step 3's connect button
likewise connects nothing yet; the wizard records the choice.

## The onboarding gate (WP41)

WP29 built the wizard but nothing routed a new owner into it: the
sign-in callback went straight to `/app/`, and the app document was
served to anyone, so a brand-new account landed on the sample home
— sample queue, sample number, demo brief — with no onboarding.
WP41 closes that with a gate whose only judge is the wizard state
itself (the business record's `wizard_complete`, the same flag
`GET /api/wizard` reports):

* **The callback.** After a sign-in, `serve_web.py` reads the
  owner's wizard state. Incomplete: the callback redirects to the
  wizard (`/#/welcome/1`, the landing page's first wizard step)
  instead of `/app/`. Complete: `/app/`, as before. If the state
  cannot be read there, the callback falls back to `/app/` and the
  document gate below makes the same call.
* **The document gate.** Requests for the app document (`/app`,
  `/app/`, `/app/index.html`) pass the gate in `send_head` before
  any file is served. No session: the gate steps aside and the
  document is the logged-out preview, sample content and all.
  Session + wizard complete: served normally — the real data path
  (WP30 onwards) exactly as it was. Session + wizard incomplete: a
  302 to the wizard; the sample home is never the response. Session
  + the wizard state will not load: a plain 503 page — "Could not
  load your setup", with a retry link — never the sample home.
  Nothing else is gated: the landing page (the wizard's own home)
  and non-document files under `/app/` serve as always.
* **The client-side guard.** The app document also carries a WP41
  script (ahead of the WP30 queue script) as a second line, for a
  copy of the page that reached the browser anyway. It reads
  `/api/me` and `/api/wizard`: signed out, it does nothing and the
  preview stands; wizard complete, it does nothing and home loads
  as usual; wizard incomplete, it first swaps the sample home for
  the owner's own state — sample approval cards hidden, counts at
  zero, the queue's empty line reading "Nothing waiting yet.", the
  brief lede replaced with a finish-setup welcome naming the real
  business, the sample line number replaced, and the finish-setup
  card rewritten around a "Finish setup" link into the wizard —
  and then replaces the location with the wizard. If `/api/wizard`
  will not load for a signed-in owner, it shows the same
  could-not-load state with a retry button instead.

Before WP41, what decided sample-vs-real in the app was the WP30
script alone: `/api/queue`'s `wired` flag. A signed-in owner whose
business was not wired to a workspace kept the sample cards, and a
new account's only business could even be wired by the pilot
mapping to a workspace that was not theirs. The gate now decides
first, on wizard state, before the document is served at all; the
WP30 `wired` logic still decides what a finished owner's queue
shows, unchanged.

## The real queue (WP30)

Audit item 11: the app's approval queue stops being a simulation for
the business that has a real workspace. The queue itself lives in the
voice worker's workspace (`state.db` on the worker's volume), which
this service cannot read — so the worker serves its own workspace
over a small internal HTTP API, and this service proxies it for the
signed-in owner. Code: `voice/mwp_voice/workspace_api.py` on the
worker (railway-worker branch), `WorkerApiClient` in `web_auth.py`,
routes in `serve_web.py`, and a WP30 script block in the app page.

### The worker's internal API (the contract)

All routes require `Authorization: Bearer <MWP_WORKSPACE_API_TOKEN>`
(constant-time compare; 401 otherwise). The API exists only when the
token is set AND a real workspace is configured on the worker; there
is no unauthenticated mode.

| Route | Response |
| --- | --- |
| `GET /internal/queue` | `{"items": [...], "counts": {"waiting", "total", "by_state"}}`. Each item carries `id`, `summary`, `what`, `why`, `risk_level`, `risk_text`, `reversal`, the read-back fields `to`, `subject`, `body`, and `state` (`requested`). |
| `GET /internal/scan` | `{"scan": {...} \| null}` — the latest daily run recorded in the workspace's `.runs`: `run_id`, `date`, `outcome`, `started_at`, `finished_at`. The scan counts the daily loop computes (scanned, findings, urgent) are logged at run time and not persisted in the run record, so the API does not invent them. |
| `POST /internal/queue/<id>/approve` | Body `{"readback_confirmed": true}`. 200: `{"id", "state", "execution": {"ok", "stage", "message", "message_id"}}`. 404 `not_found`; 409 with `error` one of `readback_required`, `pin_required`, `not_requested`, `approval_refused`. |
| `POST /internal/queue/<id>/reject` | 200: `{"id", "state"}` (`cancelled`). 404 `not_found`; 409 `not_actionable`. |

Approvals run through the same door as a phone call's — the bridge's
`ApprovalGateway.confirm` signs the yes, then the bridge executes
through the foundation's guarded path; there is no parallel write
path. The phone's two gates are not weakened for this channel, they
become 409s:

* **Read-back first.** On a call, a yes counts only after the item
  has been read back in full. Here the read-back fields ride in the
  queue payload, the app shows them in its read-back view, and only
  then sends `readback_confirmed: true`. Without it: 409
  `readback_required`, row unchanged.
* **Then the PIN.** A critical item (foundation risk `high`) needs
  the owner's PIN on a call whenever one is configured
  (`MWP_OWNER_PIN_HASH`). This channel collects no PIN in WP30, so a
  critical item with a PIN configured is 409 `pin_required` — the
  owner approves that one on a call. With no PIN configured, the call
  path proceeds after the read-back and notes the gap in the audit
  log; the API mirrors that through the same pin gate, so the audit
  record is identical (a `pin_not_configured` entry).

Reject settles the row through the bridge's cancel — the foundation's
dismissal path — with the reason "rejected by owner in the app". (A
spoken "no" on a call only defers an item; the app's Reject is a
deliberate dismissal, so it settles.)

### Which owner is mapped

`MWP_WORKER_API_BASE` + `MWP_WORKER_API_TOKEN` configure one mapping:
the pilot's. Since WP50 it serves only the business whose immutable
record id equals `MWP_PILOT_BUSINESS_ID`; with that variable unset it
serves nobody (and the web service warns at boot). Business names
never map an owner: names are owner-editable in the wizard, so a name
match let any account claim the pilot by renaming its business. The matching rule is shaped as a mapping list
(`WebAuthConfig.worker_mappings()`), so a per-business map can
replace the environment construction later without touching the
routes. An unmapped owner gets `{"wired": false}` and the app keeps
its pilot preview, labelling included.

A mapped owner whose worker does not answer gets a 502 with
`{"wired": true, "reachable": false}` — the app replaces the sample
cards with an honest "not reachable" note rather than show sample
approvals to a wired owner. Worker replies that are not the queue's
200 (or an action's 200/404/409) become the same 502.

### What the app does with it

On load the app fetches `/api/queue`. Wired and reachable: the three
sample approval cards hide, real cards render in their place in all
three sections (home, Jobs, right rail) from the one payload, the
counts and the brief lede tell the real waiting number, and a
"Last scan" line appears under the needs-you line. Approve runs the
same read-back flow as the preview (lines first, then "Yes, send
it"), and only the yes sends `readback_confirmed`; a 409 reason is
shown in plain words ("This one needs your PIN on a call first" for
`pin_required`). Reject settles the item and the queue re-reads.
Decisions re-fetch the queue, so every rendering settles together.
Not wired or signed out: nothing changes — the in-page simulation is
the fallback, with its preview labelling.

### Environment (WP30 additions)

Worker service (`my-work-pal`):

| Variable | Required | Meaning |
| --- | --- | --- |
| `MWP_WORKSPACE_API_TOKEN` | yes, for WP30 | The shared secret the web service presents to the worker's internal API. The API does not exist without it. Any long random string; set the same value on both services. |
| `MWP_WORKSPACE_API_PORT` | no | Port the internal API listens on. Default `8765`. An unusable value falls back to the default. |

Web service (`my-work-pal-web`):

| Variable | Required | Meaning |
| --- | --- | --- |
| `MWP_WORKER_API_BASE` | yes, for WP30 | Base URL of the worker's internal API, over Railway private networking: `http://my-work-pal.railway.internal:8765` (the worker service's internal hostname, port matching `MWP_WORKSPACE_API_PORT`). |
| `MWP_WORKER_API_TOKEN` | yes, for WP30 | The same shared secret as the worker's `MWP_WORKSPACE_API_TOKEN`. |
| `MWP_PILOT_BUSINESS_NAME` | no — ignored since WP50 | No longer read for mapping; if set, the web service warns at boot. Remove it. The pilot is mapped by `MWP_PILOT_BUSINESS_ID`. |

Private networking note: Railway's service-to-service network is
IPv6, so the worker's API server binds the IPv6 wildcard (dual-stack
where the platform allows, IPv4 fallback where IPv6 is unavailable)
and the web service reaches it at `my-work-pal.railway.internal` —
the worker service's name as the hostname. The API is never given a
public domain; the token is the only credential and the internal
network the only road.

## Settings (WP31)

Audit item 12: the app's Settings used to save to the browser only.
Now a save lands in the same config the worker reads, so the
assistant's name, its voice, the morning call time, the quiet hours
and the urgent-call limit the owner sets in the app are the values
WorkPal acts on.

### The worker's contract

Two routes join the WP30 internal API, same Bearer token:

* `GET /internal/settings` → `{"settings": {...}}`: the worker's
  *currently resolved* values — the six call rules
  (`morning_time`, `quiet_start`, `quiet_end`, `urgent_limit`,
  `followup_gap_hours`, `followup_cap`) resolved by WP27's
  `resolve_call_rules` from the workspace `company.yaml`
  `call_rules` section (with the delivery briefing time as the
  morning fallback), plus `assistant_name` and `voice`.
* `POST /internal/settings` accepts any subset of those eight
  fields. Validation reuses the WP27 resolution rules
  (`call_rules_errors`): an unusable field is a 400
  `{"error": "invalid_settings", "fields": {<field>: <problem>}}`
  and nothing is written — the update is all-or-nothing. A valid
  update is written to `company.yaml` atomically, line by line: the
  rule fields into the `call_rules` section, the name and voice
  into the `assistant` section, every other line, comment and
  unknown field preserved. The write is also mirrored into the
  bridge's live config, so it takes effect without a restart: the
  single-business scheduler driver re-resolves its call rules from
  that config on every planning tick, and the next call resolves
  the name and voice from it. The answer is the resolved settings
  after the write plus the `changed` field names; one log line
  names the fields changed (never values).

### Who wins

* **Mapped owner (the pilot): the worker's truth wins.** GET reads
  the worker's resolved settings through; PUT forwards the cleaned
  fields to the worker and mirrors only what the worker accepted
  into the business record (the six rule fields and
  `assistant_name` onto the record fields of the same names, the
  voice into the wizard dict, then the usual `company.yaml` sync).
  The worker's 400 passes through untouched and nothing mirrors;
  an unreachable worker is a 502 and nothing mirrors.
* **Unmapped owner: the record is the only store.** GET and PUT
  read and write the record, answered with `{"wired": false}`.
  Unset rule fields read as `null` — the worker's defaults are the
  worker's to state, and this owner has no worker yet.
* **Resolution precedence (worker side):** the deployment's
  environment still outranks the file — `MWP_ASSISTANT_NAME` over
  `assistant.name`, `MWP_TTS_MODEL` / `MWP_TTS_VOICE` over
  `assistant.voice` — then the workspace config, then the standing
  defaults ("Pal"; Cartesia's Jacqueline). The config's voice may
  be a named voice from the app (`jacqueline`, `alistair`,
  `female-nigerian`) or the wizard (`Female · American`,
  `Female · Nigerian`, `Male · British`, `Male · American`), a bare
  Cartesia voice id, or a full model string. One honest gap: the
  app's "Allen" choice has no Cartesia voice id recorded anywhere
  in the product, so choosing it stores and reports the choice but
  the worker keeps speaking in the standing default and logs a
  warning, rather than inventing an id.

### What the app does with it

Signed in, the Assistant settings panel loads from `/api/settings`
and applies the values to its controls (a voice the panel does not
offer leaves the select as it is); the section note switches from
"in this browser" to the account wording. Every change PUTs the
panel's full field set — assistant name, voice, morning time,
quiet start and end (the quiet-hours row is now two time inputs in
the existing layout), urgent limit. Success shows "Saved."; any
failure shows a plain "could not save" note instead — the panel
never claims a save the server refused. Signed out, the panel is
exactly the WP29-era preview: localStorage only.

### Environment (WP31 additions)

None. WP31 rides the WP30 variables on both services
(`MWP_WORKSPACE_API_TOKEN` / `MWP_WORKSPACE_API_PORT` on the
worker; `MWP_WORKER_API_BASE` / `MWP_WORKER_API_TOKEN` /
`MWP_PILOT_BUSINESS_ID` on the web since WP50). No new variable is read or
required by either side.

## Billing (WP32)

Audit item 13, the last wiring item: the plan an owner picked in
the wizard becomes a real Stripe subscription. Code:
`web_billing.py` (the Stripe calls, the webhook signature check,
the record updates) behind the routes in `serve_web.py`. The rules
are the decisions record's (docs/decisions-2026-11-29.md):

* **No card to start.** Signup and the wizard's step 5 plan choice
  never touch Stripe; the choice stays a stored choice (WP29).
* **A trial starts in Settings, card on file at trial start.**
  `POST /api/billing/start-trial` creates the Stripe customer (once;
  its id is saved before the Checkout Session is made) and a
  Checkout Session in subscription mode with the plan's price and
  `subscription_data.trial_period_days=14`. Payment collection is
  on, so Stripe takes the card up front and charges it when the
  14-day trial ends. WorkPal is $79/mo, WorkPal Team $149/mo.
* **The record's `plan` is the source of truth, and only Stripe's
  signed word moves it.** Checkout's success URL is a browser
  claim; the plan, the billing status and the trial/period dates
  change only in the webhook handler (or from the subscription a
  `checkout.session.completed` event names, fetched back from
  Stripe). The webhook signature is Stripe's scheme implemented
  directly — HMAC-SHA256 over `<timestamp>.<raw body>` with the
  webhook secret, five-minute replay tolerance — because the
  service is standard-library only.
* **The WP22 safety gate stands.** Only test-mode keys from the
  environment are ever used, and with `STRIPE_SECRET_KEY` unset
  the surface answers honestly: `GET /api/billing` reports
  `configured: false` and the POSTs answer 503
  `billing_not_configured`. There is no fake checkout.

### The record's billing section

Beside the top-level `plan`, the business record carries:

```json
"billing": {
  "stripe_customer_id": "cus_… | null",
  "stripe_subscription_id": "sub_… | null",
  "billing_status": "none | trialing | active | past_due | canceled",
  "trial_end": "ISO-8601 | null",
  "current_period_end": "ISO-8601 | null"
}
```

Records written before WP32 have no section and read as free/none.
Event handling: `customer.subscription.created` / `updated` fold
the subscription in (plan from the price id, status mapped —
`unpaid` reads as `past_due`); `customer.subscription.deleted`
returns the record to `plan: "free"`, `billing_status: "none"`
(the customer id stays, for the portal and re-subscribing);
`invoice.payment_failed` marks a live subscription `past_due` and
leaves the plan alone. Stripe is found by customer id
(`AccountStore.find_business_by_stripe_customer`); an unknown
customer is a 200 `ignored`.

### What the app does with it

The Settings **Plan** row reads `GET /api/billing`. Free (or any
not-live state) with billing configured shows "Start WorkPal
trial" / "Start WorkPal Team trial" buttons that POST the trial
start and follow Stripe's Checkout URL; a trialing plan shows the
trial end date in plain words, an active plan its renewal date, a
past-due plan a plain "update your card" note — each with a
"Manage billing" button that opens the Stripe Billing Portal.
When billing is not configured, or the visitor is signed out, the
row shows the plan name only, no buttons.

### Environment (WP32 additions)

Web service only, all from the Stripe dashboard (test mode):

| Variable | Meaning |
| --- | --- |
| `STRIPE_SECRET_KEY` | The test-mode secret key (`sk_test_…`). Its presence is what "billing configured" means. Never in code or git. |
| `STRIPE_WEBHOOK_SECRET` | The signing secret (`whsec_…`) of the webhook endpoint below. |
| `STRIPE_PRICE_WORKPAL` | The Price id of the $79/mo WorkPal price. |
| `STRIPE_PRICE_TEAM` | The Price id of the $149/mo WorkPal Team price. |

### The webhook to register in Stripe

In the Stripe dashboard (test mode) → Developers → Webhooks, add
an endpoint:

* **URL:** `https://my-work-pal-web-production.up.railway.app/api/billing/webhook`
* **Events:** `checkout.session.completed`,
  `customer.subscription.created`, `customer.subscription.updated`,
  `customer.subscription.deleted`, `invoice.payment_failed`,
  `checkout.session.expired`

**Payment retries (WP82c-2).** In Billing → Subscriptions and emails →
"Manage failed payments", set the final action to **cancel the
subscription**. That ends in `customer.subscription.deleted`, which is
what gives a business's phone number back. "Mark as unpaid" or "leave
past due" would keep the number held while nothing is paid.

The endpoint's signing secret is the `STRIPE_WEBHOOK_SECRET`
above. (The Billing Portal also needs its one-time activation in
the dashboard: Settings → Billing → Customer portal.)

### Sitting steps for Ibrahim — NOT YET DONE

Billing is built and tested end to end against a faked Stripe, and
it is live-safe with no keys set (the surface answers 503). It
goes live only after this sitting, in Stripe **test mode** first:

1. In the Stripe dashboard (test mode), create the two products
   and prices: **WorkPal**, $79/month recurring, and **WorkPal
   Team**, $149/month recurring. Note each Price id (`price_…`).
2. Activate the Billing Portal (Settings → Billing → Customer
   portal) with the default configuration.
3. Register the webhook endpoint above and note its signing
   secret (`whsec_…`).
4. In Railway, on the `my-work-pal-web` service only, set
   `STRIPE_SECRET_KEY` (the test-mode `sk_test_…`),
   `STRIPE_WEBHOOK_SECRET`, `STRIPE_PRICE_WORKPAL`, and
   `STRIPE_PRICE_TEAM`. Values go console-to-Railway, never
   through chat or git.
5. Proof, in test mode: sign in, start the WorkPal trial from
   Settings with a Stripe test card, and watch `GET /api/billing`
   move to `plan: "workpal"`, `billing_status: "trialing"` on the
   webhook — the audit's done-when for item 13.

Live-mode keys are a later, separate decision, gated on the WP22
safety proof like everything else that charges anyone.

## Provisioning, PIN unification, and the token relay (WP44)

WP44 closes the gaps the 2026-11-30 onboarding audit found: before
it, a finished wizard existed only in this store, and the wizard's
PIN was honoured by neither approval door.

**Provisioning flow.** When the wizard completes (the WP29
completion rule), `AuthService` hands the record to the worker's
`POST /internal/provision` (Bearer, the WP30 token): business id,
name, description, kind of work/jobs, the step-3 email choice, the
assistant name and voice choice, the owner mobile, call permission,
the plan interest, the timezone, and the wizard PIN as its salted
hash — never in clear. The worker registers the business in its
registry (the entry carries the web business id) and creates the
workspace: `company.yaml` populated from the record (an `assistant:`
section the voice config resolves, the mobile under `user.phone`,
the hash under `owner.pin_hash`), `connections.yaml` rendered from
the WP33-widened template. Re-provisioning updates config fields in
place and never wipes `state.db`, the queue, or an existing
`google-token.json`; the wizard's sample numbers are recorded in
the config only, never as the business's routing number.

The business record carries the outcome as
`provisioning: {status: "pending" | "done", attempts, last_error}`.
Completion never claims the worker side landed when it did not:
while the flag is not `done`, the wizard's Finish shows "setup is
still finishing", and every later sign-in retries the handover
until it lands. The worker's registry/workspace roots default to
siblings of the pilot workspace (`MWP_BUSINESS_REGISTRY` and
`MWP_WORKSPACES_ROOT` override them).

**Worker mapping by identity.** A deployment mapping may carry the
web business id (`MWP_PILOT_BUSINESS_ID`); `_worker_for` resolves
by that id only (WP50: the name pin and the lone-business fallback
are gone).

**PIN resolution order.** Both approval doors judge a business's
PIN the same way: `MWP_OWNER_PIN_HASH` (the pilot's env override)
first, then the workspace config's `owner.pin_hash` — where a
provisioned business's wizard PIN lives. On the app door, a
critical approval with a PIN configured answers 409 `pin_required`;
the app prompts for the PIN and resubmits it in the approve body;
a wrong PIN answers 409 `pin_incorrect` and the item stays queued.
On the phone door the same hash feeds the `PinGate` (WP40 rules
unchanged: keypad digits only). A hand-placed workspace with no
hash anywhere behaves exactly as before WP44.

**plan_interest.** The wizard's plan step records `plan_interest`
only. It never writes the record's `plan`; a plan changes solely
through the WP32 billing flow above (start-trial, then the verified
webhook). The step's copy says the trial starts when a card is
added in the app.

**Token import + relay.** The worker's
`POST /internal/google-token` (Bearer) accepts a Google token
record, validates that it carries a `refresh_token` and a `scope`
string, and writes it atomically at 0600 to the target workspace's
`google-token.json` — the API's own (pilot) workspace by default, or
the provisioned workspace a `business_id` field names. The response
carries only the granted scope names and the write result.

For the one pilot delivery, the web service relays:
`POST /api/admin/import-google-token` forwards the posted record to
that worker endpoint and returns its response. The route is gated
by the `X-Import-Key` header compared in constant time against
`MWP_IMPORT_KEY`; while that variable is unset the route answers
503 `import_not_configured`. The body is never logged or stored on
the web service. The operating pattern is deliberate: set
`MWP_IMPORT_KEY` for the one delivery, then remove it.

## Changing the call PIN in Settings (WP45)

WP45 gives the owner the PIN's own write road: the app's Settings
carry a Call PIN card (beside the Account section, revealed only
once `/api/me` confirms a session) that sets or changes the PIN
the approval doors judge against. Before WP45 the only ways in
were the wizard (WP29) and the pilot's env override; neither let
an owner change a PIN after setup.

**Hash-only flow.** The card PUTs the two typed copies to
`PUT /api/settings/pin` (session-gated; anonymous answers 401).
`AuthService.update_pin_for` validates first — ASCII digits only,
6 to 12 of them, the two copies matching — and a refusal is a 400
with the plain message the card shows; nothing is stored or
forwarded. A usable PIN is hashed on arrival with the wizard's
scheme (`hash_pin`: PBKDF2-HMAC-SHA256, 200,000 iterations, the
pin_gate format), and only the hash moves on:

* Mapped owner: the hash is forwarded to the worker's
  `POST /internal/pin` (Bearer, the WP30 token). The worker
  validates the hash's shape strictly (a plaintext PIN, or
  anything not in the stored format, is a 400
  `invalid_pin_hash`), writes it into the served workspace's
  `company.yaml` `owner.pin_hash` through the WP31 settings
  writer (atomic; every other line preserved), mirrors it into
  the bridge's live config, and re-resolves the effective hash
  (`resolve_effective_pin_hash`), so both doors judge against the
  new PIN at once — the phone gate resolves from the same live
  config on its next call. Its answer is
  `{"pin_configured": true}`; the hash is never echoed. The web
  service then mirrors the same hash onto the business record, so
  a later provisioning writes the PIN the owner just set, not the
  wizard's older one. An unreachable worker is a 502 and the
  record keeps the old hash.
* Unmapped owner: the hash lands on the business record only
  (the store provisioning reads when the workspace is created),
  and the answer carries `wired: false`.

The PIN itself is never stored, logged, or included in any
response, on either service. `GET /api/settings` reports
`pin_configured` alongside the other settings: from the worker's
live resolution for a mapped owner, from the record's hash for an
unmapped one. That flag is what the card opens on ("Set" / "Not
set").

**Pilot note.** The pilot workspace is hand-placed and its web
account is pinned to it by id (`MWP_PILOT_BUSINESS_ID`, WP50), so once
Ibrahim's account maps to the pilot workspace he sets his pilot
PIN through this card like any owner: it lands in the pilot
workspace's `owner.pin_hash` and both doors pick it up. The env
override `MWP_OWNER_PIN_HASH` is not set on the pilot deployment,
so nothing outranks it; if it ever were set, it would keep
winning (the WP44 resolution order) and a Settings change would
land in the file without changing the judged PIN until the
override is removed.

## The home top: Needs you and the finish-setup checklist (WP46)

WP46 gives the app home a top block, above the greeting, with two
sections. Both are client-side only — no new routes, no worker
changes — and both ship hidden in the document, so the logged-out
preview is byte-for-byte the page it always was.

**Needs you** (`#needs-you-section`) is a standing surface of the
WP30 real queue, not a second queue. The WP30 takeover's render
path fills it from the same `/api/queue` payload, through the
same `buildCard` the approval sections use, so its Approve and
Reject buttons run the same read-back, PIN, and gateway flow
against the same endpoints (`POST /api/queue/<id>/approve`,
`/reject`); a decision there refreshes every queue surface at
once. It shows the waiting count and the first three waiting
items. It is revealed only by a successful render — that is, only
when a signed-in owner's queue actually loaded (`wired` and
`reachable`). An empty queue shows the count settled away and one
calm line, "Nothing needs you right now." A queue that cannot
load hides the section silently; sample or stale items are never
shown in its place.

**The finish-setup checklist** (`#finish-setup-card`) is a card
of rows, one per step a signed-in owner has genuinely not
finished, judged only from payloads the web layer already
receives. Each row is a plain label, one short line of why, and
one action:

* *Set your call PIN* — shown when the `GET /api/settings`
  payload's `settings.pin_configured` is exactly `false` (the
  worker's live resolution for a wired owner, the business
  record's hash for an unmapped one; WP45). The action switches
  to the Settings view and lands on the Call PIN card
  (`#pin-section`).
* *Connect your email* — shown only when a payload states the
  connection outright, as an explicit boolean (`email_connected`,
  or `connections.email`, in the settings or scan payload). The
  action opens Connected Apps.

The email step's state **cannot be determined today**, and the
card is honest about that by omission. The settings payload
carries no connection field, the scan record names only the run
(`run_id`, `date`, `outcome`, times), and the wizard's
`email_provider` / `email_address` on the business record are the
owner's setup preference, not a connection (WP44: the choice is
recorded; connecting happens later, in Connected Apps). So with
the payloads as they stand the email row never renders; it starts
rendering only if the worker one day reports the connection in
one of those payloads. A state that cannot be determined shows
nothing, never a guess.

When every determinable step is complete the checklist card
stays hidden entirely. A settings payload that will not load
(anonymous, or the worker unreachable) likewise leaves it hidden.

WP47 closes the email row's gap from the worker side: the
worker's settings payload now carries `email_connected` (see the
WP47 section below), which is exactly the explicit boolean this
checklist reads, so the row renders whenever a wired owner's
workspace has no usable email connection. No web change was
needed; the checklist script already knew the key.

## Starter jobs (WP47)

WP47 gives the app home a **Start a job** section
(`#start-job-section`), below Needs you, with four starter chips:
*Triage my inbox* (`inbox_triage`), *Brief me for today*
(`day_brief`), *Chase overdue invoices* (`invoice_chase`), and
*Prep me for tomorrow* (`tomorrow_prep`). The section ships
hidden and the app reveals it only once `/api/me` confirms a
signed-in owner; the logged-out preview never sees it.

A chip tap opens the brief card (`#job-brief-card`) in place. The
card shows the job's own first-result line and the standing brief
every starter job runs under, in plain words: WorkPal works
read-only on the job, chooses sensible defaults and says what
they are, does not invent anything, and nothing leaves the
business without the owner's approval. One Start button records
the job; the card then follows its state from `GET /api/jobs`
(polling while anything is queued or running) and shows the
worker's own result summary when the job settles, or its plain
reason when it could not run.

The web routes are thin and store nothing:

* `POST /api/jobs` — session-gated (anonymous is a 401). The body
  is `{"kind": ...}`; the kind is validated against the four
  above before anything moves (an unknown kind is a 400 here and
  the worker is never called), then forwarded to the mapped
  worker's `POST /internal/jobs`. An unmapped owner gets a 409
  `{"wired": false, "error": "not_wired"}`; an unreachable worker
  a 502. The worker's answer (the job record and whether it was
  created or already active) passes through with the wired flags.
* `GET /api/jobs` — session-gated. Reads the mapped worker's
  `GET /internal/jobs` and returns its job list with the wired
  flags. An unmapped owner gets `{"wired": false, "jobs": []}`.

On the worker, jobs live in the served workspace's `jobs.json`
(`mwp_voice/jobs.py`). A start while the same kind is pending or
running returns the existing job instead of creating a second.
The daily loop processes pending jobs on every tick, whether or
not the day's daily run is due. Each kind runs a capability the
engine already has: the inbox scan for triage, the core-five
brief builder for the brief, the bookkeeper detail for the chase
(overdue invoices are listed in the result; follow-up drafts are
queued as pending actions for approval, never sent), and the
meetings source plus deadlines for tomorrow's prep. A job whose
capability is not configured fails honestly with a plain reason,
for example "Email is not connected yet."

**The settings signal.** `GET /internal/settings` also gains
`email_connected`, resolved by
`voice_config.resolve_email_connected` from the workspace's own
records: true when a Google token record at the resolved token
path (the `MWP_GOOGLE_TOKEN_PATH` env var, then the
`google.auth.oauth.token_path` the connections file or company
config names, then `google-token.json` in the workspace root)
carries a token and a granted gmail scope, or when an `m365`
section selects `refresh_token` auth and the env var it names
holds a value. Only scope names and token presence are read;
this is the signal the WP46 checklist's email row consumes, and
the same check gates the triage and prep jobs.

## Usage (WP48)

WP48 gives the owner a **Usage** section in the app's Settings
view (`#usage-section`, after Plan), which shows what WorkPal
has done for the business, counted from the worker's own
records. The section ships hidden and the app reveals it only
once `/api/me` confirms a signed-in owner; the logged-out
preview never sees it.

The web route is a thin forward and computes nothing:

* `GET /api/usage` — session-gated (anonymous is a 401).
  Forwards to the mapped worker's `GET /internal/usage` and
  returns its summary with the wired flags. An unmapped owner
  gets a 409 `{"wired": false, "error": "not_wired"}` — there is
  no record-side fallback to invent a summary from — and an
  unreachable worker a 502 with no usage payload.

On the worker, `mwp_voice/usage.py` builds the summary from the
served workspace's own records, and only from them:

* **scans** — the daily loop's run records (`.runs/*/summary.json`
  for the daily command), dated by `started_at`;
* **calls placed / answered** — outcome entries in the
  workspace's `call-log.jsonl` (a morning-brief or urgent
  `answered`/`no_answer`, an item call's WP39 outcomes; entries
  sharing a `call_ref` are one call, and a voicemail verdict in
  the group settles it as not answered). No record anywhere
  carries a call duration, so the summary reports no call
  minutes and estimates none;
* **jobs run, by kind** — the WP47 `jobs.json` store: jobs
  settled `done` or `failed`, dated by `finished_at`;
* **approvals carried out / items turned down** — the
  `state.db` `pending_actions` table (the transitions the audit
  log records): state `executed` by `executed_at`, states
  `cancelled`/`dismissed` by their settle timestamps. Spend
  envelopes (`data.spend_envelope`) are excluded;
* **paid data calls and recorded cost** — the spend ledger's
  reservations in status `recorded`, dated by `recorded_at`;
  the cost is each reservation's recorded `actual`, summed per
  currency as named by its spend envelope. A reservation whose
  envelope names no currency counts as a call and joins no
  total.

The summary carries the current calendar month, the last 30
days, a per-day breakdown of the last 7 days, and an
`any_records` flag. The app renders up to three plain summary
lines for the month, a by-kind list for the month (only
categories the payload carries), and the 7 days as a simple
list. When `any_records` is false it shows the empty state
instead: "No work recorded yet. Usage appears here after
WorkPal has run scans, jobs, or calls for your business."
There is no credits system and no pace claim; nothing is
estimated.

## Everyday jobs (WP49)

WP49 gives the owner an **Everyday jobs** section in the app's
Settings view (`#everyday-jobs-section`, after Usage), in the
shape of Lindy's Routines page: one row per standing behaviour
the worker runs on its own, a plain name, one line of what it
does, and a switch beside each. The section ships hidden and
the app reveals it only once `/api/me` confirms a signed-in
owner; the logged-out preview never sees it. The four rows:

* **Daily scan and brief** (`daily_run`) — "Scans your email
  and calendar and builds your morning brief."
* **Meeting notes** (`meeting_notes`) — "Turns meeting
  transcripts into notes and follow ups."
* **Notes upkeep** (`notes_upkeep`) — "Keeps your business
  notes up to date in the background."
* **Urgent calls** (`urgent_calls`) — "Calls you right away
  when something urgent cannot wait for the morning brief."

The web routes are thin forwards over the worker's settings
payload and store nothing:

* `GET /api/everyday-jobs` — session-gated (anonymous is a
  401). Reads the `daily_jobs` object out of the mapped
  worker's `GET /internal/settings`. An unmapped owner gets a
  409 `{"wired": false, "error": "not_wired"}` (the WP48 usage
  shape), an unreachable worker a 502, and a worker whose
  settings carry no `daily_jobs` object (one that predates
  WP49) a 502 too — never invented defaults presented as the
  worker's truth.
* `PUT /api/everyday-jobs` — session-gated. The body carries
  `{"daily_jobs": {...}}` in the worker's vocabulary: any of
  the four switches, each a boolean. Local validation runs
  first — unknown keys, non-boolean values, a missing object,
  or an empty set are a 400 naming the fields, and the worker
  is never called. A usable body is written back through the
  worker's `POST /internal/settings`; its verdict is final
  (its 200 answers with its own resolved switches, its 400
  passes through), an unmapped owner gets the 409, and an
  unreachable worker a 502.

The app sends the whole set with the one switch flipped on
every click, then draws the switches again from what the
worker reports — worker truth wins, never the click. A failed
save shows a plain error ("That change could not be saved.
Your everyday jobs are unchanged.") and re-reads.

On the worker, the switches live in the `daily_jobs` section
of the workspace `company.yaml`, written by the WP31 settings
road (see the `daily_jobs` settings contract in
`voice/README.md`): every switch defaults to on when the
section or the key is absent, and the daily loop resolves
them from the file on every tick, so a save here gates the
standing work from the next tick on, with no restart. The
WP47 starter jobs are not gated by these switches: they are
work the owner asked for, not standing work.

## Sessions

Stateless: the `mwp_session` cookie carries the owner id and an expiry
(30 days), HMAC-SHA256 signed with `MWP_SESSION_SECRET`. Attributes:
`HttpOnly`, `SameSite=Lax`, `Path=/`, and `Secure` whenever
`MWP_PUBLIC_BASE_URL` is https. Logout clears the browser's cookie;
the token itself stays valid until it expires, which is the standard
stateless-cookie trade-off. If `MWP_SESSION_SECRET` is unset, an
ephemeral key is generated at boot: sign-in works, but every restart
signs everyone out. Production must set it.

### Signing out (WP43)

The Sign out control lives in the app's Settings view, in an Account
section (after Plan) that shows the signed-in email. The section
ships hidden and the app reveals it only once `/api/me` confirms a
session, so the logged-out preview never shows it. Activating it
POSTs `/auth/logout`; only on success does the browser leave for the
landing page (`/`), signed out — a failed POST shows "Could not sign
out. Try again." and keeps the session. The landing page's header
carries the same control: signed in, its Log in link gives way to
Sign out, with the same POST and the same failure line.

## Environment the web service needs

| Variable | Required | Meaning |
| --- | --- | --- |
| `MWP_PUBLIC_BASE_URL` | yes | Public origin of the web service, no trailing slash. Redirect URIs are built from it. Production: `https://my-work-pal-web-production.up.railway.app` |
| `MWP_GOOGLE_OAUTH_CLIENT_SECRET` | yes, for Google | The Google client's secret. Never in code or git. |
| `MWP_MS_OAUTH_CLIENT_SECRET` | yes, for Microsoft | The Microsoft app's secret. Never in code or git. |
| `MWP_SESSION_SECRET` | yes, in production | Signs session cookies. Any long random string. |
| `MWP_ACCOUNTS_DB` | yes, on Railway | Path of the SQLite accounts database, on the persistent volume (below). Default: `accounts.db` in the working directory. |
| `MWP_WORKSPACES_DIR` | yes, on Railway | Root under which per-business workspaces are created, on the persistent volume. Default: `workspaces` in the working directory. |
| `MWP_GOOGLE_CLIENT_ID` | no | Overrides the registered Google client id (a public identifier; the registered app is the built-in default). |
| `MWP_MS_CLIENT_ID` | no | Overrides the registered Microsoft client id (public; default is the registered app). |
| `MWP_MS_TENANT` | no | Overrides the Microsoft tenant (default is the registered app's tenant). |
| `STRIPE_SECRET_KEY` | no (WP32) | Stripe test-mode secret key. Unset, the billing surface answers 503 `billing_not_configured`. Never in code or git. |
| `STRIPE_WEBHOOK_SECRET` | no (WP32) | The signing secret of the Stripe webhook endpoint. |
| `STRIPE_PRICE_WORKPAL` | no (WP32) | The Price id of the $79/mo WorkPal price. |
| `STRIPE_PRICE_TEAM` | no (WP32) | The Price id of the $149/mo WorkPal Team price. |
| `MWP_PILOT_BUSINESS_ID` | **yes, for the worker mapping** (WP44, required since WP50) | The pilot business record's id (`biz_…`). The only way an owner is mapped to the worker; unset or unmatched, nobody is wired and the web service warns at boot. |
| `MWP_IMPORT_KEY` | no (WP44) | Gates the one-delivery token relay. Unset, the relay answers 503. Set it for a delivery, then remove it. Never in code or git. |

## Redirect URIs to register

These exact URIs must be on the apps' allow-lists, or the providers
refuse the flow:

* Google Cloud console (project `my-work-pal-prod`, the My Work Pal
  OAuth client) → Authorized redirect URIs:
  `https://my-work-pal-web-production.up.railway.app/auth/google/callback`
* Microsoft app registration ("My Work Pal") → Redirect URIs (Web):
  `https://my-work-pal-web-production.up.railway.app/auth/microsoft/callback`

## Railway changes before deploying WP28

The web service (`my-work-pal-web`) needs persistent storage, or every
redeploy wipes all accounts:

1. Attach a volume to the `my-work-pal-web` service, mounted at
   `/data`.
2. Set `MWP_ACCOUNTS_DB=/data/accounts.db` and
   `MWP_WORKSPACES_DIR=/data/workspaces`.
3. Set `MWP_PUBLIC_BASE_URL`, `MWP_GOOGLE_OAUTH_CLIENT_SECRET`,
   `MWP_MS_OAUTH_CLIENT_SECRET`, and `MWP_SESSION_SECRET` (values from
   the provider consoles and a fresh random string — set them in
   Railway, never in the repo).
4. Register the two redirect URIs above on the Google and Microsoft
   apps.
5. Deploy. The start command does not change (`python3 serve_web.py`).

Boot tolerates a fresh, empty volume: the database file, its tables,
and the workspaces root are created on startup if missing.
