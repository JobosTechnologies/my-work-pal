# Product review: signup, onboarding, first-run home, wiring, and plans

Written 2026-11-29 by the product manager, after walking the live site and reading the source files end to end: the landing page and wizard (`ui/landing/index.html`), the app (`ui/app/index.html`), the morning call script (`docs/morning-call-script.md`), and the engine work behind WP20 to WP23. Ibrahim's findings from his own walk-through tonight are the brief for this review. He said his word is not law, so where the research disagrees with a first impression, the research is stated and he can overrule it knowingly.

This document recommends. Ibrahim and RoseDen decide. Nothing gets rebuilt from this document alone.

## Area 1: Onboarding length and scrolling

### What I found in our product

The flow is a signup page plus eight wizard steps:

1. Your kind of work: pick one of ten roles.
2. Your first jobs: a job list picked from step 1's answer.
3. Your tools: tick the tools you use (Gmail, Calendar, QuickBooks, Sheets, Slack, WhatsApp, Notion, HubSpot, Salesforce).
4. Your business: what the business does, where it is based.
5. Connect your email: one OAuth button.
6. The first scan: four finding cards from the connected inbox.
7. Your number and voice: pick a WorkPal line from three sample numbers, pick one of four voices, type an assistant name.
8. Meet your WorkPal: the call setup card (mobile number, permission checkbox, PIN and confirm PIN, test call), three call settings shown as rows (morning call 8:00 AM, quiet hours 9:00 PM to 7:00 AM, urgent calls up to 3 a day), then the Back and Finish buttons, then a long app preview below them.

Three steps carry the real weight. Step 5 connects the inbox, step 6 shows what the scan found, and step 8 sets up the call, which is the product. The rest vary. Step 1 exists only to filter step 2's job list. Step 3 asks which tools you use and then connects none of them; email connects at step 5 and everything else waits for the app's Connected apps page. Step 4 asks for a paragraph about the business that the assistant could draft from the scan and ask the owner to confirm later. Step 7 stacks three separate decisions on one scrolling screen, and one of them, picking between three lookalike sample numbers, has low stakes because a number can be changed later. Step 8 is two screens wearing one step number: the setup form, then a full app preview underneath the Finish button.

Scrolling is worst on steps 6, 7, and 8. The sticky Back and Continue bar fixed the lost-button problem, but the pages themselves are still long.

### What the research says

Step count on its own is a weak predictor. Userpilot's 2025 benchmark of 188 companies put average onboarding checklist completion at 19.2 percent, with a median of 10.1 percent, and average activation at 37.5 percent across 62 B2B companies ([Userpilot data, summarised by Octoagency](https://www.octoagency.io/blog/saas-onboarding-flow-design/)). Baymard's checkout research, applied to signup forms in the same piece, found the number of fields affects usability far more than the number of steps. An analysis of 100 SaaS onboarding flows found every additional minute in the flow costs roughly 3 percent of conversion, and that best-in-class products reach first value in 3 to 5 steps while most ship 9 to 13 ([Taqwah, citing UserTourKit](https://taqwah.agency/blog/saas-onboarding-best-practices)).

Two findings cut against simply shortening. Superhuman's lightweight onboarding of checklists and tooltips produced 30 percent completion and no activation gain; an opinionated, full-screen, interactive onboarding took completion above 98 percent ([Omega Point activation guide](https://www.omegapoint.systems/activation)). And the standard guidance from Nielsen Norman Group and Apple's Human Interface Guidelines is to postpone non-essential setup, ship sensible defaults, and ask for permissions in context with a reason attached, which raised grant odds 2.7 times in a 473-person study ([Octoagency, rules backed by data](https://www.octoagency.io/blog/user-onboarding-best-practices/); [Dbggr research roundup](https://dbggr.dev/articles/user-onboarding-best-practices/)).

Lindy, the closest comparable, runs its quickstart in three moves: connect email and calendar, add and verify a phone number, then connect other tools. After the number verifies, Lindy sends the first message itself, already personalised from the inbox and calendar ([Lindy quickstart summary](https://aidedex.com/guides/how-to-get-started-with-lindy/)). Our steps 5, 6, and 8 already follow that shape. Our extra length sits in the steps around them.

### Options

**Option A: cut to five or six steps.** Fold step 1 into step 2 (the kind of work becomes a filter at the top of the job list). Drop step 3 as a wizard step; the tools question moves to the app, where connecting actually happens. Move the assistant name out of step 7 into the step 8 card. Cap step 6 at the top three findings with a line that the rest are waiting in the app. Trade-off: less setup data collected up front, and step 2 gets busier.

**Option B: keep eight steps, shorten each one.** One decision per screen, step 6 capped at three findings, the app preview removed from step 8 entirely (see Area 2 for why it should not be there in its current form). Trade-off: the flow still reads as long on the progress label, and step 3 still asks a question the product does not act on.

**Option C: keep the length, make every step do something real.** This is the Superhuman route and it depends on wiring (Area 4): the connect button really connects, the scan really scans the visitor's own inbox, the test call really rings. Trade-off: it is the most work, and it does not fix steps that collect data the product never uses.

### Recommendation

Option A now, Option C as the wiring lands. Target six steps: your first jobs (with the kind-of-work filter), connect your email, the first scan, your number and voice, the call setup, and one short business step kept only because where the business is based drives the area codes offered at the number step. Every remaining step should either connect something, show a result, or set up the call. A step that only collects information we could infer or ask later does not survive.

## Area 2: Continuity. One UI/UX problem, judged screen by screen

UI and UX are one discipline here. The break Ibrahim felt when he finished setup is a single problem with a single cause: the front door and the working app were designed as two products. This section goes screen by screen so it can be compared against any other design document line by line.

### The screen-by-screen record

| Screen | Visual language | What carries over | What breaks |
|---|---|---|---|
| Landing home | Light cream paper (#f8f6ee), green-black ink (#20271d), serif display headings, forest green accent | The voice of the copy, the job card pattern (Why this job, Based on) | Nothing yet, this is the reference |
| Signup and login | Same cream and serif as landing | Google, Microsoft, Apple first, email second, matching the connect story | The pages quietly admit they are previews ("Nothing here creates an account yet") in small print under a full-price promise |
| Wizard steps 1 to 6 | Same cream and serif, site header and footer hidden, sticky action bar | Progress label (Step X of 8), Back and Continue, the job card pattern repeats step 6's findings exactly as the app shows them | Step 3 promises tool awareness the flow never uses |
| Wizard step 7 | Same cream and serif | Two-number explanation is clear | Three decisions on one long screen (Area 1) |
| Wizard step 8 | Same cream and serif, then a preview panel of the app | The call setup card matches the engine's real rules (PIN, permission, test call) | The preview under Finish shows a light, cream, simplified app with a greeting header and a jobs list. That app does not exist. The real app at /app/ is dark |
| App home | Dark surfaces (#0b100e, #0f1512), cream text (#f3efe6), amber accent (#f0b43c), Figtree sans throughout, no serif | Job cards keep Why and Based on. The approval card keeps the read-back promise | Theme, typeface, and accent colour all change at the exact moment of highest trust, right after the owner hands over a phone number and a PIN |
| App Jobs | Dark, same tokens as app home | The approval queue appears here as "Waiting for you" with the same John Tan draft | The same queue also sits in the home right rail as "Needs your approval", so one draft lives in two places with two names |
| App Scan | Dark, same tokens | Findings become job cards in the same pattern | The numbers change story: this screen scans 8,214 messages with 7,412 unread, while the wizard and the home page use the real pilot scan of 516 messages and 416 unread. Two sample datasets in one product |
| App Connected apps | Dark, same tokens | Honest badges (Sample, In pilot, Designed, Roadmap) | The landing page never introduces this badge language, so a new user meets it unexplained |
| App Meetings | Dark, same tokens | Plain honesty: "Nothing on this page is live yet" | A whole nav section that is a promise, sitting beside sections that work |
| App Routines, Customize, Settings | Dark, same tokens | Settings keeps the assistant name, voice, morning call time, and quiet hours from the wizard, with the same words | The urgent call limit set in the owner's call rules (3 a day, shown on wizard step 8) has no matching control in app Settings |

The sharpest single break is the step 8 seam. Onboarding ends by showing the owner a picture of where they will land tomorrow morning, and the Finish button lands them somewhere visibly different: different theme, different type, different layout, and a home screen organised nothing like the picture. A user does not need design vocabulary to feel that. It reads as being handed to a different company.

### What the research says

The pattern guidance for first-run design is consistent: the empty state and the first screen are the highest-leverage surfaces in the product, they should be seeded and guided rather than blank or exhaustive, and the first thing shown should be the single next action that leads to value ([Foundey pattern library](https://foundey.com/blog/saas-sales-funnel-design-patterns)). Superhuman's design reputation rests on one restrained system applied everywhere: one accent, generous space, nothing competing with the work ([Dezzayn teardown](https://www.dezzayn.com/apps/superhuman)). Activation research adds the sequence point: setup, then the first experience of value, then habit, and every screen before the value moment is judged by whether it moves the user toward it ([Omega Point](https://www.omegapoint.systems/activation)).

### Options

**Option A: bring the app to the front door.** Make the app light, cream, and serif like the landing page. The app already has theme tokens and offers Light and Sand themes in Settings, so this is partly a default change. Trade-off: a working tool used all day is often easier in a dark or neutral theme, and every app screenshot and the preview Space would need redoing.

**Option B: bring the front door to the app.** Redesign the landing page and wizard dark, in Figtree, with the amber accent. Trade-off: the cream and serif identity is the one reviewers have praised unprompted, it prints and shares well, and this is the largest single design job of the three options.

**Option C: one system, two expressions, an honest seam.** Keep light for acquisition and dark for the working app, but unify everything a user can compare: the same job card and approval card components, the same badges with the same meanings, the same button shapes and type scale, the same sample business with the same numbers, and a step 8 preview that shows the real app home, dark theme and all, so Finish lands on the screen the owner was just shown. Trade-off: two themes to maintain, and purists will still call it two looks. The user-facing test is narrower: nothing the owner was shown turns out to be a picture of something else.

### Recommendation

Option C, starting with the seam. Replace the step 8 preview with a faithful preview of the real app home before anything else in this area moves. Then adopt the shared component list (job card, approval card, badges, buttons) as the definition of one system, and unify the sample data so the wizard, the scan screen, and the app tell one business's story with one set of numbers. The theme question itself can wait for Ibrahim's call (see open questions), because the seam fix and the component fix pay off under either theme decision.

## Area 3: The first-run home

### What I found in our product

The app home main column stacks, in order: a greeting ("Good morning. Point WorkPal at the busywork."), a status line ("Your brief is ready, and one draft is waiting for your yes"), four action chips, a line status card (sample line, quiet hours, morning call time), a second statement of the same status ("Just one thing needs you, one draft is waiting for your yes"), a Finish setup card with a four-item connection checklist, today's calendar, a Talk to WorkPal card, a First look explainer card, Suggested for you with four full job cards, an "also noticed" money alert, and Recents with the three onboarding jobs.

The thing the whole product exists for, the one draft waiting for a yes, sits in the right rail under "Needs your approval". On a phone-width screen the rail moves below everything, so the approval is the last thing on the page. Meanwhile the main column leads with setup chores and a calendar. Two queues are duplicated: the approval appears in the rail and again inside Jobs as "Waiting for you", and suggestions appear as four full cards in the main column and again as a different three-card set in the rail under "Suggested jobs".

The morning call script already defines the product's own order: overnight news, today's calendar, the one thing that needs you, named, with the next step stated. The app home follows none of that order. It is organised like a dashboard inventory, everything the system contains, rather than like the call, which is the reason the owner opens the app at all.

### What the research says

The first screen should be built backwards from the first value moment, and the standard failure is an exhaustive screen that asks the new user to triage the whole product ([Omega Point](https://www.omegapoint.systems/activation); [Foundey](https://foundey.com/blog/saas-sales-funnel-design-patterns)). Superhuman's split inbox is the inbox version of the same idea: pre-triaged lanes, so the hierarchy says what deserves attention before anything is read ([Dezzayn](https://www.dezzayn.com/apps/superhuman)). Lindy mostly avoids the problem by living in Slack, iMessage, and the inbox, so the approval reaches the user where they already are ([AideDex](https://aidedex.com/guides/how-to-get-started-with-lindy/)).

### Options

**Option A: mirror the call.** Home becomes the morning call on paper: greeting, the one thing that needs you (approvals, capped at three, with a count), overnight news and today's calendar as the brief, then suggestions collapsed to a count and a link. Finish setup shrinks to a one-line progress bar that disappears when setup completes. Trade-off: the home stops advertising features, so discovery of Routines, Meetings, and Customize depends on the sidebar.

**Option B: keep the dashboard, fix the order and the duplication.** Approvals move to the top of the main column, the rail holds only what concerns the owner personally (line status, call settings, account), and each queue lives in exactly one place. Trade-off: less surgery, but the page stays long and still reads as an inventory.

**Option C: a first-run home that retires itself.** Until the owner has heard a first brief and approved a first draft, home is a guided first-morning screen: finish setup, hear your brief, approve one thing. Once those are done it flips to the steady-state home. Trade-off: two homes to design and maintain, and the flip itself needs care so returning users are not confused.

### Recommendation

Option A, with Option C's first-run state as a layer on top of it. The product has one organising idea, the call, and the home should be that idea written down: needs you first, brief second, everything else behind the navigation it already has. Delete the duplicated queue and the duplicated suggestions as part of the same change. Cap the visible approvals at three; a queue of one named thing is the promise the call makes, and the home should keep it.

## Area 4: Wiring. What is real, what is shown

### What I found in our product

Real today, for the pilot business: the voice worker and scheduler (WP20, WP21), the safety pack (WP22: read-back completion gate, six-digit PIN with lockout and keypad entry, inbound caller verification against the owner's number, limited mode for unverified callers), per-business numbers and routing (WP23), the connector hub connections (Gmail, Calendar, Drive, and the rest of the nine active connections), the first scan run on the real pilot inbox, and the sample brief audio in the production voice. The phone call is a working product.

Shown but not wired, by screen:

- Signup: "Preview signup. Nothing here creates an account yet."
- Login: "Accounts are not live yet."
- Wizard step 4: "nothing you enter is saved yet."
- Wizard step 5: the connect button "does not connect anything yet."
- The app as a whole: a static preview badged "Sample data" throughout. Approve buttons, job toggles, and routine switches are presentational. Its data is the pilot's real scan findings mixed with a second, fictional sample dataset (Area 2).
- Meetings: the page itself says nothing on it is live yet.
- Channels beyond the phone line: badged In pilot, Designed, or Roadmap. This labelling is honest and good.
- QuickBooks: not connected for any real company yet.
- Payments: absent everywhere (Area 5).

Two wiring gaps matter more than the rest. First, persistence across the seam: choices made in the wizard (jobs picked, voice, number, PIN, call settings) have nowhere to land, because the app is a preview. A user who picks a voice in step 7 and later finds a different default in Settings feels that break more than any missing feature. Second, the demo flow reads as a finished product end to end, while the preview admissions sit in small print. For a guided pilot demo that trade is fair. A stranger signing up alone deserves the same honesty in plain sight, not small print.

### What the research says

The activation literature is blunt that the first value moment has to be real to count: users who reach a meaningful outcome are far more likely to convert and stay, and prompts built on realised value outperform generic ones by a wide margin ([paywall timing research, citing ProfitWell and Totango data](https://blog.eddybogomolov.com/blog/paywall-timing-saas)). Lindy's quickstart works because each setup step performs the setup: connect, verify, and then the product messages you first, proving the wire is live ([AideDex](https://aidedex.com/guides/how-to-get-started-with-lindy/)).

### Options

**Option A: wire the spine first.** Accounts, the Google connect that signup already promises in one step, wizard choices persisted into the app, and the app home reading the real scan and the real approval queue for the signed-in business. Everything else keeps its honest badges. Trade-off: this is the biggest engineering item in the review, and it gates charging anyone.

**Option B: keep the preview, raise the honesty to shell level.** One clear "Pilot preview" label on the app shell, and controls that do nothing either explain themselves or come out. Trade-off: cheap and honest, but the product stays a demo.

**Option C: narrow the launch to a concierge pilot.** Owners onboard on a call with us, we wire their business by hand behind the same screens, and self-serve wiring lands later. Trade-off: it does not scale, and it caps how many pilots can run at once. It does match how the pilot has actually run so far.

### Recommendation

Option B's label this week, Option A as the build order, Option C as the selling motion until A lands. Define "wired" precisely so the word stops drifting: a screen is wired when the choice a user makes on it is the choice the system acts on, and the numbers on it come from that user's own business. By that definition the call is wired, the scan is wired for the pilot, and the app is not yet wired at all.

## Area 5: Plans and payment

### What I found in our product

Pricing lives on the landing page and nowhere else. Free is $0: no card to start, your first inbox scan, morning brief by phone. WorkPal is $79 a month: your own WorkPal phone number, all sixteen roles, daily inbox tidy and follow-ups. WorkPal Team is $149 a month: everything, several companies on one install, the full role set per company. The section closes with "Pilot pricing. The phone line is included in every plan."

After that page, plans vanish. Signup says "Start free, No card" and never names a plan. The wizard never mentions plans, except one orphaned line on step 7, "The line is included in every plan", shown to a user who has not been told what the plans are. The app contains no plan, billing, or upgrade surface at all; the words billing, subscription, and upgrade appear zero times in the file.

There is also a direct contradiction to fix regardless of any decision below. The pricing table makes your own phone number a $79 feature. The FAQ says "Every business gets its own line at signup." Wizard step 7 walks every user, free included, through picking a number as if it were included. One of these three statements has to change.

One more fact shapes this area: our free plan is not free to run. A claimed phone number, a daily outbound call, follow-up calls, and AI minutes are real per-user costs from the first day. A pure software free tier can afford to be casual about this. We cannot, for long.

### What the research says

ChartMogul's SaaS Conversion Report (survey of 200 software products, January 2026) found 20 percent of free trials require a card up front. Card-required trials converted at about 30 percent free-to-paid, more than five times the no-card rate; good no-card conversion is 4 to 6 percent and great is 10 to 15 percent, against 25 to 35 percent good and 50 to 60 percent great with a card ([ChartMogul](https://chartmogul.com/reports/saas-conversion-report/)).

The rate is not the whole story. First Page Sage's numbers, worked per 1,000 organic visitors, show the card wall cutting trial starts from about 85 to about 25; the opt-in trial then produces roughly 15 paying customers against the opt-out trial's 12, despite the much lower conversion rate ([First Page Sage data, via On The User](https://www.ontheuser.com/blog/free-trial-to-paid-conversion-rate)). Part of the card-required lift is also people who forgot to cancel, and that part churns in months two and three ([Subscription Index](https://www.subscriptionindex.com/guides/free-trial-strategy)). Our model differs from the studies in one respect: we run a free plan, not a timed trial, so the card question for us is really two questions: a card for the free plan, and a card at the moment a user takes a paid plan.

On timing, the paywall research agrees across sources: ask after the first meaningful result, trigger on behaviour (a blocked action, a limit reached, a milestone), and never during onboarding or mid-task. Users who reach at least one meaningful outcome before the ask convert at several times the rate of users who do not ([Bogomolov, paywall timing in SaaS](https://blog.eddybogomolov.com/blog/paywall-timing-saas)).

### Options

**Option A: no card for free, a plan moment where the money starts.** Keep "No card to start" exactly as promised. Add the plan choice at step 7, where the number is claimed: on Free, WorkPal calls your mobile from our shared line and you get the brief and the scan; on WorkPal at $79, the line you are picking is yours. Card is taken only when a paid plan is chosen, and a Plan row appears in app Settings from day one. Trade-off: free users carry call costs with no card on file, so the free plan needs honest limits (one brief call a day, no own line, a fair cap on follow-ups).

**Option B: card at signup, everyone starts on the full plan.** A 14-day reverse trial: card on file, full WorkPal plan from minute one, downgrade to Free if they do not continue. Trade-off: ChartMogul's conversion rates say this produces more paying customers per trial, and First Page Sage's per-visitor maths says it may produce fewer customers overall at our volumes. It also retires the "No card to start" headline, which is currently the first promise on the signup page, and part of the recorded lift will be forgotten cancellations, which sits badly next to "nothing sends without your yes" as a trust position.

**Option C: card at the call, not at the door.** Signup, scan, and setup stay card-free. The card is asked at step 8, to activate daily calling, framed plainly: the line and the calls cost money, the card covers them if you stay. Trade-off: step 8 is already the longest trust ask in the flow (a phone number, a permission, a PIN), and adding a card there stacks every sensitive ask into one screen.

### Recommendation

Option A. It keeps the promise the signup page makes, it fixes the step 7 contradiction by making the number step the plan step, and it puts the only card ask at the exact moment the research says asks work: after the scan has shown the user something real about their own inbox, at the point where they reach for the thing the free plan does not include. The free plan gets cost limits written down alongside it, because our free tier spends real money per user. Option B can be tested later, when there is enough traffic for a test to mean anything. Today there is not, and the trust cost is certain while the conversion gain is not.

## Sequenced plan

1. **Fix the seam and the contradictions (days, no engine work).** Replace the step 8 preview with a faithful preview of the real app home. Fix the FAQ line about the line at signup so it matches the pricing table. Unify the sample data across the wizard, the scan screen, and the app. Put one clear pilot preview label on the app shell.
2. **Add the plan moment (needs Ibrahim's call on free plan scope first).** Plan choice at step 7, card only for paid, a Plan row in Settings, written cost limits for the free plan.
3. **Put the wizard on a diet.** Fold step 1 into step 2, retire step 3 as a wizard step, move the assistant name, cap step 6 at three findings. Six steps, each one connecting, showing, or setting up the call.
4. **Rebuild home around the call.** Needs you first, brief second, suggestions collapsed, Finish setup as a slim bar, duplicated queues deleted.
5. **Wire the spine.** Accounts, Google connect, wizard persistence, app home on the real scan and queue, then Stripe for the plan chosen at step 7.
6. **One design system pass.** Shared components and tokens across landing, wizard, and app, in whichever theme direction Ibrahim picks. This is deliberately last: the seam, the plan moment, and the wiring change what the screens contain, and the system pass should polish the final contents, not the current ones.

## Open questions only Ibrahim can answer

1. What does the free plan actually include: your own phone number, or calls to your mobile from a shared line? The pricing table and the FAQ currently give opposite answers.
2. Is "No card to start" a permanent brand promise, or launch copy that can retire when there is data against it?
3. Which way does the theme go: the app stays dark and the front door stays cream under one component system, or does one side move to meet the other?
4. Is the first paid release self-serve, or a concierge pilot where setup happens on a call with us? This decides how much wiring has to land before anyone is charged.
5. When an owner picks the $79 plan at the number step, do they pay from day one, or is there a trial window first?
6. Are $79 and $149 final for launch, now that the per-user call and AI costs of the free and paid plans are visible?
