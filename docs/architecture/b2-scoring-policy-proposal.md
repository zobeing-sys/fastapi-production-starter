# B2 Scoring Policy (PROVISIONAL)

| Field | Value |
| --- | --- |
| Status | **PROVISIONAL.** Approved by the product owner on 2026-12-15 (S8 and S9 on 2026-12-19) for development and synthetic testing only. **Not approved for production activation** |
| Scope | Shadow only. No Testnet, no Mainnet, no real orders |
| Policy version | `decision-engine-v1.3.0-provisional` (`app/decision/scoring_policy.py`). It replaces `v1.1.0-provisional` and `v1.2.0-provisional`, which were never deployed; `decision-engine-v1.0.0` is not changed |
| Spec basis | Prompt 3 §14–16, §20–25, §53; Master §39–40 |

Prompt 3 names the scores, their inputs and their states, but gives **no formulas, weights or thresholds**. Every number below
is based on judgement. None has been backtested or checked against live data.

## 1. Rules that do not change

1. **Scores never override a blocker.** Asset authorization, the asset risk gate, signal state and `risk-v1.0.0` are checked
   regardless of any score. A 100-point trader on a RISK_HIGH asset is rejected.
2. **Approved limits stay as they are:** 15 s event age, 30 / 100 bps entry bands, 3 positions, 25% per asset, 90% portfolio,
   10% daily loss, RISK_NORMAL only.
3. **Missing evidence is never estimated.** A missing required input gives `INSUFFICIENT_DATA`, never 0 and never an average.
4. Scores apply to **NEW OPEN only**. INCREASE, REDUCE and FULL_CLOSE never use them.
5. No score is a probability of profit, and the UI must not present it as one.
6. Calculations are deterministic, use `Decimal`, and store every input, component and version on the decision.

`ramp(x, a, b)` is 0 at or below `a`, 100 at or above `b`, and linear between them. `inverse(x, a, b)` is `100 − ramp(x, a, b)`.

**Bands for Trader Score and Copyability:** HIGH ≥ 70, MEDIUM 50 to < 70, LOW < 50. The numeric value is shown only in the
`ESTABLISHED` state. Before that, only the band is shown (contract 3.5).

## 2. Trader Score: is this trader historically attractive?

Source: stored Nansen snapshots (30-day window). "Day" is a distinct UTC day, using its latest snapshot.

| Component | Weight | Formula |
|---|---|---|
| Return | 30 | `ramp(30-day total PnL ÷ account value, 0%, 25%)` (S8, S9). Nothing extra above 25%, so a reckless 100% month earns no more than a steady 25% one. Nansen ROI is not scored (§2.1) |
| Realized quality | 15 | 0 if realized PnL ≤ 0; else realized / (realized + abs(unrealized)) × 100 |
| Consistency | 30 | `ramp(share of the last 14 days with positive 30-day PnL, 50%, 90%)` |
| Track record | 10 | `ramp(30-day trades, 30, 200)` |
| Account size | 15 | `ramp(log10(account value USD), 4, 6)`, i.e. $10,000 to $1,000,000 |

| State | Condition |
|---|---|
| `INSUFFICIENT_DATA` | Any input missing, account value zero or negative, newest snapshot over 48 h old, fewer than 30 trades, or fewer than 3 days |
| `PROVISIONAL` | 3–13 days, or fewer than 100 trades |
| `ESTABLISHED` | At least 14 days and at least 100 trades |

Known limits:
- **Drawdown is not available** from the current feed (always NULL). It is not scored, and each score carries `drawdown: NOT_AVAILABLE`.
- Candidates come from a leaderboard, so they are already selected for recent success. Scores will look better than the traders are.
- Daily snapshots cover overlapping 30-day windows, so consistency reacts slowly.
- **Account value is today's**, not the value at the start of the 30 days, so the Return component is a proxy for return on capital. A deposit or withdrawal during the window distorts it.

### 2.1 What Nansen ROI means (checked in the provider documentation, 2026-12-15)

- **Unit:** a fraction. `0.15` means 15%.
- **Definition:** total PnL ÷ (traded notional + open notional). It is profit **per dollar traded, not return on capital**. A round trip
  counts both fills. It is null when nothing was traded.
- **History:** the provider corrected the calculation on 2026-08-24; earlier values used coin units.

**Decision S8 (2026-12-19):** the 0–50% ramp then in force suits return on capital, not profit per dollar traded. A trader who earns $80,000 on
$20 million of volume has an ROI of 0.4% and would get 0.24 of the 30 points. The Return component therefore scores
**30-day total PnL ÷ current account value**. ROI is stored in the decision inputs for audit only and never changes a score.

Sources: [leaderboard](https://docs.nansen.ai/api/hyperliquid/hyperliquid-leaderboard),
[correction](https://docs.nansen.ai/api/changelog/24-08-2026-perp-leaderboard-roi-corrections).

## 3. Copyability: can FomoCopy reproduce this trader at this size?

Source: FomoCopy's own observations of the wallet over the last 30 days. Every observed OPEN counts, including rejected ones, so a
new trader can build evidence without any trade being accepted.

| Component | Weight | Formula |
|---|---|---|
| On time | 30 | `ramp(share of OPENs decided within 15 s and not TOO_LATE, 50%, 95%)` |
| Detection delay | 20 | `inverse(90th percentile delay, 5 s, 15 s)` |
| Small-unit fit | 20 | Share of OPENs where one Base Unit, rounded down, still meets the asset minimum |
| Holding time | 15 | `ramp(median position duration, 10 min, 4 h)` |
| Complexity | 15 | `inverse(median size changes per position, 4, 20)`; 0 if over 30% of positions reverse |

| State | Condition |
|---|---|
| `INSUFFICIENT_DATA` | Any input missing, account value zero or negative, fewer than 10 OPENs, or fewer than 7 monitored days |
| `PROVISIONAL` | 10–29 OPENs |
| `MEASURING` | 30 or more OPENs, not yet established |
| `ESTABLISHED` | At least 100 OPENs and at least 30 monitored days |

- Real execution metrics (slippage, fill rate) stay `PENDING_DATA` in every state. Shadow evidence is not Mainnet proof.
- **The delay is understated today:** the recorded source time is the snapshot time, not the trader's fill time. Until that is fixed,
  the delay component must be marked `LOWER_BOUND`.

## 4. Copy Quality: is this specific OPEN worth copying?

Checked in order; the first match wins.

| Result | Condition |
|---|---|
| **REJECT** | Any hard blocker, Trader Score or Copyability `INSUFFICIENT_DATA` or LOW, Entry Quality TOO_LATE or unavailable, signal not LIVE, event older than 15 s or of unknown age, or order not executable |
| **HIGH** | Trader Score HIGH and `ESTABLISHED`; Copyability HIGH and `MEASURING` or `ESTABLISHED`; Entry Quality GOOD; asset RISK_NORMAL |
| **MEDIUM** | Everything else |

A hard blocker keeps its own reason code. `COPY_QUALITY_REJECT` is used only when the scores are the cause.

## 5. Opportunity Score: which eligible OPEN gets the capital first?

Calculated only for OPENs that passed every gate with Copy Quality MEDIUM or HIGH.

```
base  = 0.35 × Trader Score
      + 0.35 × Copyability
      + 0.15 × max(0, 100 − adverse entry bps)
      + 0.15 × max(0, 100 × (1 − event age s / 15))
score = base × 0.90 if Trader Score or Copyability is PROVISIONAL, else base
score = score − 10 if a Shadow position already exists on the same asset
result is limited to 0–100
```

Candidates are ranked within one consumer pass; the engine never waits for a better one. Ties: lower adverse bps, then earlier
source time, then source event id.

## 6. AUTO profiles

| Profile | Copy Quality | Entry Quality | Minimum score | Selection |
|---|---|---|---|---|
| STANDARD | MEDIUM or HIGH | GOOD or MOVED | 50 | All that qualify, in rank order |
| SELECTIVE | MEDIUM or HIGH | GOOD | 65 | All that qualify, in rank order |
| BEST_OPPORTUNITIES_ONLY (default) | HIGH | GOOD | 75 | Only the top-ranked one per pass |

If nothing qualifies, nothing happens. A candidate that misses its profile is stored as `OPPORTUNITY_NOT_SELECTED`. Selection never
changes sizing, capacity or any risk limit.

With the default profile, expect **no accepted Shadow entries for at least two weeks**: HIGH needs 14 days of Trader Score history
and 30 observed OPENs. SELECTIVE or STANDARD would produce evidence sooner.

## 7. Worked examples (invented numbers)

| Input | Trader A | Trader B |
|---|---|---|
| Total PnL / realized / unrealized | $80,000 / $60,000 / $20,000 | $30,000 / $9,000 / $21,000 |
| Positive days / trades / account | 80% / 150 / $250,000 | 60% / 60 / $40,000 |
| PnL ÷ account value | 32% (capped at 25%) | 75% (capped at 25%) |
| **Trader Score** | 30.00 + 11.25 + 22.50 + 7.06 + 10.48 = **81.29, HIGH** | **48.28, LOW** |
| On time / delay / small-unit fit | 86% / 8 s / 90% | 68% / 12 s / 60% |
| Holding time / size changes | 180 min / 6 | 45 min / 12 |
| **Copyability** | 24.00 + 14.00 + 18.00 + 11.09 + 13.13 = **80.21, HIGH** | **39.78, LOW** |

- **Trader A**, both scores `ESTABLISHED`, 12 bps adverse, 6 s old, no position on the asset: Opportunity Score **78.72**. It qualifies
  for every profile, including BEST_OPPORTUNITIES_ONLY (75). With a position already open on the asset: **68.72**, STANDARD and SELECTIVE.
- The same OPEN with a `PROVISIONAL` Trader Score: Copy Quality MEDIUM, score **70.85**. It qualifies for STANDARD and SELECTIVE only.
- **Trader A on a RISK_HIGH asset:** rejected with `ASSET_RISK_HIGH`. The scores are not used.
- **Trader B:** `COPY_QUALITY_REJECT`.

## 8. Reason codes

`decide_outcome` currently stores the first reason alphabetically. Proposed priority, with the Prompt 3 §53 code to store:

| Order | Cause | Stored code |
|---|---|---|
| 1 | Asset not registered or authorization revoked | `ASSET_NOT_AUTHORIZED` |
| 2 | Asset risk | `ASSET_RISK_BLOCKED`, `_HIGH`, `_UNKNOWN`, `_CAUTION` |
| 3 | Signal not LIVE, or SAFE_MODE | `SIGNAL_UNRELIABLE` |
| 4 | Trader paused by the owner | `NEW_RISK_PAUSED` (new code) |
| 5 | Old event, unknown age, or entry deviation | `TOO_LATE` |
| 6 | Direction conflict | `DIRECTION_CONFLICT` |
| 7 | Copy Quality | `COPY_QUALITY_REJECT` |
| 8 | Profile | `OPPORTUNITY_NOT_SELECTED` |
| 9 | Concentration | `CONCENTRATION_LIMIT` |
| 10 | Capital or exposure allowance | `CAPITAL_UNAVAILABLE` |
| 11 | Order below the asset minimum | `UNIT_TOO_SMALL` |
| 12 | Any other risk limit | `RISK_BLOCKED` |

The detailed internal reasons stay in `risk_reasons`, so nothing is lost.

## 9. Decisions

S1 to S7 were approved as recommended on 2026-12-15, and S8 and S9 on 2026-12-19, for development and synthetic testing only.
No decision is open.

Approved:

| # | Decision | Approved as |
|---|---|---|
| S1 | Trader Score weights, bands and states (§2) | Approve as a first Shadow version |
| S2 | No drawdown data: score without it, or cap the band at MEDIUM? | Score without it and show `NOT_AVAILABLE`. A MEDIUM cap would stop the default profile from ever accepting |
| S3 | Copyability weights, bands and states (§3) | Approve as a first Shadow version |
| S4 | Copy Quality rules (§4) | Approve |
| S5 | Opportunity Score formula (§5) | Approve |
| S6 | Profile thresholds 50 / 65 / 75 (§6) | Approve, and review after 30 days of Shadow evidence |
| S7 | Reason-code priority and the new `NEW_RISK_PAUSED` code (§8) | Approve |
| S8 | Return component (§2.1) | 30-day total PnL ÷ current account value. Nansen ROI kept for audit only |
| S9 | Return ramp ceiling | Lowered from 50% to 25%: 25% in 30 days earns full points. With 50%, a 32% month earned 19.2 of 30 points and Trader A missed BEST_OPPORTUNITIES_ONLY. Drawdown is not measured yet, so a lower ceiling also avoids favouring the most aggressive traders |

Any change needs a new policy version; stored decisions are never rescored.

## 10. Choices made during implementation

- Scores are rounded **down** to 0.01 before any comparison.
- Unknown timing, price or size on a past OPEN counts against Copyability, never in its favour.
- A pass is one run of the consumer over everything pending. BEST_OPPORTUNITIES_ONLY accepts at most one OPEN per pass.
- The same-asset penalty applies when another trader's projected position is on the asset.
- An OPEN or INCREASE recovered after an outage is history and is never copied (`TOO_LATE`).
- Daily loss is realized P&L of the UTC day plus open losses; open gains never offset it. If a price is missing, new risk is blocked.
- INCREASE uses no score. It is proportional to the projected position and passes the same blockers as an OPEN.
