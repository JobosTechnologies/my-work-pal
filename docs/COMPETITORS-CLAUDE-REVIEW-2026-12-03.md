# Claude Code's competitor review, 2026-12-03, with a reconciliation note

Source: a competitor analysis written by Claude Code on 2026-12-03 and
pasted into the main chat by Ibrahim the same day. It is preserved in
full below, unchanged: tables, sources, [unverified] marks and the
could-not-verify list all included.

Read it with one correction in mind. Claude analysed **Chief of
Staff**, the engine this product grew out of (it began as a Hermes
plugin), not **My Work Pal** as it ships. Where the two differ, the
product truth is `docs/STATUS-AND-WIRING.md`. The differences:

- **Composio is gone.** Claude credits M365 "via Composio" and names
  Composio Google/Microsoft as what is proven. WP1 (commit 7b2bb01)
  removed the Composio providers, on Ibrahim's own instruction.
  WorkPal's Microsoft 365 path is its own provider (WP36,
  refresh-token mode); its consent sitting has never been done, so
  M365 is built, not proven.
- **Hermes coupling is gone.** Approvals are not "signed under
  Hermes", and the shipped product does not run on Hermes, Claude
  Code or OpenClaw. Approvals run through WorkPal's own
  ApprovalGateway, shared by the phone call and the app (WP30), with
  read-back, keypad PIN and an audit record.
- **Voice is the first channel, not missing.** Claude lists "Mobile
  and voice: none" under where it is behind. True of the engine
  layer; false of the product. WorkPal is voice-first on LiveKit
  (agent `my-work-pal`, Cartesia voice): inbound calling is proven
  live, outbound is blocked at the Telnyx carrier, and there is no
  mobile app. Only the mobile half of that line holds.
- Prices below come from trackers and reviews, not vendor pages.
  Claude says so itself and marks weak claims [unverified]. Keep
  those marks when quoting anything from this document.

---

# Competitors

Where Chief of Staff sits in the field, where it is ahead, where it is behind, and which
claims it can make. Researched on 2026-12-03.

**How to read this.** Most prices come from third-party pricing trackers and reviews
dated June–November 2026, not from vendors' own pricing pages. Pricing changed a lot in
2026: Lindy, Fyxer, Shortwave, Attio and Howie all repriced. Check a price at its
source before quoting it anywhere public. **[unverified]** marks a claim backed by
only one weak source, or by sources that disagree.

For what Chief of Staff itself has built and proven, see
[`STATUS-AND-WIRING.md`](STATUS-AND-WIRING.md).

## The field in one table

✓ = yes · ~ = partial or configurable · ✗ = no

| Product | Entry price / user / month | Self-host | Where data lives | Approval before writes | Google | M365 | Open source |
|---|---|---|---|---|---|---|---|
| **Chief of Staff** | Free software; you pay for the model, host and paid data | ✓ | Local YAML/Markdown, or a private git repo | Every write: approval signed (under Hermes), claimed, audited | ✓ | ✓ via Composio (native Graph not live-verified) | Apache-2.0 |
| Lindy | $29.99 | ✗ | Vendor cloud | ~ per-action toggle, can be turned off | ✓ | ✓ | ✗ |
| Superhuman Mail / Go | $12–40 | ✗ | Vendor cloud | ~ drafts | ✓ | ✓ | ✗ |
| Fyxer | Free–$49 | ✗ | Vendor cloud | ~ drafts | ✓ | ✓ | ✗ |
| Shortwave | $30 | ✗ | Vendor cloud | ~ drafts | ✓ | ✗ | ✗ |
| Howie / Martin / alfred_ | ~$21–35 | ✗ | Vendor cloud | Acts on its own, or drafts | ✓ | ~ | ✗ |
| Gemini in Workspace | $14 (inside Workspace) | ✗ | Google cloud | ~ preview card; "confirm all" | ✓ | ✗ | ✗ |
| Microsoft 365 Copilot Business | $21 (on top of M365) | ✗ | M365 tenant | ~ | ✗ | ✓ | ✗ |
| ChatGPT connectors / agent | $20 | ✗ | OpenAI cloud | ~ per send; unclear for Pulse | ✓ | ✓ | ✗ |
| Claude connectors / Cowork | $20 (Pro) | ✗ | Anthropic cloud | ~ asks by default; Auto mode skips | ✓ | ~ | ✗ |
| OpenClaw | Free | ✓ | Local | ✗ acts on its own by default | ✓ via skills | ~ | MIT |
| Inbox Zero | Free self-hosted; ~$18–28 hosted | ✓ | Your server or the vendor's | ~ rules and drafts | ✓ | ✓ | AGPL |
| n8n AI agents | Free self-hosted | ✓ | Your server | ~ per-tool approval, which you set up | ✓ | ✓ | Fair-code |
| Attio / folk | $35 / $24 | ✗ | Vendor cloud | n/a (CRM) | ✓ sync | ~ | ✗ |
| Granola | Free–$14 | ✗ | Vendor cloud | n/a (read-only) | ✓ calendar | ✓ calendar | ✗ |

## By category

### 1. AI executive assistants (inbox and calendar)

- **Lindy**: a hosted agent builder.
  - Price: Plus $29.99, Pro $99.99 and Max $199.99, metered in credits.
  - Approval: replies land in Drafts. Actions that change things have an "Ask for
    Confirmation" toggle for each action, which the user can switch off. Inbox triage
    runs on its own.
  - Sources: [docs](https://docs.lindy.ai/testing/human-in-the-loop.md),
    [pricing](https://zapier.com/blog/lindy-pricing/)
- **Superhuman (Mail and Go)**: the former Grammarly, renamed in October 2025.
  - On 2026-11-19 it extended its Go assistant across Mail and Docs and launched 20+
    partner agents.
  - Auto Drafts writes a draft reply to every email that needs one. TechCrunch reported
    that many of them are sent without being edited.
  - Sources: [launch post](https://blog.superhuman.com/superhuman-expands-go-unveils-personal-ai-assistant),
    [TechCrunch](https://techcrunch.com/2026/07/14/superhumans-new-auto-draft-feature-almost-makes-me-like-ai-replies/)
- **Fyxer**: sorts the inbox, drafts replies in your voice, and takes meeting notes.
  - Price: repriced in September 2026. Free; Pro $37 (yearly) or $49 (monthly); Team
    $64/$99; Enterprise.
  - Approval: drafts wait in your mail client for you to send. I found no other
    documented approval policy **[unverified]**.
  - Source: [pricing](https://www.usecarly.com/blog/fyxer-ai-pricing/)
- **Shortwave**: an AI email client for Gmail.
  - Price: $30 / $45 / $120 per seat after a 2026-06-30 price rise.
  - Source: [price change](https://usagepricing.com/blueprint/activity/shortwave-2026-06-30-price-change)
- **Howie** (scheduling by email, with humans checking): acts on its own; pricing
  unclear **[unverified]**.
- **alfred_** (triage and a morning brief): $29.99.
- **Martin** (inbox, calendar and phone): ~$21–30 **[unverified]**.
- **Motion** and **Reclaim**: calendar planners. Reclaim was reportedly bought by
  Dropbox in 2024 **[unverified]**.
- **Pi (Inflection)**: a companion app with no email or calendar actions. Not a
  competitor.

### 2. Big-platform built-ins

These are the biggest threat: they come with a workspace the customer already pays
for.

- **Gemini in Workspace**: Business Standard costs $14 per user per month on an annual
  plan.
  - Since September 2026, sending an email or scheduling a meeting shows a preview card
    to review and confirm.
  - Consumer Gemini Agent is labelled experimental. It lets you confirm all tasks at
    once.
  - Google only.
  - Sources: [pricing](https://knowledge.workspace.google.com/admin/billing/ai-features-and-pricing-updates-for-google-workspace-business-editions),
    [update](https://workspaceupdates.googleblog.com/2026/09/create-content-schedule-events-and-coordinate-tasks-across-Workspace-regardless-of-what-app-you-are-in.html)
- **Microsoft 365 Copilot Business**: $21 per user per month ($18 on promotion until
  December 2026).
  - Copilot in Outlook, the prebuilt Researcher, Analyst and Facilitator agents, and
    custom agents built in Agent Builder or Copilot Studio.
  - Microsoft only.
  - Source: [pricing](https://www.microsoft.com/en-us/copilot/pricing/business)
- **ChatGPT**: Go $8, Plus $20, and Pro at $100 or $200.
  - Third-party guides say sending email through its Gmail and Outlook connectors
    needs approval for each email.
  - Whether Pulse also asks before sending is **[unverified]**.
- **Claude** (connectors and Cowork): since about August 2026 it can send, reply to and
  forward Gmail, create and delete Calendar events, and share, move or trash Drive
  files.
  - Outside Auto mode it asks before each write. In Auto mode it can act without asking
    unless an automated check flags the action. The support page notes that the check
    "can miss risky actions".
  - Team and Enterprise admins decide whether members may skip approvals.
  - Source: [support](https://support.claude.com/en/articles/10166901-use-google-workspace-connectors),
    fetched 2026-12-03.
  - Claude Code is also one of Chief of Staff's host platforms, so Claude both works
    with it and competes with it.

### 3. Open-source and self-hosted

- **OpenClaw** (formerly Clawdbot): a self-hosted personal agent with shell access,
  acting largely on its own. MIT licence.
  - Governance: its creator joined OpenAI in February 2026, and a nonprofit OpenClaw
    Foundation was announced in July 2026.
  - Security record:
    - CVE-2026-25253 (CVSS 8.8).
    - 341+ malicious skills found on ClawHub in early 2026.
    - OAuth tokens often kept in plain-text config files.
  - Chief of Staff runs on it, so OpenClaw is a host as well as an alternative.
  - Sources: [The New Stack](https://thenewstack.io/openclaw-foundation-nonprofit-status/),
    [Malwarebytes](https://www.malwarebytes.com/blog/news/2026/02/openclaw-what-is-it-and-can-you-use-it-safely)
- **Hermes Agent** (Nous Research): MIT licence, with a plugin catalog. Chief of
  Staff's main host. Other Hermes plugins are the nearest substitutes.
  - Source: [marketplace](https://hermes-agent.nousresearch.com/marketplace/by/nousresearch)
- **Inbox Zero**: an open-source AI email assistant you can self-host with Docker.
  Gmail and Outlook, email only.
  - Source: [GitHub](https://github.com/elie222/inbox-zero)
- **n8n AI agents**: can require approval before an agent uses a particular tool, and
  send that request through Slack, Gmail, Teams or chat.
  - The closest open-source match to the review queue, but it is a toolkit you build
    with, not a finished product.
  - Source: [docs](https://docs.n8n.io/advanced-ai/human-in-the-loop-tools)
- **Khoj**: a self-hosted "second brain" (AGPL). It overlaps only with the wiki. Its
  cloud service reportedly closed in April 2026 **[unverified]**.

### 4. Point tools Chief of Staff overlaps with

- **Attio** (CRM): Plus $35, Pro $79, up from $29 and $69 in mid-2026.
- **folk** (light CRM): Standard $24, Premium $48.
- **Granola** (meeting notes): free; Business $14; Enterprise $35. Supports MCP.
- **Bookkeeping AI**: Digits (from ~$65), Puzzle (free tier; ~$171 with human review),
  Pilot (~$169–2,000+ with accountants).
  - These are full accounting ledgers. Chief of Staff's `bookkeeper` only finds invoice
    candidates in email and tracks money owed to and by you. It is not in the same
    category.

## Where Chief of Staff is ahead

1. **Approval is built into the architecture, not a setting.** In every competitor
   that acts, approval is a default or a toggle that a user or an admin can turn off:
   Lindy's toggles, Claude's Auto mode, Gemini's "confirm all", OpenClaw's autonomy.
   Here each write is proposed, approved, claimed, executed and audited, and stuck
   actions are recovered. n8n comes closest, but you have to assemble it yourself.
2. **The data is the user's own files.** Pipeline, invoices, tasks and the wiki are
   plain YAML and Markdown on disk or in a private git repo. Of the self-hosted
   options, only OpenClaw and Inbox Zero keep data local, and neither does CRM or
   AR/AP.
3. **Breadth in one open-source bundle.** Briefing, triage, meeting prep, CRM, AR/AP,
   e-sign, wiki, SEO and competitor watch would otherwise take about five
   subscriptions (for example Fyxer + Attio + Granola + Digits + an SEO tool).
4. **No lock-in to one suite.** It works with Google or Microsoft 365, and runs on
   Hermes, Claude Code or OpenClaw. Gemini and Copilot each tie you to their own suite.
5. **Honesty is built in.** It records, for each action, whether it was proven against
   a live account, and it requires an approved budget before any paid data call. I
   found nothing equivalent elsewhere.
6. **A guarded layer over risky hosts.** Given OpenClaw's security record, a review
   queue in front of the agent's writes is a credible pitch, within the limits under
   "Claims to avoid".

## Where it is behind

- **UX**: no inbox client and no GUI; it works through a CLI and agent chat.
  Superhuman, Shortwave and Fyxer live inside the inbox.
- **Mobile and voice**: none. Gemini Live reads a daily brief aloud, and Cowork and
  Martin have mobile apps.
- **Onboarding**: needs Python, a virtual environment, provider credentials and an
  agent host. Linux or macOS in practice: Windows doesn't work today (see the status
  doc). Commercial tools take one OAuth click.
- **Integrations**: Google, M365, DocuSeal, Notion and Monid, against hundreds in
  Lindy and n8n.
- **Depth**: Attio beats it at CRM, Digits at bookkeeping, Granola at meetings.
- **Proactivity**: `daily` is read-only by design. Superhuman and Lindy act
  continuously.
- **Distribution and trust**: no brand, no SOC 2, no paid support. Claude and ChatGPT
  now send Gmail themselves, which makes the bare "agent with mail access" pitch weaker
  and leaves the approval and audit layer as the reason to choose this.

## Claims to make and claims to avoid

| Avoid | Say instead |
|---|---|
| "The only approval-gated AI assistant" | "Every write needs your approval, and every approval and execution is recorded." Under Hermes: "approvals are signed in the gateway, so the agent cannot approve its own proposals." Outside Hermes the approve command is a CLI the agent's shell could reach, so don't make the "cannot" claim there (see `SECURITY_MODEL.md`, same-user shell risk) |
| "Secure", "safe from prompt injection", "makes OpenClaw safe" | "Limits what an agent can change without you." It does not stop data leaving through reads or the host |
| "Your data never leaves your machine" | "Your records live in files you own." Email content still goes to the model provider and the connectors |
| "Replaces your bookkeeper" / "a full CRM" | "Finds invoice candidates and keeps a lightweight pipeline" |
| "Free" | "Free, open-source software. You pay for the model, the host and any paid data" |
| "Works with Google and Microsoft 365", without qualification | Name what is proven: Composio Microsoft 365 (19 actions live); Composio Google mail and Drive. Native Graph has never run against a real account (see the status doc) |
| A competitor price or feature with no date | Always date it. Prices churned throughout 2026 |

## Could not verify

- Vendor pricing pages. Every price above comes from trackers or reviews.
- Whether ChatGPT Pulse confirms before sending.
- Howie's and Martin's pricing.
- Fyxer's approval behaviour.
- Reclaim's acquisition by Dropbox.
- Khoj Cloud's shutdown.
- OpenClaw's GitHub star count.
- n8n's 2026 plans.
- Cowork's launch dates and the plans it's on.
- Whether Gemini Agent's Gmail actions are available on Workspace Business Standard.
