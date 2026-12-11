# ADR-002 (DRAFT): FomoCopy V1.1 multi-chain discovery decisions

| Field | Value |
|---|---|
| Status | **DRAFT, DOCUMENTATION ONLY.** Records the owner decisions of 2026-12-11. Nothing is implemented, deployed, merged or migrated |
| Decided by | Product owner (Hans), 2026-12-11 |
| Relationship to the Master | Does **not** amend the Prompt 1 Master. Solana Shadow needs the separate Master amendment (`MASTER-AMENDMENT-DRAFT.md`) to be approved first. If this ADR and the Master disagree, the Master wins |
| Untouched | Day-1 production, PR 24, Prompt 3 implementation and plan, ADR-001, all Alembic migrations |
| Inputs | `../REPORT.md` (research), prototype branch `claude/project-thread-89gswp` @ `a97edc6` |

## 1. Owner decisions (verbatim intent) and what they mean in design

| # | Owner decision | Design consequence |
|---|---|---|
| MC-1 | Solana Shadow: prepare a future Master amendment; do not activate | Solana work stays **research only**. Any simulation is labelled `RESEARCH_REPLAY`, never `SHADOW`, and never enters the Prompt 3 decision engine, decision inbox, Shadow positions or Shadow statistics. Activation needs the amendment approved **and** the activation gate in the amendment draft (section A7) |
| MC-2 | Separate conservative memecoin risk policy; all unknown assets remain blocked | New policy family `memecoin-risk-v0.1.0-proposed` (see `MEMECOIN-RISK-POLICY.md`), independent from `asset-risk-v1.0.0`. Any check not evaluated, stale or failing → asset is not `RISK_NORMAL`. `RISK_UNKNOWN` always blocks new risk (consistent with approved D8). For memecoins, `RISK_CAUTION` also blocks (stricter than D8 for HL assets) |
| MC-3 | Prepare a request for official builder addresses and authorized profile access | `FOMO-ACCESS-REQUEST.md` (draft, not sent). Until FOMO answers in writing, every "via FOMO" claim stays `UNVERIFIED_EXECUTION_APPLICATION`, and no automated access to FOMO pages happens (FOMO Terms §16 forbid automated extraction unless expressly authorized) |
| MC-4 | Independent read-only worker with a separate conservative rate budget; not deployed | `DISCOVERY-WORKER.md`. New process, new tables (proposed, not migrated), no imports from or into Day-1 workers, fixed budgets far below Day-1 use, fails closed on budget exhaustion |
| MC-5 | Maximum 10 Solana research wallets; do not consume the 10 HL monitoring slots | Separate registry `research_wallets` with a DB-enforced cap of 10 rows where `chain = solana` and `status = ACTIVE`. Never written to `trader_watchlist` / `trader_candidates` (their `0x` CHECK constraint already rejects Solana keys). The discovery worker opens **no** HL user-specific WebSocket subscription, so the HL "10 unique users per IP" WS limit stays fully available to the Watchlist |
| MC-6 | Evidence-based SUSPECTED labels for Discovery only; never present correlation as confirmed copying | Observed Copy Inference output is internal to Discovery. Allowed labels in V1.1: `INSUFFICIENT_DATA`, `SIMILAR_ACTIVITY`, `COPY_RELATIONSHIP_SUSPECTED`, `COPY_RELATIONSHIP_STRONGLY_SUPPORTED` (statistical), `CONFIRMED_BY_DIRECT_EVIDENCE` (only with verified direct evidence). Not exposed to Base44 owners; not an input to Trader Score, Copyability or any Prompt 3 decision |
| MC-7 | Helius: free-tier feasibility only; no paid service | `HELIUS-FREE-TIER.md`. Design fits inside Free (1M credits/month, 10 RPC req/s) with internal caps at about 60 % of it. No paid plan, no paid add-on, no Agent plan payment |

## 2. Derived architecture decisions

| # | Decision | Reason |
|---|---|---|
| AD-1 | Term: **Observed Copy Inference** (`observed_copy_inference`) for "wallet B appears to copy wallet A". "Copy Relationship" keeps its Master §43 meaning (FomoCopy user ↔ source trader) | Avoids a naming conflict with Master §43 and Prompt 3 |
| AD-2 | Chain-qualified identity `<namespace>:<reference>:<address>` for every new table; EVM hex lower-cased, Solana base58 case-preserved and 32-byte checked | Prevents cross-chain collisions (proven in prototype tests) |
| AD-3 | Four independent attribution claims: on-chain activity, protocol interaction, platform listing, execution application. App attribution is verified only by a per-trade record linking the exact trade to an address with `OFFICIAL` ownership | Never infer a FOMO submission from correlation, a builder fee amount or a listing |
| AD-4 | Source of truth: Hyperliquid venue records for HL; Solana `finalized` ledger for Solana. `confirmed` data and indexer output are cross-checks only and never advance a checkpoint | Mirrors Master §14 "current venue state wins" |
| AD-5 | Discovery is a separate worker and a separate database schema (`discovery.*`), proposed for a later reviewed migration after the current chain (PR 24, Prompt 3 B1). Runtime role gets INSERT/SELECT on `discovery.*` only, no access to Day-1 or Shadow tables | Blast-radius isolation; keeps Day-1 privileges model (PR 24 role separation) intact |
| AD-6 | Read-only by construction: the Solana client exposes only `getSignaturesForAddress`, `getTransaction`, `getAccountInfo`, `getTokenLargestAccounts`, `getMultipleAccounts` (allowlist). No `sendTransaction`, no keypair type, no signing library in the dependency set. HL client exposes only `/info` reads; the `/exchange` URL is not configurable | No real trading or signing |
| AD-7 | Memecoins have no path to `LIVE_ELIGIBLE` or `LIVE_AUTHORIZED` in V1.x: the authorization enum for Solana instruments has the single value `SHADOW_ONLY` | Task 5; Master §16 "All other assets default SHADOW_ONLY" |
| AD-8 | Discovery outputs never feed Prompt 3 (Decision Engine, Risk Engine, capital) in V1.1 | Preserves Prompt 3 scope and approvals |
| AD-9 | Core modules (identity, evidence, events, checkpoints, inference) stay venue-agnostic so the separate INVO/Involio work can add an adapter instead of a second model | Avoid duplicated models |

## 3. Explicit non-changes

- Prompt 1 Master text: unchanged (amendment is a draft only).
- Watchlist: still 10 HL wallets, ADR-001 rules, same consent flow.
- Asset Risk for HL assets: `asset-risk-v1.0.0` and its certification flow (PR 24) unchanged.
- Prompt 3 decisions D1-D9, OD-1..OD-6: unchanged and not extended to Solana.
- Rate limits for Day-1 (`HYPERLIQUID_INFO_MAX_WEIGHT_PER_MINUTE=600`, Nansen 30/min): unchanged; discovery takes a fixed slice (see `DISCOVERY-WORKER.md` section 4), it never raises them.

## 4. Open items (owner)

See `README.md` section "Remaining blockers".
