# PostgreSQL role separation: production migration plan

Status: **prepared, not applied.** Nothing in this document has been run against production. Every step below needs the owner's go-ahead at the time it is run.

## Target

| Role | Login | Owns objects | Used by | Rights |
|---|---|---|---|---|
| `fomocopy_owner` | no (NOLOGIN) | every table, sequence, function and type in `public` | nobody directly | full owner rights, plus CREATE on schema `public` |
| `fomocopy_migrator` | yes, NOINHERIT | nothing | Alembic and the operator tools (`MIGRATION_DATABASE_URL`) | member of `fomocopy_owner`; works only after `SET ROLE fomocopy_owner` (done automatically when `DB_OWNER_ROLE` is set) |
| `fomocopy_app` | yes, NOINHERIT | nothing | API and workers (`DATABASE_URL`) | see the grants list below |

`fomocopy_app` gets:

- SELECT, INSERT, UPDATE, DELETE on operational tables.
- SELECT and INSERT only on `audit_events`, `asset_risk_certifications`, `asset_risk_review_nonces` and `asset_risk_evidence_snapshots`.
- SELECT only on `risk_reviewers` and `alembic_version`.
- USAGE and SELECT on sequences.

`fomocopy_app` does not get:

- TRUNCATE, TRIGGER or any grant option.
- CREATE on the schema.
- Superuser, CREATEROLE, CREATEDB, REPLICATION or BYPASSRLS.

Why this holds:

- `fomocopy_app` owns nothing, so it cannot ALTER or DROP tables, disable triggers, replace the trigger functions, or GRANT itself anything. These denials are proven by `tests/test_db_role_separation.py`.
- The grants are defined once, in `app/db/privileges.py`. When `DB_RUNTIME_ROLE` is set, Alembic re-applies them after every upgrade, so new tables are covered and the protected tables stay restricted.

## Variables (set only at the step that says so)

| Variable | Where | Value |
|---|---|---|
| `DATABASE_URL` | API service, every worker service | private URL for `fomocopy_app` |
| `MIGRATION_DATABASE_URL` | **migration service only** (see step 6) | private URL for `fomocopy_migrator` |
| `DB_OWNER_ROLE` | migration service | `fomocopy_owner` |
| `DB_RUNTIME_ROLE` | migration service | `fomocopy_app` |

Rules:

- With `ENVIRONMENT=production`, Alembic refuses to run without `MIGRATION_DATABASE_URL`.
- It also refuses if that URL uses the same database user as `DATABASE_URL`.

Railway caveat:

- A Pre-Deploy Command runs with the API service's variables. If migrations stay in the API's Pre-Deploy step, the migrator password would also be in the running API's environment, which defeats the separation.
- Recommendation: a separate one-off **migrate** service. It uses the same image and the same database, with start command `python -m alembic upgrade head`, restart policy **Never**, and it is the only service that holds `MIGRATION_DATABASE_URL`.
- Then remove the Pre-Deploy Command from the API service.

## Step 1: Read-only privilege inspection (no changes)

Do not assume the Railway database user is a superuser. Check first.

Run `psql` against the production database with the **current** `DATABASE_URL`, in a read-only transaction:

```sql
BEGIN READ ONLY;
SELECT current_user, version();
SELECT rolname, rolsuper, rolcreaterole, rolcreatedb, rolreplication, rolbypassrls
FROM pg_roles WHERE rolname = current_user;
SELECT pg_get_userbyid(d.datdba) AS database_owner, d.datname
FROM pg_database d WHERE d.datname = current_database();
SELECT pg_get_userbyid(n.nspowner) AS public_schema_owner,
       has_schema_privilege('public', 'CREATE') AS can_create_in_public
FROM pg_namespace n WHERE n.nspname = 'public';
SELECT pg_get_userbyid(c.relowner) AS owner, count(*)
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'public' GROUP BY 1;
SELECT rolname FROM pg_roles WHERE rolname LIKE 'fomocopy_%';
ROLLBACK;
```

You can also run `python -m app.db.privileges inspect`, which is read-only, with the same `DATABASE_URL`. It prints PASS or FAIL and the list of violations. Today it should report FAIL.

**Decision gate:**

- If the current user has `rolsuper` **or** `rolcreaterole`, and is the database owner or a superuser, continue.
- **Otherwise stop.** Roles cannot be created from this account. Ask Railway support or the database provider for role management, or keep the single role and record the residual risk.

## Step 2: Backup and rollback preparation

1. Take a Railway Postgres backup (volume backup) and wait until it shows as complete.
2. Also take a logical dump from a trusted machine: `pg_dump --format=custom --no-owner --file fomocopy-pre-roles.dump "<current DATABASE_URL>"`.
   - Store the dump outside git.
   - Check it with `pg_restore --list`.
3. Record the current values of `DATABASE_URL` and the Pre-Deploy Command, so they can be put back. Keep them in the password manager, not in git or chat.
4. Record the current owner (Step 1) and `SELECT version_num FROM alembic_version;`. This should be `0023_asset_risk_signed_cert` after PR 24.
5. Stop the workers during the change window, so no write runs mid-change. Trading is DISABLED in any case.

## Step 3: Role creation (current admin user, once)

Run in `psql` as the Step 1 user. Set passwords interactively with `\password` so they never appear in shell history or logs.

```sql
CREATE ROLE fomocopy_owner NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
CREATE ROLE fomocopy_migrator LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
CREATE ROLE fomocopy_app LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
GRANT fomocopy_owner TO fomocopy_migrator;
GRANT CONNECT ON DATABASE railway TO fomocopy_migrator, fomocopy_app;  -- use the real database name
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE, CREATE ON SCHEMA public TO fomocopy_owner;
GRANT USAGE ON SCHEMA public TO fomocopy_app;
\password fomocopy_migrator
\password fomocopy_app
```

## Step 4: Ownership and grants

Generate the ownership statements. This changes nothing; it only prints SQL. Run it with `MIGRATION_DATABASE_URL` set to the migrator URL and `DB_OWNER_ROLE=fomocopy_owner`:

```bash
python -m app.db.privileges show-ownership > ownership.sql
python -m app.db.privileges show-grants    > grants.sql   # also needs DB_RUNTIME_ROLE
```

Review both files. Then run them as the **current owner** from Step 1, in one transaction:

```sql
BEGIN;
\i ownership.sql
\i grants.sql
COMMIT;
```

Notes:

- `ALTER TABLE ... OWNER TO` takes a short ACCESS EXCLUSIVE lock per table, so run this inside the maintenance window from Step 2.
- No data is moved or rewritten.
- `tests/test_db_role_separation.py::test_existing_database_is_transferred_without_data_loss` runs exactly this sequence on a copy that was migrated the old way and contains data.

## Step 5: Railway variable changes

Make these changes in order. Do not delete the old values until Step 8 has passed.

1. Create the **migrate** service: same repository and image as the API, start command `python -m alembic upgrade head`, restart policy Never. Give it:
   - `ENVIRONMENT=production`
   - `DATABASE_SSL_MODE=require`
   - `DATABASE_URL=<fomocopy_app URL>`
   - `MIGRATION_DATABASE_URL=<fomocopy_migrator URL>`
   - `DB_OWNER_ROLE=fomocopy_owner`
   - `DB_RUNTIME_ROLE=fomocopy_app`
   - the same `JWT_SECRET` and `BACKEND_SERVICE_TOKEN` references (the settings require them)
2. API service and every worker service: set `DATABASE_URL` to the `fomocopy_app` private URL. Do **not** add `MIGRATION_DATABASE_URL` to them.
3. API service: remove the Pre-Deploy Command, since migrations now run from the migrate service.

## Step 6: Deployment order

1. Merge PR 24 (owner decision).
2. Run the **migrate** service once. It should log `Running upgrade ...` or nothing to do, then re-apply the runtime grants, and exit 0. If it exits non-zero, stop. The API still runs the old code on the old variables until step 3.
3. Deploy the API with the new `DATABASE_URL` (`fomocopy_app`).
4. Deploy the workers: the position worker (restart policy Always, start command `python -m app.workers.position_monitor_worker`), the watchdog, the market worker and the discovery worker, each with the `fomocopy_app` URL.
5. For every later release: run migrate first, then deploy the API and workers.

## Step 7: Post-deployment validation

1. `python -m app.db.privileges inspect` with the **runtime** `DATABASE_URL` must report `"status": "PASS"` with no violations. It is read-only.
2. `GET /health` returns 200, and the readiness or Global Health endpoint shows the database CONNECTED and no new REQUIRES_REVIEW reason.
3. `python -m app.services.asset_risk_reviewer_cli verify-chain`, run with the migrator variables, reports `VERIFIED`.
4. Worker logs show no `permission denied` errors for 15 minutes. The position worker holds its advisory lock and its heartbeat is fresh.
5. As `fomocopy_app`, in `psql`, each of these must fail:
   - `BEGIN; ALTER TABLE audit_events DISABLE TRIGGER ALL; ROLLBACK;` fails with "must be owner"
   - `BEGIN; UPDATE audit_events SET action = action; ROLLBACK;` fails with "permission denied"
6. Trading stays DISABLED (`execution: DISABLED` everywhere).

## Rollback procedure

| Failure point | Rollback |
|---|---|
| Step 3 or 4 fails inside the transaction | Nothing was committed. Optionally `DROP ROLE fomocopy_app, fomocopy_migrator, fomocopy_owner;` |
| Migrate service fails (Step 6.2) | The API still runs on the old code and old variables. Fix the cause and re-run it. Alembic is idempotent at head. |
| API or workers fail with `permission denied` after Step 6.3/6.4 | Put back the recorded old `DATABASE_URL` on the API and workers (the old user still exists and still has its rights, unless it lost them because it was not a superuser; see the next row) and redeploy. Then investigate with `python -m app.db.privileges inspect`. |
| The old user was **not** a superuser and lost access after the ownership transfer | Set `DB_OWNER_ROLE` to the old user and run `python -m app.db.privileges show-ownership` (as `fomocopy_owner`, through the migrator) to generate the reverse `OWNER TO <old user>` statements. Run them, then restore the old `DATABASE_URL`. |
| Data problem of any kind | Restore the Step 2 backup (Railway backup restore, or `pg_restore` of the dump into a new database, then switch `DATABASE_URL`). |
| Code rollback | Revert the merge commit and redeploy. The older code reads only `DATABASE_URL`; keep it pointing at a role that can run that code (the old user). |

Do not drop the old user until the new setup has run cleanly for at least one full day.

## Production migration risks

- **Railway account rights are unknown.** If the Railway user is neither a superuser nor has CREATEROLE, the plan stops at Step 1.
- **Ownership transfer takes locks.** `ALTER ... OWNER` takes ACCESS EXCLUSIVE locks briefly. Run it with the workers stopped.
- **Missing grants on unknown objects.** A table created outside Alembic would not be covered by the generated statements. The inspection in Step 1 lists every owner, so check it.
- **Pre-Deploy leaks the migrator credentials.** Migrations left in the API Pre-Deploy step would put `MIGRATION_DATABASE_URL` in the API environment. Use the separate migrate service.
- **Default privileges only cover the owner role.** They apply only to objects that `fomocopy_owner` creates. A migration run without `DB_OWNER_ROLE` would create objects owned by the migrator; Alembic then fails because `SET ROLE` is missing, and the tests cover this.
- **The old superuser still exists.** Anyone holding its URL can still bypass every control. Rotate its password after Step 8 and keep it out of every service.
- **Connection URL format.** Railway provides `DATABASE_URL` references for the default user only. The new URLs must be built by hand with the private host, port and database, and stored as sealed variables.

## Step 8: Close-out

- Rotate the password of the old admin user, and keep it only in the password manager.
- After one clean day, remove any stale variables.
- Run `python -m app.db.privileges inspect` again and keep the output in the deployment record.
