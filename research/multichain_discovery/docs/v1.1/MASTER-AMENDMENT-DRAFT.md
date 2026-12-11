# V1.1 Amendment M-1 to the Prompt 1 Master (Multi-chain research and future Solana Shadow)

| Field | Value |
|---|---|
| Status | **APPROVED_IN_PRINCIPLE_NOT_ACTIVE** for V1.1 only (owner decision FD-1, 2026-12-11). Solana discovery READ ONLY; Solana Shadow NOT AUTHORIZED; unknown memecoin risk BLOCKED. Activation still requires every item of section A7 |
| Amends | Applies to V1.1 only. The authoritative V1 Master (`docs/specs/PROMPT_1_MASTER.md`) is **not modified** (FD-2) and remains authoritative for V1 |
| Master §0 procedure | Recorded conflicts below are resolved by this amendment only after explicit owner approval |

## A0. CONFLICT_DETECTED records this amendment resolves

| affected_component | master_requirement | conflicting_requirement | recommended_resolution |
|---|---|---|---|
| Market scope | §1 "Hyperliquid-first"; §15 "Initial market: Hyperliquid perpetuals … Do not aggressively expand asset coverage during MVP" | Solana / Pump.fun discovery and future Solana Shadow | A1, A2: admit Solana for read-only research now and Shadow-only later; Hyperliquid stays the only execution venue |
| Terminology | §43 "COPY RELATIONSHIP" (source trader → user attribution) | Detection of copying between external wallets | A5: new term "Observed Copy Inference" |
| Asset Risk | §17-18 risk gate; approved D8 (RISK_UNKNOWN blocks) | Memecoins have no risk producer | A4: separate memecoin risk policy; unknown stays blocked |
| Capacity | §13 "10 ACTIVE REAL-TIME SOURCE WALLETS" | Solana research wallets | A3: separate cap of 10 research wallets that are not real-time source wallets |

## A1. Scope (adds to §1 and §15)

1. Hyperliquid remains the **only** venue for Testnet and Mainnet execution in V1.x.
2. Solana mainnet is admitted as a **research chain**: read-only observation of public wallets and pump.fun / PumpSwap trades, for discovery and Observed Copy Inference.
3. Solana Shadow (simulated mirroring inside FomoCopy's Shadow engine) is **defined but inactive** until A7 is met.
4. No other chain is admitted by this amendment.
5. Nothing in this amendment permits signing, order placement, token approvals, bridging, swaps or any movement of funds on any chain.

## A2. Source of truth (adds to §14)

For Solana: the `finalized` ledger is authoritative. `confirmed` data, webhooks and indexers (Helius parsed data, Nansen, Birdeye) are discovery or cross-check data only, under the same rule as §9 for Nansen: an empty or missing indexer result never means "no activity".

## A3. Capacity (adds to §13)

1. At most **10 Solana research wallets** may be actively observed.
2. Research wallets are **not** real-time source wallets. They never count toward, consume or evict any of the 10 Hyperliquid Watchlist slots, and Watchlist rules (consent, no silent eviction) are unchanged.
3. Research observation must not reduce Hyperliquid monitoring capacity (rate budget, WebSocket user limits).

## A4. Asset authorization and risk for memecoins (adds to §16-18)

1. Every Solana token is `SHADOW_ONLY` in V1.x. `LIVE_ELIGIBLE` and `LIVE_AUTHORIZED` are not reachable for memecoins, by user action or automatically.
2. Memecoins use a separate, versioned memecoin risk policy. Any asset whose checks are missing, stale or failing is not `RISK_NORMAL`. `RISK_UNKNOWN` blocks new risk; for memecoins `RISK_CAUTION`, `RISK_HIGH` and `RISK_BLOCKED` also block new risk. Reductions and closes of simulated positions are never blocked.
3. Symbols and names are display data. Identity is the chain-qualified mint address.

## A5. Observed Copy Inference (new section)

1. "Observed Copy Inference" is FomoCopy's evidence-based estimate that one external wallet copies another. It is distinct from the §43 Copy Relationship.
2. Labels: `INSUFFICIENT_DATA`, `SIMILAR_ACTIVITY`, `COPY_RELATIONSHIP_SUSPECTED`, `COPY_RELATIONSHIP_STRONGLY_SUPPORTED`, `CONFIRMED_BY_DIRECT_EVIDENCE`.
3. Correlation alone can never produce `CONFIRMED_BY_DIRECT_EVIDENCE`, and no wallet may be described as a confirmed copier without direct evidence.
4. In V1.x inferences are Discovery data only: not shown to ordinary users, not an input to Trader Score, Copyability, Decision Engine, Risk Engine or capital allocation.

## A6. Attribution to applications (new section)

A trade is attributed to an application (for example FOMO) only when a per-trade record links that exact trade to an address the application officially owns. A builder fee amount, a platform listing or a third-party label is never sufficient.

## A7. Activation gate for Solana Shadow (all required, each approved in writing)

1. This amendment approved.
2. Memecoin risk policy approved as a versioned policy, with a producer implemented and tested on golden mainnet fixtures.
3. Separate Solana Shadow capital pool defined (currency, SOL/USD price source, limits), not shared with the approved Hyperliquid Shadow configurations.
4. Day-1 GO and Prompt 3 Day-2 acceptance completed for Hyperliquid.
5. Discovery worker running read-only with its budgets for at least 7 days without affecting Day-1 health (evidence report).
6. A Solana Shadow test plan executed (recovery, dedup, slot ordering, fees, slippage) with results reviewed.

## A8. Unchanged

Everything else in the Master, including §4 Base44 boundary, §11 Follow ≠ LIVE_AUTHORIZED, §13 Watchlist X/10 display, §17 Mainnet NEW OPEN rule, and the non-negotiable invariants.

---
*Approval record:* approved in principle by the product owner on 2026-12-11, scope V1.1 only, not active (FD-1). Activation requires a separate written decision after section A7 is met.
