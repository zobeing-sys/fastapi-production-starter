# Memecoin risk policy proposal: `memecoin-risk-v0.1.0-proposed`

| Field | Value |
|---|---|
| Status | **PROPOSAL.** Not approved, not implemented, not active. Thresholds are starting points to be calibrated on golden mainnet fixtures; none is validated |
| Applies to | Solana SPL / Token-2022 tokens traded on pump.fun bonding curves or PumpSwap pools. Research replay only until Master Amendment M-1 A7 is met |
| Separate from | `asset-risk-v1.0.0` (Hyperliquid assets, PR 24). Shares only the five Master risk states |
| Owner decision | MC-2 (2026-12-11): separate conservative policy, all unknown assets remain blocked |

## 1. Principles

1. **Default is `RISK_UNKNOWN`, and it blocks.** An asset is `RISK_NORMAL` only when every check below was evaluated from fresh, authoritative evidence and passed.
2. **Worst-of aggregation.** The asset state is the worst state of any check. One missing check makes the whole asset `RISK_UNKNOWN`.
3. **For memecoins only `RISK_NORMAL` admits new simulated risk.** `RISK_CAUTION` also blocks (stricter than approved D8 for HL assets, because memecoin failure modes are fast and total).
4. **Exits are never blocked.** Simulated REDUCE / CLOSE always run (they may be marked "degraded estimate").
5. **Authorization never changes.** Whatever the risk state, the asset stays `SHADOW_ONLY`.
6. **Evidence-bound and versioned.** Each evaluation stores the check inputs (evidence ids, slot, raw values), the policy version and a hash of the policy constants, like the Day-1 asset-risk snapshots.

## 2. Checks

Evidence: `F` = finalized RPC read, `E` = derived from finalized pump.fun / PumpSwap events, `C` = computed. Credit costs from [Helius credits](https://helius.dev/docs/billing/credits) (standard RPC 1 credit).

| # | Check | Evidence | NORMAL | CAUTION | HIGH | BLOCKED | Not evaluable → |
|---|---|---|---|---|---|---|---|
| R1 | Token program | `getAccountInfo(mint)` owner (F) | SPL Token or Token-2022 | | | anything else | UNKNOWN |
| R2 | Mint authority | mint account (F) | none | | | set (supply can be inflated) | UNKNOWN |
| R3 | Freeze authority | mint account (F) | none | | | set (holders can be frozen) | UNKNOWN |
| R4 | Token-2022 extensions | mint account (F) | none, or metadata-only | | | transfer fee, transfer hook, permanent delegate, non-transferable, default-account-state frozen, confidential transfer | UNKNOWN |
| R5 | Venue state | bonding-curve account / PumpSwap pool (F) | active curve, or migrated with pool found | | | curve `complete` but not migrated; pool disabled | UNKNOWN |
| R6 | Liquidity depth | real reserves from latest verified trade event or account (E/F) | curve real SOL ≥ 20 SOL, or pool quote ≥ 50 SOL | 10-20 / 25-50 SOL | < 10 / < 25 SOL | 0 | UNKNOWN |
| R7 | Simulated impact | constant-product quote for one research unit (0.1 SOL) incl. event fee bps (C) | all-in ≤ 1.5 % | ≤ 3 % | > 3 % | quote fails | UNKNOWN |
| R8 | Liquidity freshness | age of the reserve evidence (C) | ≤ 30 s | | | | > 30 s → UNKNOWN |
| R9 | Token age | creation slot / first trade time (F/E) | ≥ 24 h | 6-24 h | 1-6 h | < 1 h | UNKNOWN |
| R10 | Holder concentration | `getTokenLargestAccounts` minus curve / pool / known program accounts (F) | top-10 ≤ 30 % | ≤ 45 % | ≤ 60 % | > 60 % | UNKNOWN |
| R11 | Creator holding | creator from curve account + its token balance (F) | ≤ 5 % | ≤ 10 % | ≤ 20 % | > 20 % | UNKNOWN |
| R12 | Sell-ability (anti-honeypot) | successful sells by distinct non-creator wallets in the last 30 min (E) | ≥ 10 | 5-9 | 1-4 | 0 | UNKNOWN |
| R13 | Trading breadth | distinct traders in the last 60 min (E) | ≥ 30 | 15-29 | 5-14 | < 5 | UNKNOWN |
| R14 | Fees | protocol + creator + other fee bps from the latest verified event (E) | ≤ 150 bps | ≤ 250 bps | > 250 bps | | UNKNOWN |
| R15 | Data integrity | log truncation / balance-delta mismatch rate on this mint in the last 100 events (C) | 0 % | ≤ 2 % | ≤ 10 % | > 10 % | UNKNOWN |
| R16 | Denylist | owner-maintained list of mints / creators (manual) | not listed | | | listed | NORMAL (list empty) |

Notes

* R6, R12, R13 use only `consistency = VERIFIED` events (event amount equals balance delta, logs complete).
* R10 needs owner resolution of the largest token accounts so the curve / pool vault is excluded; if any of the top accounts cannot be resolved, R10 is UNKNOWN.
* R14 reads fees from each event because pump.fun fee rates vary (fee program, creator fees, cashback, holder rewards; [pump-public-docs](https://github.com/pump-fun/pump-public-docs)).

## 3. Evaluation and freshness

| Rule | Value |
|---|---|
| Snapshot max age for new simulated risk | 60 s overall; R8 30 s |
| Re-evaluation trigger | before every simulated entry, and at most every 60 s per tracked mint |
| Budget per evaluation (Helius Free) | about 5 credits for account reads (mint 1, curve/pool 1, largest accounts 1, owners via `getMultipleAccounts` 1-2) plus 10-30 credits for the last 30-60 min of curve history (`getTransactionsForAddress`, 10 credits per 100 txs) for R12/R13/R15. INFERRED total ≈ 36 credits worst case |
| Budget cap | max 200 evaluations per day (≈ 7,200 credits/day worst case), inside the Discovery Helius budget (`HELIUS-FREE-TIER.md`). Cached results are reused within the 60 s freshness window |
| Failure | provider error, 429, timeout or credit cap → state `RISK_UNKNOWN` (blocks), reason recorded |

## 4. Output

`{asset_key, policy_version, policy_hash, state, checks: [{id, state, inputs, evidence_ids}], evaluated_slot, evaluated_at}`; append-only; the worst failing checks are listed first as reasons.

## 5. What this policy does not do

- It does not make any token eligible for live trading, ever, in V1.x.
- It does not judge whether a token is a "good trade"; it only decides whether a simulation may open risk.
- It does not replace legal or compliance review of memecoin features.

## 6. Approval needed

Approve (a) the check list, (b) the threshold values for research use, (c) CAUTION-blocks for memecoins. Calibration plan: run read-only on golden fixtures + 7 days of research data, report the share of mints per state, then revise to `v0.2.0` before any approval request.
