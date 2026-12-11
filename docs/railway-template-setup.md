# Railway template composer (unpublished)

Maintainer checklist for creating an **unpublished** Railway template. This file does **not** create a template, deploy, or publish. The template has **not** been created. Composer settings below are a checklist only; they have not been tested as a live one-click configuration.

Creating a template in the Railway dashboard or with `railway templates create` needs a separate authorization. Publishing to the Marketplace is another.

## Railway actions (current status)

| Action | What it does | Kickbacks | Current status |
|---|---|---|---|
| Unpublished template | Saved on the workspace Templates page | No | **Not created** |
| Publish to Marketplace | Listed publicly; one-click deploy | Eligible if ToS/Fair Use hold | Not done |
| Kickbacks | 15% of **usage** from other users' deploys; +10% (25% total) with Template Queue support | Not guaranteed; not income | Do not change earnings settings |
| Open Source & Technology Partners | Extra perks for owners of the underlying technology | We are not FastAPI/Postgres maintainers | Do not claim partner/verified |

This project is **not** a Railway-verified template and **not** an official FastAPI or Railway partner listing. Do not promise 24/7 support.

## Recommended Marketplace metadata

- **Name:** FastAPI Production Starter (capital case, spaces, no dashes)
- **Category:** Starters
- **Icon:** 1:1 aspect ratio, transparent background. Provide a real PNG/SVG before publish. Do not invent an image URL.
- **Workspace display name:** Use the real publisher identity (for example TECH-NIN9).
- **Deploy button:** Official image `https://railway.com/button.svg`. The href exists only after Railway assigns a code. Do not invent a code; do not put a fake button in the README.

## What lives where

| Item | Declared in this Git repo? | Applied how |
|---|---|---|
| Dockerfile, Alembic, FastAPI | Yes | Built by Railway from the GitHub source |
| `python -m alembic upgrade head` | Documented only | **Pre-Deploy Command** in the Railway UI (template composer or Settings → Deploy). **Must be set there.** |
| Healthcheck `/health` | Docker `HEALTHCHECK` is local-only | Railway **Healthcheck Path** in Settings → Deploy. Liveness only: it does **not** confirm that tables exist. |
| `ENVIRONMENT`, `DEBUG`, `DATABASE_SSL_MODE`, `DATABASE_URL`, `JWT_SECRET` | Examples in `.env.example` / README | Template **Variables** tab |
| `PORT` | Dockerfile default 8000 | Injected by Railway; do not override |
| `railway.toml` / `railway.json` | **No** | As of 18 October 2026, Config as Code is deprecated: new services cannot opt in. Existing files on services that already use them still work until **1 December 2026**. Do not add these files to fake Pre-Deploy. |
| FastAPI `CMD` / lifespan | Uvicorn only | Must **not** run Alembic |

## Services the user should get on Deploy

These services are the **intended** template shape. They do not exist until the template is created and someone deploys it.

1. **api** — this GitHub repository (Dockerfile detect). Public HTTP domain. No volume on the API.
2. **Postgres** — Railway PostgreSQL plugin. **Private only** (no public TCP proxy). Volume at `/var/lib/postgresql/data`. No HA, no extra PITR unless decided later.

Postgres volumes incur usage **while the volume exists**, even if the database deploy is stopped. Do not add Redis, workers, preview environments, or extra volumes.

## Variables for `api`

Set these on the API service in the Railway UI / template composer:

| Key | Value | Notes |
|---|---|---|
| `ENVIRONMENT` | `production` | Required by Settings |
| `DEBUG` | `false` | Production rejects `true` |
| `DATABASE_SSL_MODE` | `require` | Railway Postgres uses a self-signed cert |
| `DATABASE_URL` | `${{Postgres.DATABASE_URL}}` | Private network. Never `DATABASE_PUBLIC_URL` |
| `JWT_SECRET` | `${{secret(64)}}` | Template function; production minimum is 32 characters |
| `JWT_ALGORITHM` | `HS256` | Only allowed algorithm |
| `JWT_EXPIRE_MINUTES` | `60` | Optional to expose |
| `CORS_ORIGINS` | empty | `*` is rejected by the app |
| `APP_NAME` | `fastapi-production-starter` | Optional |
| `PORT` | *(Railway injects)* | Do not set a competing value |

## Settings → Deploy (must be set in the Railway UI)

The template has **not** been created. When it is, set these in the composer or in Settings → Deploy. They are not stored in Git. Source: [Pre-deploy command](https://docs.railway.com/deployments/pre-deploy-command).

| Field | Value |
|---|---|
| Pre-Deploy Command | `python -m alembic upgrade head` |
| Pre-deploy timeout | `300` (optional; appears after the command is typed) |
| Healthcheck Path | `/health` |
| Start command | empty (Dockerfile `uvicorn ... --port ${PORT:-8000}`) |

`GET /health` is **liveness**. A `2xx` response means the HTTP process is up. It does **not** mean PostgreSQL is reachable or that Alembic created `users` / `tasks`. Schema creation depends on Pre-Deploy succeeding.

Official Pre-Deploy constraints that match this starter:

- Runs **between build and deploy**, in a **separate** container.
- Has the API **environment variables** and **private network** (so `${{Postgres.DATABASE_URL}}` / `*.railway.internal` works).
- Alembic and `alembic.ini` are in the production image (`requirements.lock.txt`).
- Non-zero exit → **no retry**, new deployment **does not proceed**.
- Must not require Uvicorn to be running.
- Must not write to a volume (schema changes go to Postgres, not the API filesystem).

Do **not** put `alembic upgrade head` in the Dockerfile `CMD` or FastAPI lifespan.

**FomoCopy production:** migrations use `MIGRATION_DATABASE_URL` (required when `ENVIRONMENT=production`, and it must be a different role from `DATABASE_URL`). Because a Pre-Deploy Command receives the API's variables, run migrations from a separate one-off migrate service instead; see `docs/operations/postgres-role-separation.md`.

## Recovery if Pre-Deploy fails

1. Open the failed deployment logs (pre-deploy step).
2. Confirm Postgres is online in the **same** project and environment.
3. Confirm `DATABASE_URL` is the private reference and `DATABASE_SSL_MODE=require`.
4. Do not point migrate at another project's database.
5. After the cause is fixed, redeploy. Alembic at `head` is idempotent.
6. SSH is a **diagnostic** fallback, not the Marketplace happy path:

```bash
railway ssh --service api -- python -m alembic current
railway ssh --service api -- python -m alembic upgrade head
```

## GitHub source

The Marketplace source is the GitHub repository. `main` contains the FastAPI tree, Dockerfile, Alembic, and CI. One-click deploy still needs a Railway template, which has **not** been created.

The GitHub repository is **private**. Marketplace users cannot clone it unless GitHub access is granted or visibility is changed later. That is a separate authorization. Do not change visibility from this checklist.

## Support (Template Queue)

If the template is published later: answer deploy, migrate, JWT, and SSL questions in Central Station. Do not promise 24/7 coverage or custom feature work. Kickbacks are program rules for the template author, not a forecast, and they do not apply until the template is published.
