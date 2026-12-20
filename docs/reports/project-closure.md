# FomoCopy V1: project closure record

- **Date:** 2026-12-20.
- **Decision:** the project owner closed the project in its current state. Prompts 1 to 3 are delivered; the Prompt 2 runtime campaign and Prompt 4 were not run.
- **Mode at closure: SHADOW ONLY.** Trading is disabled, both Shadow flags are off, no funds exist in the system, and no Testnet or Mainnet order was ever sent.

## 1. What was delivered

| Item | State |
|---|---|
| Prompt 1 (master) and Prompt 2A-2E (Day 1) | Implemented and merged |
| Prompt 3 (Day 2), Sections 4-81 | Implemented and merged (PRs #27, #29-#37). Base44 screens of Sections 58-60: designed, not implemented |
| Database schema | Alembic head `0029_shadow_alerts` |
| Tests | 1345 pass on PostgreSQL 16; GitHub CI green on `main` |
| Retention of `service_health` | PR #38: rows older than 48 h are purged hourly by the watchdog |
| Prompt 2 runtime campaign kit | PR #38: `docs/operations/prompt2-runtime-campaign.md`, `scripts/campaign/` |
| Prompt 4 (Day 3, Testnet) | Specification committed (`docs/specs/PROMPT_4_DAY3_FINAL.md`); not started |

## 2. Deployed state (Railway project `rare-smile`, environment `production`)

The only Railway environment is named `production`. It runs as a non-trading, Shadow-only deployment.

- API (`fastapi-production-starter`) and workers (`sweet-prosperity` position monitor, `lucid-optimism` watchdog, `just-strength` public market data) run commit `e361007` (PR #38).
- Migrations applied up to `0029` by the `fomocopy-migrate` service on 2026-12-20.
- Postgres volume grown from 500 MB to 5 GB on 2026-12-20, after `service_health` filled it on 2026-12-16 (the watchdog had crashed with `DiskFull`). The first retention purge deleted 149,861 rows.
- Railway does not deploy `main` automatically on these services: a new commit needs an explicit redeploy, `fomocopy-migrate` first.

## 3. Open items at closure

These block production trading. They do not affect the Shadow-only deployment.

1. **Day-2 report blocker 1, open.** The Prompt 2 audit verdict is NO_GO until the runtime campaign is run: controlled disruptions of the workers and the database, recovery evidence, and the Base44 UI screenshots. The runbook and the evidence scripts are ready; the campaign needs the operator and the Base44 app.
2. **Day-2 report blocker 2, cleared.** CI is green on `main`.
3. **Day-2 verdict stays CONDITIONAL_GO (Shadow only).** A GO needs blocker 1 closed and a rerun of the Prompt 3 compliance audit.
4. **Prompt 4 not started.** Its Section 0 forbids starting before that GO. The Mainnet read-only endpoints hard-coded in `app/services/connection_monitor.py`, `app/services/hyperliquid_account_state.py` and `app/workers/public_market_worker.py` are its first batch.
5. **Base44 screens of Sections 58-60** are not built; the backend serves their data (Shadow API contract 3.3-3.10).
6. **Pre-existing Ruff debt** outside the files CI lints is left as is.

## 4. How to resume

1. Run the campaign in `docs/operations/prompt2-runtime-campaign.md` and collect `evidence/` and the Base44 screenshots.
2. Rerun the Prompt 3 compliance audit with that evidence.
3. Only with a GO, start Prompt 4 at its batch 1.
