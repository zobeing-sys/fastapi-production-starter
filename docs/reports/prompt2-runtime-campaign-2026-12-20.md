# Prompt 2 runtime campaign: results (2026-12-20)

Run on the Railway production environment (project `rare-smile`), following
[the runbook](../operations/prompt2-runtime-campaign.md). All times are UTC.
Trading stayed `disabled` for the whole run. There were no orders, no Agent Wallet, no Mainnet and no funds involved.

- **Wallet:** `0x3ff54fd26855db3758d0b5ae7aed47440c47f705`. It is a public Hyperliquid wallet, one of the 100 traders that Nansen discovery saved.
- **Evidence source:**
  - The `campaign-collector` service runs `scripts/campaign/collector.py`. It prints one `CAMPAIGN_SNAPSHOT` per cycle: `/health/trading` plus a digest of the watchlist, monitor state, source evidence, backfills, worker registry, incidents and audit tables.
  - Railway logs for the API, the worker, the watchdog, the market worker and Postgres.
  - Base44 screenshots taken by the operator.
- **Evidence level:**
  - Runtime snapshots are level 3.
  - Steps 2 to 4 are controlled failure injection on a real deployment, so they are level 4.

## Verdict per step

| Step | Tests | Grade |
|---|---|---|
| 0. Baseline | none | PASS |
| 1. Consent → ACTIVE | 2C-01, 2C-03 | PASS (reserve R1) |
| 2. Kill and restart the worker | 2C-11, 2E-07, 2E-08, 2E-10 | PASS |
| 3. Cut and restore PostgreSQL | 2E-11, 2E-12 | PASS, with a deviation (restart instead of a 2-minute stop) |
| 4. Restart the backend | 2C-12, 2E-13 | PASS |
| 5. Revoke consent → RELEASED | Release lifecycle | PASS |
| All | Base44 UI checks | PARTIAL |

**Global rules:**

- **`trading` stays disabled: PASS.** It was `disabled` in every snapshot.
- **No duplicates: PASS.**
  - `state_version` only moved forward: 29 → 54 across step 3, and 54 → 69 across step 4.
  - The step 2 backfill reported `duplicates_ignored 0`.
  - No audit id was written twice.
- **Never `healthy` during a disruption: PASS.** In every step, `healthy` only came back after a `VERIFIED` reconciliation recorded after the restore (`wallet_source_evidence.reconciliation_checked_at`).

## Timeline and evidence

### Step 0. Baseline: PASS

- `TRADER_FOLLOWED` was recorded at 09:15:08 (audit id 2860).
- The wallet had no watchlist row, and trading was disabled.
- Screenshot 1 was received.

### Step 1. Consent → ACTIVE: PASS (reserve R1)

| Time | Event |
|---|---|
| 09:18:27 | Watchlist request. `consent_granted_at` = 09:18:27. |
| 09:18:52 | Activate returned 202. |
| 09:19:02 | Worker logged `Activation ACTIVATED` and initialized the baseline. |
| ~09:19:15 | `/health/trading` reported `healthy`, with source state and reconciliation `VERIFIED`. |

- **R1:** the audit log records `WATCHLIST_SLOT_REQUESTED`, but no separate event records the activation.

### Step 2. Kill and restart the worker: PASS

| Time | Event |
|---|---|
| 09:23:25 | Worker stopped: start command set to `sleep 86400`, then redeployed. |
| 09:23:26 | Watchdog reported `FAILED`. Incident `POSITION_WORKER_STOPPED` (CRITICAL) opened. |
| 09:23:15 → 09:27:15 | Health was `degraded`. |
| 09:26:11 | Worker start command restored and redeployed. |
| 09:26:12 | Backfill `RECOVERED`, using the checkpoint from 09:23:01 to 09:26:12. |
| 09:26:20 | Incident resolved. |
| 09:27:45 | `healthy`, after the reconciliation at 09:26:12. |

- **Backfill result:**
  - It recovered 4 BTC INCREASE fills from 09:25:21.
  - `duplicates_ignored 0`, `matches_source true`, `exposure_matches true`.
  - `entry_price_matches false`: see defect D4.
- **Screenshot 4** (Infrastructure page, worker stopped) was taken at 09:23:54.

### Step 3. Cut and restore PostgreSQL: PASS (with a deviation)

- **Deviation:** Postgres was **restarted** instead of being stopped for 2 minutes. This protected the only production database. Downtime was about 1 s: shut down 09:30:50, ready 09:30:51.
- **2E-11, PASS:**
  - Health was not `healthy` from 09:30:53 to 09:31:42.
  - Incident `SIGNAL_LOSS_MARKET_DATA_FEED` was open from 09:31:04 to 09:31:46.
- **2E-12, PASS:**
  - The worker's first observation after the restore, at 09:30:52.9, recorded a `VERIFIED` reconciliation (`CONTINUOUS_SNAPSHOT`, `state_version` 44).
  - Further reconciliations followed every ~10 s.
  - `healthy` came back at 09:31:47, after the reconciliation at 09:31:46.5.
  - The gap was below `reconciliation_gap_seconds`, so the plan required no fill backfill.
  - `trader_position_monitor_states.last_reconciliation_at` stays at 09:26:12, because only the backfill path writes it. This is a misleading field, not a missing reconciliation. See D2.
- **Side effects:**
  - The position worker restarted (new instance at 09:30:52).
  - `just-strength` crashed with `OperationalError` (AdminShutdown), then `PendingRollbackError`, and Railway restarted it. See defect D1.
- **Screenshots 6 and 7 are missing.** With 1 s of downtime, the "database down" screen could not be captured.

### Step 4. Restart the backend: PASS

- At about 09:33, the API, `sweet-prosperity`, `lucid-optimism` and `just-strength` were restarted.
- Health was not `healthy` from 09:33:22 to 09:34:27, and was `healthy` again from about 09:34:32.
- After the restart:
  - the watchlist row was still `ACTIVE`;
  - `state_version` continued from 54 to 69;
  - no audit id was written twice.
- Incidents, both resolved:
  - `POSITION_WORKER_STOPPED`, 09:33:32 to 09:33:39;
  - `SIGNAL_LOSS`, 09:33:48 to 09:34:30.
- Screenshot 8 (Watchlist `ACTIVE`, 09:38:24) was received.
- **Reconciliation:** after the worker restart, the reconciliation at 09:34:30.0 came before `healthy` at 09:34:32.
- **Brief `healthy` reading:** `healthy` showed once at 09:33:28, right after the API restart. The worker had not stopped yet, and a reconciliation at 09:33:22.9 had just run. The worker was stopped from 09:33:32.

### Step 5. Revoke consent → RELEASED: PASS

| Time | Event |
|---|---|
| 09:38:45.8 | Last source attempt, before the revocation. |
| 09:38:52.999 | `MONITORING_CONSENT_REVOKED`. `consent_revoked_at` = 09:38:53. |
| 09:38:55.98 | `WATCHLIST_SLOT_RELEASED`. `released_at` = 09:38:56. `slot_number` = null. `monitoring_authorized` = false. |

- No source attempt happened after the revocation.
- Health went back to `degraded` because no wallet is monitored.
- The RELEASING screenshot was received.

### Incident after the run: accidental re-consent, then cleanup

The operator was retaking screenshot 2 (the consent dialog) and confirmed the dialog by mistake instead of cancelling it. This was undone at once:

| Time | Event |
|---|---|
| 09:40:58 | `POST /service/watchlist/…/request 200`. Audit `WATCHLIST_SLOT_REQUESTED` (id 3126). Status `REQUESTED`, consent granted. |
| 09:43:18 | `DELETE /service/watchlist/…` returned 200. Audit `MONITORING_CONSENT_REVOKED` (id 3148). |
| 09:43:25 | `WATCHLIST_SLOT_RELEASED` (id 3149). Status `RELEASED`, `slot_number` null. |

- The wallet was never activated: `activated_at` is null and `last_heartbeat_at` is null.
- No source attempt happened after 09:38:45.8.
- Screenshot 9 shows the final state: both rows `RELEASED`, 10 of 10 slots available, 0 reserved, 0 active.
- **Consequence for the evidence:** the request → revoke → release path was exercised a second time, from `REQUESTED` rather than `ACTIVE`, and gave the same correct result.

## Screenshots

| # | Content | Status |
|---|---|---|
| 1 | Trader followed, not monitored | received |
| 2 | Consent dialog | received (taken after the fact, see above) |
| 3 | Watchlist ACTIVE at step 1 | missing (screenshot 8 shows ACTIVE after step 4) |
| 4 | Worker stopped | received (09:23:54) |
| 5 | Health recovered after step 2 | missing |
| 6 | Database down | missing (1 s downtime) |
| 7 | Health recovered after step 3 | missing |
| 8 | Watchlist ACTIVE after the restart | received (09:38:24) |
| 9 | Watchlist after release | received (RELEASING, then RELEASED with slots freed) |

## Defects found

| Id | Severity | Defect |
|---|---|---|
| D1 | High | `just-strength` and the position worker crash on a database disconnect (`PendingRollbackError`) instead of rolling back and reconnecting. Railway restarts them. |
| D2 | Low | `trader_position_monitor_states.last_reconciliation_at` is written only by the backfill path. Continuous reconciliations do not update it, so it looks stale (09:26:12) even though reconciliations happen every ~10 s. |
| D3 | Medium | Activation writes no audit event of its own. Only `WATCHLIST_SLOT_REQUESTED` exists. |
| D4 | Low | Backfill reconstruction: `entry_price_matches false`, while exposure matches. |
| D5 | Medium (Base44) | The Infrastructure page shows PostgreSQL and WebSocket as UNAVAILABLE while the backend reports CONNECTED, and it does not show the worker state. Cause: `src/lib/infra-probe.server.js` compares `database_status` and `websocket_status` case-sensitively against `["ok","connected","healthy"]`, but the backend sends `CONNECTED` in upper case. It also never reads `watchdog_status`. |
| D6 | Low (Base44) | After STOP MONITORING, the "Removal sent" banner says the backend did not report a lifecycle state, although the row turns RELEASED. The slot counters were correct after a refresh. |
| D7 | Resolved | The Base44 secret `BACKEND_BASE_URL` pointed elsewhere. The operator fixed it before step 0. |

Clock-skew incidents (`CLOCK_SKEW_WARNING`) opened and resolved by themselves 3 times, at 09:05, 09:19 and 09:23.

## Consequence for the Prompt 3 gate

The campaign supplies the missing runtime evidence:

- **All Prompt 2 runtime tests pass**: 2C-01, 2C-03, 2C-11, 2C-12, 2E-07, 2E-08, 2E-10, 2E-11, 2E-12, 2E-13, plus the release lifecycle.
- **Limits:**
  - Step 3 was a ~1 s restart, not a 2-minute outage.
  - D1, the workers crashing on a database disconnect, is a real robustness defect, even though Railway restarts the services and the state was recovered correctly.
  - Screenshots 3, 5, 6 and 7 are missing.
  - The Base44 Infrastructure page is wrong (D5).

These go into the Prompt 3 compliance audit rerun.
