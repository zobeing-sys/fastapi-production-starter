# Observed Copy Inference: exact proposed thresholds

| Field | Value |
|---|---|
| Policy | `copy-inference-0.1.0-provisional` (code constant today: `copy-inference-0.1.0-proposed`) (`research/multichain_discovery/mcd_proto/copy_detection.py`, `CopyPolicy`, branch `claude/project-thread-89gswp` @ `11ab515`) |
| Status | **PROVISIONALLY APPROVED FOR OFFLINE RESEARCH ONLY** (owner decision FD-15, 2026-12-11 11:22 UTC). Not calibrated on real data; must pass `VALIDATION-PROTOCOL.md` before any change of status |
| Restrictions (FD-15) | Research and internal analysis only. No public accusations or labels. No automatic Follow. No monitoring activation. No trading or Shadow activation. No production deployment. No Base44 display; no input to Trader Score, Copyability or Prompt 3 |
| Explicitly named by the owner | HL lag 300 s, Solana lag 120 s, 30-day rolling window, ≥ 5 matching entries, STRONG 15 matches on ≥ 3 days, similarity ≥ 0.40 / ≥ 0.60, shift test p ≤ 0.05 / ≤ 0.01, asymmetry ≥ 0.30 / ≥ 0.60, crowd check required for STRONG, incomplete history → INSUFFICIENT_DATA, CONFIRMED only with direct allowlisted evidence |
| Other values in this file | Covered by the same provisional approval ("approve the proposed thresholds"): ≥ 5 entries per wallet, ≥ 3 instruments, lag MAD, size spread 0.50, exit similarity 0.50 with ≥ 5 exits, exit fraction ±0.20, 99 shifts, crowd cap 0.20 |
| INVO | Same detector and thresholds (INVO V1.1-DESIGN §3.1 uses it as is). INVO adds only two direct-evidence sources (below); it changes no number |

## 1. Matching rules (what counts as one "matching trade")

| Rule | Value |
|---|---|
| Event types matched as entries | OPEN, INCREASE, FLIP |
| Event types matched as exits | REDUCE, CLOSE |
| Instrument | identical chain-qualified instrument (e.g. `hypercore:mainnet:perp:BTC`); no cross-venue or symbol mapping |
| Direction | identical (LONG/LONG or SHORT/SHORT) |
| Ordering | follower strictly after leader; lag 0 never counts |
| Same instant (HL) / same slot without in-block index (Solana) | AMBIGUOUS, never counts |
| **Maximum time lag** | **300 s** Hyperliquid; **120 s** Solana; 120 s any other chain (inclusive) |
| Pairing | one-to-one, greedy in follower time order, nearest leader event first |
| Event quality | only `consistency = VERIFIED` events (Solana: event amount = balance delta, logs complete) |
| Exit fraction similarity | leader and follower reduced share of position within **±0.20** (absolute) |

## 2. Minimums and observation period

| Item | Value |
|---|---|
| Minimum entries per wallet | **5** for the leader **and** 5 for the follower in the window |
| Minimum matching trades | **5** for SUSPECTED; **15** for STRONGLY_SUPPORTED |
| Observation period | **30-day rolling window (provisionally approved, FD-15)**, re-evaluated nightly. The prototype does not yet enforce it (the caller supplies the window); an implementation must. `coverage_complete = true` required for the whole window; STRONG needs matches on **≥ 3 distinct UTC days** |
| Coverage | incomplete history (e.g. beyond HL's 10,000 most recent fills) → INSUFFICIENT_DATA regardless of matches |

## 3. Similarity thresholds

| Measure | SUSPECTED | STRONGLY_SUPPORTED |
|---|---|---|
| Follower match rate (matched follower entries ÷ follower entries) | **≥ 0.40** | **≥ 0.60** |
| Distinct instruments matched | n/a | **≥ 3** |
| Distinct days with matches | n/a | **≥ 3** |
| Lag consistency (MAD of lags) | n/a | **≤ max(10 s, 0.5 × median lag)** |
| Size consistency (population std. dev. of ln(follower notional ÷ leader notional), same quote asset, ≥ 2 pairs) | n/a | **≤ 0.50** |
| Exit similarity (follower exits on matched instruments matched to a prior leader exit within lag and ±0.20 fraction ÷ those follower exits) | n/a | **≥ 0.50**, with **≥ 5** follower exits |

## 4. False-positive safeguards

| Safeguard | Threshold | Effect |
|---|---|---|
| Time-shift null model | **99** deterministic circular shifts of the leader timeline (shifts within 4 × max lag of zero are skipped); p = (1 + shifts with ≥ observed matches) ÷ (1 + shifts used) | SUSPECTED needs **p ≤ 0.05**; STRONG needs **p ≤ 0.01** (the floor with 99 shifts: no shift may match as often as reality) |
| Lead/lag asymmetry (fwd − rev) ÷ (fwd + rev), rev = same matching with roles swapped | SUSPECTED **≥ 0.30**; STRONG **≥ 0.60** | blocks "common driver" and "follower actually leads" |
| Leader specificity (population baseline) | an alternative wallet "explains" the follower if it has ≥ 5 entries, ≥ **5** matches against the follower and a match rate ≥ the leader's | share of eligible alternatives **≥ 0.20** → common signal → capped at **SIMILAR_ACTIVITY**; 1 or more but < 0.20 → possible co-copier → capped at **SUSPECTED** |
| Baseline required for STRONG | STRONG is impossible without a population baseline | prevents the "news crowd" false positive shown in tests |
| Ambiguous ordering | same instant / unknown in-block order never counts | prevents simultaneity being read as copying |
| No cross-instrument mapping | HL `SOL` perp never matches any Solana mint | prevents symbol coincidences |
| Unverified data excluded | inconsistent or truncated events dropped | prevents decoding errors creating matches |
| Wording | every non-confirmed result carries "correlation only: not a confirmed copier"; `may_be_called_confirmed_copier` only for CONFIRMED | MC-6 |

## 5. Classification (evaluated in this order)

| Label | Condition |
|---|---|
| `CONFIRMED_BY_DIRECT_EVIDENCE` | ≥ 1 allowlisted direct-evidence record naming exactly this leader and follower, from an allowed source, with a recorded verification step. Allowed now: `PLATFORM_OFFICIAL_COPY_RECORD` and `SIGNED_FOLLOWER_DECLARATION` (platform source), `ONCHAIN_COPY_PROGRAM_ACCOUNT` (finalized chain / venue source). **INVO extension (design only):** sources `PLATFORM_AUTHORIZED_FEED` (Involio-granted data) and `WALLET_SIGNATURE_CHALLENGE`; never `PLATFORM_PUBLIC_PAGE` for INVO. Third-party labels never count |
| `INSUFFICIENT_DATA` | coverage incomplete, **or** < 5 entries for either wallet, **or** 0 ordered matches |
| `SIMILAR_ACTIVITY` | ≥ 1 ordered match but SUSPECTED not met |
| `COPY_RELATIONSHIP_SUSPECTED` | matches ≥ 5 **and** match rate ≥ 0.40 **and** p ≤ 0.05 **and** asymmetry ≥ 0.30 **and** not a common signal |
| `COPY_RELATIONSHIP_STRONGLY_SUPPORTED` | SUSPECTED **and** matches ≥ 15, match rate ≥ 0.60, ≥ 3 instruments, ≥ 3 days, p ≤ 0.01, asymmetry ≥ 0.60, lag MAD rule, size spread ≤ 0.50, ≥ 5 follower exits with exit similarity ≥ 0.50, population baseline supplied and no alternative explainer |

## 6. Known limits of these numbers

- Uncalibrated: false-positive / false-negative rates are unknown until run on labelled pairs (known copy bots vs independent traders).
- The p-value floor is 0.01; finer separation needs more shifts.
- HL lag 300 s may miss slow manual copiers and include fast news reactors; the asymmetry and specificity checks are the main defence.
- The 30-day window is approved but not yet enforced in prototype code (documentation-only mode).
