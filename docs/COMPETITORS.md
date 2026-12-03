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
