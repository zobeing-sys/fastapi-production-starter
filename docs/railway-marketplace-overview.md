# FastAPI Production Starter — Marketplace overview

This file is the Marketplace listing copy. It follows Railway's template overview structure. It is **not** a published listing. No template ID, deploy URL, or live demo is claimed here. A Railway template has **not** been created.

Repository title: **FastAPI Production Starter — Railway First**.

Suggested Marketplace name: **FastAPI Production Starter**

Suggested category: **Starters**

Short description: A small FastAPI API starter with PostgreSQL, explicit Alembic migrations, JWT auth, and user-isolated CRUD.

---

# Deploy and Host FastAPI Production Starter with Railway

## What is FastAPI Production Starter?

FastAPI Production Starter is a small Python API base for Railway. It gives you a FastAPI app, PostgreSQL, Alembic migrations you run on purpose, JWT login, and task CRUD that stays private to each user. It is meant to be a documented starting point for an API — not a full-stack product, not a frontend, and not a platform with workers, billing, or AI agents.

## About Hosting FastAPI Production Starter

Hosting this starter on Railway means running two pieces: an API service built from the repository Dockerfile, and a Railway PostgreSQL plugin with its volume. The API binds `0.0.0.0` and uses the platform `PORT`. It talks to Postgres over the private network with `DATABASE_SSL_MODE=require`. `JWT_SECRET` must be a generated secret, not a default. Schema is applied with Alembic (`0001` → `0003`) in a Railway **Pre-Deploy Command** (`python -m alembic upgrade head`) before Uvicorn starts. The FastAPI process does not migrate on startup. If Pre-Deploy exits non-zero, Railway does not start the new API deployment.

A Marketplace template has not been created. One-click deploy is not available until that template exists and Pre-Deploy, healthcheck, private Postgres, and production variables are set in the Railway UI. `GET /health` is liveness only; it does not prove that tables exist.

## Common Use Cases

- Start a FastAPI API on Railway without assembling Docker, Postgres, and JWT from scratch
- Teach or demo explicit Alembic migrations, bcrypt passwords, and per-user data isolation
- Bootstrap a personal or client backend that only needs accounts and CRUD before you add your own domain logic
- Fork a MIT-licensed starter that already uses a Dockerfile Railway can detect
- Keep a local Compose workflow and a Railway production workflow that share the same application code

## Dependencies for FastAPI Production Starter Hosting

- Python 3.12
- FastAPI, Uvicorn, Pydantic Settings
- PostgreSQL (Railway plugin in production; Compose PostgreSQL 16 locally — the plugin major version is not pinned to 16)
- SQLAlchemy 2 and psycopg 3
- Alembic
- PyJWT (HS256) and pwdlib bcrypt
- Docker (local Compose and the production image)

### Deployment Dependencies

- [FastAPI](https://fastapi.tiangolo.com/)
- [Railway PostgreSQL](https://docs.railway.com/databases/postgresql)
- [Alembic](https://alembic.sqlalchemy.org/)
- Source repository: [TECH-NIN9/fastapi-production-starter](https://github.com/TECH-NIN9/fastapi-production-starter) (public distribution; development source `TECH-NIN9/fastapi-railway-starter` remains private)
- [Pre-Deploy Command](https://docs.railway.com/deployments/pre-deploy-command)

### Implementation Details

- Dockerfile multi-stage image, non-root user, `requirements.lock.txt` only
- Private `DATABASE_URL` reference to the Postgres service (`*.railway.internal`)
- `JWT_SECRET` generated with a Railway template function such as `${{secret(64)}}` (32+ characters required in production)
- `ENVIRONMENT=production`, `DEBUG=false`, `DATABASE_SSL_MODE=require`
- Healthcheck path `/health` (liveness; does not query Postgres or confirm migrations) — set in the Railway service / template Settings
- Pre-Deploy Command (template composer / Settings → Deploy, not in the Dockerfile): `python -m alembic upgrade head` to revision `0003_create_tasks` on an empty database belonging to this project
- Optional Pre-deploy timeout: `300` seconds
- Cross-user task access returns HTTP 404
- No Redis, Celery, frontend, or AI agents
- This overview is listing copy only; the template has not been created or published, and the composer checklist has not been tested as a live template

### Limitations and support

- Not a Railway-verified template and not an official FastAPI or Railway partner listing
- `GET /health` is liveness only; it does not prove Postgres is reachable or that tables exist
- No Redis, Celery, frontend, email verification, refresh tokens, or rate limiter
- Schema setup depends on a Railway Pre-Deploy Command in the template or dashboard, not on files in this Git tree
- The public GitHub repository is published; a Railway Marketplace template has still **not** been created, so one-click deploy is not available yet
- Persistent Postgres volumes incur usage while the volume exists, even if the database deploy is stopped
- If published later, questions about deploy, migrate, JWT, and SSL can go to the Railway Template Queue. That is not 24/7 coverage or custom feature work

### Why Deploy FastAPI Production Starter on Railway?

Railway can host the API and PostgreSQL on a private network, inject `PORT`, and run an explicit Pre-Deploy migration before the API process starts. This starter is a small FastAPI API base. It does not include a frontend, full-stack UI, workers, or AI agents. Hosting still requires configuring Pre-Deploy, healthcheck, private `DATABASE_URL`, and `JWT_SECRET` in Railway — those settings are not stored in this Git repository.
