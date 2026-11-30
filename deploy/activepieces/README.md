# Connector hub — Activepieces deployment package

Activepieces (MIT, open source) is the connector hub behind My Work
Pal's Connected Apps: everything beyond our direct Gmail / Calendar /
phone layers. One instance, hosted by JobOS Labs; one project per
owner inside it; the foundation's agent layer reaches each owner's
connected pieces through that project's MCP server. The design and the
catalog verification live in `docs/activepieces-integration.md`; this
package is how the instance actually gets stood up.

## What is in this package

| File | Purpose |
|---|---|
| `docker-compose.yml` | Production topology: Activepieces + PostgreSQL 16 + Redis 7, app bound to localhost behind our reverse proxy. |
| `.env.example` | Every secret the instance needs, as placeholders. Real values live only on the host. |
| `health-check.sh` | Probes `/` and `/api/v1/flags`; exit 0 only when the hub answers both. |

## Pilot stand-up (single container)

For a first live instance on any Docker host with ~2 GB free RAM:

```bash
docker run -d --name mwp-activepieces-pilot \
  -p 8080:80 \
  -e AP_DB_TYPE=PGLITE \
  -e AP_REDIS_TYPE=MEMORY \
  -e AP_FRONTEND_URL=https://pieces.<our-domain> \
  -e AP_ENCRYPTION_KEY=<32 hex chars> \
  -e AP_JWT_SECRET=<64 hex chars> \
  activepieces/activepieces:latest
./health-check.sh https://pieces.<our-domain>
```

PGLite + in-memory queue is a pilot shape: a restart loses the queue,
and it is one tenant deep. Move real owners to the compose topology.

## Production stand-up

1. Point the subdomain's DNS at the host; terminate TLS at the proxy.
2. `cp .env.example .env`, fill in real values on the host.
3. `docker compose up -d`, then `./health-check.sh $AP_FRONTEND_URL`.
4. Create the instance admin through the instance's own first-run
   sign-up, using the JobOS Labs operator account.
5. Register **our** platform OAuth apps (Google, Slack, Intuit,
   Microsoft, Zoho, …) in the instance admin, so owner consent screens
   say "My Work Pal", never a third party.
6. Per owner: create one project, have the owner connect their apps
   inside My Work Pal, then issue the project's MCP token into that
   owner's config by env reference (`MWP_ACTIVEPIECES_MCP_TOKEN`, see
   `shared/config/connections.google.yaml.example`).

## Railway shape (when the hub moves to Railway project "my-work-pal")

Railway cannot run this compose file as-is; mirror it as three
services in the project: (1) the `activepieces/activepieces` image with
the env vars from `.env.example` plus `AP_DB_TYPE=POSTGRES`,
`AP_POSTGRES_*` pointing at (2) a Railway PostgreSQL service, and
`AP_REDIS_TYPE=STANDALONE` with `AP_REDIS_HOST` pointing at (3) a Railway
Redis service. Set `AP_FRONTEND_URL` to the service's public domain.
Creating services needs the workspace owner's Railway login — that is
the one step that cannot be done from the build sandbox.

## MCP wiring into the foundation

- The agent layer connects per owner: endpoint + token come from the
  owner's own config (`connections.activepieces.mcp`), never shared.
- Reads (search, list, get) may run freely while preparing a brief or
  a proposal. Any consequential write runs only as an approved pending
  action, inside the foundation's guarded executor, so the audit log
  stays the single record.
- Trigger-driven Activepieces flows are not used for owner-facing
  actions in Phase 1; the agent-driven MCP pattern is the only path.

## Status (2026-11-28)

Packaged and ready. A live run was attempted in the build sandbox —
see the stand-up log in `docs/activepieces-integration.md`. The
remaining step for a public instance is a host with Docker and ~2 GB
free RAM (or the Railway services above, which need Ibrahim's Railway
login).

## Live deployment notes (verified 2026-11-28)

The hub is LIVE on Railway (project "my-work-pal", service "connector-hub"):
https://connector-hub-production.up.railway.app — Postgres + Redis are
Railway built-in services, wired by reference variables. The operator
admin account has been created by the owner (hub flags report
USER_CREATED: true). Corrections proven against the live instance,
superseding the package defaults above:

- AP_REDIS_TYPE must be STANDALONE (the latest image rejects REDIS;
  valid values are SENTINEL / MEMORY / STANDALONE).
- AP_ENCRYPTION_KEY must be a 32-character hex string (64 is refused).
  AP_JWT_SECRET stays 64 hex.
- AP_REDIS_PASSWORD is required: Railway Redis demands auth, and the
  app fails with NOAUTH without it.
- The generated Railway domain needs its target port set to 80 before
  the app page loads.
- Both instance secrets were generated with Railway's secret()
  function; no secret values are recorded in this repo.

Next steps inside the hub (owner's signed-in admin session): create
the per-owner pilot project (JobOS), issue its MCP token into the
owner config by env reference (MWP_ACTIVEPIECES_MCP_TOKEN), and
register the JobOS Labs platform OAuth apps (Google first) so owner
consent screens say My Work Pal.
