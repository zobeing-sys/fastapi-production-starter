# FastAPI Production Starter — Railway First

A clean, secure, and deployment-ready FastAPI starter for developers who want to build and deploy Python APIs on Railway without unnecessary complexity.

[![CI](https://github.com/TECH-NIN9/fastapi-production-starter/actions/workflows/ci.yml/badge.svg)](https://github.com/TECH-NIN9/fastapi-production-starter/actions/workflows/ci.yml)

This repository is a small production base: PostgreSQL, explicit Alembic migrations, JWT authentication, and user-isolated task CRUD. It does not include Redis, Celery, a frontend, billing, or AI agents.

## Deploy on Railway

[![Deploy on Railway](https://railway.com/button.svg)](https://railway.com/deploy/fastapi-production-starter)

Deploy this FastAPI backend with PostgreSQL directly from the Railway Marketplace. The template uses the repository's Dockerfile to build the API and provisions a PostgreSQL service for your new Railway project.

- FastAPI with JWT authentication
- PostgreSQL with persistent storage
- SQLAlchemy and Alembic migrations
- Docker deployment
- Automated tests and CI

[Railway Marketplace listing](https://railway.com/deploy/fastapi-production-starter)

## Overview

Use this starter when you want a FastAPI API that can run locally with Docker Compose and deploy on Railway from the existing Dockerfile.

Typical cases:

- A personal or client API that needs accounts and per-user data on Railway
- A teaching or boilerplate project that shows migrations, auth, and isolation without extra moving parts
- A starting point you can extend without first ripping out a marketplace stack

## Current status

Application version: **0.1.0** (`app/__init__.py` and `pyproject.toml`). This section is the single status snapshot. Later sections do not add new validation results.

### Tests

This snapshot records **prior** runs. Figures below are not a claim that tests were re-executed for a later documentation-only edit.

**Latest local full suite** on this working tree (after the `TEST_DATABASE_URL` guard, scheme allowlist, and `APP_NAME` alignment): **95 passed**, 0 failed, 0 skipped, **1** Starlette `TestClient`/`httpx` deprecation warning. Integration tests used isolated PostgreSQL at `127.0.0.1:55432/app_test`, not the application database. That isolated instance is not a live service described here. This local result is **not** a GitHub Actions run.

**Earlier local run** (non-integration only, after the production JWT rejection and ignore-rule work): **59 passed** with `python -m pytest -m "not integration"`. Compose was not started for that run.

**Remote GitHub Actions** on published commit `c51b86c` (`feat: finalize production starter template`): the job **Ruff, migrations, and pytest** **succeeded**, including Ruff, Alembic migrations, and Pytest. That remote result is **not** the local 95-test command and is **not** a Railway deploy.

**Earlier remote GitHub Actions** on published commit `4000a50` (`chore: initial public release`): **86 tests collected, 86 passed**, 0 failures, **12.28 seconds**, with 1 deprecation warning related to Starlette `TestClient` and `httpx`.

**Historical** (before those working-tree changes): **84 tests passed** with Ruff, Alembic at `0003_create_tasks`, and pytest against Compose PostgreSQL 16. That run is not a re-validation of the current tree. What it exercised: FastAPI factory, `GET /` and liveness `GET /health` (no database query), Pydantic Settings, SQLAlchemy 2 sessions, `DATABASE_URL` normalization, SSL policy by environment, Alembic `0001` → `0003` by explicit command only, JWT register/login/`GET /auth/me`, and task CRUD isolated to the token subject (cross-user access returns `404`).

### Railway

A public Railway deploy of the **application** was previously tested (authentication, task CRUD, user isolation). That project is not a live demo. This README does not publish a Railway URL. That earlier deploy does **not** validate the current working tree. A Railway deploy of **this** tree has **not** been validated.

The Railway PostgreSQL plugin is **not** pinned to major version 16. Local tests use PostgreSQL 16. Alembic and SQLAlchemy are expected to work with the plugin, but the plugin major version can differ.

The template is listed on the Railway Marketplace (see [Deploy on Railway](#deploy-on-railway) above). A one-click deploy of **this** tree from that listing has **not** been independently re-validated in this snapshot. Pre-Deploy, healthcheck, and production variables still must match the checklist in the detailed Railway section below.

### CI

The workflow `.github/workflows/ci.yml` runs on `main` for pushes and pull requests: Ruff, explicit Alembic, and pytest.

The remote GitHub Actions run for published commit `c51b86c` (`feat: finalize production starter template`) **succeeded**, including Ruff, Alembic migrations, and Pytest. An earlier remote run on `4000a50` also succeeded (86 passed). A passing CI run is **not** a validated Railway deployment. No Railway deploy of this tree has been performed or validated.

### Repositories

- Development source (**private**): `TECH-NIN9/fastapi-railway-starter`
- Public distribution (**published**): [`TECH-NIN9/fastapi-production-starter`](https://github.com/TECH-NIN9/fastapi-production-starter)

## Stack

| Piece | Choice |
|---|---|
| Language | Python 3.12 |
| API | FastAPI 0.143.3, Uvicorn |
| Settings | Pydantic Settings |
| Database | PostgreSQL 16 locally; SQLAlchemy 2 + psycopg 3 |
| Migrations | Alembic (explicit `upgrade head`) |
| Auth | pwdlib bcrypt (12 rounds), PyJWT HS256 |
| Containers | Dockerfile + Compose |
| Quality | Pytest, Ruff, GitHub Actions on `main` |

## Requirements

- Python 3.12
- pip
- Docker and Docker Compose for the local database (and optional API container)

## Local installation (Python 3.12)

From a clean checkout:

```bash
python3.12 -m venv .venv
```

Activate the virtual environment:

- Linux/macOS: `source .venv/bin/activate`
- Windows (PowerShell): `.venv\Scripts\Activate.ps1`

Install from the lock files:

```bash
python -m pip install --upgrade pip
python -m pip install -r requirements-dev.lock.txt
python -m pip install --no-deps -e .
```

`requirements.lock.txt` is the runtime set used by the Docker image (no pytest or Ruff). `requirements-dev.lock.txt` adds those tools. `pip install -e ".[dev]"` works for a looser local install; CI and the production image use the locks.

Copy the environment template and generate a secret:

```bash
cp .env.example .env
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

Windows PowerShell:

```powershell
Copy-Item .env.example .env
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

Put the generated value in `JWT_SECRET` inside `.env`. Do not commit `.env`.

The process will not start until `JWT_SECRET` is set. Production rejects secrets shorter than 32 characters and a small list of weak values.

## Docker Compose

The Compose file interpolates `JWT_SECRET` for the `api` service even when you start **only** Postgres. Copy `.env.example` to `.env` and set `JWT_SECRET` **before** any `docker compose` command. Without that value, `docker compose up -d postgres` fails at interpolation.

1. Copy `.env.example` to `.env` and set `JWT_SECRET`.
2. Start PostgreSQL, migrate, then start the API if you need the container:

```bash
docker compose up -d postgres
alembic upgrade head
docker compose up --build api
```

The API listens on `0.0.0.0` and uses `PORT` (default `8000`). Compose maps host port `8000` to the container. If port 8000 is already used on the host, do not change the project default; bind a different host port only for local checks.

Start only the database when you run the API on the host (still requires `.env` with `JWT_SECRET`):

```bash
docker compose up -d postgres
```

From the host, `DATABASE_URL` should use `localhost` (see `.env.example`). Inside Compose, the API service already uses host `postgres` on internal port `5432`.

If the host already has PostgreSQL on port 5432, do not stop that process. Publish Compose on a free port:

```powershell
$env:POSTGRES_HOST_PORT=5433
docker compose up -d postgres
```

Then point the host `DATABASE_URL` at that port, for example `postgresql://postgres:postgres@localhost:5433/app`. Tests honor `POSTGRES_HOST_PORT` or `TEST_DATABASE_URL`.

Confirm:

- http://127.0.0.1:8000/ → JSON with `name`, `version`, and `docs_url`
- http://127.0.0.1:8000/health → `{"status":"ok"}`
- http://127.0.0.1:8000/docs → Swagger UI

`GET /health` only means the HTTP process is up. It does not mean PostgreSQL is reachable.

## Environment variables

Settings load from the environment and optional `.env` via Pydantic Settings.

| Variable | Notes |
|---|---|
| `JWT_SECRET` | Required. No insecure default. Production: at least 32 characters and not a listed weak value, including the JWT used by local tests and CI. |
| `JWT_ALGORITHM` | Must be `HS256`. |
| `JWT_EXPIRE_MINUTES` | Access token lifetime in minutes. Default `60`. |
| `CORS_ORIGINS` | Comma-separated explicit origins. Empty disables CORS. `*` is rejected. |
| `DATABASE_SSL_MODE` | `prefer` locally. Production must be `require`, `verify-ca`, or `verify-full`. |
| `DATABASE_SSL_ROOTCERT` | CA file path; required for `verify-ca` and `verify-full`. |
| `ENVIRONMENT` | `development`, `production`, or `test`. |
| `DEBUG` | Must be false in production. |
| `PORT` | Used by Uvicorn; default `8000`. Railway injects this. |
| `DATABASE_URL` | `postgresql://`, `postgres://`, or `postgresql+psycopg://`. Host: `localhost`. Compose API: `postgres`. Railway: private plugin URL. |
| `POSTGRES_HOST_PORT` | Host port published by Compose for Postgres. Default `5432`. |

Never put the CA private key, database password, JWT secret, access token, or a full `DATABASE_URL` in logs or git.

## Migrations

Apply schema explicitly from the project virtualenv. The API, Dockerfile, and Compose do **not** run Alembic on startup. Do not use `create_all()`.

```bash
alembic upgrade head
alembic current
```

Expected current revision: `0003_create_tasks`.

| Revision | What it does |
|---|---|
| `0001_initial_schema` | Alembic baseline (no domain tables) |
| `0002_create_users` | `users` table |
| `0003_create_tasks` | `tasks` table with `user_id` FK `ON DELETE CASCADE` |

If `alembic` cannot connect, confirm the Compose Postgres container is healthy (`docker compose ps`) and that the host URL reaches that container. Match `DATABASE_SSL_MODE` to the environment. Do not set `DATABASE_SSL_MODE=disable` in production to “fix” TLS errors.

## Endpoints

| Method | Path | Auth | Notes |
|---|---|---|---|
| `GET` | `/` | No | Name, version, docs URL |
| `GET` | `/health` | No | Liveness; no database |
| `GET` | `/docs` | No | Swagger UI |
| `POST` | `/auth/register` | No | `201` public user; `409` duplicate email |
| `POST` | `/auth/login` | No | OAuth2 password form; `401` on failure |
| `GET` | `/auth/me` | Bearer | Current user |
| `GET` | `/tasks` | Bearer | Current user's tasks |
| `POST` | `/tasks` | Bearer | Create |
| `GET` | `/tasks/{id}` | Bearer | `404` if missing or not owned |
| `PATCH` | `/tasks/{id}` | Bearer | Partial update; extra fields forbidden |
| `DELETE` | `/tasks/{id}` | Bearer | `204` empty body |

## Authentication (Bearer)

Passwords are hashed with bcrypt via `pwdlib` (12 rounds) and never stored or returned in plaintext. Access tokens are HS256 JWTs signed with `JWT_SECRET`.

Register:

```bash
curl -X POST http://127.0.0.1:8000/auth/register \
  -H "Content-Type: application/json" \
  -d "{\"email\":\"you@example.com\",\"password\":\"your-password\"}"
```

Login uses the OAuth2 password form (`username` is the email):

```bash
curl -X POST http://127.0.0.1:8000/auth/login \
  -H "Content-Type: application/x-www-form-urlencoded" \
  -d "username=you@example.com&password=your-password"
```

The response is `{"access_token":"...","token_type":"bearer"}`.

Call a protected endpoint:

```bash
curl http://127.0.0.1:8000/auth/me \
  -H "Authorization: Bearer ACCESS_TOKEN"
```

Missing, malformed, expired, or wrongly signed tokens return `401` with `WWW-Authenticate: Bearer`. Token lifetime is `JWT_EXPIRE_MINUTES` (default `60`).

## Tasks

All `/tasks` endpoints require a valid Bearer token. The owner is taken from the token; a `user_id` in the body is rejected. Accessing another user's task returns `404`, not `403`.

```bash
curl -X POST http://127.0.0.1:8000/tasks \
  -H "Authorization: Bearer ACCESS_TOKEN" \
  -H "Content-Type: application/json" \
  -d "{\"title\":\"Buy milk\",\"description\":\"2 liters\"}"

curl http://127.0.0.1:8000/tasks \
  -H "Authorization: Bearer ACCESS_TOKEN"

curl http://127.0.0.1:8000/tasks/TASK_ID \
  -H "Authorization: Bearer ACCESS_TOKEN"

curl -X PATCH http://127.0.0.1:8000/tasks/TASK_ID \
  -H "Authorization: Bearer ACCESS_TOKEN" \
  -H "Content-Type: application/json" \
  -d "{\"completed\":true}"

curl -X DELETE http://127.0.0.1:8000/tasks/TASK_ID \
  -H "Authorization: Bearer ACCESS_TOKEN"
```

`title` is required and at most 200 characters. `description` is optional and at most 2000 characters. `completed` defaults to `false`.

## Tests (PostgreSQL)

PostgreSQL 16 must be running for the integration tests. The suite **requires** `TEST_DATABASE_URL` and will refuse to start integration fixtures without it. That URL must be a **disposable isolated** local database, not the API database. Starting the API does **not** require `TEST_DATABASE_URL`.

Compose interpolates `JWT_SECRET` even when you start **only** Postgres, so `.env` must contain a non-empty `JWT_SECRET` before any `docker compose` command (see Docker Compose above). Copying `.env.example` without filling that value is not enough.

The application Compose Postgres (`app` on host port **5433** in the usual local layout) is **not** a test database. Integration tests parse `TEST_DATABASE_URL` and reject database name `app`, port `5433`, and non-loopback hosts. One test runs `alembic downgrade` to `base` on the test URL, which drops tables there.

Set `JWT_SECRET` to the **test-only** value already used by the test suite and CI (`ENVIRONMENT=test`). This README does not print that value. `ENVIRONMENT=production` rejects it because it is in the weak-secret list. Do not use that test value on Railway or any production host. Generate a unique secret for real deploys.

For this PowerShell process only (do not put this in `.env` or point it at the API):

```powershell
$env:TEST_DATABASE_URL = "postgresql://127.0.0.1:55432/app_test"
python -m pytest -m integration -q
```

Use your own local credentials in the URL if the server requires them. Never paste production or Railway URLs here. Never use database `app` or port `5433`.

Non-integration tests do not need `TEST_DATABASE_URL`:

```bash
python -m ruff check app tests alembic
python -m pytest -m "not integration" -q
```

Same checks as CI (still requires an isolated `TEST_DATABASE_URL` in that process):

```bash
python -m ruff check app tests alembic
python -m pytest -v
```

Integration tests apply `alembic upgrade head` again when they need a migrated database. That second call is idempotent. One test walks `0001` → `0002` → `0003` via `downgrade` to `base` and then restores `head` on the **test** URL only. Tests that share one database use unique emails. The API process and its `.env` `DATABASE_URL` are unchanged by this variable.

Starlette currently warns that `TestClient` prefers `httpx2` over `httpx`. That warning appears only in tests. The pins remain FastAPI 0.143.3 and `httpx==0.28.1`; the production image does not install httpx. `pwdlib` 0.3.1 is still labeled Beta upstream; this starter keeps the bcrypt hasher pin rather than switching password libraries.

## CI and Docker

The workflow in `.github/workflows/ci.yml` starts PostgreSQL 16, installs `requirements-dev.lock.txt`, runs Ruff, applies migrations explicitly, then runs pytest. See Current status for the successful remote run on commit `c51b86c`. That CI result is not a validated Railway deploy.

The production image builds from `Dockerfile`: Python 3.12-slim, non-root user, `requirements.lock.txt` only, Uvicorn on `0.0.0.0` and `${PORT:-8000}`. Alembic files are copied into the image so you can migrate inside the running container. The image does not run migrations on start.

## Railway service configuration

This starter is meant to run on Railway from the existing Dockerfile. There is no `railway.json` or `railway.toml`. As of 18 October 2026, Railway [Config as Code](https://docs.railway.com/config-as-code) is deprecated: **new** services cannot opt in. Files already in use on existing services still work until the hard cutoff of **1 December 2026**. This starter does not add those files. Set Pre-Deploy in the dashboard instead. The image is detected from the Dockerfile.

Use the Marketplace button at the top of this README, or clone the public repository [`TECH-NIN9/fastapi-production-starter`](https://github.com/TECH-NIN9/fastapi-production-starter). The private development source remains private.

To create a **new** Railway project without the Marketplace (do not reuse unrelated projects), add PostgreSQL, deploy this public repo or `railway up`, and set:

| Variable | Value |
|---|---|
| `PORT` | Injected by Railway. Do not hardcode it. |
| `ENVIRONMENT` | `production` |
| `DEBUG` | `false` |
| `DATABASE_URL` | Private Postgres URL (`*.railway.internal`). Do not use `DATABASE_PUBLIC_URL`. |
| `DATABASE_SSL_MODE` | `require` for Railway Postgres (TLS with a self-signed server cert). Do not set `disable`. Use `verify-full` only with `DATABASE_SSL_ROOTCERT`. |
| `JWT_SECRET` | At least 32 random characters. Generate locally or with a Railway template function. Never commit it. |
| `JWT_ALGORITHM` | `HS256` |
| `CORS_ORIGINS` | Empty, or an explicit comma-separated list. `*` is rejected. |

### What the template / dashboard should set

These values live in the Railway service **Settings → Deploy** panel (or the template composer). They are **not** in this Git tree and are **not** in the Dockerfile `CMD`. Confirm them after a Marketplace or manual deploy. This snapshot does **not** treat Marketplace one-click as a validated production deploy.

| Setting | Value | Where |
|---|---|---|
| Pre-Deploy Command | `python -m alembic upgrade head` | Railway UI / template composer |
| Pre-deploy timeout | `300` seconds (optional cap) | Railway UI, after the command is entered |
| Healthcheck Path | `/health` | Railway UI / template composer |
| Start command | leave empty (Dockerfile Uvicorn) | Railway UI |

Official Pre-Deploy behavior ([Railway docs](https://docs.railway.com/deployments/pre-deploy-command)): the command runs in a **separate** container after the image build, on the **private network**, with the API service environment variables. Alembic is installed in the production image. If the command exits non-zero, Railway **does not retry** and **does not start** the new API deployment. The command must not depend on Uvicorn already running. It must not write to a volume (Postgres data lives on the database service).

Expected revision after a successful pre-deploy: `0003_create_tasks`. Later deploys replay `upgrade head` (no-op when already at head). Point this only at an empty database that belongs to this project.

Do not enable a public TCP proxy on Postgres. Do not migrate inside the API process startup.

### If Pre-Deploy fails

The new deployment is aborted; the previous successful deployment (if any) stays as Railway left it. Typical causes: Postgres not ready, wrong `DATABASE_URL`, `DATABASE_SSL_MODE` not `require`, or Alembic cannot reach `*.railway.internal`.

Diagnostic fallback (requires a Railway SSH key; does **not** replace Pre-Deploy for one-click users):

```bash
railway ssh --service api -- python -m alembic current
railway ssh --service api -- python -m alembic upgrade head
```

`railway run` injects variables into a **local** process. `postgres.railway.internal` does not resolve on your laptop, so local `railway run alembic` is not a reliable migrate path.

Creating Railway resources consumes plan usage (CPU, memory, volume, and possibly egress). Volume storage still bills while the volume exists, even if the Postgres deploy is stopped.

Maintainer notes: `docs/railway-marketplace-overview.md` and `docs/railway-template-setup.md`.

## Known limitations and security decisions

- SQLAlchemy is synchronous. There is no async session or background worker.
- `GET /health` is liveness, not readiness. It can return `ok` while the database is down or unmigrated.
- There is no email verification, password reset, refresh token, or rate limiter.
- Cross-user task access is `404` on purpose, so existence of another user's id is not confirmed.
- CORS never allows `*`. An empty `CORS_ORIGINS` means browser CORS is not opened.
- Production requires `DATABASE_SSL_MODE` of `require` or stronger, and `DEBUG=false`.
- `pwdlib` is still a Beta package; this project pins `pwdlib[bcrypt]==0.3.1` and does not switch to Argon2 here.
- Local tests use PostgreSQL 16. The Railway PostgreSQL plugin is not pinned to 16 (see Current status).
- One-click schema setup depends on a Railway **Pre-Deploy Command** configured in the dashboard or template composer, not in this Git tree. As of 18 October 2026, new services cannot opt into Config as Code (`railway.toml` / `railway.json`); the 1 December 2026 cutoff applies to services that already use those files.

## License

Original source in this repository is licensed under the MIT License. See `LICENSE`.

Third-party packages are not copied into this repository. They keep their own licenses when installed from PyPI. In particular, `psycopg` is licensed under LGPL-3.0-only and is used only as an installed dependency.
