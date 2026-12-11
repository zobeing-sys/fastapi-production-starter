# Discovery worker design (independent, read-only, not deployed)

| Field | Value |
|---|---|
| Status | DESIGN ONLY (decision MC-4). No code in `app/`, no migration, no Railway service |
| Name (proposed) | `discovery_worker` (new module outside the Day-1 worker set), Railway service only after a separate approval |
| Prototype basis | `research/multichain_discovery/mcd_proto` on branch `claude/project-thread-89gswp` |

## 1. Boundaries

| Must | Must not |
|---|---|
| Read public data only (HL `/info` reads, HL coin-level `trades` WS, Solana finalized reads) | Call HL `/exchange`, any Solana send method, hold keys, sign |
| Write only to schema `discovery.*` | Read or write Day-1, Watchlist, Follow, Asset Risk, Shadow or Prompt 3 tables (one exception: read-only view of candidate wallet addresses, decision D-W1) |
| Run in its own process with its own heartbeat and kill switch | Share a process, import path or job queue with `position_monitor_worker`, watchdog, `public_market_worker` or the API |
| Stay inside fixed budgets that code caps and env can only lower | Raise Day-1 limits or take capacity Day-1 needs |
| Fail closed (skip work) on any budget, provider or data-integrity problem | Affect Day-1 Global Health or Watchlist state |

## 2. Pipeline

```
HL trades WS (≤5 coins, 1 conn) ──► trade buffer (10 min) ──► leader trades seen? ──► same-side followers ≤300 s ──► candidate counts
Solana logsSubscribe (≤10 research wallets) ──► getTransaction ──► pump.fun decode ──► leader buys ──► sampled curve windows ──► candidate counts
candidate counts (≥3 distinct leader entries in 7 days) ──► verification queue (≤20/day/chain)
verification: HL userFillsByTime ≤5 pages | Solana getTransactionsForAddress ≤5 pages ──► activity_events + checkpoints
nightly: Observed Copy Inference (population baseline = other candidates of the same leader + sample of stream wallets)
──► discovery.observed_copy_inferences (internal review only)
```

Key point: on Hyperliquid, the public `trades` stream includes `users: [buyer, seller]` ([subscriptions](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/websocket/subscriptions.md)), so leader **and** candidate trades on the subscribed coins are visible **without any REST weight and without any user-specific subscription**. REST is used only to verify promoted candidates.

## 3. Leaders and wallets

| Set | Source | Cap |
|---|---|---|
| HL leaders | read-only view of discovered candidate wallets (Top 100) — needs D-W1; otherwise a manually seeded `discovery.research_leaders` list | 100 (observed passively in the trades stream; no per-wallet cost) |
| Solana research wallets | `discovery.research_wallets`, chain = solana, status ACTIVE, **max 10** enforced by a DB trigger/constraint (MC-5); added only by an operator CLI with a reason | 10 |
| Candidates | promoted from candidate counts | 20 verifications/day per chain; candidates expire after 30 days without new evidence |

## 4. Rate budgets (proposed, conservative)

### 4.1 Hyperliquid

Documented limits: 1,200 REST weight per minute per IP; max 10 WS connections, 1,000 subscriptions, **10 unique users across user-specific subscriptions** per IP ([rate limits](https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/rate-limits-and-user-limits.md)). Day-1 runs with `HYPERLIQUID_INFO_MAX_WEIGHT_PER_MINUTE=600` through the durable shared ledger (P0-P3 ceilings 100/75/50/25 %).

| Budget item | Value | Why |
|---|---|---|
| REST weight | **≤ 60 weight/min** (10 % of Day-1's 600) and **≤ 30,000 weight/day** | Railway egress IPs may be shared with Day-1 services, so discovery assumes the same per-IP limit |
| Admission | through the existing durable ledger as the lowest priority (P3), so existing ceilings and pauses apply: no discovery request while recovery is active or P0 work ran in the window, and any 429 pauses everyone | Day-1 keeps absolute precedence. Needs one reviewed Day-1 change later (new work class) — decision D-W2 |
| Health gate | discovery REST stops whenever Day-1 Global Health is not HEALTHY or the Watchlist backlog > 0 | Never compete during incidents |
| WebSocket | **1 connection**, coin-level `trades` for ≤ 5 coins, **0 user-specific subscriptions** | Keeps all 10 WS user slots for the Watchlist (MC-5) |
| Verification cost | userFillsByTime ≈ 20 + extra weight per 20 items (number undocumented; Day-1 assumes 1) → ≈ 120 per 2,000-fill page; ≤ 5 pages per candidate | 20 candidates/day ≈ 12,000 weight/day, inside the daily cap |
| History limit | only the 10,000 most recent fills are reachable; candidates whose window is not fully covered get `INSUFFICIENT_DATA` | documented API limit |

### 4.2 Solana (Helius Free)

As in `HELIUS-FREE-TIER.md`: ≤ 4 req/s, ≤ 20,000 credits/day, ≤ 600,000 credits/month, 1 WS connection, ≤ 10 subscriptions, no webhooks, no Enhanced/DAS.

### 4.3 Nansen

**0 calls** from the discovery worker in V1.1. Existing Nansen budget (30 req/min, credits) stays with Day-1 discovery.

### 4.4 Budget enforcement

Constants in code are maximums; environment variables may only lower them; values above the maximum are rejected at start-up (fail closed). Every provider call is written to `discovery.provider_usage` (provider, method, weight/credits, outcome). A daily report shows usage vs budget.

## 5. Data model (proposed for a later reviewed migration; not created)

Schema `discovery`: `chain_wallets`, `wallet_links`, `instruments`, `evidence_records` (append-only), `app_address_registry`, `trade_link_records`, `source_transactions`, `activity_events` (unique `(chain, tx_id, component, wallet_key)`), `stream_checkpoints` (versioned; advanced in the same transaction as events), `research_wallets` (cap 10 for Solana), `research_leaders`, `candidates`, `observed_copy_inferences`, `direct_copy_evidence`, `memecoin_risk_snapshots` (append-only), `provider_usage`. Shapes as in `../REPORT.md` section 3.2. Database role `discovery_app`: USAGE on schema `discovery` only; no privileges on `public` Day-1 tables (fits the PR 24 role-separation model).

## 6. Recovery and correctness

- Checkpoints per stream (HL wallet fills, Solana wallet signatures, curve windows); inclusive overlap and dedup by event id; Solana only `finalized`.
- WebSocket gaps covered by periodic reconciliation (Solana every 10 min; HL trades stream gaps mark affected windows as coverage-incomplete instead of guessing).
- Crash at any point re-reads and dedups; no partial cursor moves (proven in prototype tests).
- Inference runs are versioned (policy version + data window) and reproducible.

## 7. Outputs and labels (MC-6)

- Labels allowed in Discovery: `INSUFFICIENT_DATA`, `SIMILAR_ACTIVITY`, `COPY_RELATIONSHIP_SUSPECTED`, `COPY_RELATIONSHIP_STRONGLY_SUPPORTED`, `CONFIRMED_BY_DIRECT_EVIDENCE` (only with verified direct evidence).
- Every result stores features, reasons, counter-evidence and the sentence "correlation only: not a confirmed copier" unless directly confirmed.
- Access: internal operator CLI / admin-only service route behind the service token. No Base44 route, no owner-facing field, no input to Trader Score, Copyability or Prompt 3.

## 8. Observability and kill switch

- `DISCOVERY_ENABLED` (default **false**); `DISCOVERY_HL_ENABLED`, `DISCOVERY_SOLANA_ENABLED` sub-switches.
- Own heartbeat table and log stream; not part of Day-1 Global Health (so it can never degrade it), but a discovery failure is visible in its daily report.
- Metrics: provider usage vs budget, 429 count, WS reconnects, coverage-incomplete windows, events ingested, inferences by label.

## 9. Test plan before any deployment

1. Budget tests: maximums cannot be raised by env; daily/monthly caps stop the right workloads in priority order.
2. Isolation tests: no import between discovery and Day-1 modules; DB role cannot read/write Day-1 tables; worker never opens a user-specific HL WS subscription; HL client has no `/exchange`; Solana client allowlist has no send method.
3. Limiter tests: under full discovery load, Watchlist P0/P1 requests are never delayed (extends Day-1 rate-limit tests).
4. Golden fixtures: real finalized pump.fun txs (incl. `buy_v2`, multi-trade, Token-2022, truncated logs, `emit_cpi`), one day of HL trades stream, HL fills incl. flips/liquidations.
5. Recovery tests: crash at each stage; WS gap; Solana tx not yet finalized; HL 2,000-fill page boundary at the same millisecond.
6. Label tests: correlation never yields CONFIRMED; no label reaches any Base44 route.

## 10. Owner decisions needed for this design

| # | Question | Recommendation |
|---|---|---|
| D-W1 | May discovery read candidate wallet addresses from Day-1 via a read-only view? | Yes, addresses only, via a dedicated view |
| D-W2 | Join the shared durable HL limiter as P3 (needs a small reviewed Day-1 change), or require a separate egress IP? | Join the shared limiter as P3; a separate IP is unverified and may be paid |
| D-W3 | Which ≤ 5 HL coins to stream? | BTC, ETH, SOL (Master §15 candidates) + 2 most-traded by Top-100 leaders |
| D-W4 | Where the worker would run when approved (new Railway service) | Decide at deployment time, after Day-1 GO and Prompt 3 acceptance |
