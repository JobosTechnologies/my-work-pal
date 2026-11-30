# Web accounts and sign-in (WP28)

Audit item 8 (docs/wiring-audit-2026-11-30.md): the web service stops
being a static file server with decorative buttons and gains real
accounts. Code: `web_auth.py` (the flow and the store) wired into
`serve_web.py` (the routes). Standard library only.

## Routes

| Route | What it does |
| --- | --- |
| `GET /auth/google/start` | 302 to Google's authorize URL, with a random single-use `state` (10-minute life, kept server-side). 503 when Google sign-in is not configured. |
| `GET /auth/microsoft/start` | Same, for Microsoft. |
| `GET /auth/google/callback` | Verifies `state`, exchanges the code, reads the profile, finds-or-creates the owner, sets the session cookie, 302 to `/app/`. |
| `GET /auth/microsoft/callback` | Same, for Microsoft (profile from Microsoft Graph `/me`). |
| `GET /api/me` | The signed-in owner's `email`, `name`, `provider`, `business_id`, `business_name`, `plan` as JSON; 401 when there is no valid session. |
| `POST /auth/logout` | Clears the session cookie (`Max-Age=0`). |
| `GET /api/wizard` | The signed-in owner's wizard state (WP29); 401 without a session. Never carries the PIN or its hash — only `pin_set`. |
| `PUT /api/wizard` | Merges one wizard update into the owner's business record (WP29); 401 without a session, 400 on a validation failure, in which case nothing is stored. |

Everything else is served exactly as before: the landing at `/`, the
app under `/app/`. The landing's Google and Microsoft buttons (signup
and login) point at the real start routes; the Apple button is
unchanged — no Apple app is registered, and nothing fakes it. The
email forms on those pages are still previews. The app asks `/api/me`
on load: with a session, the account chip shows the owner's name and
email; on 401 it keeps the pilot preview labeling.

## What a signup creates

Sign-in is find-or-create on (provider, provider subject id), so a
second login returns the same owner and the same business — never a
duplicate.

* An `owners` row: id (`own_…`), provider, provider subject, email,
  name, created_at.
* A `businesses` row: one JSON record in the worker registry's
  `BusinessRecord` shape (see `voice/mwp_voice/business_registry.py`)
  plus one extra field, **`plan`, default `"free"`**. The worker-side
  `BusinessRecord` gained the same `plan` field in WP29, so the
  worker reads it natively (records written before that load as
  `"free"`). The business name starts as a placeholder ("<owner
  name>'s business"); the setup wizard collects the real one
  (audit item 9, WP29 below).
* A workspace directory `<MWP_WORKSPACES_DIR>/<business_id>/` with a
  `company.yaml` seeded from `examples/company.yaml` with the business
  name filled in. The remaining values are the example defaults the
  wizard overwrites.

Note the two stores: this SQLite database is the web service's account
store. The worker's file registry is a separate store today; making
the wizard write through one path is audit item 9, not this one.

## The setup wizard (WP29)

Audit item 9: the landing wizard's six steps stop being page-local
state. Signed in, each step's Continue PUTs that step's fields to
`/api/wizard`, the wizard opens prefilled from `GET /api/wizard`, and
Finish PUTs everything — step 6 and its PIN included — before going
to `/app/`. Not signed in, the wizard behaves exactly as the preview
it was, and step 6 says plainly that signing in is what saves the
setup.

What a PUT accepts (all fields optional; unknown keys are ignored):

| Field | From | Rule |
| --- | --- | --- |
| `kind_of_work`, `jobs` | step 1 | `jobs` is a list of job names |
| `business_name`, `business_does`, `business_based` | step 2 (the name itself comes from the signup) | text |
| `email_provider`, `email_address` | step 3 | the mailbox the owner picked — recorded as a choice; connecting it stays the connector hub's job, and nothing here pretends otherwise |
| `plan` | step 5 | one of `free`, `workpal`, `team` |
| `number_choice` | step 5 | the number picked from the list, recorded as data — buying it from a carrier is audit item 10, not this one |
| `voice`, `assistant_name` | step 5 / the app | text |
| `owner_mobile`, `call_permission` | step 6 | when `call_permission` is true, the (merged) mobile must carry at least 7 digits |
| `pin` | step 6 | exactly 6 digits; see below |

Validation is all-or-nothing: one bad field fails the whole PUT with
a 400 and nothing is stored. The choices live in the business record
under `wizard`; the fields the worker's record shape already names
are mirrored onto it (`business_name`, `plan`, `assistant_name`,
`owner_phone` from `owner_mobile`, `number` from `number_choice`,
`pin_hash`). `wizard_complete` turns true when steps 2, 5 and 6 have
all landed. Each accepted PUT also rewrites the workspace
`company.yaml` from the record — the business name under `company:`,
plus the assistant name and voice when the file has an `assistant:`
section carrying those keys; every other line is preserved.

The PIN deserves its own paragraph. It is accepted only over the
authenticated PUT, hashed on arrival, and never stored, logged, or
echoed — responses carry `pin_set: true/false` and nothing more. The
hash is the worker's exact scheme (`voice/mwp_voice/pin_gate.py`:
PBKDF2-HMAC-SHA256, 200,000 iterations, 16-byte salt, stored as
`pbkdf2_sha256$200000$<salt hex>$<digest hex>`), so the hash the
wizard writes is the hash the worker's gate verifies on a call; the
WP29 tests judge web-written hashes with the worker's own verify.

Deliberately still preview: the step 6 "test call" button plays the
sample brief and is labelled that way on the page — a real test call
waits on the carrier work (audit item 10). Step 3's connect button
likewise connects nothing yet; the wizard records the choice.

## Sessions

Stateless: the `mwp_session` cookie carries the owner id and an expiry
(30 days), HMAC-SHA256 signed with `MWP_SESSION_SECRET`. Attributes:
`HttpOnly`, `SameSite=Lax`, `Path=/`, and `Secure` whenever
`MWP_PUBLIC_BASE_URL` is https. Logout clears the browser's cookie;
the token itself stays valid until it expires, which is the standard
stateless-cookie trade-off. If `MWP_SESSION_SECRET` is unset, an
ephemeral key is generated at boot: sign-in works, but every restart
signs everyone out. Production must set it.

## Environment the web service needs

| Variable | Required | Meaning |
| --- | --- | --- |
| `MWP_PUBLIC_BASE_URL` | yes | Public origin of the web service, no trailing slash. Redirect URIs are built from it. Production: `https://my-work-pal-web-production.up.railway.app` |
| `MWP_GOOGLE_OAUTH_CLIENT_SECRET` | yes, for Google | The Google client's secret. Never in code or git. |
| `MWP_MS_OAUTH_CLIENT_SECRET` | yes, for Microsoft | The Microsoft app's secret. Never in code or git. |
| `MWP_SESSION_SECRET` | yes, in production | Signs session cookies. Any long random string. |
| `MWP_ACCOUNTS_DB` | yes, on Railway | Path of the SQLite accounts database, on the persistent volume (below). Default: `accounts.db` in the working directory. |
| `MWP_WORKSPACES_DIR` | yes, on Railway | Root under which per-business workspaces are created, on the persistent volume. Default: `workspaces` in the working directory. |
| `MWP_GOOGLE_CLIENT_ID` | no | Overrides the registered Google client id (a public identifier; the registered app is the built-in default). |
| `MWP_MS_CLIENT_ID` | no | Overrides the registered Microsoft client id (public; default is the registered app). |
| `MWP_MS_TENANT` | no | Overrides the Microsoft tenant (default is the registered app's tenant). |

## Redirect URIs to register

These exact URIs must be on the apps' allow-lists, or the providers
refuse the flow:

* Google Cloud console (project `my-work-pal-prod`, the My Work Pal
  OAuth client) → Authorized redirect URIs:
  `https://my-work-pal-web-production.up.railway.app/auth/google/callback`
* Microsoft app registration ("My Work Pal") → Redirect URIs (Web):
  `https://my-work-pal-web-production.up.railway.app/auth/microsoft/callback`

## Railway changes before deploying WP28

The web service (`my-work-pal-web`) needs persistent storage, or every
redeploy wipes all accounts:

1. Attach a volume to the `my-work-pal-web` service, mounted at
   `/data`.
2. Set `MWP_ACCOUNTS_DB=/data/accounts.db` and
   `MWP_WORKSPACES_DIR=/data/workspaces`.
3. Set `MWP_PUBLIC_BASE_URL`, `MWP_GOOGLE_OAUTH_CLIENT_SECRET`,
   `MWP_MS_OAUTH_CLIENT_SECRET`, and `MWP_SESSION_SECRET` (values from
   the provider consoles and a fresh random string — set them in
   Railway, never in the repo).
4. Register the two redirect URIs above on the Google and Microsoft
   apps.
5. Deploy. The start command does not change (`python3 serve_web.py`).

Boot tolerates a fresh, empty volume: the database file, its tables,
and the workspaces root are created on startup if missing.
