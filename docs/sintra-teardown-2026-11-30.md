# Sintra teardown: features and design, 2026-11-30

Written for one purpose: My Work Pal has to design its own mobile app version, and My Work Pal also has AI employees. Sintra (sintra.ai, by PlayOS, Inc.) is the most polished public example of a product that presents named AI employees to small business owners. This document takes Sintra apart on features and design only. Pricing is out of scope, per Ibrahim's instruction on Nov 29.

## How to read this document

Every finding is marked one of two ways:

- **SEEN**: it is in one of the nine App Store screenshots Ibrahim took on Nov 29, or on a public page read directly for this teardown. The source is named.
- **CLAIMED**: it comes from Sintra's own marketing copy, store listing text, or a third-party review. It may be true; it was not verified hands on. The app itself is paywalled, and nobody on this side has paid or signed up.

Sources used: the nine screenshots (App Store listing and its preview panels), sintra.ai homepage, the Sintra help centre article "What are Sintra AI employees and how do they work?", the Apple App Store and Google Play listing text, and public reviews from Unite.AI, Lindy, Autonomous, Enrich Labs, Gmelius, AI Mojo, and Professionals Toolkit. Where reviews disagree with Sintra's own pages, both sides are stated.

## The headline findings

1. Sintra fields **12 core AI employees**, all included on every plan, plus a community marketplace where users hire employees other users built, plus a builder for making your own. The roster is in section 1.
2. Their control model is an approval card, not a queue with a safety gate. Anything that sends, publishes, schedules, or spends shows a card the owner approves first. There is no read-back step, no PIN, no caller check, and the owner can deliberately set scheduled tasks to run with no approval at all. My Work Pal's model is stricter on purpose. Section 5.
3. **Sintra has no phone channel at all.** No phone number, no inbound calls, no outbound calls. A comparison review states that Sintra's own help centre says its AI receptionist features cannot handle phone calls. The only voice anywhere is "voice conversations (beta)" inside the mobile app, which is talking to the assistant in the app, not a call. Section 7.
4. The design system is the real lesson. Every helper is a 3D astronaut character with its own colour, and that colour follows the helper through avatars, chat headers, cards, and marketing panels. Three patterns are worth borrowing directly: the helper picker carousel, the chat thread with action cards pinned to it, and the integrations grid where every card carries a plain Connected or Not connected state. Section 9.

## 1. The employee roster

**SEEN** (help centre article, read directly; the same 12 appear on the homepage and in both store listings):

| Employee | Role | What it does, per Sintra's help centre |
|---|---|---|
| Buddy | Business strategy | Go-to-market plans, competitor analysis, pricing and growth strategy, marketing plans, product launches, investor updates |
| Cassie | Customer support | Writes replies to customer emails and comments, builds FAQs and product guides, designs support templates. Runs two built-in automations: Inbox Manager (sorts a Gmail or Outlook inbox, drafts replies) and Facebook Commenter (drafts replies to Facebook Page comments). Replies are drafts, never sent on their own |
| Commet | E-commerce and websites | Builds and edits the owner's Sintra website, writes product pages, reviews the store and funnel, helps with Shopify updates |
| Dexter | Data analysis | Sales and KPI reports, spreadsheet analysis, trends, charts, forecasts |
| Emmie | Email marketing | Newsletters, welcome and nurture sequences, abandoned cart and win-back emails, campaign plans |
| Gigi | Personal growth | Productivity systems, daily plans, routines, goals, meal and workout plans; can use Strava activity if connected |
| Milli | Sales | Researches prospects, writes cold outreach, follow-ups, sales scripts, proposals. With Gmail or Outlook connected, outreach can be sent from the owner's own inbox, with approval |
| Penn | Copywriting | Ad copy, blog posts, website copy, video ad scripts, promotional material, brand messaging |
| Scouty | Recruiting | Job posts, CV screening criteria, screens CVs the owner shares, interview questions, onboarding checklists |
| Seomi | SEO | Website SEO audits, keyword research, content planning for search, AI search visibility checks. Can audit any public website |
| Soshie | Social media | Posts, captions, campaigns, content calendars, social images and short videos, written from the owner's Brand Kit and Brain AI. Can create, schedule, and publish to connected social accounts, with approval |
| Vizzy | Virtual assistant | Scheduling, reminders, research, document prep, general admin. Runs two built-in automations: Meeting Notetaker (joins online meetings, sends a summary with action items) and Daily Summarizer (a short daily overview of calendar and inbox) |

Two things sit around the core 12:

- **Community marketplace (SEEN, help centre).** Users can hire AI employees built by other users, free. A hired employee reads the hiring business's Brain AI and works in its connected apps. The owner can rename it and add rules, skills, and personality notes; its look and role stay as the creator set them. If the creator unlists it, the hirer keeps it with a Delisted badge. If Sintra removes it for a policy breach, it stops working everywhere.
- **Build your own (SEEN, help centre).** Every employee, core, hired, or custom, is made of three layers. A **soul file** (who it is: role, personality, expertise, boundaries, always active), **skills** (step-by-step workflows, one per job, used when a message matches; each can run to about 400,000 characters), and **rules** (short plain-language directions set in chat, such as "always write in UK English", highest priority, always active). Agencies can give custom employees their own names and avatars to present work under a client's brand.

How work gets routed **(SEEN, help centre)**: the owner can chat one-to-one with a named employee, or start in **Team chat** on the homepage, where a Team Leader plans the work, hands each part to the right specialist, and pulls the results together. Several chats can run at once; each shows its status, and the owner is notified when something needs input or approval.

## 2. Brain AI: the shared knowledge system

Brain AI is the centre of the product. Every employee reads the same Brain, which is why the owner teaches the business once instead of briefing twelve chatbots.

What goes in **(SEEN across the screenshots and the help centre)**:

- Files (documents, pricing PDFs; the screenshot shows "company_pricing.pdf, file item")
- Webpages (the screenshot shows "walkers.com, Webpage item, Walkers website home page")
- Snippets and typed notes, including company values ("Companies values: Safety, Velocity, Spe..." in the screenshot, with a lock icon)
- Media (photos and brand assets; Soshie's example asks for photos in a Brain AI "Autumn" folder)
- Brand material: services, clients, tone of voice, brand kit, FAQs, policies
- Things said in chat: a chat with Vizzy in the screenshots ends with "Saved to Brain AI" after the owner announces a new service tier, and the reply confirms "the whole Sintra team will know about the service update"

How it is presented **(SEEN, screenshots)**: the Brain AI screen leads with a summary card named for the business ("John Pizza's Brain") with four counts: Files, Media, Snippets, Webpages. Below it sit Integrations, then "All knowledge", a searchable list with a filter button and a blue add button. The integrations live inside the Brain AI screen, which teaches the owner one idea: what the team knows and what it can reach are the same place.

Each business profile has its own Brain **(CLAIMED, AI Mojo and Lindy reviews)**, so switching workspaces switches what every employee knows.

## 3. Integrations

**SEEN (screenshots)**: integration cards for LinkedIn (Organization), Google Calendar, Facebook + Instagram, and Gmail, each with a one-line plain description of what the connection lets helpers do ("Let helpers send email and read your inbox", "Allow helpers to see and schedule events") and a state pill: "Connected" in green or "Not connected" in grey.

**SEEN (sintra.ai AI agents page, via search extract)**: 28 connections are native. By category: Gmail, Outlook, Google Calendar, Google Tasks; LinkedIn, Facebook, Instagram, TikTok, YouTube, Meta Ads; HubSpot, Salesforce; Shopify, Webflow, WordPress.com; QuickBooks, Xero; Notion, Google Drive, Dropbox; Slack, Trello, Todoist, Linear; Google Analytics, Google Workspace Admin; GitHub; Strava.

**CLAIMED (Sintra's own pages)**: more than 1,000 further apps connect through an integrations catalogue, which third-party guides attribute to Composio. Sintra also states plainly that it offers **no public API**; connections are built-in only.

One design point worth noting: connections are wired to the employee who uses them, not presented as plumbing. The agents page phrases it as cause and effect: connect Facebook and Cassie starts drafting comment replies; connect Google Analytics and Dexter pulls your weekly report.

## 4. Automations and scheduled work

**SEEN (help centre)**:

- Four named built-in automations ship with two employees: Cassie's Inbox Manager and Facebook Commenter; Vizzy's Meeting Notetaker and Daily Summarizer.
- Any task that works in chat can be put on a schedule by asking in chat ("Run this every Monday at 8 am and email me the summary"). The owner reviews an automation card and approves it. Scheduled tasks live in a **Tasks tab**, where they can be paused, edited, run, or deleted.
- AI employees can also **use a website directly** when no integration exists: open pages, click menus, fill forms, read the screen, with the owner able to watch live. If a site needs a login, the employee pauses and the owner logs in; the employee cannot log in for them. Browser tasks can run on a schedule if the site needs no login.

**SEEN (screenshots)**: Soshie's panel shows the result of scheduled work as a stack of outcome cards: a Facebook "Update Announcement, Scheduled, 6:00 PM", an Instagram "New product release, Published, 2h ago", a LinkedIn "Job listing post, Published, 5d ago", plus a "7 posts to review" card and a reach figure ("5,649 people reached"). Scheduled, published, and waiting-for-review states all live in one visual stack.

**CLAIMED (AI Mojo review)**: helpers proactively surface daily task suggestions drawn from Brain AI data, business goals, and current projects. The screenshots support a light version of this: the Inbox has an **Ideas** section where an employee offers work ("Scouty has an idea: I will analyze your most requested job...").

## 5. The approval and control model

This is the section that matters most for My Work Pal, because the two products make the same promise with different machinery.

**SEEN (help centre, "Approve anything that goes out")**: "Anything that sends, publishes, schedules or spends shows a card for you to approve first. AI employees won't publish or send anything externally without your approval, **unless you deliberately set up a scheduled task to do it without your approval**."

**SEEN (screenshots)**, the model has three surfaces:

1. **The action card inside chat.** A chat with Cassie produces a floating card under the thread: Gmail icon, "Customer email draft", an amber "Needs action" state, and a "Review" button. The work product travels with the conversation that made it.
2. **The Inbox to-do.** A single Inbox screen aggregates waiting work across all employees, grouped and counted: "6 new social media posts" (Soshie), "14 new comment responses" (Cassie), "36 email responses drafted" (Emmie). Counts first, employee name under each line. Below the to-do sits the Ideas section for proactive suggestions.
3. **State cards.** Finished items carry their outcome as a coloured word with an icon: "Needs action" (amber, with an Approve button), "Approved" (green, with View), "Declined" (red, with View). Approve and decline happen at the card, in one tap.

What the model does **not** have, anywhere in the screenshots, the help centre, or the reviews: no read-back step before a yes counts, no PIN or second factor for high-risk approvals, no distinction between low-risk and high-risk actions, no audit trail presented to the owner, and no equivalent of a caller check. Approval is a tap on a card. And the escape hatch is built in and documented: a scheduled task can be set to run with no approval at all.

## 6. Workspaces and team

**SEEN (screenshots)**: a "My workspaces" list with a tile, a name, and a sharing line per workspace ("Shared · 4 people"), an "Add workspace" row, and a settings gear on the active workspace. Example workspaces shown: a personal one, English Tutoring, Knitting Stories, New Restaurant. The marketing headline is "Switch between multiple workspaces."

**SEEN (homepage)**: workspaces can be shared with the team for real-time collaboration, and business profiles are described as unlimited on the homepage (an AI Mojo review says up to five profiles; the two Sintra sources disagree with each other, so treat the count as unsettled).

**CLAIMED (Enrich Labs review)**: unlimited team members at no extra cost on every plan.

## 7. Channels: chat, one app-only voice beta, and no phone

This was checked specifically, because it decides where My Work Pal is different.

- **Chat is the channel.** Web app, iPhone, iPad, and Android apps, all synced; start on desktop, check on the phone **(SEEN, help centre and store listings)**.
- **Voice exists only as an in-app beta.** Both store listings say: "Prefer to talk? Try voice conversations (beta), only in the app." That is the owner talking to the assistant inside the app. It is not a phone call: no number is involved, nobody can call it, and it cannot call anybody **(SEEN, App Store and Play Store listing text)**.
- **There is no phone handling at all.** A comparison review (Professionals Toolkit, Sintra vs Marblism) states it directly: "Sintra's helpers cannot" handle calls, and "Sintra's help center says its AI receptionist features cannot handle phone calls" or interact directly with external clients by phone. Milli, the sales employee, writes cold call **scripts**; she does not place calls **(SEEN, homepage)**.
- Nothing in the screenshots, the homepage, the help centre, or any review found for this teardown mentions a business phone line, inbound call answering, outbound calls, voicemail, or a dialable number for any employee. The only phone number attached to Sintra anywhere is PlayOS's own support number in the Play Store developer listing.

**Finding: the phone channel is absent from Sintra entirely.** Their employees live in chat. Ours lives on a real phone line. That gap is the product difference, and it is documented, not guessed.

## 8. Where reviewers say the polish ends

Worth knowing before borrowing anything: how deep the execution goes is contested.

- Sintra's own help centre describes real execution with approval: outreach sent from the owner's inbox, posts published to connected accounts, inbox sorting, meeting notes **(SEEN)**.
- Two competitor-written reviews (Autonomous and Lindy, both selling alternatives, so read with that in mind) say the helpers mostly draft and advise rather than execute inside real systems, that helpers work in isolation with no shared task context, and that there is no custom automation across tools **(CLAIMED, contested)**.
- The fair summary from the neutral reviews (Unite.AI, Enrich Labs, Gmelius): strong at content, drafting, planning, and light work for non-technical owners; thin when the work gets complex. Brain AI is praised as the right idea by reviewers on all sides.

For the mapping below, what matters is the surface: whatever the depth behind it, the screens and patterns in sections 1 to 7 are what owners see, and they are the standard the My Work Pal app will be compared against.

## 9. Design inventory

### The visual language

**SEEN (screenshots throughout)**:

- **Every helper is a 3D character.** A Pixar-style astronaut in a rounded helmet, rendered large and glossy. The character is the brand: the app icon is one, the store panels are built around them, and a large character overlaps the bottom of nearly every phone mock, breaking out of the frame toward the viewer.
- **Each helper owns a colour.** Cassie is blue, Soshie is pink and purple, Vizzy is cream and yellow, Emmie is gold, Scouty is teal green, Milli reads grey-blue, Buddy grey. The colour is consistent across the small round avatar in lists, the chat header, the to-do rows, and the full-size character.
- **Each feature panel has its own pastel gradient.** Blue for instant help, lavender for automation, pale yellow for training the Brain, white for control. One purple line icon sits above each headline: a chat heart, a calendar check, a graduation cap, a cursor, a bell, a brain, stacked layers, a sparkle wand. One idea per panel, one icon, one headline.
- **Headlines are short, bold, rounded sans, black on light**, with one phrase picked out in the panel's accent colour: "Get **instant help** from your AI employees", "**Automate work** even while you sleep", "Train employees to **use your knowledge**".
- **Cards are white, very rounded, softly shadowed**, floating over the gradient or over the phone frame. Status is a small coloured pill or coloured word, never a heavy badge.
- **The phone mock is the hero of every panel.** Screens are shown inside a realistic phone frame at an angle, with cards and characters spilling out of it. Desktop appears once, behind the phone, to make the sync point.

### Screen patterns worth studying

1. **The helper picker carousel (SEEN).** A horizontal row of helper cards, avatar plus name plus role ("Cassie, Customer Support"), the chosen one raised and in colour, neighbours greyed and cropped at the edges. It reads as a team you scroll through, and it invites the owner to pick a person, not a function.
2. **Chat with the action card pinned to it (SEEN).** The thread looks like a normal messenger: owner bubble in light blue on the right, employee reply in plain text on the left under a header with the employee's avatar, name, and role. A small "Thought for 8s" line shows the employee thinking. The deliverable arrives as a card attached under the thread with its state and one button. The composer is a rounded "What's on your mind?" field with attach and send icons.
3. **The employee profile header (SEEN).** Opening an employee shows a large round portrait, the name in a script style, and two pill buttons naming the jobs: "Social Media" and "Train Helpers". Training is a first-class action on the employee's own screen, not buried in settings.
4. **The Brain summary card (SEEN).** A purple gradient card with the business's name, four knowledge counts, and a 3D brain render. It turns an abstract knowledge base into a thing with a size the owner can watch grow.
5. **The integrations grid (SEEN).** Two-column cards, real product logos, one plain sentence about what the connection does, and a state pill in the corner. Connected and not connected are equally visible, so the grid doubles as a setup checklist.
6. **The Inbox to-do with counts (SEEN).** One screen, three groups: waiting work counted in bold ("36 email responses drafted") with the responsible employee named underneath in grey, then an Ideas section. Nothing about it looks like an admin console; it looks like a message inbox.
7. **The workspace switcher (SEEN).** A simple list: logo tile, name, "Shared · 4 people", a gear on the current one, an add row. Switching businesses is presented as switching conversations.
8. **Outcome stacks (SEEN).** Scheduled and published work shown as overlapping cards with platform logos, a state word, and a time ("Published, 2h ago"). History is presented as proof of work, not as a log file.

### Phone and desktop

**SEEN (screenshots and listings)**: one product, two surfaces. The desktop web app (app.sintra.ai) and the phone app run the same employees and the same Brain; the sync panel shows the phone in front and the desktop behind, same employee on both. The phone is where approvals and quick checks happen; the desktop tab in the browser window is titled "Sintra Helpers", suggesting the helper roster is the desktop home. Voice conversations exist only on the phone.


## 10. The mapping: Sintra on one side, My Work Pal on the other

Where My Work Pal stands, from the decisions record (Nov 29) and the wiring audit (Nov 30), so the mapping is honest: the Paper theme is the product default; the app home is the morning call on paper with **one** approval queue under one name; nothing leaves the business without the owner's yes; approvals on the phone are guarded by a read-back gate and a PIN for critical items; the foundation is the cloned Chief of Staff system with its 26 skills; the wiring between the app, the hub, and the worker is the current work, ahead of the mobile app. Sintra is the reference for presentation. The wiring audit is the reminder that presentation is the part they finished and we have not.

### Borrow: patterns to take into the app version as they are

| Sintra pattern | My Work Pal screen | How it lands |
|---|---|---|
| Helper picker carousel: avatar, name, role, chosen one in colour | The app's team view of the jobs WorkPal runs | WorkPal speaks with one voice, but the work underneath has roles: inbox, calendar, bookkeeper, pipeline, deadlines, documents. Present those jobs as a scrollable team row with plain role names, so the owner picks a job the way Sintra owners pick a person. The assistant stays the single voice on the call; the carousel is how the app shows who did the work |
| Action card pinned to the chat thread, with state and one button | App home and the thread view | Our approval card already leads the home. Borrow the placement inside conversation: when the morning call produces a draft, the card sits in that conversation in the app, with the same state words, so the call and the app tell one story |
| Integrations grid: logo, one plain sentence, Connected or Not connected pill | Connected Apps | Our catalog badges (Sample, In pilot, In the works, Planned) describe build state, which owners should not have to decode. When the wiring lands, each card also needs Sintra's plain connection state and one sentence on what the connection lets WorkPal do, in their style: connect QuickBooks and the bookkeeper starts reading invoices |
| Brain summary card with four counts | The knowledge or workspace screen the app does not have yet | Show what WorkPal knows as counts an owner can watch grow: files, notes, rules, webpages. Our version can go one better (see below), but the card itself, a named brain with a size, is the right shape |
| Inbox to-do with bold counts and the employee named underneath | The approval queue when more than one job is waiting | Our home leads with the one thing. When several items wait, group them Sintra's way: the count in bold, the job that produced it in grey underneath. Same information, calmer order |
| "Train Helpers" as a pill button on the employee's own screen | Customize, and the call itself | Teaching sits on the employee's screen in Sintra, not in settings. Our owner teaches by talking: "from now on, always send invoices on Fridays" becomes a saved rule. Put a Teach action where the owner already is, in the app and on the call, and show the rules list in plain words |
| Outcome stacks: Scheduled, Published, with times | Activity in the app | Our audit log is complete and unreadable to an owner. Present finished work as Sintra does, as a short stack of proof cards: what was sent, what was booked, when. The log stays underneath for anyone who needs it |
| Workspace switcher list: tile, name, "Shared · 4 people", add row | Business switching (the registry already holds many businesses) | Fits the Team plan and owners with more than one business. The switcher reads as switching conversations, which matches how owners already think about separate businesses |
| One ask box, system routes the work (Team chat) | The app ask bar and the in-app call | Sintra routes a request to the right specialist behind one chat box. Our assistant already routes to its skills the same way. Keep the owner's side that simple: one place to ask, on screen or by voice |

### Do better: where our model is stronger and the app should show it

1. **Approval with a read-back and a PIN, against a tap.** Sintra's approval is one tap on a card, the same tap for a social post and for an email to a client, and their help centre documents scheduled tasks that run with no approval at all. Ours separates the risks: a yes on the phone counts only after the draft is read back in full, critical approvals need the six-digit PIN, every approval is signed and lands in an audit log, and nothing in the system sends on a schedule without the owner's yes. The app should make this visible as a feature, in plain words: "WorkPal reads it back before anything sends. Big things ask for your PIN." Sintra cannot copy this onto their screens without rebuilding their model.
2. **Approvals that move real work.** Reviewers on both sides describe Sintra's helpers as drafting first and executing thinly. Our foundation executes through the guarded queue: the send, the calendar change, the invoice action happen only through a signed approval, and the wiring audit's item 3 closes that loop on the real queue. When the app is wired, an approval in the app settles the same record the phone sees. One queue, two doors, no simulation left.
3. **A brain the owner can open.** Brain AI is a closed store inside a closed product, and Sintra offers no public API at all. Our knowledge lives in the owner's own workspace as plain files a person can read, and the whole system is open source end to end. The knowledge screen should say so: these are your files, in your workspace, and here is what WorkPal learned from them. That is a trust claim Sintra structurally cannot make.
4. **Calm, not characters.** Sintra's design is built for energy: glossy 3D astronauts, pastel gradients, panels that shout one line at a time. Ibrahim's design law for My Work Pal is the opposite: calm and professional, nothing that looks AI coded, no clutter, owners who are often older and must never feel overwhelmed. Borrow Sintra's clarity, one idea per screen, plain state words, big tap targets. Do not borrow the mascots or the noise. A WorkPal screen should feel like the Paper homepage, not like a toy aisle.
5. **Plan state in plain sight.** Sintra meters work in credits, and reviewers name credits running dry without warning as a top complaint. Our decisions already put a Plan row in Settings and written cost limits on the free plan. The app should show the plan and what it covers as plainly as Sintra shows a Connected pill.

### Not applicable: where the call layer changes the question

1. **The helper carousel as the home screen.** Sintra's home is a team you pick from, because chat is all they have. Our home is already decided: the morning call on paper, the one thing first, the brief second. The call is the picker. An owner who wants Milli taps a card; an owner who wants WorkPal answers the phone.
2. **Voice conversations (beta) in the app.** Sintra's only voice is talking to the assistant inside their app. We have that path too, the in-app call, and it is the smaller of our two. The larger one has no Sintra equivalent at all, so there is nothing to borrow: a real phone number for the business, inbound calls answered, the outbound morning brief, urgent calls, a follow-up call when the owner misses the first one, voicemail when nobody picks up, quiet hours at night.
3. **The "automate while you sleep" social stack as the automation story.** Sintra's automation face is scheduled posts and their outcome cards. Our scheduler is call-first: the morning call, the follow-up rules, the urgent limit. Scheduled background jobs exist in the foundation, but the owner-facing automation surface is the call rules screen, not a post calendar. The outcome-stack presentation is borrowed above; the content of the stack is ours: calls made, items settled, follow-ups cancelled because the owner handled them in the app.
4. **"Needs action" as the whole control model.** Covered in "do better": their card is a component worth copying visually and a model worth beating visibly.

### What the phone-call layer gives us that Sintra does not have

Stated once, plainly, because it is the reason this teardown ends here:

- A real phone number for the business, one per business, that clients can call and that WorkPal can call out from. Sintra has no number, for any employee, at any price found in these sources.
- An assistant that reaches the owner. Sintra waits inside an app for the owner to open it. WorkPal rings the owner's mobile with the morning brief, batches what needs them into one short call, and calls again later only if the item is still open.
- Approvals with no screen at all. Read-back, a spoken yes, a keypad PIN. An owner driving, cooking, or working with their hands can clear the queue. Sintra's queue needs eyes and a tap.
- A channel clients already trust. Sintra's own help centre, as quoted by reviewers, says its employees cannot interact directly with external clients by phone. A small business runs on its phone line. Ours answers it.

## 11. What could not be verified

- **Everything behind the paywall.** The live app's real screens beyond the store preview panels, the marketplace in use, Team chat in use, and whether approval cards behave exactly as the help centre describes. Nobody paid, signed up, or went past any paywall for this teardown.
- **Execution depth.** Sintra's help centre describes sending and publishing with approval; two competitor reviews say the helpers mostly draft. Both cannot be fully right, and there was no hands-on test to settle it.
- **Voice conversations (beta).** Both store listings mention it; no public source found describes what it does beyond talking to the assistant in the app. It is treated here as in-app talk only, which is all the evidence supports.
- **Workspace and profile counts.** Sintra's homepage says unlimited profiles; a review of Sintra's own material says up to five. Unsettled.
- **The 1,000+ integrations figure.** The 28 native connections come from Sintra's own agents page. The larger number is Sintra's claim for a catalogue that third parties attribute to Composio; the individual connections were not verified one by one.
- **Helper colours for the full roster.** Colours were seen in the screenshots for Cassie, Soshie, Vizzy, Emmie, Scouty, Milli, and Buddy. The remaining helpers' colours were not in the screenshots provided and are not guessed here.
- **Ratings and user counts.** The App Store header in the screenshots shows 4.6 stars and 2.8K ratings; Sintra's pages claim figures such as 40,000+ business owners and 100M+ prompts. Store figures are marked SEEN; Sintra's own figures are CLAIMED and were not audited.
