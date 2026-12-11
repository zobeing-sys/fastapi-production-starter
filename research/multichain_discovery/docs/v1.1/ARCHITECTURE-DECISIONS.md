# ADR-002 (DRAFT): FomoCopy V1.1 multi-chain discovery decisions

| Field | Value |
|---|---|
| Status | **DRAFT, DOCUMENTATION ONLY.** Decision register for V1.1 research (MC-1..MC-7, then FD-1..FD-16 final research decisions, 2026-12-11). Nothing is implemented, deployed, merged or migrated. V1.1 implementation is **not started** |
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

## 1A. Final research decisions (owner, 2026-12-11 11:10 UTC)

Documentation only. These supersede nothing above; they close the questions MC-1 left open.

### Multi-chain

| # | Decision | Register status |
|---|---|---|
| FD-1 | Solana Master Amendment M-1 approved **in principle, for V1.1 only** | RB-1 = `APPROVED_IN_PRINCIPLE_NOT_ACTIVE` |
| FD-2 | The authoritative V1 Master (`docs/specs/PROMPT_1_MASTER.md`) is **not modified**. M-1 lives as a V1.1 document only | binding |
| FD-3 | Solana discovery remains **READ ONLY** | binding |
| FD-4 | Solana Shadow remains **NOT AUTHORIZED** (activation gate M-1 §A7 still applies in full) | binding |
| FD-5 | Unknown memecoin risk remains **BLOCKED** | binding (memecoin policy itself still a proposal, RB-2) |
| FD-6 | All Hyperliquid V1 controls preserved (Watchlist 10 / ADR-001, consent, Asset Risk v1.0.0 and certification, rate limits, D1-D9 / OD-1..OD-6 Shadow-only, no trading) | binding |

### INVO / Involio (recorded here for completeness; detailed design is maintained in the INVO thread's V1.1-DESIGN.md)

| # | Decision | Register status |
|---|---|---|
| FD-7 | Opt-in wallet verification design approved | approved (design) |
| FD-8 | Verification challenge expires after **30 minutes** | binding |
| FD-9 | Wallet/profile verification expires after **90 days** | binding |
| FD-10 | Fresh verification required after expiry (no silent renewal) | binding |
| FD-11 | Never collect private keys | binding |
| FD-12 | Never request **transaction** signatures (only an off-chain message signature may be requested) | binding |
| FD-13 | If an INVO wallet cannot sign messages, require **official Involio confirmation** instead | binding |
| FD-14 | Maximum **3 active challenges** per INVO handle **or** wallet (2026-12-11 11:19 UTC). 30-minute expiry, 90-day reverification, replay protection and no private-key collection preserved | binding |

### Copy detection (offline research)

| # | Decision | Register status |
|---|---|---|
| FD-15 | Copy-detection thresholds `copy-inference-0.1.0-provisional` approved **PROVISIONALLY FOR OFFLINE RESEARCH ONLY** (2026-12-11 11:22 UTC): HL lag 300 s, Solana 120 s, 30-day rolling window, ≥ 5 matches, STRONG ≥ 15 matches on ≥ 3 days, similarity ≥ 0.40 / ≥ 0.60, shift test p ≤ 0.05 / ≤ 0.01, asymmetry ≥ 0.30 / ≥ 0.60, crowd check required for STRONG, incomplete history → INSUFFICIENT_DATA, CONFIRMED only with direct allowlisted evidence. Restrictions: research/internal only; no public accusations or labels; no automatic Follow; no monitoring activation; no trading or Shadow activation; no production deployment. Full values: `COPY-DETECTION-THRESHOLDS.md`; validation: `VALIDATION-PROTOCOL.md` | provisional (offline research) |
| FD-16 | Validation targets **provisionally approved for offline research** (2026-12-11 11:24 UTC): SUSPECTED max false-positive rate **1 %**, STRONGLY_SUPPORTED max **0.1 %**. Targets, **not achieved results**. Requirements: real, authorized public data; confidence intervals; sufficient sample sizes; crowd stress test; blinded independent review; **two successful campaigns**; U1-U11 before any user-facing classification; CONFIRMED only with direct allowlisted evidence; never automatically trigger Follow, monitoring, Shadow or real trading. **User-facing copy detection: NOT AUTHORIZED** | provisional (offline research) |

FD-14 (max 3 active challenges per INVO handle or wallet), FD-8 (30-minute challenge expiry), FD-9/FD-10 (90-day reverification), replay protection and FD-11 (no private keys) are unchanged by FD-15.

Consistency with this register: FD-11/FD-12 match AD-6 (no keys, no signing on our side). A verified INVO wallet link counts as `SIGNED_OWNERSHIP_PROOF` (or official-attestation) evidence in the shared identity model (AD-2, AD-9), with a 90-day `valid_until`; after expiry the link reverts to unverified.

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

See `README.md`: "Remaining blockers" (RB-1..RB-12) and "Genuine unresolved implementation dependencies".
