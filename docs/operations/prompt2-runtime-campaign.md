# Prompt 2 runtime campaign

This campaign produces the runtime evidence the Prompt 2 audit lacked. It clears **blocker 1** of the Day-2 report
(`docs/reports/day2-report.md`, item #52): "Day-1 critical controls not established as PASS".

FOLLOW != MONITORING != TRADING. Nothing in this campaign signs a transaction, places an order or enables trading.

## What it proves

| Step | Prompt 2 tests | What must be shown |
|---|---|---|
| 1. Consent → ACTIVE | 2C-01, 2C-03 | Monitoring reaches ACTIVE for one real public wallet, and its current Hyperliquid position state is stored |
| 2. Kill and restart the worker | 2C-11, 2E-07, 2E-08, 2E-10 | Health leaves HEALTHY, the checkpoint survives, reconnect uses the checkpoint, missing events are backfilled, RECOVERED only after reconciliation |
| 3. Cut and restore PostgreSQL | 2E-11, 2E-12 | Health leaves HEALTHY while the database is down. After restore, state is reloaded and reconciled before HEALTHY |
| 4. Restart the backend | 2C-12, 2E-13 | Source state is recovered, with no duplicate source state |
| 5. Revoke consent | Release lifecycle | RELEASING → RELEASED, the slot is freed, nothing is fetched after revocation |
| All steps | Base44 UI checks | Base44 screens show the same state as the backend at the same moment |

Global pass rules, checked on every snapshot:
- `/health/trading` is **never `healthy`** between a disruption and the end of reconciliation;
- **no duplicate** source event: `state_version` only moves forward, backfills report duplicates as ignored, and no
  audit event is written twice for one source event;
- `trading` stays `disabled` and `execution_readiness` stays `DISABLED` everywhere.

## Roles

| Who | Does what |
|---|---|
| You (product owner) | Run the steps on the deployed backend, take the Base44 screenshots, send me the evidence folder |
| Claude | Prepared this guide and the scripts. Reads the evidence, checks every pass rule, writes the result into the audit |

## 0. Preconditions

1. **A non-production deployment** (for example a Railway "staging" environment) with:
   - the API (`uvicorn app.main:app`), the position worker (`python -m app.workers.position_monitor_worker`), the
     watchdog (`python -m app.workers.position_worker_watchdog`) and the public market worker
     (`python -m app.workers.public_market_worker`);
   - PostgreSQL 16, migrated to head (`0029_shadow_alerts`);
   - `APP_ENV` not equal to `production`;
   - the Shadow flags **off** (`SHADOW_API_ENABLED` and `SHADOW_DECISION_ENGINE_ENABLED` unset). They are not part of
     this campaign.
2. **One real public Hyperliquid wallet**:
   - present in the cached leaderboard (`GET /service/traders/top`);
   - ideally with an open position and frequent trading, so that a fill happens during step 2 and the backfill has
     something to recover. Any public address works: no key, no funds, read-only.
3. **Base44 connected to that backend**, with the owner following the wallet (FOLLOW). FOLLOW alone never starts
   monitoring.
4. **A read-only database user** for the evidence script, if possible. The script runs every query in a READ ONLY
   transaction in any case.
5. On the machine that runs the scripts: this repository checked out, Python 3.12, `pip install -r requirements.lock.txt`.

## Set up the session

Set the secrets in your shell only. Never paste them in a chat, a ticket or a screenshot.

```bash
export BACKEND_SERVICE_TOKEN='<service token of the non-production backend>'
```

```bash
export EVIDENCE_DATABASE_URL='<read-only database URL of the non-production backend>'
```

Set the campaign values. The `SINCE` time must be just before step 1.

```bash
export API_URL='https://<non-production-backend-host>' WALLET='0x<public wallet>' RUN='2026-12-20-run1' SINCE="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
```

One snapshot is one command. Change only `--step` and `--note`:

```bash
python -m scripts.campaign.capture_evidence --api-url "$API_URL" --wallet "$WALLET" --campaign-id "$RUN" --since "$SINCE" --step 00-baseline --note "before consent"
```

Each snapshot writes `evidence/prompt2-campaign/<RUN>/<step>.json` and refuses to overwrite an existing file. During a
disruption, take one snapshot every 30 seconds with numbered steps (`02b`, `02c`, ...), so the transitions are visible.

## Steps

Before each disruption and after each recovery, take the Base44 screenshot listed in the step. The timestamp shown on
screen must be visible, so it can be matched with the snapshot.

### Step 0. Baseline

- Action: none.
- Snapshot: `00-baseline`.
- Expected: no `trader_watchlist` row for the wallet, or a row that is not ACTIVE.
- Base44: the trader page shows FOLLOWED and not monitored.

### Step 1. Consent, then ACTIVE (2C-01, 2C-03)

- Action: in Base44, request monitoring for the wallet and confirm the explicit authorization. Then activate it.
  - Fallback if Base44 cannot send the call yet:
    `python -m scripts.campaign.signed_watchlist_call --api-url "$API_URL" --wallet "$WALLET" --owner-id '<owner id>' --action request`,
    then the same command with `--action activate`. It needs `WATCHLIST_SIGNING_SECRET` in the environment. Using the
    fallback means step 1 has no Base44 evidence: say so in the notes.
- Snapshots: `01a-consent-recorded` right after the request, `01b-subscribing` right after activation, then `01c-active`
  once the watchlist status is ACTIVE and health is `healthy`.
- Expected:
  - `trader_watchlist`: `monitoring_authorized = true`, `consent_granted_at` set, status SUBSCRIBING then ACTIVE;
  - `trader_position_monitor_states`: `baseline_initialized = true`, `last_snapshot_at` recent;
  - `wallet_source_evidence`: `last_success_at` recent, no failure;
  - `audit_events`: one consent event and one activation event.
- Base44: the consent dialog, then the Watchlist showing ACTIVE.

### Step 2. Kill and restart the worker (2C-11, 2E-07, 2E-08, 2E-10)

- Action: stop the **position worker** service only (not the watchdog, not the API). Keep it stopped for 3 minutes, then
  start it again.
- Snapshots: `02a-worker-stopped` right after the stop, then every 30 s while it is stopped (`02b`, `02c`, ...), then
  every 30 s after the restart until health is `healthy` again (`02x-recovered` for the last one).
- Expected:
  - while stopped: health is **not** `healthy`, `position_worker_state` is not ACTIVE, the watchdog reports it, an
    incident is opened in `service_incidents`;
  - after restart: a `trader_position_backfills` row from the stored checkpoint, with `completion_status` RECOVERED
    (not RECONCILIATION_FAILED) and `duplicates_ignored` counted, then `reconciliation_status` not MISMATCH in
    `wallet_source_evidence`;
  - health becomes `healthy` only **after** the reconciliation time;
  - if the wallet traded during the stop: the missed fill appears in `recovered_events`.
- Base44: the health screen while the worker is stopped, and after recovery.

### Step 3. Cut and restore PostgreSQL (2E-11, 2E-12)

- Action: stop the PostgreSQL service for 2 minutes, then start it again.
- Snapshots: `03a-postgres-down` and one every 30 s while it is down (the database part of these files will show an
  error, which is expected), then every 30 s after restore until `healthy` (`03x-recovered`).
- Expected:
  - while down: `/health/trading` answers with `database_status` UNAVAILABLE and `status` `degraded`;
  - after restore: monitor state and checkpoints reloaded (same `state_version` or higher, never lower), a new
    reconciliation, then `healthy` only after it.
- Base44: the health screen while the database is down, and after recovery.

### Step 4. Restart the backend (2C-12, 2E-13)

- Action: restart every backend service (API and workers) at once.
- Snapshots: `04a-restarted` as soon as the API answers, then every 30 s until `healthy` (`04x-recovered`).
- Expected:
  - the monitor state is the same as before the restart, recovered from the database;
  - no duplicate source event: `state_version` continues from its value before the restart, and no audit event is
    repeated;
  - `healthy` only after reconciliation.
- Base44: the Watchlist and the health screen after recovery, without reloading anything by hand.

### Step 5. Revoke consent, then RELEASED

- Action: in Base44, stop monitoring the wallet and confirm. Fallback: the same script with `--action release`.
- Snapshots: `05a-releasing` right after, then `05b-released` once the status is RELEASED.
- Expected:
  - `trader_watchlist`: `monitoring_authorized = false`, `consent_revoked_at` set, RELEASING then RELEASED,
    `released_at` set, slot freed;
  - `wallet_source_evidence`: no new `last_attempt_at` after `consent_revoked_at`;
  - one revocation audit event and one release audit event.
- Base44: the Watchlist showing the slot freed.

## Base44 screenshots to send

One screenshot per line, each with its on-screen time visible:

1. Step 0: trader followed, not monitored.
2. Step 1: consent dialog with the explicit authorization.
3. Step 1: Watchlist showing ACTIVE.
4. Step 2: health screen with the worker stopped.
5. Step 2: health screen recovered.
6. Step 3: health screen with the database down.
7. Step 3: health screen recovered.
8. Step 4: Watchlist and health after the restart.
9. Step 5: Watchlist after release.

## What to send back

- the folder `evidence/prompt2-campaign/<RUN>/` (all JSON snapshots);
- the 9 screenshots, named `NN-<step>.png`;
- the exact start and end time of each disruption (stop, start), and any step you skipped or did differently.

The snapshots hold public data only (a public wallet, states, timestamps). They hold no token, no password and no
database URL. Check them before sending anyway.

## How the result is graded

For each test in the table above, I record PASS, PARTIAL, FAIL or UNVERIFIED with the snapshot files that prove it.
Runtime snapshots are level 3 evidence. Steps 2 to 4 are controlled failure injection on a real deployment: level 4.
Then the Prompt 3 compliance audit is rerun with this evidence, to decide whether Prompt 4 readiness becomes GO.
