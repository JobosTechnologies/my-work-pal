# Google app verification: runbook (WP84j)

For RoseDen and the owner. Until this is done, outside owners who connect
Google see an "unverified app" screen, and Google stops new sign-ins after
**100 new users** in total. Our own sign-in needs it before WorkPal opens to
the public. (Composio-held connections use Composio's app, not ours.)

**Plainly, for launch:** until Google approves, a public launch on WorkPal's
own Google sign-in is capped at 100 Google owners, for good, and the pilot
and test accounts count. Microsoft sign-ins and Composio-held Google
connections aren't affected by this cap (RoseDen confirms Composio's Google
app is verified for these scopes).

Verification started on 2026-12-04 (PARITY-PLAN, "Self-serve sign-up"): the
homepage and privacy policy live on `myworkpal.jobos.us`, and jobos.us is the
verified authorised domain. This runbook is the rest of the packet.

Checked against Google's pages on 2026-12-15 (sources at the end). Google
changes these rules; re-check the Cloud Console before submitting.

## Why we need it

WorkPal's Google sign-in asks for scopes Google classes as **restricted**:
`gmail.readonly` (the brief reads the inbox), `gmail.compose` (drafts)
and `drive`. Restricted scopes need restricted-scope
verification, and because WorkPal reads that data on its own servers, a
yearly **security assessment** (CASA) by a Google-approved assessor.

This was true before WP84h: the brief's inbox read alone needs it.

## What we ask for, and why

The scope list lives in `shared/scripts/google_oauth.py` (and the same list
in `voice/mwp_voice/workspace_provision.py`). Google wants each one
justified, and asks why a narrower scope isn't enough.

| Scope | Class | What WorkPal does with it |
|---|---|---|
| `gmail.readonly` | restricted | Reads the inbox to build the morning brief and answer "what needs me" on a call. |
| `gmail.compose` | restricted | Makes drafts the owner approves, in the owner's own Drafts. |
| `gmail.send` | sensitive | Sends an email only after the owner's yes (and PIN where set). |
| `calendar.readonly`, `calendar.events` | sensitive | Reads the day for the brief; creates invites the owner approves. |
| `drive` | restricted | Finds and reads files the brief and calls refer to; files documents, creates folders, shares, trashes and restores files, each only after the owner's yes. |
| `contacts.readonly` | sensitive | Reads the owner's contacts to fill in who people are in the business's company list and notes. |
| `spreadsheets.readonly`, `spreadsheets` | sensitive | Reads the owner's sheets; adds rows only after the owner's yes. |

Before submitting, check each class in the Console's Data Access page, which
groups the scopes into sensitive and restricted.

**Drive scope (product call made 2026-12-15, built in WP84k):** keep `drive`
and stop asking for `drive.readonly`, which `drive` already covers. WorkPal
no longer asks for it, and drops it from older workspace configs that still
list it. Tokens already granted with it keep working. One change for owners: on
Google's consent screen an owner could once allow read-only Drive and
decline full Drive; now declining Drive turns off Drive reads too. Before recording the
video, remove `drive.readonly` from the Console's Data Access page too, so
the consent screen and the submission match the code. `drive.file` would lose
searching and acting on the owner's existing files; it's the fallback only if
Google turns `drive` down (with Google's file picker). None of this removes
the security assessment while `gmail.readonly` stays.

## Steps (owner or RoseDen, in this order)

0. **The web app on our own domain.** Production today answers on a
   Railway address we don't own, which can't be verified. RoseDen confirms
   `myworkpal.jobos.us` serves the web service, sets `MWP_PUBLIC_BASE_URL`
   to it, and moves the Google and Microsoft sign-in return addresses and
   the Stripe webhook to it. MetaMuse then re-tests sign-in, connect and a
   checkout. Also check whether the Google app is still in **Testing**: if
   so, its sign-ins expire every 7 days, and step 3 fixes that.
1. **Domains.** Verify the WorkPal domain in Google Search Console with an
   Owner or Editor account on the Cloud project. Google won't approve
   until this is done.
2. **Branding.** In the Console's OAuth branding page: app name, logo,
   support email, homepage, privacy policy, terms. Brand verification takes
   about 2-3 business days.
   - Homepage: the public landing page (it must work signed out and say
     what WorkPal does).
   - Privacy policy: `https://<domain>/privacy` (this WP adds that address;
     it opens the privacy page). It must be on the homepage's domain and
     carries the Limited Use statement.
   - Terms: `https://<domain>/terms`.
3. **Publishing status:** move the app from Testing to In production.
4. **Scope justifications:** paste the table above, one line per scope.
5. **Demo video**, on YouTube as Unlisted, recorded on `myworkpal.jobos.us`
   with #92 and this WP live. It must show:
   - the sign-in, with the app name on Google's consent screen and the
     client ID in the browser's address bar;
   - each restricted scope in use: the brief reading email, a draft made and
     approved, a Drive file restored after approval.
   Use a test Google account with made-up mail, never real customer data.
6. **Submit.** Google's Trust and Safety team reviews, then contacts us for
   the security assessment.
7. **Security assessment (CASA).** A Google-approved assessor tests the
   worker and web app (OWASP ASVS based). Google quotes 2-3 weeks for
   tier 2 and 4-6 weeks for tier 3, with assessor fees of about
   $500-$4,500, paid by us. It must be renewed at least every 12 months
   from the assessor's approval letter. Don't say "security assessed"
   anywhere until it passes.

## Before step 2: confirm these are true

The privacy page now says WorkPal follows Google's Limited Use rules and that
people at My Work Pal don't read Google data unless the owner asks, it's
needed for security, or the law requires it. Publishing that is a
commitment:
- support and RoseDen must not open an owner's mail or files to debug,
  without the owner's request;
- Google data is never used to train models or for ads (the page already
  says so);
- logs must not hold message bodies (WP52 keeps query strings out; worker
  logs hold counts and states, not content);
- each service named on the page (LiveKit, including the Gemma model it hosts, Anthropic, Cartesia, Composio); also confirm which model production actually runs (`MWP_LLM_MODEL` on the worker; blank means Gemma), whether LiveKit runs it itself or passes it to another company (then that company is named too), and make the page match before it goes public; switching to Claude means changing this line the same day
  is on terms that don't let it train on our data. If one isn't, change
  the page before publishing;
- the owner signs off on the "no one reads your Google data" line; nothing
  in the code enforces it, it's a working rule.

## Timeline and owners

| Step | Who | Target |
|---|---|---|
| Step 0: web app on `myworkpal.jobos.us`, Testing-mode check | RoseDen, then MetaMuse | 2027-01-08 |
| Drop `drive.readonly` (WP84k): built 2026-12-15; remove it from the Console's Data Access page | Claude; RoseDen for the Console | 2027-01-12 |
| Branding, video | RoseDen and the owner | 2027-01-15 |
| Submit for review | owner | 2027-01-22 |
| Security assessment booked and passed | RoseDen, with an assessor | target 2027-03-01, fallback 2027-04-15 |

The 2027-03-01 target is optimistic: Google's first review often takes
weeks before it asks for the assessment, and the assessment can need fixes.
Microsoft's equivalent (publisher verification) is tracked under WP69b.

Until approved, keep outside Google sign-ins under 100 (the pilot and test
accounts count).

## Sources

- Restricted scope verification: https://developers.google.com/identity/protocols/oauth2/production-readiness/restricted-scope-verification
- Security assessment: https://support.google.com/cloud/answer/13465431
- Restricted scopes list: https://support.google.com/cloud/answer/13464325
- Gmail scopes: https://developers.google.com/workspace/gmail/api/auth/scopes
- Unverified apps and the 100-user cap: https://support.google.com/cloud/answer/7454865
- User Data Policy (Limited Use): https://developers.google.com/terms/api-services-user-data-policy
