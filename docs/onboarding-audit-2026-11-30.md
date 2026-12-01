# My Work Pal onboarding audit — 2026-11-30

Scope: code audit only, at commit `fc9f0a3`. No code was changed for this audit.

## Executive finding

The wizard is a real account-settings form, but it is not yet an end-to-end provisioning flow.

A signed-in owner's answers are validated and saved into the web service's SQLite business record, and some are mirrored onto fields with worker-shaped names. That is where the path normally stops. The web service does not create a worker registry entry, does not provision a phone number, does not transfer an email connection or scan, does not copy the workspace to the worker, and does not give the worker the wizard PIN, mobile, voice, jobs, or business description.

The one live bridge to the worker is the WP30/WP31 proxy. It is selected by a configured business-name match, not by the account's immutable business ID. A business that matches the pilot name receives the pilot worker's queue, scan, settings, and approval actions. A completed owner who does not match receives `wired: false`; the app then leaves its sample/preview content in place rather than substituting an empty, account-owned home.

## 1. What is created before and during the wizard

### First Google/Microsoft sign-in

`AuthService.handle_callback` exchanges the OAuth code, reads the provider profile, and calls `_find_or_create`. For a new owner it creates:

- an `owners` row keyed by provider and provider subject;
- one JSON business record in the `businesses` table of the web service's SQLite store (`MWP_ACCOUNTS_DB`);
- a directory under the web service's `MWP_WORKSPACES_DIR/<business_id>/`;
- exactly one file in that directory: `company.yaml`, seeded from `examples/company.yaml`, with the placeholder business name substituted for the example name.

Evidence: `web_auth.py:739-807`.

The initial business name is not collected by OAuth. It is a placeholder: `"<profile name>'s business"`, or `"My business"` when the profile has no name. Evidence: `web_auth.py:766-780`.

The workspace skeleton is not a working worker workspace. Creation writes only `company.yaml`; it does not create the worker's connections, state database, business files, or registry record. Evidence: `web_auth.py:800-814`.

### What `PUT /api/wizard` does

For a signed-in owner, `AuthService.update_wizard`:

1. validates the whole payload before storing anything;
2. merges accepted fields into `business["wizard"]`;
3. hashes a supplied PIN and stores only `business["pin_hash"]`;
4. mirrors selected fields onto the top-level business record:
   - `business_name`
   - `plan`
   - `number`, from `number_choice`
   - `assistant_name`, if supplied
   - `owner_phone`, from `owner_mobile`
5. recomputes `wizard["wizard_complete"]`;
6. saves the JSON record back to the web SQLite store;
7. calls `_sync_company_yaml`, which can rewrite the **web-volume** skeleton's company name and, only if that file already has an `assistant:` section with the relevant keys, assistant name/voice.

Evidence: `web_auth.py:852-895` and `web_auth.py:897-929`.

The seeded template has no `assistant:` section, so for a fresh web workspace the name/voice part of `_sync_company_yaml` is normally a no-op. Evidence: `examples/company.yaml:1-40` and `web_auth.py:1268-1289`.

### What marks completion

`wizard_complete` is recomputed on every wizard PUT:

- Step 2 counts when `wizard.business_does` is non-empty **or** `wizard.business_name` is present.
- Step 5 counts when `wizard.plan` is present.
- Step 6 counts when `wizard.owner_mobile` is present **and** the business record has a `pin_hash`.

Nothing else is required. Steps 1, 3, and 4 are not part of completion, and `call_permission` is not part of the server-side completion formula, even though the browser's Finish handler requires the permission checkbox.

Evidence: `web_auth.py:1200-1210`; browser Finish checks at `ui/landing/index.html:1008-1023` and `ui/landing/index.html:1083-1093`.

## 2. Step-by-step data trace

The six wizard sections are all in the single landing-page markup block at `ui/landing/index.html:497`. The gather/save code is at `ui/landing/index.html:1031-1093`.

| Step | What the owner supplies | What is persisted | Actual consumer |
| --- | --- | --- | --- |
| 1. First jobs | `kind_of_work`; selected job titles as `jobs[]` | `wizard.kind_of_work`, `wizard.jobs` | Wizard prefill only. No app, worker, skill-selection, or job-activation consumer was found. |
| 2. Business | `business_does`; `business_based`; optionally `business_name` read from the separate signup form's DOM | `wizard.business_does`, `wizard.business_based`, `wizard.business_name`; `business_name` is also mirrored to the top-level record | `business_name` is used by `/api/me`, the app account identity, the WP41 finish-setup text, and the name-only worker mapping. `business_does` and `business_based` are used only for wizard prefill. They are not synced to the worker or used to draft. |
| 3. Email | Either the sign-in mailbox or `email_provider="other"` plus a typed `email_address` | `wizard.email_provider`, `wizard.email_address` | Wizard prefill only. No OAuth token, connector-hub connection, mailbox connection, or scan is created. The code itself says the wizard records the choice and that connecting it remains another system's job: `web_auth.py:835-843`. |
| 4. First scan | Nothing | Nothing. There is no step-4 gather result and its Continue has no `data-wz-save` attribute | No consumer. The page displays a static sample scan said to come from the JobOS pilot inbox. It does not trigger or read a scan for the signed-in business. |
| 5. Plan, number, voice | `plan`; for paid plans, `number_choice`; `voice` | `wizard.plan`, `wizard.number_choice`, `wizard.voice`; top-level `plan` and `number` are mirrored | Plan is displayed by `/api/me` and billing summary, but selecting it in the wizard does not start Stripe checkout or a trial. Number is record-only; no carrier provisioning or worker registry update occurs. Voice is wizard state and, for an unmapped owner, can be read back through record-backed Settings; it is not sent to the worker by the wizard. |
| 6. Call setup | `owner_mobile`; `call_permission`; a six-digit `pin`, sent only in the Finish PUT | `wizard.owner_mobile`, `wizard.call_permission`; top-level `owner_phone`; top-level `pin_hash` | Mobile and permission are not consumed by the worker from this record. PIN is consumed only as `pin_set` and as part of `wizard_complete`; no production approval path reads this hash. The displayed morning time, quiet hours, and urgent-call limit are static Step 6 display values and are not gathered or saved by the wizard. |

### Step 1 detail

The occupation changes a static list of suggested jobs in the browser. Selected titles are saved, but nothing later reads `jobs` to enable skills, create routines, or configure the foundation. Evidence: `ui/landing/index.html:953-985` and `ui/landing/index.html:1036-1041`; repository-wide consumer search found the field only in `web_auth.py`, the landing wizard, tests, and documentation.

### Step 2 detail

Step 2 has no business-name input of its own. Its gather function tries to read `#signup [name="business"]` from the same landing-page DOM. That can work for the in-page email-form preview, but a Google/Microsoft OAuth user leaves the page for the provider and returns through the callback; the signup field was never submitted to the account backend.

Evidence: `ui/landing/index.html:1043-1052`; OAuth creation and placeholder naming at `web_auth.py:766-795`.

The separate email signup submit handler also tries to copy the business field into an element named `wz-business`, but no such element exists in the landing page. Evidence: `ui/landing/index.html:681-688`.

### Step 3 detail

The signup page says Google sign-in "connects Gmail and Calendar in one step" and Microsoft sign-in "connects Outlook mail and calendar in one step." The account OAuth flow does neither:

- the only requested scope is `openid email profile`;
- the callback uses the access token only to fetch the profile;
- the token is not stored, and no refresh token is requested or retained.

Evidence: signup copy in `ui/landing/index.html:497`; `web_auth.py:96`; authorize request at `web_auth.py:718-733`; callback token use at `web_auth.py:739-764`.

Step 3's own Connect button has no connect action. Its small print says it does not connect anything yet. Continue merely records the selected mailbox choice. Evidence: Step 3 markup at `ui/landing/index.html:497`; gather code at `ui/landing/index.html:1053-1060`.

### Step 4 detail

Step 4 is explicitly a sample from the pilot inbox. Its copy says that on the owner's account the page will show the owner's numbers from the connected mailbox. At this commit there is no per-account connection or scan behind that statement, and no wizard action starts one. A mapped pilot can later receive the worker's latest scan through `/api/queue` or `/api/scan`, but that is the pre-existing single worker workspace's scan, not a scan created by this wizard for a new business.

Evidence: Step 4 markup at `ui/landing/index.html:497`; scan proxy at `web_auth.py:971-1019`.

### Step 5 detail: plan

The wizard directly writes the selected value to the top-level record's `plan`. Evidence: `web_auth.py:869-876`.

That conflicts with the billing module's stated rule: the record's `plan` is the app's source of truth and changes only from a verified Stripe webhook; starting a trial does not itself change it. Evidence: `web_billing.py:4-22` and `web_billing.py:278-306`.

Consequences:

- choosing WorkPal or Team in the wizard makes `/api/me` and `/api/billing` report that plan even though no card, checkout, trial, or subscription exists;
- `billing_status` remains `none`, so the app can simultaneously present a paid plan name and offer to start that plan's trial;
- no worker or entitlement consumer was found for the wizard-set plan, so this is primarily an inconsistent billing/entitlement record rather than a working paid-plan activation.

### Step 5 detail: number

The three selectable numbers in the wizard are sample `555` numbers. Saving one mirrors it to `business["number"]`. No web-service code calls the worker's provisioning function, creates a carrier number, or registers the number for routing.

Evidence: Step 5 markup at `ui/landing/index.html:497`; mirror at `web_auth.py:873-874`; worker provisioning exists separately at `voice/mwp_voice/provisioning.py:266-307`, with no call from `web_auth.py` or `serve_web.py`.

### Step 5 detail: assistant name, voice, and appearance

- The wizard UI does **not** collect an assistant name. The backend accepts `assistant_name`, but `wzGatherStep('5')` sends only plan, voice, and number. Evidence: `web_auth.py:1152-1188`; `ui/landing/index.html:1061-1069`.
- Step 5 copy says the assistant name is set in the app "under Customize." The actual assistant-name control is in Settings, not Customize. Evidence: Step 5 markup at `ui/landing/index.html:497`; Settings control at `ui/app/index.html:2073-2079`.
- The worker resolves a voice from its environment first, then from **its own workspace** `company.yaml` `assistant.voice`. Evidence: `voice/mwp_voice/voice_config.py:144-180` and `voice/mwp_voice/voice_config.py:264-294`.
- The wizard writes voice only to the web record and attempts to sync the separate web-volume skeleton. It does not call the worker settings API. Therefore a wizard voice does not reach the pilot worker. A later Settings save by a mapped owner does reach the worker through WP31. Evidence: wizard sync at `web_auth.py:888-929`; mapped Settings path at `web_auth.py:1050-1119`; worker settings write/read at `voice/mwp_voice/workspace_api.py:437-520`.
- For an unmapped owner, Settings reads and writes the web record, so the voice can be displayed back, but no worker is serving that business and the choice has no speaking consumer. Evidence: `web_auth.py:1060-1099` and `web_auth.py:1378-1411`.
- The wizard collects no assistant appearance/avatar choice. The app's visual theme is a browser-local preference stored in local/session storage or a cookie, not in the business record or worker config. Evidence: `ui/app/index.html:17-33` and `ui/app/index.html:5183-5225`.

### Step 6 detail: mobile and call permission

The wizard mirrors the mobile to the web record's `owner_phone`. The worker does not read the web account store. In single-business mode its scheduler uses `MWP_OWNER_PHONE`; in registry mode it uses the separate worker-side registry record's `owner_phone`.

Evidence: web mirror at `web_auth.py:877-878`; worker phone resolution at `voice/mwp_voice/voice_config.py:552-558`; call routing and owner-phone selection at `voice/mwp_voice/livekit_worker.py:1049-1086`.

No code path copies the web record's `owner_phone` or `call_permission` into either worker source.

### Step 6 detail: PIN mismatch

This is a three-way split:

1. **Wizard:** the raw PIN is accepted only over the authenticated Finish PUT, hashed with the worker-compatible PBKDF2 format, and stored as `pin_hash` in the **web** business record. Evidence: `web_auth.py:625-670` and `web_auth.py:863-868`.
2. **Phone:** the worker's PIN gate is built from `resolve_owner_pin_hash()`, which reads only `MWP_OWNER_PIN_HASH` from the worker environment. It never reads the web business record. Evidence: `voice/mwp_voice/voice_config.py:346-356` and `voice/mwp_voice/livekit_worker.py:1081-1086`.
3. **App:** the app approval request sends only `readback_confirmed`. The worker workspace API's `pin_configured` flag is also derived only from `MWP_OWNER_PIN_HASH`, not from the web record. Evidence: `ui/app/index.html:5866-5895`; `web_auth.py:1021-1049`; `voice/mwp_voice/workspace_api.py:796-805`.

Therefore the premise that the app approval path checks the wizard's business-record PIN is not true at this commit. The workspace API checks only whether a worker-environment PIN exists:

- If `MWP_OWNER_PIN_HASH` is set, a critical app approval returns `409 pin_required`; the app does not collect a PIN and cannot satisfy that gate there.
- If `MWP_OWNER_PIN_HASH` is not set, a critical app approval can proceed after read-back attestation even when the owner set a wizard PIN, because that wizard hash is ignored.
- If the environment hash represents a different PIN, the wizard PIN is irrelevant to both phone and app approvals.

Evidence: `voice/mwp_voice/workspace_api.py:563-625`.

The hash format is compatible; the storage location and consumer are not connected.

### Step 6 detail: test call

The "Hear your test call" button uses the generic sample-brief player and plays `assets/sample-brief.mp3`. It does not place a call, call the worker, or use the selected voice. The page's small print acknowledges that it plays the sample brief.

Evidence: `ui/landing/index.html:925-944`; Step 6 markup at `ui/landing/index.html:497`.

## 3. Provisioning gap

### What exists after a new owner finishes

After completion, the durable objects are:

- the web owner row;
- the web business-record JSON, including `wizard`, mirrored plan/number/owner phone, and `pin_hash`;
- a web-volume workspace directory containing the seeded `company.yaml`, possibly with its company name and any pre-existing assistant keys rewritten;
- a session cookie.

No new object is created in the worker's environment by the wizard.

### Can today's worker serve that business?

Not from onboarding alone.

The worker has two separate ways to know a business:

1. **Single-workspace mode:** it opens the one directory named by `MWP_WORKSPACE_DIR`. Its daily loop explicitly serves that one workspace and says registry mode is not served by the loop. Evidence: `voice/mwp_voice/voice_config.py:722-733`; `voice/mwp_voice/daily_loop.py:100-110`.
2. **Registry mode:** it reads a worker-side file registry configured by `MWP_BUSINESS_REGISTRY`; records are created through the worker-side registry/provisioning code. Evidence: `voice/mwp_voice/business_registry.py:141-260` and `voice/mwp_voice/provisioning.py:266-307`.

The worker contains no reference to the web service's accounts DB or web workspaces directory. The web service contains no call that registers a business, provisions a number, or copies its skeleton to the worker. Manual operator work could create a matching worker workspace/registry entry, but the product flow does not.

### How `WorkerApiMapping` decides

The web config creates at most one mapping, from `MWP_WORKER_API_BASE` and `MWP_WORKER_API_TOKEN`. Its name is `MWP_PILOT_BUSINESS_NAME`, or `None` when that variable is empty.

Evidence: `web_auth.py:199-213`.

`_worker_for` then applies this rule:

- named mapping: return the worker client only when `business["business_name"]` is exactly equal to the configured name;
- nameless mapping: return the worker client only when the web store contains exactly one business;
- otherwise: return `None`.

Evidence: `web_auth.py:938-950`.

This is not an ID binding. The business record's immutable `business_id` and the owner ID are not compared with any worker-side identifier.

### Consequences for a non-pilot business

For a completed owner whose name does not match:

- `GET /api/queue` returns HTTP 200 with `wired: false`, an empty item list, zero counts, and `scan: null`;
- `GET /api/scan` returns `wired: false`, `scan: null`;
- queue actions return `409 not_wired`;
- Settings reads and writes only the web business record and web-volume `company.yaml`.

Evidence: `web_auth.py:957-1049` and `web_auth.py:1050-1119`.

The app's WP30 script only takes over the sample queue when the response says `wired: true`. For `wired: false`, it leaves the existing preview/sample surfaces in place. Evidence: `ui/app/index.html:5704-5714` and `ui/app/index.html:5999-6013`.

So the backend's `wired: false` response is honest, but the completed-owner app experience is not an honest empty workspace: it remains the pilot/sample preview, with only account-identity elements changed by `/api/me`.

### Name-collision consequence

Because the only mapping key is the mutable/display `business_name`, any account whose record is made to carry the exact configured pilot name receives the pilot mapping. That includes access to the pilot queue and scan and the ability to send pilot queue actions and mapped Settings changes through the web service, subject to the worker API's own gates.

The wizard validator accepts `business_name` as a normal text field, and `update_wizard` mirrors it to the top-level record used by `_worker_for`. Evidence: `web_auth.py:1152-1168`, `web_auth.py:863-876`, and `web_auth.py:938-950`.

Conversely, the intended pilot owner will not map if their record's business name differs by even one character from `MWP_PILOT_BUSINESS_NAME`. The placeholder created at OAuth makes this especially brittle because the wizard has no dedicated business-name field.

## 4. OAuth → wizard → app flow

### Normal states

- **No cookie / signed out:** `/app`, `/app/`, and `/app/index.html` serve the public preview. The gate steps aside. Evidence: `serve_web.py:470-489` and `serve_web.py:511-529`.
- **OAuth success, wizard incomplete:** callback sets the session cookie and redirects to `/#/welcome/1`. Evidence: `serve_web.py:141-172`.
- **OAuth success, wizard complete:** callback redirects to `/app/`. Evidence: `serve_web.py:141-172`.
- **Signed-in incomplete owner requests the app directly:** the server gate redirects to the wizard before serving the app document. Evidence: `serve_web.py:470-489`.
- **Signed-in complete owner requests the app:** the document is served; WP30 then either takes over with the mapped worker queue or, for an unmapped owner, leaves the preview in place.
- **Signed-in owner signs out:** WP43's app and landing controls POST `/auth/logout`; the server clears the cookie, and the app control leaves for `/` only after a successful response. Evidence: `serve_web.py:388-397`; `ui/app/index.html:5670-5700`; landing script at `ui/landing/index.html:1150-1180`.

### Failure and edge states

1. **Callback state-read fallback is narrower than its comment.** The callback catches only `AuthError` from `wizard_state` and defaults to complete, sending the owner to `/app/`. Other exceptions propagate instead of using that fallback. The document gate, by contrast, catches all exceptions and returns the 503 setup-error page. Evidence: `serve_web.py:141-172` and `serve_web.py:470-503`.

2. **Valid cookie but missing business record becomes signed-out preview.** `owner_for_session` returns `None` if either the owner or business is missing. The gate treats `None` the same as no session and serves the preview; `/api/me` returns 401. This avoids serving another business, but a corrupt signed-in state silently downgrades to sample content rather than the setup-error state. Evidence: `web_auth.py:822-838`; `serve_web.py:470-489`.

3. **Expired/invalid cookie also becomes signed-out preview.** This is reasonable for a public preview, but the user is not told that their session ended when following an app link.

4. **Finish can succeed as an HTTP request and still bounce.** The final PUT can return 200 while `wizard_complete` remains false—most notably when Step 2 supplied neither `business_does` nor a usable `business_name`. The browser treats any 200 as success and navigates to `/app/`; the server gate immediately redirects back to Step 1. The wizard does not explain which completion field is missing. Evidence: `ui/landing/index.html:1083-1093`; `web_auth.py:1200-1210`; `serve_web.py:470-489`.

5. **Per-step Continue does not wait for save success.** The click handler starts the PUT but does not prevent the anchor's hash navigation. A rejected or failed save can therefore be left behind as the owner advances. The final Finish PUT re-gathers the current DOM for Steps 1, 2, 3, and 5, which mitigates some losses, but it does not solve the missing-Step-2 completion bounce above. Evidence: `ui/landing/index.html:1064-1093`.

6. **The wizard can be "complete" without doing Steps 1, 3, or 4.** This follows directly from the completion formula. It can also be complete with `call_permission: false`, because permission is not in the formula, although the standard browser Finish path requires it.

7. **Apple is a dead account path.** Both signup and login present Apple as creating/continuing an account, but its link goes only to `/#/welcome/1`. There is no Apple OAuth start/callback route; the server supports only Google and Microsoft. An unsigned Apple user can browse the preview wizard and Finish into the signed-out app preview, but no account is created. Evidence: signup/login markup at `ui/landing/index.html:497`; auth route maps at `serve_web.py:64-68`.

8. **OAuth failure is a plain-text dead end.** A callback with a missing code or expired/reused state returns a 400 text response with no link back to login or the wizard. Evidence: `serve_web.py:141-160` and `web_auth.py:739-758`.

## 5. Copy promises the system does not keep

| Promise or implication | Reality at `fc9f0a3` |
| --- | --- |
| Google/Microsoft signup connects Gmail/Outlook and Calendar in one step | OAuth is identity-only; tokens are discarded after profile lookup. |
| Step 1 jobs are "picked for your kind of work" and the owner keeps the ones they want | Suggestions change in the browser and selections are stored, but no job/skill/routine is activated or suppressed from those selections. |
| Step 2: WorkPal uses what the business does "to draft in your voice" | `business_does` has no drafting, app, or worker consumer. |
| Step 3: "The moment it connects, WorkPal scans it" | The button does not connect; no scan is triggered; only the choice is recorded. |
| Step 4: "On your account, this page shows your own numbers" | Step 4 always shows the static pilot sample in the wizard; no new-account scan exists. |
| Step 5: paid plan gives the owner a line, and the number is "chosen and set up inside the system" | A sample number is recorded. No number is bought, provisioned, routed, or registered. |
| Step 5: choosing a paid plan starts the plan path | The wizard writes the plan name directly but does not start checkout/trial; billing state remains `none`. |
| Step 5: voice choice is the voice WorkPal will use | Wizard voice does not reach the worker. Only a later mapped Settings save does. |
| Step 6: the entered mobile "is the only number that gets your brief and your approval queue" | The worker never reads the web record's mobile; it uses worker env or worker registry data. |
| Step 6: "This is the voice that will call you tomorrow morning" beside the test-call button | The button plays a sample MP3; no call is placed and the selected voice is not used. |
| Step 6 morning/quiet/urgent values are part of setup | Those Step 6 rows are display-only in the wizard and are explicitly not saved there. Real values are controlled separately through Settings. |
| Apple signup/login creates or continues an account | Apple is only a link into the preview wizard; there is no Apple auth backend. |

Some limitations are acknowledged in small print—Step 3's button, Step 5's plan/number preview, Step 6's sample test call, and Step 6's unsaved call settings. The headings and completion flow nevertheless present the sequence as finished setup, while the operational provisioning is absent.

## Ranked conclusions

### Broken

1. No provisioning bridge from a completed web account to a worker-served business.
2. Worker access is bound by mutable business name rather than owner/business ID; non-matches fall back to sample app content, and exact name matches receive the pilot worker.
3. Wizard PIN is not the PIN used by either the phone gate or the app approval gate; both use only the worker environment hash.
4. Email connection and first scan are not implemented in onboarding, despite signup and Step 3/4 copy.
5. Finish/completion semantics can bounce a user without explanation and can mark setup complete without Steps 1, 3, 4, or call permission.
6. Apple account entry is a dead end.
7. Wizard plan selection corrupts the plan/billing distinction by writing a paid plan name without trial, card, subscription, or webhook.

### Wired but unconsumed

- `kind_of_work` and `jobs`: stored and prefilled only.
- `business_does` and `business_based`: stored and prefilled only.
- `email_provider` and `email_address`: stored and prefilled only.
- `number_choice`: mirrored to the record, but never provisioned or routed.
- `owner_mobile` and `call_permission`: mirrored/stored in the web record, but never transferred to the worker's scheduler or consent path.
- Wizard `voice`: stored and record-readable, but not transferred to a worker by the wizard.
- Backend `assistant_name`: accepted and mirrored, but not collected by the wizard UI.

### Cosmetic or secondary

- Step 5 points owners to "Customize" for the assistant name; the control is in Settings.
- Step 6's static call-setting rows duplicate Settings defaults but are not wizard-saved.
- The "Female · Nigerian" label is not a Nigerian Cartesia voice; the code records that it resolves to a South African stand-in. Evidence: `voice/mwp_voice/voice_config.py:161-180`.
- OAuth errors land on a plain 400 page with no recovery link.
