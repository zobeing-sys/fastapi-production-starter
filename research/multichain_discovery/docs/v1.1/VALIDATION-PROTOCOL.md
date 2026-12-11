# Observed Copy Inference: real-data validation protocol and user-facing evidence bar

| Field | Value |
|---|---|
| Status | **PROTOCOL DEFINITION ONLY** (owner task, FD-15, 2026-12-11). Validation targets **provisionally approved for offline research** (FD-16, 2026-12-11 11:24 UTC). These are **targets, not achieved results**: no validation has been run. Nothing is implemented or deployed |
| User-facing copy detection | **NOT AUTHORIZED** (FD-16) |
| Policy under test | `copy-inference-0.1.0-provisional` (`COPY-DETECTION-THRESHOLDS.md`) |
| Scope | Offline research. Read-only public data. Results are internal; no labels are published, no Follow, monitoring, Shadow or trading is triggered |
| Preserved | FD-8 (30-min challenge expiry), FD-9/10 (90-day reverification), FD-14 (max 3 active challenges per INVO handle or wallet), replay protection, FD-11 (no private keys), FD-12 (no transaction signatures) |

## Part A. Validation protocol

### A1. Questions the protocol must answer

1. **False positives:** how often do pairs that cannot be copying receive SUSPECTED or STRONGLY_SUPPORTED?
2. **Crowd effects:** do market-wide reactions (news, liquidation cascades, listings) create labels, and does the crowd check stop them?
3. **Stability:** do labels flip between nightly runs on overlapping 30-day windows?
4. **Coverage:** what share of wallets is `INSUFFICIENT_DATA` because of HL's 10,000-fill limit or gaps?
5. **Recall (weak):** on the few pairs with direct evidence, does the detector reach at least SUSPECTED?

### A2. Data (read-only, offline)

| Item | Rule |
|---|---|
| Source | Hyperliquid public `/info` (`userFillsByTime`) and coin-level `trades` stream for the same period. Solana only after a Helius Free key exists (RB-8); otherwise HL only |
| Where it runs | An offline research environment (developer machine or sandbox with network access). **Not** a production service, **not** the production egress, **not** the production database |
| Budget | HL ≤ 60 weight/min and ≤ 30,000 weight/day, as in `DISCOVERY-WORKER.md`, even off-production (good-citizen limit) |
| Windows | 3 consecutive 30-day windows (W1-W3), plus nightly re-runs inside W3 for stability |
| Snapshot | Every raw response stored with SHA-256; dataset manifest hashed; the run records the policy version and code commit, so every number is reproducible |
| Privacy | Wallet addresses stay in the internal dataset; reports use pseudonymous ids. No result leaves the project |

### A3. Test sets

| Set | Construction | Expected label | Minimum size |
|---|---|---|---|
| **N1 Placebo shift** | Real leader/candidate pairs, leader timeline shifted by +24 h + k·37 min (k = 1..5), far beyond the 300 s lag. Only **one** shift per pair counts toward n (shifts of the same pair are correlated) | never ≥ SUSPECTED | see A4 sample sizes (unique pairs) |
| **N2 Role reversal** | Every pair that scored ≥ SUSPECTED, re-run with leader and follower swapped | never ≥ SUSPECTED (asymmetry must flip) | all such pairs |
| **N3 Disjoint periods** | Leader from W1, follower from W3, time-aligned artificially | never ≥ SUSPECTED | 1,000 pairs |
| **N4 Random active pairs** | Wallets active on the same coins in the same window, sampled at random | ≥ SUSPECTED should be rare; every hit reviewed manually | 2,000 pairs |
| **C1 Crowd stress** | Windows around the top 1 % of 5-minute volume/volatility intervals per coin (news, liquidation cascades); pairs of wallets on the same side within 300 s | labels capped at SIMILAR_ACTIVITY by the crowd check unless leader-specific | all pairs in ≥ 20 events |
| **C2 Crowd ablation** | Re-run C1 and N4 **without** population baseline | measures how many labels the crowd check removes | same as C1/N4 |
| **P1 Direct-evidence positives** | Pairs with allowlisted direct evidence only: INVO `WALLET_SIGNATURE_CHALLENGE` follower declarations, Involio `PLATFORM_AUTHORIZED_FEED` records, on-chain copy-program accounts | ≥ SUSPECTED expected | as available (likely few); recall reported with its count, not as a rate if n < 20 |
| **S1 Stability** | Nightly runs over W3 | label changes only when underlying evidence changes | 14 nights |

Population baseline for every run: ≥ 50 eligible wallets (≥ 5 entries) drawn from the same coins and window via the trades stream, stratified by activity level. Runs without a baseline are reported separately and cannot produce STRONG (FD-15).

### A4. Acceptance targets (provisionally approved, FD-16)

| Metric | Target (provisional) | How it is judged |
|---|---|---|
| False-positive rate, SUSPECTED or higher, on placebo negatives (N1 + N3) | **≤ 1 %** | **One-sided 95 % Clopper-Pearson upper bound ≤ 1 %**, not the point estimate |
| False-positive rate, STRONGLY_SUPPORTED, on placebo negatives (N1 + N3) | **≤ 0.1 %** | One-sided 95 % Clopper-Pearson upper bound ≤ 0.1 % |
| N2 role reversal | **0** pairs keep ≥ SUSPECTED in both directions | count |
| C1 crowd stress | **0** STRONGLY_SUPPORTED; every SUSPECTED confirmed leader-specific by blinded review | count + review |
| C2 crowd ablation | reported: labels removed by the crowd check | count (diagnostic) |
| S1 stability | ≤ 5 % of pairs change label night-to-night without new matched evidence | proportion (proposed, not part of FD-16) |
| Coverage | share of INSUFFICIENT_DATA by cause reported | diagnostic |
| Sensitivity | each threshold ± 25 %: no label depends on one threshold edge for > 20 % of positives | diagnostic (proposed, not part of FD-16) |

**Minimum sample sizes** (unique, independent negative pairs; computed from the exact binomial bound, one-sided 95 %):

| Observed false positives | n needed for upper bound ≤ 1 % | n needed for upper bound ≤ 0.1 % |
|---|---|---|
| 0 | **299** | **2,995** |
| 1 | 473 | 4,742 |
| 2 | 628 | 6,294 |
| 5 | 1,049 | 10,511 |

Rules: plan for **≥ 5,000 unique negative pairs per campaign** (enough for the 0.1 % target with 1 false positive); count at most one placebo variant per (leader, follower) pair; cap any single leader at 5 % of the negatives so one busy wallet cannot dominate; report point estimate, exact interval and n for every set. If n is below the table for the observed count, the campaign is **inconclusive**, not passed.

**Campaigns:** a pass needs **two successful campaigns** on **different, non-overlapping 30-day windows**, with thresholds frozen before the second campaign starts (no tuning on the judging window).

**Data:** real, publicly available, authorized data only: Hyperliquid public `/info` and public `trades` stream (venue records), Solana finalized ledger via an authorized RPC account. No scraped platform pages (FOMO Terms §16, Involio Terms §5.2), no reverse-engineered APIs.

### A5. Manual review

- Every STRONGLY_SUPPORTED result and a random 50 SUSPECTED results get a **blinded two-person review** of the evidence pack (matched pairs, lags, sizes, exits, p-value, asymmetry, crowd share, coverage proof). Reviewers do not see the label.
- Disagreements are recorded; a result both reviewers judge "plausibly common signal" counts as a false positive.

### A6. Outcomes

| Outcome | Action |
|---|---|
| All targets met | Keep `0.1.0-provisional` for offline research; report to owner; candidate for `v0.2.0` approval request (still not user-facing) |
| A false-positive target missed | Recalibrate (tighten the failing criterion), version as `0.2.0-candidate`, repeat A3-A5 on a fresh window. Never tune on the same window used to judge |
| Crowd target missed | Strengthen the crowd check (larger baseline, lower 0.20 cap) before anything else |
| Recall unknown (P1 too small) | Report as unknown; do not lower thresholds to "find more copiers" |

### A7. Deliverable of a validation run

`VALIDATION-REPORT-<window>.md` with: dataset manifest hash, code commit, policy version, set sizes, confusion counts per set, confidence bounds, crowd ablation, stability, coverage, sensitivity, manual-review summary, decision recommendation.

## Part B. Evidence required before ANY user-facing classification

**User-facing copy detection is NOT AUTHORIZED** (FD-16; FD-15; M-1 §A5.4). Before that could change, **all** of the following must exist and be approved in writing:

| # | Requirement | Evidence |
|---|---|---|
| U1 | Real-data validation passed | Two successful campaigns (A4) on non-overlapping windows meeting the FD-16 targets with exact 95 % bounds and sufficient n, crowd stress test passed, blinded independent review |
| U2 | Approved, non-provisional policy | Versioned policy with hash, owner sign-off, recorded in the decision register |
| U3 | Master / amendment change | M-1 §A5.4 (inferences not shown to ordinary users in V1.x) amended for the target version; V1 Master unchanged unless the owner decides otherwise |
| U4 | Legal / data-protection review | Written review of labelling third-party wallets and linking handles to wallets (INVO X6), incl. defamation risk and personal-data rules for pseudonymous identifiers |
| U5 | Wording and display rules | Approved copy: no "copier" or accusation wording below CONFIRMED; statistical labels shown as "similar timing observed" style text with method explanation; CONFIRMED only with the direct-evidence source named |
| U6 | Per-result evidence pack | Every displayed result reproducible from stored evidence: matched pairs, window, coverage proof, p-value, asymmetry, crowd share, policy version, data hashes |
| U7 | Direct evidence for CONFIRMED | Allowlisted, verified record naming both wallets; for INVO: Involio authorized feed or wallet-signature challenge within FD-8 (30 min), FD-14 (≤ 3 active), FD-9/10 (90-day validity), replay-protected, no keys, no transaction signatures |
| U8 | Dispute and correction process | A way for a wallet owner to contest a label, with a response time and removal path; removal requests honoured |
| U9 | Freshness and expiry | Displayed results ≤ 24 h old, 30-day window, automatic expiry; expired verifications revert to unverified |
| U10 | Isolation proven | Tests showing labels never trigger Follow, monitoring consent, Watchlist changes, Shadow activation or trading, and never feed Trader Score, Copyability or Prompt 3 decisions (unless separately approved) |
| U11 | Product purpose decision | Owner decision on what the user sees and why (former B8), separate from this research approval |

Until U1-U11 are met, results stay in internal research storage only.
