# WP66a — Hub check: can WorkPal plug into our Activepieces hub, and how

Date: 2026-12-03. Scope: read-only. No logins, no credentials handled,
nothing changed on the hub, in Railway, or in Google Cloud. Every claim
below comes from the hub's own public responses, Activepieces' own
documentation, or this repo's earlier notes, each cited where it is used.

## Short answer

Yes, WorkPal can plug into the hub, through the hub's per-project MCP
server, which is live on our instance today and included in the Community
Edition we run. QuickBooks and the CRM do not need direct connects for
capability reasons: their pieces are already installed in the hub. What
the hub cannot do on Community Edition is the per-business Connect button
inside WorkPal's own UI (that is Activepieces' paid Embed/Enterprise
offering), and platform API keys for admin automation (Enterprise only).
Neither blocks the launch shape in the parity plan: reads through the
hub, writes behind WorkPal's approval, connections made operator-assisted
in the hub UI.

## What the hub is, verified live on 2026-12-03

- Address: https://connector-hub-production.up.railway.app, Railway
  service `connector-hub` in project JobOS Technologies.
- Up and healthy: `GET /api/v1/health` returns `{"status":"Healthy"}`;
  the login page loads.
- Version: **Activepieces 0.82.0, Community Edition**, read from the
  instance's own `GET /api/v1/flags` (`CURRENT_VERSION: "0.82.0"`,
  `EDITION: "ce"`). The same flags report `LATEST_VERSION: "0.95.0"`, so
  the instance is behind current. Upgrading is a separate decision (see
  the to-do list); nothing in this check depends on it.
- 764 pieces installed (`GET /api/v1/pieces`, public catalog metadata),
  including every Google piece (Gmail, Calendar, Drive, Docs, Sheets,
  Slides, Contacts, Forms, Tasks), `@activepieces/piece-quickbooks` and
  `piece-quickbooks-sandbox`, `@activepieces/piece-hubspot`,
  `@activepieces/piece-salesforce`, Zoho CRM, Slack, and the Microsoft
  Outlook pieces. The apps the parity plan needs after launch are present.
- Flags worth knowing: `PIECES_SYNC_MODE: "OFFICIAL_AUTO"` (catalog stays
  current on its own), `EXECUTION_DATA_RETENTION_DAYS: 30`,
  `SMTP_CONFIGURED: false` (the hub cannot send email invites today).

## The integration routes, checked one by one

### 1. MCP server, per project — YES, live, this is the route

- Live on our instance: `GET /mcp` answers "Use POST with Authorization:
  Bearer \<token\> for MCP requests", and a POST with a bad token returns
  401 "Invalid or expired access token". Auth is enforced; the endpoint
  is not open.
- OAuth is also present on this instance:
  `GET /.well-known/oauth-authorization-server` returns an issuer document
  naming `/authorize`, `/token`, and `/register` (dynamic client
  registration) endpoints, so an MCP client can also connect through the
  OAuth flow instead of a static token.
- Activepieces' docs confirm the model and the edition: "Every
  Activepieces project can act as an MCP server, a place an AI can
  connect to in order to run that project's flows"
  (docs: Embeddable MCP, activepieces.mintlify.dev/docs/embedding/embeddable-mcp),
  and the MCP server overview describes per-project servers whose tools
  cover flows, runs, tables, connections and pieces, with credentials
  never returned by any tool (activepieces.mintlify.dev/docs/mcp/overview).
  Independent edition tracking agrees the per-project MCP server is "in
  every edition, with no plan flag" (opentools.live/project/activepieces).
- How WorkPal uses it: enable the MCP server on the "JobOS Pilot"
  project (Project Settings, MCP Server), take the project's MCP token,
  and store it on the worker as `MWP_ACTIVEPIECES_MCP_TOKEN` (the env
  name the WP5 design already reserved, see
  `docs/activepieces-integration.md`). WorkPal connects as an MCP client
  scoped to that one project, sees the connected pieces' actions as
  tools, and runs every write through the existing ApprovalGateway, the
  same door as email and calendar today. A flow that starts with the MCP
  trigger also becomes a callable tool, which is how a fixed, pre-approved
  operation (for example "create this invoice") can be exposed as one
  named tool instead of raw piece actions.

### 2. Per-flow webhook URLs — YES, Community Edition core

A published flow with a Webhook trigger is callable over HTTP at
`<hub>/api/v1/webhooks/<flowId>` (the base is confirmed in the instance's
own flags, `WEBHOOK_URL_PREFIX`), with a synchronous variant that waits
for the run and returns its output. No credential beyond the unguessable
flow URL. Useful for deterministic, pre-built operations; the MCP route
above is the general one, and this stays a supporting option.

### 3. REST API with a platform API key — NO on Community Edition

The routes exist on our instance (`/api/v1/flows`, `/api/v1/flow-runs`,
`/api/v1/app-connections` all respond), but platform API keys are an
Enterprise-edition feature; on Community Edition the API expects a
signed-in user's token, which is a person's session, not a service
credential (docs and edition comparisons agree: "API keys exist only on
the Platform and Enterprise editions", scalekit.com/blog/activepieces-mcp-vs-api;
"Enterprise edition API keys are ee code, not in the MIT Community build",
opentools.live/project/activepieces). Do not plan any WorkPal-to-hub
automation on API keys unless the edition changes.

### 4. Embed, per-business connect inside our own UI — NO on Community Edition

Activepieces' own docs state it in the first line: "Embedding is
available on our enterprise plan" (Embeddable MCP doc, cited above). The
Embed SDK, signing keys, per-business projects provisioned from our app,
and a Connect button under our brand all sit behind that plan. On
Community Edition, a business's connections are created by someone
signed into the hub UI, in that business's project. For a controlled
launch that is workable: the operator (Ibrahim or RoseDen in his signed-in
session) creates the project and walks the owner through connecting, or
connects with the owner present. It is not self-serve, and the plan
should not promise a Connect button per business until either the
edition changes or WorkPal builds its own direct OAuth per app (the
route WP72 already takes for Google).

## Recommendation

Build on the hub through MCP, in the parity plan's order: reads first,
then writes behind approval, with the hub serving the long tail of apps
(QuickBooks, HubSpot or the chosen CRM, and the rest of the catalog) that
WorkPal should not hand-build. Keep direct connects where the plan
already has them and where depth matters (Google today; QuickBooks or
CRM direct only if a specific piece action turns out too shallow in
testing, which is a per-app finding, not a reason to bypass the hub up
front). The one structural limit to carry honestly into launch copy:
connecting a new business is operator-assisted in the hub UI on this
edition, not a self-serve button.

## The Google secret question

Claude's ask: the hub's Google pieces were configured with Custom OAuth2
App entries (client ID + secret) on Nov 28-29. The "My Work Pal Web"
Google client gained a new secret on Nov 29, and the old Nov 27 secret is
slated for deletion. Does the hub still use the old one?

What can be determined without operator access:

- Nothing direct. The hub never displays a stored secret back; connection
  settings are write-only by design, and the connections list itself
  requires a signed-in session (`GET /api/v1/projects` without one
  returns 403). No public endpoint answers this question, and none should.
- The last recorded signal is from Nov 29: 9 connections Active in the
  "JobOS Pilot" project (Google set, Outlook, Slack). No newer signal is
  reachable from outside.
- Background mechanics that shape the safe order: a Google connection
  stays working on its stored refresh token, but every token refresh
  (access tokens live about an hour) presents the stored client secret.
  If the hub's stored secret is the old one and the old one is deleted
  first, refreshes fail with an invalid-client error and the Google
  connections break until the secret is re-entered. Deleting first and
  watching is therefore a test that can break production; do not run it
  in that order.

The definitive check, once an operator session exists, in safe order:

1. In the hub UI, open each Google piece's Custom OAuth2 App entry and
   re-enter the current (Nov 29) client secret, then save. Re-entering
   the current secret is harmless if it is already the stored one, and
   corrective if it is not. (The value moves page to page in the
   operator's own session, never through chat or this repo.)
2. Confirm one Google connection still runs (a flow run or the
   connection's test) after the re-entry.
3. Only then delete the old Nov 27 secret in Google Cloud Console.
4. Watch one Google connection across the next hour; a successful refresh
   after the deletion proves the hub runs on the current secret.

## What Ibrahim needs to do or provide

- Operator route: sign in to the hub as admin (jobostech@gmail.com) in RoseDen's cloud browser and hand the session back, the established pattern for signed-in portal work; no credential passes through chat.
- In that sitting: turn on the MCP server for the "JobOS Pilot" project and move the project MCP token into the worker env as `MWP_ACTIVEPIECES_MCP_TOKEN`, page to page, so WorkPal can make its first MCP call.
- In the same sitting: re-enter the current Google client secret in each Google piece's Custom OAuth2 App entry (step 1 of the secret check above).
- After that sitting: delete the old Nov 27 secret in Google Cloud Console (project my-work-pal-prod, client "My Work Pal Web"), then leave one Google connection running so its next refresh proves the hub is on the current secret.
- Decide: upgrade the hub from 0.82.0 toward current (0.95.0) before building on it, or build on 0.82.0 as it stands.
- Decide: per-business connect stays operator-assisted in the hub UI for launch, or budget for Activepieces Embed/Enterprise when the self-serve Connect button is wanted.

## Method note

Probed 2026-12-03 (evening, ET) from this VM: `/`, `/api/v1/flags`,
`/api/v1/health`, `/api/v1/pieces`, `/api/v1/flows`, `/api/v1/flow-runs`,
`/api/v1/app-connections`, `/api/v1/projects`, `/mcp` (GET and one POST
with an invalid token), and `/.well-known/oauth-authorization-server`.
All read-only; the only POST carried a deliberately invalid token to
confirm auth is enforced. No login was attempted.
