# Competitors: the field WorkPal is judged against

Written December 3, 2026. This document exists so any agent working on
WorkPal (RoseDen, Grokbot, Claude Code) can study the competitive field
from this repo alone, without redoing the research.

Rules for this document:

- Every fact names its evidence. Firsthand means Ibrahim used the
  product or screenshotted it himself. Web source means a published page,
  cited at the end of the section. If a price or fact is not published,
  this document says "not published" rather than guessing.
- Competitor marketing claims are recorded as claims, not as verified
  performance.
- Each section ends with two blocks: what WorkPal must match, and where
  WorkPal can beat it. WorkPal's recorded edges, used throughout: owner
  approval is enforced in the execution path before anything leaves the
  business (signed gateway, read-back, keypad PIN, audit trail); pricing
  is published and flat (Free / $79 / $149); the code is open source;
  voice-first, with a call brain that decides when a call is worth
  making and batches items into one short call; no data is shared with
  advertising partners.

The detailed firsthand evidence for Lindy and MyCo lives in
`docs/competitor-teardown-lindy-myco-2026-12-01.md`. The grading table
that scores WorkPal against this whole field is section 3 of
`docs/STATUS-AND-WIRING.md`.

## The field at a glance

| Competitor | What it is | Entry price | Main channel |
|---|---|---|---|
| Lindy AI | Agent platform for work tasks, meetings and calls | $29.99 per user per month | Web app, email, phone |
| MyCo | Text-first assistant for client-based small businesses (by HoneyBook) | Free tier, then $19 per month | Text (iMessage, SMS, WhatsApp) |
| Wajo AI | Text-first errand assistant named Fo | Not published | Text |
| Nomadian | AI workforce platform: a team of named AI specialists (by Hancom) | Not published | Web app (virtual office), beta from Dec 15, 2026 |
| Meta Muse | Meta's personal AI agent for consumers | Free tier, then $20 per month | Mobile app, web, WhatsApp |
| Grok | xAI's general assistant, with an agent tier (Grok Bot) | Free tier, paid from $8 per month (reported) | Web, X, mobile apps, voice |
| readywhen | Commitment tracker for individuals; mines meetings, Slack and email | Not published | Web app, iPhone app |

## 1. Lindy AI

Full evidence: `docs/competitor-teardown-lindy-myco-2026-12-01.md`,
sections 1 and the December 1 addendum. Summary only here.

**What it is.** An agent platform aimed at working professionals and
teams. Users build agents for email, meetings, research and follow-up
work. Lindy also runs inside other AI apps (Claude Desktop, ChatGPT,
Claude Code, Cursor, Codex, VS Code), acting under the workspace's
existing approval rules.

**Pricing (published, per user per month, no annual option).** Plus
$29.99 (3,000 credits), Pro $99.99 (15,000 credits), Max $199.99
(35,000 credits), Enterprise custom. Credits pool across a workspace,
plan credits do not roll over, top-ups cost $10 per 1,000. Voice costs
extra: one review lists calls at about 20 credits a minute plus $10 per
phone number. A phone line arrived on paid plans in October 2026.

**Channels.** Web app with a chat composer, email, Slack, a Mac desktop
app that records meetings on the owner's machine without a bot, Fathom
import, phone calls, and presence inside third-party AI apps.

**Strongest moves.** A home screen with one composer and a short
finish-setup checklist. A meetings product that works today. A
searchable integrations directory plus three generic doors (MCP server,
API key, saved website login). Members, roles and per-seat plans for
teams. Plain markdown memory files the owner can read.

**What users praise or complain about.** Evidence here is firsthand
trial use, not review mining. Two honest findings from the trial: the
setup checklist was still unfinished after days of real use, and
Lindy's own pages disagree with each other about the retired free plan
and trial terms. WorkPal should not repeat either pattern.

**What WorkPal must match.** Meeting coverage that works today, a home
screen with one main action, an integrations story an owner can browse,
and team seats before selling a Team plan.

**Where WorkPal can beat it.** Lindy prices per seat in credit bands an
owner cannot predict; WorkPal publishes flat prices. Lindy's approval
rules are settings; WorkPal enforces approval in the execution path.
Lindy does not place judgment calls to the owner; WorkPal's call brain
decides when a call is worth making and batches the rest.

Sources: `docs/competitor-teardown-lindy-myco-2026-12-01.md` (firsthand
trial account, December 1, 2026, plus Lindy's published pricing as
checked there).

## 2. MyCo (myco.com)

Full evidence: `docs/competitor-teardown-lindy-myco-2026-12-01.md`,
section 2. Summary only here.

**What it is.** A text-first assistant for small businesses that work
with clients: home services, cleaning companies, salons, consultants,
photographers, coaches. Built by HoneyBook. The owner texts it like a
person; it handles inbox triage, scheduling, invoice chasing and client
follow-ups, and drafts everything for approval before it reaches a
client.

**Pricing (published).** Free $0 with no card, 1,000 credits a month.
Starter $19 (5,000 credits), Pro $49 (15,000 credits, adds MyCo Pay and
branding), Ultra $99 (45,000 credits). Yearly billing saves 20 percent.
A referral loop pays both sides 5,000 credits when an invited business
sends its first text. MyCo Edge pairs a business with a HoneyBook AI
engineer for free setup sessions.

**Channels.** Text first: iMessage, SMS or WhatsApp. A web app mirrors
the same conversation, with a "Needs you" section, starter chips and a
chat composer.

**Strongest moves.** Activation is one text message: send "hi" and the
assistant is live in under a minute, with no dashboard to learn. The
morning brief opens the conversation. Starter chips turn the first
request into a tap. The referral loop is built into the product and the
pricing page.

**What users praise or complain about.** Evidence is firsthand
screenshots and MyCo's own site; no independent complaint record was
collected for this section, so none is claimed.

**What WorkPal must match.** Activation measured in one message, not a
six-step wizard. A standing "Needs you" surface. Starter requests an
owner can tap. A referral loop.

**Where WorkPal can beat it.** MyCo's draft-first rule is a policy
stated in its FAQ; WorkPal enforces the same rule in code, with
read-back, PIN and an audit record. MyCo has no voice channel and no
phone number of its own in the evidence collected; WorkPal is
voice-first with a real phone line. MyCo prices in credits; WorkPal
publishes flat prices.

Sources: `docs/competitor-teardown-lindy-myco-2026-12-01.md` (firsthand
screenshots, December 1, 2026, and MyCo's own pricing page as checked
there).

## 3. Wajo AI

**Evidence note.** WorkPal has never run Wajo. Everything here comes
from Ibrahim's screenshots of Wajo's Facebook ad and its comment
thread, December 2, 2026. Treat product claims as ad claims and
sentiment as a small, self-selected comment sample.

**What it is.** A text-first errand assistant called Fo. Its line is
"Your errands, handled. Just text Fo." The owner texts a job; Fo calls,
books, cancels or chases, then reports back when it is done.

**Pricing.** Not published. Commenters on the ad asked directly ("Is
there a fo fee?") and got no public answer; one assumed about $20 a
month "like the rest."

**Channels.** Text. No app, per its own commenters.

**Strongest moves.** Fo stays on hold with businesses and calls the
owner back when a verification step needs them. That one behaviour drew
the warmest comments on the ad. A small business owner in the thread
uses the free tier for invoices, customer emails and Google Sheets
upkeep.

**What users praise or complain about.** Praise: the hold-staying and
the verification callback. Complaints, all from the same thread: no
published price; no app, yet it demands full Google account access up
front; its privacy notice shares data with advertising partners; a
rotating virtual card that some vendors reject; one outage report ("It
went out on me today"). Several commenters compared Fo with Muse by
name and treated a general assistant as the alternative.

**What WorkPal must match.** Staying on hold and calling the owner back
for verification is the behaviour users repeat to each other. WorkPal's
call rules and follow-up logic have to be at least that dependable, and
say so in plain words.

**Where WorkPal can beat it.** Every complaint on that thread is a
WorkPal design point: published price, approval before anything leaves
the business, open source, no advertising data sharing, and a real app
plus a real phone number instead of text only.

Sources: Ibrahim's screenshots of the Wajo AI Facebook ad and comments,
December 2, 2026 (held outside this repo, summarised in
`docs/STATUS-AND-WIRING.md` section 3 notes).

## 4. Nomadian

**What it is.** An AI workforce platform from Hancom, the South Korean
software company. Instead of one assistant, the owner picks a team of
named AI specialists who work together in a 3D virtual office: Ara
(team lead, assigns work and checks results before they reach the
owner), Leo (sales ops), Miro (growth marketing), Sanja (email
marketing), Max (issue tracking), Chloe (data analysis), Priya (hiring
and HR), Sol (business writing), Amara (contracts), Luca
(productivity), Remi (customer care) and Noa (creative direction).
Results open as finished documents (docs, sheets, slides) the owner can
edit in place or download. Work is organised into rooms and projects,
with a "Needs you" review step for approvals. Press coverage says it is
built on Amazon Bedrock, targets businesses with fewer than 10
employees, and that Hancom is pursuing an AWS Marketplace listing and
partner channels such as Small Business Development Centers and SCORE.

**Pricing.** Not published. No price appears on the official site or in
the press coverage checked; the beta is waitlist-gated.

**Channels.** Web app (the virtual office). No text, voice or phone
channel is published in the sources checked, so none is claimed here.

**Launch status.** Waitlist open now. Early access runs in three
cohorts of 10,000 seats: December 15, 2026, January 15 and February 15,
30,000 seats in total. Press coverage puts a global commercial release
in March 2027.

**The Nomadian 500.** A leaderboard promotion wrapped around the beta.
Founders use Nomadian on real work, share results by March 15, 2027,
and 500 are named to the list, announced March 2027. First place is
$200,000 of business growth funding, from $500,000 in total prize
value, plus a Times Square billboard, mentoring and event trips down
the rankings, and an honoree seal for all 500. Joining the waitlist
awards nothing; prizes go only to entrants who win, under the official
rules.

**Strongest moves.** The team framing itself: twelve named specialists
with roles an owner already understands, a lead who checks work before
it lands, and finished documents as the deliverable. The launch engine
is the other move: a prize leaderboard and 30,000 scarce beta seats
create demand before the product is generally available.

**What users praise or complain about.** No user evidence exists yet;
the product is pre-launch. None is claimed.

**What WorkPal must match.** A visible team. Owners are being taught to
expect named specialists and a lead who checks the work, not one
assistant with invisible skills. WorkPal's skills need an owner-facing
shape that reads the same way. Finished documents as deliverables, not
only briefs and drafts, is the second expectation.

**Where WorkPal can beat it.** Nomadian is a waitlist and a marketing
campaign today, with no published price and no phone channel. WorkPal
runs on the owner's real inbox, calendar and phone line now, enforces
approval in the execution path rather than showing an approve button,
publishes its prices, and is open source.

Sources: https://nomadian500.com/ (official site, read December 3,
2026); https://en.sedaily.com/business/2026/11/23/hancom-hires-us-executive-to-launch-ai-workforce-platform
(Hancom's US commercialisation plans); https://theworldofai.org/ai-news/7cbc123f/
(platform details, AWS relationship, March 2027 commercial release).

## 5. Meta Muse

**What it is.** Meta's personal AI agent for consumers, launched
September 8, 2026, built on Meta's Muse Spark model. It is a separate
product from the Meta AI chatbot. Where Meta AI answers questions, Muse
carries out multi-step tasks: sending email, booking travel, filling
out forms, shopping and negotiating on the user's behalf, working in a
visible on-screen browser, and asking for approval before sensitive
steps. This is the assistant Wajo's commenters named as the
alternative, and the "$20 baseline" in WorkPal's grading: the thing
people believe already does this job.

**Pricing (published by Meta, as reported by the sources below).**
Free with a usage limit that resets (the exact free allowance is not
published on Meta's Help Center page). Power $20 per month, 500
million Muse tokens per week. Maximum $100 per month, 3 billion Muse
tokens per week. All plans carry the same features; the tiers differ
only in weekly usage. Meta says Muse is in limited testing and not
available in every location. Reported availability: the United States
and Canada at launch, with Japan and Singapore added by November 2026.

**Channels.** iOS and Android app, muse.ai on the web, a Mac app in the
US and Canada, and WhatsApp where offered. It connects to email,
calendar, payments, health, shopping and smart home apps.

**Strongest moves.** Distribution and price. Muse arrives inside apps
people already use, starts free, and its first paid tier is $20. It
also works visibly: the user watches it act in a live browser window,
which makes an agent's work easy to trust or correct.

**What users praise or complain about.** No firsthand evidence was
collected for Muse. The one signal on record is indirect: commenters
on a competitor's ad reached for Muse by name as the comparison point,
which says the product owns the category in at least some buyers'
minds. Pricing coverage notes the token allowance is hard for a buyer
to translate into real work.

**What WorkPal must match.** A free tier a person can actually start
today, an agent that finishes multi-step jobs instead of only advising,
and a presence where the owner already is. A $20 general agent is the
floor buyers compare against; WorkPal has to be obviously worth more
than the floor for business work.

**Where WorkPal can beat it.** Muse is a personal errand agent for
consumers. WorkPal is built for a business: it works the owner's inbox,
pipeline, invoices and meetings on a schedule, speaks on a real phone
number with a call brain that decides when to call, and enforces
approval in the execution path with an audit record. WorkPal also
publishes flat prices in dollars of work, not token allowances, and
shares no data with advertising partners.

Sources: https://www.fool.com/investing/2026/09/11/mark-zuckerberg-s-meta-is-charging-consumers-for-a-personal-ai-agent-for-the-first-time-here-s-what-usd20-and-usd100-a-month-could-add-to-revenue/
(launch and pricing); https://techjournal.org/what-is-meta-muse and
https://pandromeda.com/ai/meta-muse-price-plans-features-and-whats-new-after-connect
(plan table as listed on Meta's subscription help page, checked
November 2026); https://realpython.com/what-is-meta-muse/ (launch
scope and availability). Note: muse.ai itself could not be fetched
directly during this pass (December 3, 2026), so Muse pricing here is
as reported by multiple sources citing Meta's own Help Center, not read
off Meta's page firsthand.

## 6. Grok

**What it is.** xAI's general assistant. It answers questions with live
search across the web and X, writes and edits, analyses uploaded files,
generates images and video, holds voice conversations and keeps memory
across chats. Higher tiers add Grok Bot, an agent that works on a
persistent cloud computer and runs set routines, and Grok Build, a
coding agent. Grok matters to WorkPal twice over: buyers compare every
assistant against it, and a Grok agent is one of the reviewers of this
repo.

**Pricing.** xAI's own pricing page (read December 3, 2026) presents
the tiers by usage allowance relative to the Plus plan (Limited, Basic,
4x Plus, 15x Plus, 50x Plus) and sells a shared weekly usage pool
across chat, voice, image, video, the agent and coding. Dollar prices
were not shown in the fetched page text. Sources citing xAI's pages in
November 2026 report the current lineup as: Free $0, Plus $8 per month,
Premium $30 per month (includes Grok Bot and full X Premium benefits),
Super $100 per month, Ultra $200 per month, with Business at $30 per
user per month and Enterprise custom. Plan names changed during 2026
(the older SuperGrok naming is being replaced), so check
https://x.ai/pricing before quoting a Grok price anywhere.

**Channels.** grok.com on the web, inside X, mobile apps, and voice
mode. Paid tiers bundle X subscription benefits, which is part of the
offer and part of the lock-in.

**Strongest moves.** Live answers: search over the web and X in real
time, with citations, so the assistant sounds current on news, markets
and what people are posting. One subscription pool across every
surface, including the coding agent. An agent tier that runs routines
on a cloud computer without the user present.

**What users praise or complain about.** No firsthand product evidence
was collected for this section. Review coverage consistently credits
the live X and web search as the reason to pick Grok, and notes the
deciding value question is whether the bundled X benefits replace a
bill the buyer already pays.

**What WorkPal must match.** Currency. Owners will ask WorkPal things
a live-search assistant answers instantly, and a stale or hedged answer
reads as a worse product. Scheduled routines that run without being
asked are the second expectation Grok Bot sets.

**Where WorkPal can beat it.** Grok is a general assistant tied to a
social platform and a usage pool measured in multiples. WorkPal acts
inside one business's real systems, on a real phone number, with
approval enforced before anything leaves and a flat published price.
Grok's agent works for whoever prompts it; WorkPal's queue, read-back
and PIN exist because a business owner's name is on what goes out.

Sources: https://x.ai/pricing (official pricing page, read December 3,
2026); https://inferencehub.org/blog/grok-pricing-2026 and
https://fruitpunch.ai/review/grok (current plan names and prices as
checked November 2026); https://workinsiders.com/tools/grok/ (feature
and Grok Bot summary from vendor documentation).

## 7. readywhen (app.readywhen.ai)

**Evidence note.** Firsthand: Ibrahim screenshotted readywhen's email
connect flow himself on December 3, 2026, then connected it to the
JobOS Technologies workspace and screenshotted the app in use the
same day. Everything in this section comes from those six
screenshots. Pricing was not examined; where this section has no
evidence it says so rather than guessing. This is a sighting record,
not a teardown.

**What it is.** A commitment tracker for individuals. Its onboarding
starts with connecting email: "Every good assistant starts with your
email. That's where readywhen learns." The first screen, headed
"Give readywhen its first superpower", offers "Connect Gmail" (the
primary button) or "Connect Outlook", with a "Skip for now" link.
Once connected, its own welcome text states the job: "Hi, I'm
readywhen. I keep track of the things you said you'd do: I find the
commitments buried in your meetings, Slack, and email, draft your
follow-ups, set up routines that bring the work to you, and make
sure nothing slips." It mines meetings, Slack and email for things
the user promised, puts them on a Board, drafts follow-ups, and runs
Routines. It is a chat-first web app, and an iPhone app exists and
is on the App Store (a promo card with a QR code appears inside the
web app).

**The connect flow, as evidenced.** Before the Google screen,
readywhen shows a pre-consent dialog, "Heads up before you connect
Gmail", with three points. First, under a Composio badge: "readywhen
connects through Composio, a trusted partner. Tick all the boxes so
readywhen can do its job properly." Second: "You have the final say —
readywhen never sends or deletes without your approval." Third: "Your
data stays yours — ISO 27001 certified. Never used to train AI
models." A "Learn how my data is handled" link sits under the points,
with Cancel and Continue buttons. The trust line on the connect
screen itself reads "ISO 27001 certified, encrypted and never used
for training". Continuing lands on Google's account chooser, which
reads "to continue to Composio" and links Composio's Privacy Policy
and Terms of Service.

**Auth route.** Composio's managed OAuth app. The Google consent
screen carries Composio's name, not readywhen's, so the Google
verification and the CASA assessment for the Gmail scopes sit with
Composio, and the owner's mail is read and written through Composio's
tool calls. What that route costs and carries is set out in the
December 3, 2026 research note on Google OAuth and CASA routes, held
outside this repo.

**Inside the app, as evidenced.** The left sidebar holds Board,
New chat and Chats, and under Resources: "2nd Brain", Assets, Skills
and Routines. The composer reads "Delegate something to me. Type @
to use a skill." On connect it began reading email immediately:
"Email is the only source connected, so I'll read that first."

**The first scan, and its honesty.** The first email pass reported
mostly automated alerts, receipts and sign-up emails, and no
commitments found. It named the closest miss and explained why it
was not saved: "The closest was your July note to Bill with the PRD
and market analysis. It was a hand-off with no promise attached, so
I haven't saved it as a commitment." It also said its first full
pass was still running and it could not yet say the board was
clear, rather than declaring the board clear. Follow-up chips
offered: "Show me what I've missed", "Connect Slack", "Connect
Calendar".

**The Connected apps page.** Headed "Connected apps — Connect your
apps so readywhen can fill your board and get things done for you",
with a "Private by design" badge and a help card: "Not sure where to
start? Tell readywhen which apps you use and it will set them up
with you in chat", with an "Ask readywhen" button. Every app in the
list carries a Connect button, its own "Ask readywhen" button, and
a one-line description written as an outcome, not a feature: Gmail
(Connected — "Catches what you agree to over email"), Slack
("Catches what you agree to in messages"), Google Calendar ("Knows
your meetings and when things are due"), Notion ("Catches asks in
your pages and comments"), Granola ("Catches what's agreed in your
meeting notes"; a personal notes key, so only your meetings come
in), Fathom ("Catches what's agreed on your calls"), Jira ("Brings
in issues assigned to you"), Linear ("Brings in issues assigned to
you"), ClickUp ("Brings in tasks assigned to you"), Monday.com
(Beta — "Brings in items assigned to you"), Salesforce (Beta —
"Brings in follow-ups on your deals"), Microsoft Teams (Beta —
"Catches what you agree to in chats"), Outlook ("Catches what you
agree to over email"), Google Drive ("Catches what's agreed in your
calls and docs"). Apps that are not ready carry an honest Beta
label rather than presenting as finished.

**Pricing.** Not examined. Unknown.

**Comparisons that matter.** readywhen's "never sends or deletes
without your approval" is the same owner-yes rule WorkPal is built
on. readywhen states it as a promise in its onboarding; WorkPal
enforces the same rule in the execution path (signed gateway,
read-back, keypad PIN, audit trail). And readywhen names the third
party in its own dialog before the Google screen appears. That
disclosure is the honest way to run the managed-auth route. It is
not the route WorkPal is taking: WorkPal connects through its own
Google app and is on the own-verification path (branding verification
plus the AL1 CASA assessment for the restricted scopes), so the
consent screen WorkPal's owners see carries My Work Pal's name.

The centres are different. readywhen's centre is one person's
commitments: what the user promised, tracked on a Board. Nothing in
either sighting shows a phone-call layer, approval by voice, or
money work such as invoice chasing. WorkPal's centre is the
business owner: the morning call, the approval gate, and actions
carried out across the business's own apps. readywhen's "Ask
readywhen" setup, where the assistant sets an app up with you in
chat, is the same direction as WorkPal's connect-in-the-moment rule
(the WP64 connect card), arrived at independently. And readywhen's
iPhone app is shipped; WorkPal's mobile app is last in the build
order, by Ibrahim's decision.

**What WorkPal must match.** Stating the final-say rule and the
data-handling terms up front, inside the connect flow itself, before
the owner grants access — not only in a privacy policy.

**Where WorkPal can beat it.** The consent screen: WorkPal's owners
continue to "My Work Pal", not to a partner's app, and no third
party's servers carry the mail in between. Nothing in either
sighting shows a voice or phone channel for readywhen; that absence
is only an absence of evidence, not a finding. Two of its habits
are worth matching regardless: outcome-first one-liners on every
connected app, and a scan that explains its near-misses instead of
only reporting successes.

Sources: Ibrahim's screenshots of the readywhen connect flow and of
the app in use on the JobOS Technologies workspace, December 3, 2026
(held outside this repo).

## Wider field, from Claude Code's review, 2026-12-03

The seven sections above are the rivals Ibrahim named. Claude Code's
review of the same field, written the same day, covers a wider set,
mostly inbox and calendar assistants, platform built-ins and
open-source tools. Its full text is preserved in
`docs/COMPETITORS-CLAUDE-REVIEW-2026-12-03.md`; read the reconciliation
note at the top of that file before using any of it, because Claude
analysed the Chief of Staff engine layer, not My Work Pal as shipped.

Source quality warning, carried from Claude's review: most prices in
this section come from third-party pricing trackers and reviews dated
June to November 2026, not from vendors' own pricing pages, and
pricing churned throughout 2026. **[unverified]** marks a claim backed
by only one weak source, or by sources that disagree. Check a price at
its source before quoting it anywhere public.

**Superhuman Mail / Go.** The former Grammarly, renamed October 2025.
Its Go assistant spread across Mail and Docs on November 19, 2026,
with 20+ partner agents; Auto Drafts writes a draft reply to every
email that needs one, and TechCrunch reported many are sent unedited.
Price: $12 to $40 per user per month (trackers, 2026). Approval:
drafts, no enforced gate. Implication for WorkPal: it sets the
inbox-UX bar; WorkPal has no inbox client and does not try to be one.

**Fyxer.** Sorts the inbox, drafts replies in the owner's voice, takes
meeting notes. Price: free; Pro $37 (yearly) or $49 (monthly); Team
$64/$99; repriced September 2026 (pricing blog, not Fyxer's own page).
Approval: drafts wait in the mail client; no other documented policy
**[unverified]**. Implication: Fyxer is the closest price anchor for
an email-and-meetings assistant; its gate is the drafts folder, ours
is the gateway.

**Shortwave.** An AI email client for Gmail. Price: $30 / $45 / $120
per seat after a June 30, 2026 rise (price-change tracker). Approval:
drafts inside its own client. Implication: another proof that the
assistants owners see daily live inside the inbox; WorkPal reaches
the owner by phone and app instead.

**Howie, Martin, alfred_.** Point agents: Howie schedules by email
with humans checking (price unclear **[unverified]**, acts on its
own); Martin covers inbox, calendar and phone at about $21 to $30
**[unverified]**; alfred_ does triage and a morning brief at $29.99.
Approval: they act on their own or draft. Implication: the $21 to $35
band is what a single-job agent costs; Martin's phone channel is the
nearest neighbour to WorkPal's, without the approval gateway.

**Gemini in Workspace.** Google's built-in. Business Standard is $14
per user per month on an annual plan (Google's own billing page).
Since September 2026, sending mail or booking a meeting shows a
preview card to confirm; the consumer Gemini Agent is experimental
and offers a "confirm all" that approves a batch at once. Google only.
Implication: this is the biggest threat, because it arrives inside a
suite the customer already pays for; its confirm-all is exactly the
weakening WorkPal's per-item approval refuses.

**Microsoft 365 Copilot Business.** Microsoft's built-in. $21 per user
per month on top of M365 ($18 on promotion to December 2026,
Microsoft's own pricing page). Copilot in Outlook plus prebuilt
Researcher, Analyst and Facilitator agents and custom agents from
Agent Builder or Copilot Studio. Microsoft only. Approval: partial,
inside the tenant. Implication: the same bundling threat on the
Microsoft side; WorkPal's answer is suite independence plus the
gateway, not feature count.

**ChatGPT connectors / agent.** OpenAI's assistant with Gmail and
Outlook connectors. Go $8, Plus $20, Pro $100 or $200 (third-party
guides, 2026). Approval: per send, according to third-party guides;
whether Pulse also asks before sending is **[unverified]**.
Implication: the $20 baseline now sends email itself, so "an agent
with mail access" is no longer a pitch; the approval and audit layer
is the pitch.

**Claude connectors / Cowork.** Anthropic's assistant. Since about
August 2026 it can send, reply to and forward Gmail, create and delete
Calendar events, and share, move or trash Drive files (Anthropic
support page, fetched December 3, 2026). Pro is $20. Approval: asks
before each write by default; Auto mode can act without asking unless
an automated check flags the action, and Anthropic's own page notes
the check "can miss risky actions"; Team and Enterprise admins decide
whether members may skip approvals. Implication: the strongest
mainstream assistant still offers a skip mode; WorkPal's gateway has
none. Claude Code is also a tool that works on this repo, so Claude
is collaborator and competitor at once.

**OpenClaw.** A self-hosted personal agent with shell access, acting
largely on its own. Free, MIT licence. Its creator joined OpenAI in
February 2026 and a nonprofit foundation was announced in July 2026.
Security record: CVE-2026-25253 (CVSS 8.8), 341+ malicious skills
found on ClawHub in early 2026, OAuth tokens often kept in plain-text
config files (The New Stack, Malwarebytes). Claude lists it as a
Chief of Staff host; My Work Pal as shipped does not run on it (see
the review's reconciliation note). Implication: its record is the
standing argument for a guarded layer in front of any agent's writes.

**Hermes Agent.** Nous Research's agent, MIT licence, with a plugin
catalog. Chief of Staff began as a Hermes plugin; WorkPal removed
that coupling in WP1 and ships on its own stack. Other Hermes plugins
remain the nearest substitutes at the engine layer. Implication:
engine-layer comparisons belong to the review doc; the product is
judged on STATUS-AND-WIRING.

**Inbox Zero.** An open-source AI email assistant, self-hostable with
Docker, AGPL. Free self-hosted; about $18 to $28 hosted (trackers).
Gmail and Outlook, email only. Approval: rules and drafts.
Implication: it sets the open-source floor for email-only help;
WorkPal's bundle goes well past email, which is the point and the
burden.

**n8n AI agents.** A workflow toolkit, free self-hosted, fair-code
licence. It can require approval before an agent uses a particular
tool and route that request through Slack, Gmail, Teams or chat (n8n
docs). Implication: the closest open-source match to a review queue,
but it is a toolkit the buyer assembles, not a finished product;
WorkPal sells the finished thing.

**Attio.** A modern CRM. Plus $35, Pro $79, up from $29 and $69 in
mid-2026 (trackers). **folk.** A light CRM: Standard $24, Premium $48.
Approval does not apply; both are records systems with sync.
Implication: Attio is the CRM depth bar and folk the light-CRM price
bar; WorkPal's pipeline is a lightweight tracker and must be sold as
one (see Claims discipline below).

**Granola.** Meeting notes: free, Business $14, Enterprise $35;
supports MCP; read-only, so no approval question. Implication: the
meeting-notes depth bar, against a WorkPal bot that has yet to join a
real call.

**Digits, Puzzle, Pilot.** Bookkeeping services: Digits from about
$65, Puzzle free tier and about $171 with human review, Pilot about
$169 to $2,000+ with accountants (trackers and reviews). These are
full accounting ledgers, some with humans in the loop. Implication:
WorkPal's bookkeeper finds invoice candidates and tracks money owed;
it is not a ledger and must never be sold as one.

Also noted in Claude's review: Motion and Reclaim (calendar planners;
Reclaim reportedly bought by Dropbox in 2024 **[unverified]**), Khoj
(a self-hosted second brain overlapping only the wiki; its cloud
service reportedly closed in April 2026 **[unverified]**), and Pi
(a companion app with no email or calendar actions, not a competitor).

## Claims discipline

Adapted from Claude Code's review (2026-12-03), with the wording made
accurate for My Work Pal as shipped. The full original table sits in
`docs/COMPETITORS-CLAUDE-REVIEW-2026-12-03.md`.

| Avoid | Say instead |
|---|---|
| "The only approval-gated AI assistant" | "Every write needs your approval, and every approval and execution is recorded." Approvals run through WorkPal's own ApprovalGateway, shared by the phone and the app: the agent proposes, the owner approves after read-back (with keypad PIN on calls), and the gateway executes and audits. Do not claim more than the gateway enforces |
| "Secure", "safe from prompt injection", "makes OpenClaw safe" | "Limits what an agent can change without you." It does not stop data leaving through reads or the host |
| "Your data never leaves your machine" | "Your records live in files you own." Email content still goes to the model provider and the connected services |
| "Replaces your bookkeeper" / "a full CRM" | "Finds invoice candidates and keeps a lightweight pipeline" |
| "Free" | "Free, open-source software. You pay for the model, the host and any paid data" |
| "Works with Google and Microsoft 365", without qualification | Name what is proven: Google Gmail and Calendar on WorkPal's direct provider, live on the pilot. Microsoft 365 is WorkPal's own provider (WP36, refresh-token mode) and its consent sitting has never been done, so it is not proven. Composio: WP1 removed the old Composio providers. Since the 2026-12-04 decision (docs/PARITY-PLAN-2026-12.md), a business's Google data may connect through Composio as a launch bridge (WP78). Say so plainly where it applies (the connect dialog names Composio), and never imply Composio is WorkPal's own connection |
| A competitor price or feature with no date | Always date it. Prices churned throughout 2026 |
