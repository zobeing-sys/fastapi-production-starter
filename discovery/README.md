# FomoCopy V1.1 Discovery MVP (read-only research)

**Status:** research MVP on branch `claude/project-thread-89gswp`. Not merged, not deployed. It has no
production migrations and is not in any Docker image (the images copy only `app/`). Nothing
can sign, send, trade, Follow, monitor or start Shadow. Copy inference is internal research
only (FD-15/FD-16): user-facing copy detection is NOT AUTHORIZED.

| Module | Purpose |
|---|---|
| `core/` | The 59-test prototype (identity, evidence, normalizers, pump.fun decoder, checkpoints, copy inference `copy-inference-0.1.0-provisional` with the 30-day window, read-only Solana adapter). |
| `store.py` | Separate SQLite research store (rejects PostgreSQL URLs). Atomic events+cursor+attribution ingest, coverage tracking, candidates, inferences, provider usage, opt-in tables. A DB trigger caps ACTIVE Solana research wallets at 10. |
| `budget.py` | Discovery budgets, all fail closed. Hyperliquid: <= 60 weight/min (rolling 120 s window of 120), <= 30,000/day. Helius: plan must be declared as the documented Free tier (1,000,000 credits) or everything is denied; <= 60 % monthly (600k), 20k/day, 4 req/s; undocumented method cost = denied. Env vars can only lower. |
| `clients/hyperliquid.py` | `POST /info` only, allowlist `userFillsByTime`, `approvedBuilders`. Every request passes the Discovery budget AND the unmodified Day-1 `DurableRateLimiter` as work class `MULTICHAIN_DISCOVERY` (P3: 25 % ceiling, paused in recovery). Limiter missing, erroring or denying means no request. |
| `clients/solana_rpc.py` | JSON-RPC allowlist of 5 read methods, `finalized` commitment everywhere. The RPC URL (contains the API key) comes from `HELIUS_RPC_URL` only and is never logged. |
| `solana_discovery.py` | Research-wallet ingest; for each leader buy, mint signatures after the leader tx within 120 s produce candidate observations; promotion after 3 distinct leader buys; unreachable or busy windows are `INCOMPLETE`. |
| `hl_discovery.py` | Coin-level `trades` WebSocket (<= 5 coins, never user-specific subscriptions) -> same-side followers within 300 s; `userFillsByTime` verification with coverage. |
| `attribution.py` | Evidence-based attribution. FOMO builders are THIRD_PARTY (DefiLlama), so "via FOMO" stays unverified. Builder-fills CSV import needs an explicit, verified column map. FOMO/INVO profile data is `NOT_AVAILABLE`; profile links only from valid opt-in verifications. |
| `opt_in.py` | Prepared, not active: 30-min challenge, max 3 active per handle and per wallet, single use, 90-day validity. With no signature verifier configured, every completion is rejected. |
| `inference.py` | Offline inference over PROMOTED/VERIFIED candidates; incomplete coverage gives `INSUFFICIENT_DATA`. |
| `api.py` | Standalone GET-only FastAPI app (`/discovery/v1/...`), bearer `DISCOVERY_API_TOKEN` (missing = 503). Envelope says read-only, trading disabled, not user-facing; every non-confirmed inference carries "Correlation only: not a confirmed copier." |
| `worker.py` | `python -m discovery.worker --once [--solana] [--hl-verify] [--infer]`; does nothing unless `DISCOVERY_ENABLED=true`. |

Tests (not collected by the app CI, which runs `tests/` only):

```bash
python -m pytest discovery/tests            # 125 pass; 4 PostgreSQL tests skip
TEST_DATABASE_URL=postgresql://... python -m pytest discovery/tests   # 129 incl. real shared limiter
```

Live Hyperliquid and Helius were NOT reachable from the build sandbox, so all provider behaviour
is verified on synthetic fixtures only. See the evidence report in project files
(`reports/multichain-discovery/v1.1-mvp/EVIDENCE-REPORT.md`).
