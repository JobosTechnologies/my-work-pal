# Competitor teardown: Lindy and MyCo

Date: December 1, 2026
Product: My Work Pal (JobOS Labs)

## How to read this document

Facts come from two kinds of sources, and each section says which kind it rests on.

- **Firsthand** means Ibrahim's own screenshots and accounts: the Lindy trial account under smiletvafrica10@gmail.com (Smile TV Africa workspace), a second Lindy account he created under jobostech@gmail.com to study the onboarding, and a MyCo account signed in as JobOS Technologies (jobostech@gmail.com).
- **Web sources** means third-party write-ups and the companies' own public pages, found by search on December 1, 2026. Pricing pages change often. One reviewer noted that Lindy's own pages contradict each other: the live pricing page shows the current plans, while a Lindy Academy billing page still shows a retired plan lineup and a free plan that no longer exists. Treat every web-sourced price as a snapshot, not a promise.

## 1. Lindy

### Signup and setup flow (firsthand)

The signup sells speed. The headline is "Get your dream AI assistant in minutes," with three short promises under it: an inbox you can breathe in, every meeting covered, follow-through on autopilot.

The first real step is connecting a work email. The page offers Connect Google and Connect Outlook buttons, plus a quiet option to skip email and calendar setup. Under the buttons sit trust logos (Apple, Adobe, McKinsey, NVIDIA, Airbnb, Shopify) and compliance lines covering data encryption, GDPR, SOC 2, and HIPAA. Section 4 of this document covers why WorkPal must not copy that part.

The trial step takes a card before the trial starts. Ibrahim's signup ran through Link, which had his main email and Visa debit card on file, and the button said "Start free trial." The page states the terms plainly: first 7 days free, then $29.99 per month, cancel anytime.

Sign-in options on the login page: Slack, Google, Microsoft, email, and SSO.

After signup, the home page carries a "Finish setup" checklist with four items: connect your phone, connect your email, connect your calendar, connect Slack. Setup is treated as a list to finish inside the product, not a gate before it.

### Home surface (firsthand)

The home screen is a chat. A greeting line ("Good afternoon, Smile"), one large question ("What can I help you with?"), and a single composer: "Ask Lindy anything..." with a model picker set to Auto and a microphone button. A line under the composer reads "Reach me via text message," with a green dot, so the text channel is visible from the first screen.

Below the composer:

- A "Suggested for you" row of three ready-made agents: Daily lead research, Competitor intelligence, Morning industry briefing.
- A meetings strip with Past, Upcoming, and Recurring tabs. With no calendar connected it shows a connect prompt in place of meetings.
- A Recents list of things Lindy has done or can do, written as plain job phrases: "Manage quotes, jobs, and unpaid invoices," "Answer my calls and book appointments," "Manage reviews and fix recurring complaints."

The left sidebar holds Search, Home, Use cases, Apps, Meetings, Routines, and Customize, with Recents underneath and a Rewards entry at the bottom. A banner at the top pushes one next action at a time ("Connect Slack to work with Lindy") with a Connect workspace button.

### Settings map (firsthand)

The settings sidebar has two groups.

Personal:

- **General.** Profile picture with upload and delete, full name (editable), email address, phone number (shown as not added on his account), password (shown as not set, because the account uses Google sign-in, with a Set Password link), time zone picker (Eastern Standard Time on his account), theme picker (System Default), a Two-Factor Authentication section that cannot be turned on until a password exists, and an "Enable Lindy workflows" toggle described as advanced agentic workflows for power users. At the bottom, a Danger zone with a red Delete Account button that permanently deletes the account and all data.
- **Meetings**
- **Integrations**
- **Phone numbers**
- **AI apps**

Workspace:

- **Settings**
- **Notifications**
- **Billing**
- **Usage**
- **Credentials**
- **Members and groups**

The General page confirms the trial account details firsthand: account email smiletvafrica10@gmail.com, full name "Smile TV Africa."

Two things stand out. First, usage gets its own page, separate from billing, so an owner can see work done without opening payment settings. Second, the account basics (name, phone, time zone, theme, 2FA, delete) all live in one General page rather than being scattered across the app.

### Billing and credits (firsthand: his trial account)

The Billing page for the Smile TV Africa workspace shows:

- Current plan: Lindy Trial, $0 per month. Billing period ends December 5, 2026.
- A plain warning line: "Your new billing plan Plus Monthly will start on Dec 5th 2026."
- A red Cancel subscription button on the same card.
- Credits: 9,921 credits left out of 10,000 included in the plan. The page notes that the plan allocation resets on December 5, 2026.
- Payment method: Link, tied to his main email. An Edit payment method button sits beside it.
- Invoice billing details: legal name "Smile TV Africa," billing address and tax ID not set, and a toggle for emailing invoices to smiletvafrica10@gmail.com.

So the trial he actually received came with 10,000 credits and a card already on file, and the paid plan starts automatically on a named date unless he cancels. The charge date, the credit balance, and the cancel button are all on one page. Nothing about the state of the trial is hidden.

### Pricing tiers (web sources)

Third-party reviews checked against Lindy's pricing page in September 2026 agree on the current lineup. All prices are per user, per month, month to month only, with no annual option:

- **Plus:** $29.99, 3,000 credits per user, 2 connected inboxes.
- **Pro:** $99.99, 15,000 credits per user, 3 inboxes, computer use, live onboarding.
- **Max:** $199.99, 35,000 credits per user, 5 inboxes, computer use, live onboarding.
- **Enterprise:** custom pricing, with SSO, SCIM, audit logs, and HIPAA with a signed BAA.

Credit mechanics from the same sources:

- Every seat adds its credits to one shared workspace pool.
- Plan credits reset each cycle and do not roll over. Top-up credits cost $10 per 1,000 and never expire.
- Lindy publishes wide cost bands: everyday asks run 2 to 250 credits, deep work 250 to 1,000, big builds 1,000 to 2,500.
- Voice costs extra: one review lists phone calls at 20 credits a minute plus $10 per phone number. Paid plans gained a phone line in October 2026.
- Anyone who uses Lindy takes a seat, including a teammate whose first act is mentioning Lindy in Slack.

Two cautions. The trial allocation Ibrahim received (10,000 credits) matches none of the published tiers, so trial terms differ from plan terms. And several sources describe new accounts starting with $50 in free credits for 7 days with no card, while his signup took a card upfront through Link. The public story and the lived flow do not fully agree.

## 2. MyCo

MyCo is built by HoneyBook and aimed at small businesses that work with clients: home services, cleaning companies, salons, consultants, photographers, coaches. (Web source: MyCo's own site.)

### Text-first onboarding and activation (firsthand)

The last onboarding step is a single screen headed "MyCo works by text." The owner enters a mobile number, picks where MyCo should text (iMessage, SMS, or WhatsApp), and taps one button whose label follows the choice: "Text MyCo on iMessage," "Text MyCo by SMS," or "Text MyCo on WhatsApp." The instruction under the choices says to scan a code and send MyCo a quick "hi." Sending that first text is the activation. There is no dashboard to learn before the assistant is alive.

The phone mockups on that page show the whole product promise in one short thread:

- 9:41 AM, MyCo texts first: "Morning Jordan. Rachel Moreno wants a first consultation on Sep 12. You're free at 10 AM or 2 PM."
- MyCo follows with a question: "Want me to offer her both?"
- The owner replies: "Offer 10 and send her the intake form."
- MyCo confirms with the work done: "Done. Rachel has the 10 AM slot and the intake form. I put a hold on your calendar."
- The owner adds a second job in the same thread: "Also nudge Dana about invoice #2218."
- MyCo: "On it. I texted Dana a friendly reminder with the payment link."

The web version of the same conversation (WhatsApp and SMS variants) keeps the same shape: MyCo opens with the morning brief, asks one question, takes short replies, and reports back with the finished work.

### Web app structure (firsthand)

The browser app mirrors the text thread. The sidebar holds New, Jobs, Library, Client messages, Connected apps, Vault, and Contacts. Under that sit two collapsible groups: Channels (SMS shown, with an unread dot) and Chats, which groups conversations under "Needs you" and by day ("Today"). A Free invites entry sits above the account block at the bottom.

The main pane is a chat. MyCo's first message in the web chat points back to text: "Hey JobOS, good to see you here too! Texting me is still the easiest way to reach me, but I'm happy to help right here. What can I do for you?"

A new chat opens with "Ready when you are, JobOS." and a composer ("Ask anything...") with a microphone button. Under the composer are starter chips: Triage my inbox, Plan tomorrow's route, Automate a chore, Prep me for tomorrow. Each chip is a complete first request an owner can tap instead of thinking up a prompt.

### Approval model (web source: MyCo's own site, matching the screenshots)

MyCo states the rule plainly in its FAQ: it drafts the reply, the reminder, and the follow-up, and the owner reads it, edits it if they want, and decides what reaches clients. It never messages clients without asking. It does reach out to the owner first: when something needs the owner, such as a lead going quiet or a balance still owed, MyCo texts the owner with the next step ready.

### Morning brief and recurring jobs (web source)

The morning brief is a headline feature: MyCo checks the inbox and calendar before the owner is up and sends one message covering what came in, what is due today, and which emails still need the owner. Recurring work is sold the same way: say it once in plain language ("chase unpaid invoices," "every morning at 7, tell me what's on today") and it runs every week or every day from then on.

### Pricing tiers and referral credits (web source: MyCo's pricing page)

- **Free:** $0, no card needed, 1,000 credits a month. Text or browser, connections to inbox, calendar, CRM, and bookkeeping, and it texts you when something needs you.
- **Starter:** $19 per month, 5,000 credits, unlimited connections, group chats. Listed as free for 3 months.
- **Pro:** $49 per month, 15,000 credits, adds MyCo Pay (MyCo buys what you need and you approve every total) and your brand on what MyCo sends.
- **Ultra:** $99 per month, 45,000 credits, adds research across the web and long documents, outreach lists and big projects, priority support.

Yearly billing saves 20 percent (Starter $15, Pro $39, Ultra $79 per month).

Credits measure work the same way Lindy's do: small jobs use a few, bigger jobs use more, and the plan balance refills monthly.

The referral loop is built into the pricing page: every business you bring to MyCo earns both sides 5,000 credits, described as a full month of Starter. The credits land once the invited business sends MyCo its first text, and they stay until used. Owners ask MyCo itself for their invite link. The Free invites entry in the app sidebar (firsthand) is the in-product half of the same loop.

MyCo also runs Edge, a design-partner program where a HoneyBook AI engineer builds a business's setup with them over at least three sessions, free, with the business keeping what gets built. (Web source.)

## 3. What WorkPal can take from each

Each item below names what WorkPal already has, then the gap the competitor exposes.

### Activation speed (MyCo)

WorkPal already has: a six-step welcome wizard that collects the business record, assistant name and voice, call rules, and a PIN, then provisions the worker workspace.

The gap: MyCo is alive after one phone number and one text. WorkPal asks for much more before the assistant does anything. The fix direction is to let an owner reach a live assistant with the smallest possible first step (mobile number plus one channel), then collect the rest of the setup inside the product the way Lindy's Finish setup checklist does.

### A finish-setup checklist on the home surface (Lindy)

WorkPal already has: the onboarding gate that routes an incomplete owner back to the wizard.

The gap: once inside, WorkPal gives no visible list of what is left to connect. Lindy's home page shows the four remaining connections with a Connect button each. WorkPal's home should show the same kind of short remaining-setup list until setup is done, then drop it.

### Needs-you placement (MyCo)

WorkPal already has: the approval queue in the worker's review queue, surfaced in the app, with read-back and PIN rules on approvals.

The gap: MyCo puts "Needs you" in the sidebar as a standing group, one glance from anywhere. WorkPal's queue sits in the app home, one step further away. The queue should be a named, always-visible sidebar section with a count, in the app and later in the chat surface.

### Starter chips (MyCo, and Lindy's suggested agents)

WorkPal already has: the morning brief, the scan, and the core skills (briefing, bookkeeper, pipeline, deadlines, knowledge).

The gap: a new owner faces an empty composer and has to invent the first request. MyCo's chips (Triage my inbox, Prep me for tomorrow) and Lindy's suggested-agent cards teach the owner what to ask for. WorkPal should ship a small set of starter actions under the composer and on the home surface, each wired to a skill that already runs.

### A visible usage ledger (Lindy)

WorkPal already has: a spend ledger in the workspace state database and per-minute call costs tracked for the pilot.

The gap: the owner cannot see any of it. Lindy gives Usage its own settings page and shows the credit balance on the Billing page. WorkPal needs an owner-facing usage view: calls made, minutes used, actions taken, and what each cost, in plain numbers. The ledger exists; the page does not.

### Trial state on one page (Lindy)

WorkPal already has: Stripe billing with a 14-day trial, card on file at trial start, a billing portal, and a free tier (scan, sample brief, about a week of morning calls from the shared line, no own number).

The gap: Lindy's Billing page shows the trial end date, the exact plan and date that follow, the balance, and the cancel button on one screen. WorkPal's billing view should state the same four things as plainly: when the trial ends, what starts then, what it costs, and where to cancel.

### Referral loop (MyCo)

WorkPal already has: nothing equivalent.

The gap: MyCo pays both sides a month of Starter credit when an invited business sends its first text, and puts Free invites in the sidebar. A WorkPal referral reward (for example, a free month or added call minutes for both businesses once the invited owner activates) is a growth loop worth adding once billing is live. Activation, meaning the first real assistant action, is the right trigger, because it cannot be gamed by empty signups.

### Settings grouping (Lindy)

WorkPal already has: app Settings with an Account section and sign-out, a Call PIN card, call-rule settings that drive the worker, and Connected Apps with a Tools and Channels split.

The gap: settings are spread across surfaces. Lindy's map is two clean groups, personal and workspace, with General holding every account basic in one place. WorkPal should group its settings the same way: one Account page (name, email, phone, time zone, theme, PIN, sign out, delete) and one Business group (notifications, billing, usage, connections, members). The pieces exist; the grouping does not.

### Channels as a first-class list (MyCo)

WorkPal already has: the Channels direction set on November 28, 2026 (phone line live; SMS, WhatsApp, Slack, email planned; iMessage honestly labelled as roadmap only).

The gap: MyCo's sidebar lists channels with unread state, and its onboarding makes the channel the product. WorkPal's channels should appear in the app the same way, each with its live or not-live state stated honestly.

## 4. What not to copy

### Compliance claims that are not backed

Lindy's signup page prints GDPR, SOC 2, and HIPAA compliance lines and famous-company logos as trust decoration. WorkPal has no SOC 2, no HIPAA posture, and no GDPR programme today. Printing those claims without the work behind them would be a false statement to buyers. WorkPal keeps its standing rule: no compliance claims and no logo walls until they are earned and verified.

### Per-seat pricing for a solo-owner product

Lindy charges per user, and every person who touches the assistant takes a seat, including someone whose only act is mentioning it in Slack. WorkPal is built for one business owner. Per-seat pricing would tax the owner for their own team helping them, and it fights the product's shape. WorkPal prices per business, as the current $79 and $149 plan work already assumes.

### Wide, opaque credit bands

Lindy prices an "everyday ask" at anywhere from 2 to 250 credits. A range that wide tells the owner nothing about what a job will cost before it runs. MyCo uses the same credit idea with the same softness. WorkPal's ledger should show plain units instead: minutes on calls, actions taken, and the actual cost of each, posted after the work and visible before anything billable runs up. Owners should never have to guess what a request costs.

### A public story that disagrees with itself

Lindy's reviewers found the company's own pages describing two different plan lineups at once, and the no-card free-credit start described in write-ups did not match the card-upfront flow Ibrahim actually went through. Conflicting pricing stories cost trust at the exact moment a buyer is deciding. WorkPal keeps one pricing page, one trial story, and terms that match the checkout flow word for word.

## Source notes

- Lindy signup, login, home, Billing, and General settings: screenshots from Ibrahim's own accounts, December 1, 2026 (trial account smiletvafrica10@gmail.com; study account jobostech@gmail.com).
- MyCo onboarding and web chat: screenshots from Ibrahim's account (JobOS Technologies, jobostech@gmail.com), December 1, 2026.
- Lindy pricing tiers and credit mechanics: third-party reviews (Layer3 Labs, CloudTalk, Coworker, Professionals Toolkit, 5MinSystems, Taskade) checked against lindy.ai/pricing in September 2026, retrieved December 1, 2026.
- MyCo pricing, referral terms, approval model, morning brief, and Edge programme: myco.com pricing and product pages, retrieved December 1, 2026.

## Addendum: Lindy Meetings, Integrations, and Phone numbers (firsthand, December 1, 2026)

Three more settings screens from Ibrahim's trial account.

**Meetings.** Lindy records meetings two ways. A Mac desktop app records on the owner's own machine and produces notes without adding a bot to the call (Apple silicon, macOS 15 or later). Past meetings recorded with another tool can be imported; Fathom is the named source. A banner asks for calendar permissions when they are missing. Contrast with WorkPal: our meeting layer joins Zoom, Teams, and Meet calls with a bot that announces itself and records with consent. Lindy's local recording avoids the bot entirely on a Mac, but it only covers meetings the owner attends on that machine.

**Integrations.** A searchable directory with three generic doors at the top: MCP server (paste a server URL), API (use an API key or token), and Browser (save a website login). Below that, a Slack connect banner, then a Connected and Popular grid: Text, Google Sheets, Google Drive, Google Calendar, Gmail, HubSpot, Slack, Telegram, Microsoft Outlook, YouTube, Airtable, Asana, Calendly, Discord, Dropbox, Google, Google Docs, Microsoft Outlook Calendar, Microsoft Teams, Notion, People Data Labs, Salesforce, Twilio, Typeform, Zendesk, Coding Agent, LinkedIn, TikTok, and more under All. The lesson is breadth through generic doors: one MCP door and one saved-login door cover the long tail without building each integration. WorkPal's Connected Apps grows through the self-hosted hub instead, which is slower per app but keeps connections under our own name.

**Phone numbers.** The assistant's own phone line is a paid-plan feature ("Your Lindy's phone line needs a paid plan"). Calls to and from US and Canadian numbers are supported by default; calls from other countries, including forwarded calls, may be turned away. The page carries one plain approval setting: Outbound call approvals, "Choose whether Lindy asks before placing calls through your assistant's phone line", set on his account to Ask for approval, with a note that always-allow still includes calls to other people, not just calls to the owner. A separate Workflow numbers section holds numbers that workflows call from and answer on; his account has none. WorkPal's standing rule is stricter (nothing leaves the business without the owner's yes, set per owner in their call rules), but Lindy shows the same idea presented as one simple dropdown an owner can understand at a glance.

**AI apps.** Lindy also runs in the other direction: the assistant can be used from inside other AI apps. Setup cards cover Claude Desktop, ChatGPT web, Claude Code, Cursor, Codex, VS Code, and Other. Connected apps appear after sign-in, and the page explains access in plain language. Read access: read private and team threads, see routines, skills and workflows, read mini apps and their code, search meetings and files. Write access: start threads that can ask Lindy to use your tools, reply in threads, create, change and delete routines and skills, change and deploy mini apps, build, publish and share workflows, and use your credits and connected accounts. The important line: an app with thread access can ask Lindy to use your tools under the workspace's existing approval rules, so the approval gate survives delegation to another AI. For WorkPal this is a later distribution play, not a launch feature, but the principle is worth keeping: if WorkPal ever opens a door to other AI tools, the owner's approval rules must still gate every write.

**Notifications.** Email notifications are five plain toggles: Confirmation (the agent needs your confirmation), Authentication requests, Errors, Messages (the agent sends you a message), and Meeting folder updates. Goal notifications can be bundled: at most one message about your goals every few hours, with the interval picked by the owner (his account shows every 3 hours, across all goals); anything that comes up in between waits for the next bundle. One in-app option plays a sound when a thread finishes. The bundling is the same instinct as WorkPal's call brain, which batches waiting items into one short call with a minimum gap between calls. Lindy exposes the interval as one plain owner setting; WorkPal's gap and thresholds live in call rules the owner can change in Settings, but they are not presented as one simple "how often may I interrupt you" control.

**Usage.** A workspace page that shows where credits went, by agent, by member, and by model, over a chosen period. Three summary cards: credits used this billing period (79 on his trial, with a pace marker against the plan total), credits left (9,921 of 10,000, rendered in plain words as "about 501 days at this pace"), and when the balance runs out ("After reset", estimated at the current pace, resets Dec 5). Below, a daily bar chart with an anomaly callout in plain language: "Nov 29 used 11.9x your daily average, led by Lindy conversations and automations", with a button to show that day. The by-agent table splits his 79 credits between "Lindy conversations and automations" (73 percent, includes phone and email conversations) and his named agent "Smile's Lindy" (27 percent). WorkPal keeps an internal spend ledger but shows the owner none of this. A page in this shape, work done by kind with pace in plain words and unusual days called out, is one of the clearest things to take from Lindy.

**Credentials.** A workspace vault for secrets the agents may use, in two kinds. A Login credential holds a website, username, and password; Lindy's browser signs in with it when a task opens the site, and the page states plainly that Lindy's AI never sees the password. An API key credential holds a display name, an optional base URL, an authentication type (Bearer token shown), the key itself, and an optional documentation URL, with an equally plain warning: eligible agents can read this key and send it to any host. Both kinds are write-only (the value cannot be viewed after saving) and scoped by a "Who can use it?" choice (Only me, or shared). WorkPal has no owner-facing credential vault today; connections run through OAuth in the hub. If owners ever need to hand WorkPal a key or a login for a long-tail tool, this is the shape to copy: two kinds, write-only values, per-owner scoping, and the risk of each kind stated in plain words at the moment of saving.

**Members and groups.** The workspace team page leads with three summary cards (member count, the shared credit pool with used and remaining for the period, and the next billing date). Members and Groups are separate tabs, with Active and Pending member lists. Inviting is a small modal: paste teammate emails, pick a role, then choose a plan for each invitee, which is where the per-seat pricing becomes visible. Two roles, each described by what it can do in plain words: Member, "Can use and create agents", and Admin, "Manage billing, add team members, and inspect spend". WorkPal is solo-owner first, with the Team price held for later; the piece worth keeping is the plain outcome wording for roles, which an owner can understand without a manual.

**Use cases.** A gallery of role-shaped starting points, grouped by function. Marketing: Media buyer, Marketing analyst, Social media manager, SEO specialist, Marketing strategist. Sales and client management: Account manager, Sales development rep. Operations and finance follows below. Each card shows the tools it touches, a one-line promise, three checkmarked outcomes, a "See how it works" link, and a "Start in chat" button. Opening a card shows two short sections: How it works, and Your first result, which names a concrete first deliverable with guardrails inside it (the Media buyer's first result audits the last seven days of ad performance, falls back to campaign-report emails if accounts are unavailable, and ends "Do not change campaigns").

The mechanism matters more than the gallery. Pressing Start in chat drops a complete operating brief into the conversation as a visible message from the user, and the agent starts work under it immediately. The Media buyer brief, read in full from his account, instructs the agent to: inspect the existing context and connected tools itself; start the read-only work now; choose sensible reversible defaults and state them briefly; not ask the owner to define requirements, pick metrics, name tools, or make a plan; treat optional integrations as non-blocking for the first result; put drafts containing questions in fenced code blocks, with those questions addressed to recipients, not the owner; if essential access is missing, prepare a clearly labeled starter draft under 150 words using only known facts; never present a template for the owner to fill in or make exporting files or manual setup the recommended next step; never invent a connection, tool capability, or business information, or claim personalized work is complete when it is not; after the result, offer one concrete recommended next action acceptable with one click, and ask exactly one question, "Ready to start?", before a Markdown checklist with the recommended option already checked; end after the last checkbox with no follow-up question; keep drafts and recommendations private; and ask for approval before sending messages, publishing content, changing ad spend, or activating recurring work. The agent then runs (his screenshot shows a read-only paid ads audit running at 3 minutes) and offers a single Connect MetaAds card with a Skip option when it needs a connection.

For WorkPal this is the strongest pattern in the whole teardown. A use case is not a template; it is a pre-written standing brief that encodes how the owner wants work done, shown openly in the chat where the owner can read and edit it. WorkPal's starter chips should grow into this: one tap inserts a visible brief in the owner's own words, the assistant starts read-only work at once, and the approval rule is written into the brief itself.

**The brief, executed (worked example, firsthand).** The Media buyer run shows what the pattern produces when access is missing. The agent checked its existing access before touching the request and reported the blocker plainly: the workspace has Google connected only as a Gmail inbox (smiletvafrica10@gmail.com), no Google Ads or Meta Ads account is connected, and there is no readable campaign-report email tool, so there is no spend, impression, or result data to audit. It stated it would not make up performance numbers and that nothing in the ad accounts had been read or changed. It then named what it could do the moment one account became reachable, with the defaults it would use unless told otherwise (last 7 days ending today, November 25 to December 1, 2026; account level, then campaign, then ad; no campaign, budget, or bid changes of any kind; no messages sent to anyone). It delivered the labeled starter brief in a fenced code block, under 150 words, with scope, deliverable, constraints, the inputs needed before it is actionable, and the line "Nothing in this brief has been sent to anyone." It closed with the single question "Ready to start?" and a checklist with the recommended option pre-checked (connect Google Ads and it runs the audit itself, no export needed), the alternatives unchecked (connect Meta Ads instead; hold the audit and write ad copy for review first; keep it read-only on the Gmail side and audit from report emails the owner forwards), plus a Connect MetaAds card with Skip. This is WorkPal's own honesty standard, connected never presented as working, running inside a competitor's product.

**The brief is a template; Routines are toggles (firsthand).** A second use case, Data analyst, confirms the mechanism: the card promises answers "with the query to back it up", its first result is to analyze one recent dataset it can already access and produce three useful findings with their source data and any limitations, and the brief it drops into chat is word for word the same standing brief as the Media buyer's, with only the workflow line and the first-result line swapped. One reusable brief, many doors. The run starts at once ("Starting read-only data analysis workflow", then "Reviewing what I found") and lands in the sidebar Recents beside the earlier audit thread.

The Routines page shows what the assistant does on its own, "on a schedule or when something happens", split Personal and Workspace. Suggested routines come "from how you work" and carry a time-saved line (Daily lead research, "Could save 5 hrs/week"; Competitor intelligence, 3 hrs/week; Morning industry briefing, 30 min/day), each with Set it up and a dismiss control. Below, the built-in behaviors are plain toggles grouped by area with a count of how many are on: Email (3 of 4 on: drafting, labeling, follow-up bumps on, time-sensitive alerts off), Meetings (3 of 3 on: recording, prep, scheduling), Every day (1 of 1 on: Daily briefs). WorkPal's daily loop already runs its scan, brief, and queue refresh on a timer inside the worker; what it lacks is this page, the standing behaviors named in plain words with a switch beside each. The time-saved lines are estimates presented as card copy; WorkPal should suggest routines the same way but keep any savings claim clearly an estimate.

**Memory.** Under Customize, Lindy's memory is a small file browser: plain markdown files the owner can open and manage (his trial account holds episodes.md, instructions.md, and memory.md), split Personal and Workspace. This is the same bet WorkPal already made: each owner's business lives in plain YAML and Markdown files in their own workspace, readable by a person, not locked in a database. No action needed; it confirms the architecture.
