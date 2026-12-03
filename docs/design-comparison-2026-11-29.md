# Design comparison: Claude package, ChatGPT direction, and what we built

Written 2026-11-29, at Ibrahim's request. He asked how unique the screens are, from the home page onto the onboarding, and what the outside designers said compared with what we built. This document reads all three sources against the product manager's review from the same day (`docs/product-review-2026-11-29.md`) and uses that review's screen-by-screen table as its spine.

One ruling governs everything below, and Ibrahim has already made it: the homepage as it stands, light cream with serif headings, stays, and it is the default design identity for the whole product. Dark is a theme a user can choose. Dark is never the forced default. The app inside has to stop feeling like a different system from the homepage and the onboarding. Every source is judged against that ruling.

## What each source actually is

**The ChatGPT document (`DESIGN.md`) is a written design direction.** It runs 101 lines. It opens with a section headed "Instructions for Claude," so it was written as a brief for another AI to execute. It contains principles (Calm, Safe, Serious), a token table with hex values for two themes called Paper and Forest, a workspace shell description, a behavior table for each app area, interaction requirements for the phone line, draft approval and the first inbox scan, a product language table, and a review checklist. It contains no code, no components, and no drawn screens.

**The Claude package (the zip) is a design system built from that brief.** It contains a token layer in three forms (`tokens.json`, `tokens.css`, and a generated `api/tokens.md`), twenty components, and a long README. Each component has a rules README, a static HTML preview, and an API stub. The API stubs say plainly that the system ships no JavaScript to mount the components; the previews are documentation, and a builder is expected to build to the README guidelines. The package also has a `bundle.css` with the shared `mwp-` classes and a cover card. It contains no full screens. There is no homepage, no signup page, and no onboarding wizard anywhere in it.

**What we built is the only source with screens.** The landing file holds the home page, sixteen role pages, a demo page, signup, login, the eight-step onboarding wizard, and the privacy and terms pages. The app file holds eleven views (home, jobs, approvals, call, meetings, routines, apps, scan, customize, settings, menu) and already ships six theme preferences. Both are live.

This matters for the uniqueness question. The two external sources agree with each other so often because they are one lineage: a brief and its execution. Where they differ, the difference is a place where Claude extended the brief or corrected it. Agreement between them is not two independent opinions arriving at the same answer.

## Where the two external sources agree, and where Claude went past the brief

For the two themes they share, Claude's token values are the ChatGPT table copied exactly. Paper canvas `#f8f6ee`, surface `#fffdf6`, text `#20271d`, text-muted `#555e50`, border `#dbddd0`, control-border `#818a79`, action `#19251c`, focus `#526842`, positive `#286143`, attention `#795318`, critical `#9c3634`. Forest canvas `#101612`, surface `#161f19`, action and focus `#dff486`, attention `#f4be60`. The principles, the product language table, the approval rules, the phone line rules, and the pre-ship checklists also match closely, often phrase for phrase.

Claude extended the brief in these places:

- **Themes.** The brief specifies Paper, Forest, and a System option. The package ships five full themes (Forest, Paper, Midnight, Sand, High contrast) plus Match my device, with a complete token set for each one.
- **Call tokens.** The brief has no token for the phone line. The package adds `call` (a teal, `#0f6b5c` on Paper, `#5cc9b0` on Forest) and `call-surface`, reserved for call icons and the line panel, and forbids teal anywhere else.
- **Status surfaces.** The package adds a fill behind every status color (`positive-surface`, `attention-surface`, `critical-surface`) and `accent-text`, `action-hover`, and `on-critical`, none of which appear in the brief.
- **Type scale.** The brief gives ranges. The package fixes a scale: display 56px serif for the public hero, greeting 36px serif for the Today greeting in the workspace, section 28px serif, then sans styles from 18px down to a 12px meta.
- **Components with behavior rules.** The brief names shared components in one sentence. The package writes twenty of them up with contents, states, and rules (details in the screen sections below).
- **One correction.** The brief describes "the searchable catalog of 780+ connectors." The package's ConnectedApps README tells the builder to take the count from the live catalog and not hard-code 780+. The package is right and the brief is wrong on this point; see the errors section.

## Screen by screen

### Home page

- **Claude package:** designs no homepage. The README's public site section says to keep the editorial layout, open with the phone call and a playable sample brief, and label samples as samples. The only public-facing artwork is the cover card: the product name in large serif, with a twelve-bar audio waveform cut out of an action-colored slab. The waveform stands for the morning call.
- **ChatGPT direction:** prose only. Keep the editorial layout and warm photography, start with the phone-first proposition and a playable sample brief, then a day in the life, the role directory, and the connector section.
- **What we built:** the reference both documents point at. Paper `#f8f6ee`, ink `#20271d`, muted `#555e50`, line `#dbddd0`, deep green `#19251c`, lime `#dff486`, Georgia serif headings, the hero "Your chief of staff calls you," a playable sample brief in the production voice, sixteen role pages, pricing at $79 and $149, and a connector section that says 778 integrations.
- **Agreement and conflict:** our homepage token values match the external Paper theme value for value, under different names (`--paper`, `--ink`, `--muted`, `--line`, `--deep` against `canvas`, `text`, `text-muted`, `border`, `action`). The homepage needs no design adoption at all. It is already the Paper theme both outsiders describe. Our logo and phone mock already use the waveform bars that the Claude cover card treats as the brand motif.

### Signup and login

- **Claude package:** no screens. The README contributes language rules only: write buttons as verbs with their object, keep sample data labeled, use verified pricing and claims.
- **ChatGPT direction:** no screens. It says to inspect the current routes and preserve working integrations before editing anything.
- **What we built:** signup and login in the same cream and serif as the homepage, Google, Microsoft and Apple first and email second, with the preview admissions in small print ("Nothing here creates an account yet"). The product manager's review flags the small print sitting under a full-price promise.
- **Agreement and conflict:** nothing to adopt and nothing in conflict. Neither outsider designed the entry to the product, so our pages stand as the only design for them.

### Onboarding

- **Claude package:** designs no wizard. Two of its components cover fragments of our steps. InboxScan matches step 6 (the first scan): four checkable counts, a source link per finding, the scan time, the word "Possibly" where evidence is incomplete, and four named states (Connect your inbox, Scanning your inbox, No drafts ready for review, We couldn't finish the scan). PhoneLine matches part of step 8: the WorkPal number kept visibly separate from the owner's own number, the next briefing and quiet hours in the owner's time zone, and states for Setup needed and unsupported regions.
- **ChatGPT direction:** no wizard. Its first-scan section directs the same behavior as InboxScan in prose: a few verifiable findings, grouped, linked to sources, with "Possibly overdue" wording and a path to schedule the morning call.
- **What we built:** the only onboarding that exists. Signup plus eight steps: kind of work, first jobs, your tools, your business, connect your email, the first scan (four findings from the real pilot scan, 516 messages and 416 unread), your number and voice (with playable voice previews), and the call setup card: mobile number, permission checkbox, a six-digit PIN with a confirm field, and a test call. The product manager recommends cutting to six steps; that argument is about our flow, and neither external source speaks to it, because neither one has a flow.
- **Agreement and conflict:** the scan behavior agrees across all three sources. The call setup is ours alone. Neither external source mentions the PIN anywhere, although the real product gates approvals with one (the WP22 safety work) and step 8 collects it. Any design adopted from outside has to add the PIN to its approval and phone flows, or it designs a product weaker than the one we run.

### App home (Today)

- **Claude package:** designs the parts, not the assembled screen. Composer (the command input, with QuickAction shortcuts under it: Call WorkPal, Plan today, Draft a follow-up, Check my inbox), StatusBar (line state and number, next briefing with time zone, quiet hours, each item linking to its setting), AgendaList for meetings, and a greeting set in 36px serif. The shell is a 232px sidebar, a flexible main column, and a 300 to 360px right rail with approvals first and suggested jobs below. Under 760px, a bottom tab bar holds Today, Jobs, Calls and Approvals.
- **ChatGPT direction:** the same shell in prose, with a 220 to 248px sidebar. It puts the composer central on Today, the phone line and next briefing nearby, and decisions first in the right rail.
- **What we built:** a dark app by default, on a 268px sidebar with a 330px rail. Fraunces serif for display type, Figtree for body, amber `#f0b43c` as the working accent, cream text `#f3efe6`. The home stacks the greeting, a status line, action chips, a line status card, a Finish setup checklist, today's calendar, a Talk to WorkPal card, a First look card, four full suggested job cards, a money alert, and Recents. The approval sits in the right rail, last on a phone. The product manager's review covers the ordering problem in full.
- **Agreement and conflict:** the three-column shell and the rail order (approvals first, suggestions below) agree across all three. Three things conflict. Our sidebar is wider than either outsider allows. Our accent is amber, and in both external systems amber is `attention`, a state color for decisions, never the brand accent. Our greeting is set in Fraunces; both outsiders set the workspace greeting in Georgia, the same serif as the homepage. Our own teal tokens for the phone line (`teal-surface`, `teal-border`) land close to Claude's `call` teal idea, reached independently.

### Approvals and jobs

- **Claude package:** ApprovalCard is the most detailed component spec in either external source. Contents in order: status and drafted time, a title naming the action ("Review invoice reminder"), the envelope (To, From with the sending account, Subject, Source), the full draft with every Cc and Bcc shown, attachments with sizes, then Approve and send, Edit, and Hold. After approval the message waits ten seconds with an Undo toast, then shows Sending, and shows Sent only once the provider accepts it. On failure the card keeps the draft, says whether it was sent, says whether a retry is safe, and makes the primary action fix the cause. A history list records each step. JobCard carries a title, a plain description, a facts list (when it runs, which apps it uses), and an Add job button that reads "Added" for three seconds before the card leaves the suggestions. StatusChip fixes the state vocabulary for the whole product: Drafted, Needs review, Held, Approved, Sending, Sent, Failed for drafts; Setup needed, Ready, On a call, Scheduled, Answered, Missed, Failed for the line and calls; Connected, Reconnect needed, Not connected for connections; plus a dashed sample chip for sample data.
- **ChatGPT direction:** the same approval rules in prose, in its interaction requirements. Its workspace table separates Jobs (assigned job, last run, work prepared, next action) from Routines (schedule, time zone, trigger, last run, next run), a split the Claude package folds into JobCard and Table.
- **What we built:** an approval card that keeps the read-back promise, living in two places with two names: "Needs your approval" in the home rail and "Waiting for you" inside Jobs. Job and finding cards carry our own pattern, "Why this job" and "Based on," which grounds every suggestion in the scan evidence behind it. Neither external source has that pattern.
- **Agreement and conflict:** the approval rules agree everywhere, and Claude's envelope and state list are stricter and more complete than ours. The duplication and the two names are ours to fix, and the product manager already has them on the list. Our Why and Based on lines are worth keeping inside any adopted JobCard; they are the reason a suggestion from us reads as grounded rather than generated.

### Calls

- **Claude package:** PhoneLine (above) plus CallHistory, a table with direction, local time, result, duration, and a recording or transcript link per call. Its preview shows the missed-call handling our product promises: "No answer. WorkPal tried again at 8:15 AM." The teal `call` token marks the line and nothing else, so the owner can find the number at a glance.
- **ChatGPT direction:** the same in prose. Separate the real line, scheduled calls, history, and playback. Use "Call WorkPal" for dialing and "Play brief" for listening.
- **What we built:** a call view with the line status card, quiet hours, morning call time, and sample states, badged as sample data. The real calling engine sits behind it (WP20 to WP23), which neither external source knows about in any detail.
- **Agreement and conflict:** labels and layout agree. One serious conflict hides in Claude's previews: the PhoneLine and StatusBar previews print the real pilot line (the number is scrubbed in this copy and replaced with the sample `+1 555 010 2000`). We took that number off the public pages on Nov 29 and replaced it with the sample number `+1 609 555 0148`. Lifting Claude's previews into the product as they stand would publish the real line again.

### Connected apps

- **Claude package:** ConnectedApps shows connected accounts first, each with its identity, its scope written in plain words ("Reads mail and writes drafts. Sends only after you approve."), how many jobs use it, a status chip, and Manage. An expired account says when it expired and which jobs paused, and offers Reconnect. The catalog below has search, category filters, and a Connect button per app, with the connector count taken from the live catalog.
- **ChatGPT direction:** the same layout, with the count stated as "780+ connectors."
- **What we built:** connected accounts with honest badges (Sample, In pilot, Designed, Roadmap), then a catalog. Our copy says 778 integrations in both the landing file and the app file.
- **Agreement and conflict:** layout agrees. The count does not: 780+ in the brief, 778 in our product, and a warning against hard-coding in the package. Our badge ladder is a second honesty language that neither external source has; theirs is the connection status chip. The two can merge, with the chip carrying connection state and the badge carrying build state, but nobody should ship both unexplained.

### Settings and appearance

- **Claude package:** ThemePicker is the package's signature component, and it exists nowhere else as a designed object. Six radio options (Forest, Paper, Midnight, Sand, High contrast, Match my device), each with a swatch drawn in that theme's own tokens so the user sees the theme before choosing. High contrast lists first when the device asks for more contrast. The choice sets `data-theme` on the html element, saves to the user's account and to local storage, and applies before first paint. The theme belongs to the person, so two people on one business can see different themes. Settings also carries business branding: logo, display name, assistant name, voice, and one accent color that may replace `accent-text` only, with an automatic fallback when the accent fails 4.5:1 contrast.
- **ChatGPT direction:** appearance gets three lines. Forest for the workspace, Paper and System as options, persist the preference, apply before first paint. The same business branding, in one paragraph.
- **What we built:** a working theme picker already, with six options of our own: Dark, Light, Midnight, Sand, High contrast, System. The set matches Claude's almost option for option, under different names for the two main themes, and with Dark as the default. Settings also holds the assistant name, voice, morning call time, and quiet hours from the wizard. The urgent call limit from the owner's call rules has no matching control here, as the product manager noted.
- **Agreement and conflict:** the mechanism agrees everywhere, down to apply-before-first-paint. The conflict is the default and the names. Both external sources default the workspace to the dark theme (Forest). Ibrahim's ruling makes the homepage look the default for the whole product, so the picker needs renaming (Dark to Forest, Light to Paper) and re-defaulting, not rebuilding. The component already exists.

## What is genuinely unique in each source

**Unique to the Claude package:**

- ThemePicker as a designed component, with swatches rendered in each theme's own tokens and the prefers-contrast ordering rule.
- Five complete theme token sets. The brief only ever specified two.
- The `call` and `call-surface` teal pair, reserved for the phone line alone.
- Status surface fills behind every status color, and the StatusChip state families with their exact state lists, including the dashed sample chip.
- The ApprovalCard send sequence: ten-second undo hold, Sending as its own state, Sent only on provider acceptance, and a failure state whose primary action fixes the cause.
- Machine-readable tokens (`tokens.json`) with a generated API document, so the system can be checked and regenerated rather than re-read.
- The cover card's waveform motif: the morning call drawn as bars cut out of a color slab.
- Business branding fenced to `accent-text` with a contrast fallback, keeping status colors under product control.

**Unique to the ChatGPT direction:**

- Very little survives as unique, because the package absorbed it. What remains: the Jobs and Routines split as separate designed areas, the explicit instruction to inspect current routes and preserve working integrations before editing, the 44px mobile action target, and the line about offering transcripts for audio and explaining a missing transcript. It also holds the one factual error the package corrected, the 780+ connector count.

**Unique to what we built, and worth keeping:**

- The onboarding wizard itself, including the call setup card with permission, PIN, and test call. No external source has a wizard, a PIN, or a test call.
- The "Why this job" and "Based on" grounding pattern on job cards and scan findings.
- The honesty badge ladder (Sample, In pilot, Designed, Roadmap) on connected apps and channels.
- The real pilot scan as the sample story (516 messages, 416 unread), and the sample brief recorded in the production voice, plus playable previews for all four wizard voices.
- Pricing and plan copy that exists nowhere outside: $79 and $149, "No card to start," the line included in every plan.
- Six working themes already wired in the app, and Fraunces as a display serif in the app. The externals use Georgia everywhere; Fraunces is the one type choice that is ours alone, and it is close enough to Georgia in spirit that keeping or dropping it is a taste call, not a system break.

## What the external sources got wrong

Checked against the real files and the real product:

1. **The connector count.** The brief says 780+. Our landing page and our app both say 778 integrations. The package's own ConnectedApps README warns against the hard-coded number. Adopt the warning, not the number.
2. **The dark workspace default.** Both sources default the signed-in product to the dark theme: the brief in one line ("Forest for the workspace"), the package in its theme table ("Dark default for the workspace") and again in the ThemePicker README. Ibrahim has ruled the other way. The homepage look is the default identity for the whole product, and dark is an option a user picks. On this point both outsiders are simply overruled, and the package is also in mild tension with itself, since it defaults new accounts to Match my device, which hands a light-mode phone the Paper theme anyway.
3. **The real phone number in the previews.** The package's PhoneLine and StatusBar previews print our actual pilot line (the number is scrubbed in this copy and replaced with the sample `+1 555 010 2000`). Our public build removed that number on Nov 29 in favor of a sample number. The previews also invent the owner's mobile as a 555 number while presenting the WorkPal line as real, which mixes a real identifier into sample data, the exact habit the package's own sample-data rules argue against.
4. **A third sample business.** The package's previews run on Harbor Plumbing: Maria the owner, Dan Reyes the customer, owner@harborplumbing.com, Invoice #1042 for $2,480. Our build already tells two sample stories (the real pilot scan in the wizard, and a larger invented dataset in the app scan, 8,214 messages), and the product manager has flagged that as a defect. Adopting Claude's examples as they stand adds a third business with a third set of numbers.
5. **Invented product facts presented as copy.** The PhoneLine README writes the unsupported-region state as "Numbers aren't available in Sierra Leone yet. WorkPal can still call your mobile from a US number." No file in our product states which countries numbers are available in. The sentence may turn out to be true, but it arrived as design copy, not as a checked fact, and it should be verified before it ships anywhere.
6. **No PIN.** Neither source mentions the approval PIN. The product has one, the wizard collects one, and the safety rules depend on one. A design system for this product that omits it is incomplete in a way that matters more than any token.
7. **The package's coverage claim.** The package README says the system "covers the public site and the signed-in workspace." It designs the workspace components and the token layer. The public site gets type styles, a cover card, and advice. The homepage, signup, login, wizard, pricing, and legal pages have no designed counterpart in the package, so "covers" overstates what is in the zip. Relatedly, the `api/` folder reads like a developer API and is stubs: the package ships CSS and static previews, no mountable components.

## Fit with the ruling, and the recommended blend

The blend that lands the homepage-as-default outcome with the least rework uses each source for what it actually is:

- **Our homepage and wizard stay as they are.** They already carry the Paper values, the Georgia serif, and the copy both outsiders praise. The wizard gets the product manager's diet and its step 8 preview fix, on our own design.
- **The ChatGPT document becomes the behavior checklist.** It is a brief, and it reads well as one: shell layout, approval rules, phone line rules, scan behavior, language table, pre-ship checks. Where it and the package disagree, the package wins on the connector count and the brief wins nowhere on themes, because the ruling settles themes.
- **The Claude package becomes the component and token library for the app.** Its tokens, its StatusChip vocabulary, its ApprovalCard, StatusBar, PhoneLine, InboxScan, JobCard, and ThemePicker are the fastest route to an app that belongs to the same system as the front door, provided its defaults are flipped to the ruling and its sample data is replaced with ours.

Concretely, the app needs these changes to join the system:

1. **Default and names.** Change the app default theme from Dark to the light theme. Rename the picker options Dark to Forest and Light to Paper, keeping Midnight, Sand, High contrast, and System. Add Claude's swatches to the existing picker and save the choice per user, applied before first paint. The picker exists; this is labels, a default, and persistence.
2. **Token alignment.** Adopt the shared token names (`canvas`, `surface`, `surface-raised`, `text`, `text-muted`, `border`, `control-border`, `action`, `on-action`, `accent-text`, `focus`, `positive`, `attention`, `critical`, `call`, `call-surface`, plus the three status surfaces) as aliases over the app's current tokens, with the Paper values as the root default. Our light theme in the app is close to Paper already (cream surfaces, ink `#15201b` against Paper's `#20271d`); the values converge with a short mapping pass.
3. **Accent discipline.** Retire amber as the app's brand accent. `action` takes that job (deep forest `#19251c` on Paper, lime `#dff486` on Forest). Amber survives only as `attention`, where both external systems and our own status language already put it. Formalize our existing teal line tokens as `call` (`#0f6b5c` on Paper, `#5cc9b0` on Forest) and use teal for the phone line alone.
4. **Type.** Set the app greeting and display type in the homepage serif stack (Georgia). Fraunces can be retired in that one step, or adopted deliberately across both files later; leaving the app on Fraunces while the front door uses Georgia keeps a small, visible seam at exactly the greeting the owner reads first.
5. **Components to port, in the app's existing shell.** StatusBar on the home view, carrying line state, next briefing with time zone, and quiet hours in one strip. ApprovalCard with its envelope and StatusChip states, in one queue with one name. PhoneLine in the call view, with our sample number in previews and the owner's real number only in their own account. InboxScan's four states in the scan view. JobCard's Add and Added behavior, keeping our Why this job and Based on lines inside it. Keep the 268px sidebar or trim it toward the 232 to 248px range both outsiders describe; the shell shape already matches.
6. **The seam.** Replace the wizard's step 8 preview with a faithful preview of the real app home in the Paper default, so Finish lands on the screen the owner was just shown (the product manager's first sequenced item).
7. **One sample story.** Port no Harbor Plumbing content. The wizard, the app scan, and any component preview we adopt all tell the pilot business's story with the pilot numbers, and the app scan's larger invented dataset gets retired in the same pass.

## Recommended adoption path, in order

1. Flip the app default to light, rename the picker options to Forest and Paper, and add the token aliases with Paper values at the root. Small, mechanical, and it satisfies the ruling in one move.
2. Fix the step 8 preview so it shows the real app home. The seam closes while the app still wears its current components.
3. Port StatusChip and ApprovalCard into the app's approvals and the Jobs queue, and give the queue one name in both places.
4. Port StatusBar and PhoneLine into home and Calls, with the `call` teal discipline and our sample number in every preview.
5. Port InboxScan's four states into the scan view, and unify the sample data on the pilot story.
6. Finish ThemePicker properly: swatches in each theme's own tokens, per-user saving, prefers-contrast ordering.
7. Run both outsiders' pre-ship checklists (they are nearly the same list) as the QA gate for the whole pass: all themes, Today, Calls, Approvals and Connected apps at 360, 768 and 1440px, keyboard only, held and failed drafts, expired connections, and homepage facts checked against the product.

The short version for Ibrahim: the home page and the onboarding are unique because only we built them. The outsiders brought a well-made parts kit and a good brief for the inside of the product. Adopt the parts kit, flip its default to our homepage, keep our wizard and our grounding patterns, and the app stops feeling like a different company.
