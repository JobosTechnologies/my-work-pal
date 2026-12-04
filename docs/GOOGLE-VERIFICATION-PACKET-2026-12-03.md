# Google OAuth verification packet — My Work Pal

Prepared 2026-12-03, the day Ibrahim said "start the verification now."
Domain decision (his): no new domain. The app homepage and privacy policy
live on **myworkpal.jobos.us**, a subdomain of jobos.us pointed at the web
service. jobos.us is the authorized domain to verify in Google Search
Console.

App: Google Cloud project **my-work-pal-prod**, OAuth client **My Work Pal
Web** (client ID 405208189499-3q9gbpc4idggq2eq8bmupncvkk3hk6md.apps.googleusercontent.com).
Consent screen publishing status: **Testing**, with named test users
(recorded in `docs/wp6-google-sitting.md`). Until verification completes,
sign-ups stay test-users-only.

Nothing in this packet was guessed. Anything not established from the repo
or a live check is marked TO CONFIRM.

---

## 1. What already exists (inventory, 2026-12-03)

**Homepage.** `ui/landing/index.html`, one page app served at the root of
the web service by `serve_web.py`. Title: "My Work Pal — Your business,
briefed by phone." It describes the product in plain sections: what
WorkPal does, the roles it can be hired for, connected apps, pricing, a
demo, and an FAQ. The footer names the owner ("© 2026 JobOS Labs. My Work
Pal is built by JobOS Labs"), links a contact address
(hello@myworkpal.com), the Privacy Policy, and the Terms of Service.

**Privacy policy.** Exists, as a hash route inside the landing page
(`#/privacy`). Full current text, quoted:

> Privacy Policy. My Work Pal is in pilot. This is how we handle your
> information today, in plain words. Your data stays yours: The email,
> calendar and business information you connect belong to you and your
> business. Connecting them lets WorkPal do its work. It does not make
> them ours. Stored per business: Each business's information is stored
> separately, in that business's own workspace, so one business never
> sees another's. Never sold, never shared: We do not sell your
> information, and we do not share it with advertisers or data brokers.
> Never used to train models: Your business information is not used to
> train AI models. Nothing leaves without your yes: WorkPal drafts
> messages and documents for you. Nothing is sent from your accounts
> until you approve it. Delete anytime: You can ask us to delete your
> information at any time, and we will remove it. Email
> hello@myworkpal.com and we will take care of it.

**Terms of service.** Exists, also a hash route (`#/terms`). Short pilot
terms: pilot service, the approval rule, accounts, pricing, cancel
anytime, open source note.

**Consent screen facts recorded in the repo.** Project and client both
named "My Work Pal"; publishing status Testing; test users added at the
WP6 sitting. The app name exactly as it appears on the consent screen,
the support email on the consent screen, and whether a logo is uploaded:
**TO CONFIRM** in the console at the sitting. No logo file exists
anywhere in the repo, and the landing page has no favicon, so the
working assumption is no logo is uploaded yet.

**Scopes.** Two different requests exist in the code, and they are not
the same thing:

- Web sign-in (`web_auth.py`): `openid email profile`. Identity only.
  Non-sensitive.
- Workspace connection (`shared/scripts/google_oauth.py`,
  `REQUIRED_SCOPES`): the consent a business runs to connect its Gmail,
  Calendar, Drive, Contacts and Sheets. Ten scopes, listed in section 3.
  This is the set verification will judge.

The pilot's own Google token is recorded with **15 granted scopes**
(`docs/STATUS-AND-WIRING.md` §2.4: "the WP33 10-scope set plus bundled").
The exact extra five are not enumerated anywhere in the repo:
**TO CONFIRM** from the token itself before the verification form is
filed, so the form and the token agree.

---

## 2. The checklist, in order

### RoseDen can do (no console, no Ibrahim sitting)

1. ~~Add the custom domain myworkpal.jobos.us to the web service.~~
   DONE 2026-12-03 (section 6 has the DNS records it produced).
2. Write this packet. DONE.
3. Serve the privacy policy at a plain path (for example `/privacy`) on
   the web service, not only as a hash route, once Claude's updated copy
   exists. Small engineering change, no console needed. The copy itself
   is Claude's lane (website copy); the gap list is section 5.
4. Prepare the demo account and walkthrough notes Google's reviewers
   will ask for: a test business they can sign into, with the connected
   Google account already consented, so a reviewer can see each scope in
   use.
5. Draft the verification form answers from section 3 so the sitting is
   paste-and-check, not compose-on-the-spot.
6. After DNS resolves: confirm https://myworkpal.jobos.us/ serves the
   landing page and the certificate is issued, and re-run the live
   checks on the app under the new domain.

### Ibrahim console sitting (one sitting, Google Cloud Console + Search Console)

1. Create the two DNS records in section 6 at jobos.us's DNS host
   (which host that is: TO CONFIRM; labs.jobos.us already resolves, so
   the host exists and he has used it).
2. Verify jobos.us in Google Search Console (domain property, DNS TXT
   method is the usual route).
3. OAuth consent screen: confirm the app name reads "My Work Pal",
   the support email is a monitored jobos.us or myworkpal.com address
   (hello@myworkpal.com only counts once its mail setup exists; it has
   no MX records today), the homepage URL is
   https://myworkpal.jobos.us/, the privacy policy URL is the plain
   path from RoseDen item 3, and jobos.us is listed under Authorized
   domains.
4. Upload the app logo if one is ready (requirements in section 7; a
   logo triggers branding verification, so this can also be deferred
   until after scope verification: TO DECIDE at the sitting).
5. Confirm the scopes listed in the console match section 3 exactly,
   and submit for verification with the justifications from section 3.
6. Answer Google's follow-up questions as they arrive (they come by
   email to the consent screen's contact address; that inbox must be
   watched for the whole review).

### Google's clock (nobody can shorten these)

1. Branding verification (name, logo, domains): days to a few weeks.
2. Sensitive scope verification: runs with branding, weeks is normal.
3. Restricted scope security assessment (CASA, section 4): the long
   pole. Assessor scheduling plus remediation rounds put this at
   several weeks to a few months, and it renews every year.
4. While all of this runs, the app stays in Testing or unverified
   status: the "Google hasn't verified this app" warning shows, and
   only named test users can connect. Launch stays test-users-only
   until this finishes.

---

## 3. The scopes, and what we tell Google each one is for

Classification is Google's own tiering (sensitive scopes need
verification; restricted scopes need verification plus the security
assessment in section 4).

| # | Scope | Tier | Shipped feature it serves |
|---|-------|------|---------------------------|
| 1 | gmail.readonly | **Restricted** | Morning brief, inbox triage, deadline tracking |
| 2 | gmail.compose | **Restricted** | Draft replies and chase drafts, held for approval |
| 3 | gmail.send | **Restricted** | Sending an email the owner has approved |
| 4 | calendar.readonly | Sensitive | Reading the day's meetings for the brief |
| 5 | calendar.events | Sensitive | Creating a calendar invite the owner has approved |
| 6 | drive.readonly | **Restricted** | Finding and reading a file the owner asks about |
| 7 | drive | **Restricted** | Creating a Google Doc for the owner (upload-and-convert path) |
| 8 | contacts.readonly | Sensitive | Looking up a person the owner names |
| 9 | spreadsheets.readonly | Sensitive | Reading values from a sheet the owner points at |
| 10 | spreadsheets | Sensitive | Appending rows to a sheet, as an approved write |

Justification drafts, one per scope, in the plain words the form wants:

1. **gmail.readonly** — "My Work Pal reads the owner's business email
   to prepare a short morning brief: what arrived, what needs a reply,
   and any dates or amounts that matter. It also sorts new mail into
   categories the owner can see. Reading is the product's main job;
   without it there is no brief." (Proven live on the pilot.)
2. **gmail.compose** — "When mail needs an answer, My Work Pal writes a
   draft reply and holds it in the owner's review queue. The draft is
   not sent unless the owner approves it." (Drafting ships with the
   inbox tools; sends are gated, see next scope.)
3. **gmail.send** — "My Work Pal sends an email only after the owner
   has approved that exact message in the app or by phone with their
   PIN. The send is the last step of the approval flow, and every send
   is written to an audit log the owner can read." (Proven live on the
   pilot; this is the one executable email action.)
4. **calendar.readonly** — "The morning brief names the day's meetings
   with their times, and checks tomorrow for anything the owner should
   prepare for. That needs read access to the calendar." (Proven live
   on the pilot.)
5. **calendar.events** — "When the owner approves it, My Work Pal books
   a meeting and sends the invite. The owner hears or reads back the
   title, time and guests before saying yes, and nothing is booked
   without that yes." (WP60, shipped and deployed; live proof with the
   owner is scheduled.)
6. **drive.readonly** — "The owner can ask My Work Pal about a file in
   their Drive, for example the amount on an invoice or the date in a
   document. WorkPal finds the file and reads it to answer." (WP33,
   built and wired; live proof is WP72 in the parity plan.)
7. **drive** — "Creating a Google Doc for the owner goes through
   Drive's upload-and-convert path, which needs the full Drive scope.
   A document is created only as an action the owner approved first,
   and the write is queued behind the same approval gate as email."
   (WP33, built and wired; live proof is WP72.)
8. **contacts.readonly** — "When the owner names a person, My Work Pal
   looks up that contact's details so a draft or an invite carries the
   right address. Contacts are read, never changed, under this scope."
   (WP33, built and wired.)
9. **spreadsheets.readonly** — "The owner can point My Work Pal at a
   sheet, for example a list of invoices, and have the values read back
   or used in the brief." (WP33, built and wired; live proof is WP72.)
10. **spreadsheets** — "Appending a row to the owner's sheet, for
    example logging a new invoice, is a write. It is queued and runs
    only after the owner approves it, like every write in the product."
    (WP33, built and wired; the append is a queued MEDIUM-risk write.)

Note for the form: the provider code also accepts broader alternate
scopes for a few tools (`gmail.modify`, full `calendar`, full
`contacts`, `documents`, `documents.readonly`) if a token already
carries them. The consent flow never asks for them. If Google asks what
the app requests, the honest answer is the ten above plus the three
identity scopes at sign-in.

---

## 4. The restricted-scope reality

Five of the ten scopes are restricted: all three Gmail scopes and both
Drive scopes. Restricted scopes trigger a **security assessment**
(CASA: Cloud Application Security Assessment) by a Google-approved
assessor, on top of ordinary verification. Facts of that process:

- It is paid. Google does not set the price; the assessor does, and it
  is real money for a small company. The exact current price is
  TO CONFIRM with assessors when we get quotes.
- It takes weeks to months, and it **renews every 12 months**. Let it
  lapse and the restricted scopes stop working for new grants.
- The parity plan already says this plainly (docs/PARITY-PLAN-2026-12.md):
  "Self-serve sign-up for any business that uses Gmail cannot launch
  until Google verifies the app (restricted scopes: a security
  assessment that takes weeks)."

**Could a narrower scope set avoid it?** Partly, and the trade is bad:

- Drive could drop to `drive.file` (sensitive, no assessment). But
  `drive.file` only reaches files the app itself created or files the
  owner picks one at a time. Drive search across the owner's existing
  files, the feature WP33 shipped and WP72 will prove, would stop
  working. Invoices and documents the owner already has would be out
  of reach.
- Gmail cannot be narrowed the same way. `gmail.metadata` (sensitive)
  returns headers only: no message body, no content search. The brief
  and triage read bodies. And sending has no sensitive-tier scope at
  all: `gmail.send` is restricted, full stop. Any version of WorkPal
  that sends the owner's approved email carries at least one
  restricted scope, so the assessment cannot be avoided while email
  sending exists in the product.

Conclusion: trimming Drive would shrink the assessment's surface a
little and cost a shipped feature. The assessment itself is unavoidable
for the product as designed. Budget for it as a yearly cost of the
Gmail and Drive features.

---

## 5. Privacy policy gap list

What Google requires of the policy, point by point, against the current
page (quoted in section 1). The copy fix is Claude's lane; this is the
checklist his copy has to satisfy.

| Requirement (Google) | Current page | Gap |
|---|---|---|
| Policy is reachable at a public URL on the verified domain, linked from the homepage | Linked in the footer, but only as a hash route (`#/privacy`) inside the app page | Serve it at a plain path on myworkpal.jobos.us (RoseDen item 3). A hash fragment is not a URL a reviewer can open directly |
| Policy names the app and the developer consistently with the consent screen | Says "My Work Pal" and "JobOS Labs" | Matches, as long as the console names match (TO CONFIRM at the sitting) |
| Policy states the app uses Google APIs and complies with the Google API Services User Data Policy | No mention of Google at all | Missing entirely. Must be added |
| **Limited Use disclosure**: the policy must state that use and transfer of information received from Google APIs adheres to the Google API Services User Data Policy, including the Limited Use requirements | Absent | Missing entirely. This sentence is effectively mandatory wording for restricted scopes |
| Policy describes what Google user data is accessed, per service | Says "email, calendar and business information you connect" in one line | Too thin. Needs a plain list: email messages, calendar events, Drive files, contacts, spreadsheets, and what each is used for (section 3 is the source text) |
| Policy describes how data is used, and states it is not used for advertising and not sold | Says never sold, never shared with advertisers or data brokers, never used to train models | Mostly covered. The training line is confirmed accurate for the voice path by LiveKit's terms (checked 2026-12-03); keep it only for what is actually true |
| Policy describes sharing: who else receives the data (processors) | Says "we do not share it" | Incomplete. The product runs on named processors (Railway hosting, LiveKit and its inference providers for voice, the connector hub). Honest copy lists the categories of processor without promising zero sharing |
| Policy describes retention and deletion | "Delete anytime... email us and we will take care of it" | Needs how long data is kept, and the deletion route stated as a commitment, not a favour |
| Policy describes security measures in general terms | Not mentioned | Add a short plain statement (encryption in transit, per-business storage separation is already claimed and is true) |
| Contact route for privacy questions | hello@myworkpal.com | The address has no MX records today, so mail to it cannot arrive. Either complete its mail setup or use a jobos.us address that receives mail |

The terms page has no Google-specific requirements, but the same
plain-path treatment is worth doing while the privacy page is moved.

---

## 6. Domain wiring: done, and the DNS records now needed

DONE 2026-12-03: the custom domain **myworkpal.jobos.us** was added to
the Railway service **my-work-pal-web** (production). Railway confirms
it registered (domain ID ea5a74b5-c459-476d-9922-f78577beba27, sync
ACTIVE, certificate status: validating ownership). The existing
my-work-pal-web-production.up.railway.app domain is untouched and still
serves the app.

Railway issued these two records. They must be created at jobos.us's
DNS host (Ibrahim's step; RoseDen does not hold that DNS):

| Type | Name | Value |
|------|------|-------|
| CNAME | `myworkpal` | `4q4tmdfy.up.railway.app` |
| TXT | `_railway-verify.myworkpal` | `railway-verify=ea189ac020ee666317f77c872f7030b58932c6a7981ffdf6dc4ff91c03a2a67a` |

Until both exist, the domain will not resolve to the service and the
certificate will not issue. After they exist, propagation can take up
to 72 hours; Railway checks on its own and the status flips without
further action here.

Note: the web service still uses the railway.app address as its public
base URL (`MWP_PUBLIC_BASE_URL`). The sign-in callbacks keep working on
that address. Switching the public base URL to myworkpal.jobos.us is a
separate, deliberate change for later; verification only needs the
homepage and privacy policy reachable on the authorized domain, which
the records above achieve.

---

## 7. Homepage and branding

**Homepage requirements vs the current landing page:**

| Requirement | Current state |
|---|---|
| Homepage on the verified domain (jobos.us subdomain counts) | Will be true once section 6 DNS lands |
| Homepage explains what the app does | Yes: product sections, roles, demo |
| Homepage shows the app's name as on the consent screen | Title and headings say "My Work Pal" (TO CONFIRM the console name matches) |
| Homepage links the privacy policy | Yes, footer link (hash route today; plain path is RoseDen item 3) |
| Homepage is public, no sign-in wall | Yes |
| Homepage is not a parked or placeholder page | Yes, it is the real product page |

**Branding items:**

- **Logo.** Google's verification wants a logo file of at least
  120x120 pixels, square, PNG or JPG, under 1 MB, matching the logo
  shown on the product itself. **No logo file exists in the repo**
  and the landing page has no favicon. A logo has to be produced and
  then used in both places (console and site) so they match. Uploading
  a logo triggers branding verification of its own; the team can also
  submit scope verification first and add the logo after. TO DECIDE at
  the sitting.
- **App name consistency.** "My Work Pal" appears as the page title,
  the consent-facing product name, and the client name in the console.
  One spelling everywhere, including the capitalisation, or branding
  review stalls.
- **Support and contact emails.** The consent screen's support email
  and the policy's contact address should be the same address, and it
  must actually receive mail (see the hello@myworkpal.com note in
  section 5).

---

## 8. What remains, in one view

**RoseDen:** privacy page at a plain path once Claude's copy lands;
reviewer demo account and walkthrough; form answers pre-drafted from
section 3; post-DNS live checks.

**Ibrahim, one sitting:** the two DNS records; Search Console domain
verification; consent screen names, emails, homepage and privacy URLs;
scope list confirmed against section 3; submit; watch the contact inbox
afterwards. Plus two decisions: the logo (now or after), and confirming
the pilot token's exact 15 scopes before filing.

**Google:** branding review, sensitive scope review, and the CASA
security assessment for the five restricted scopes, renewed yearly.
Weeks to months, outside anyone's control here. Test users only until
it lands.
