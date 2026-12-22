# Automatic trader selection (Lot 6)

Shadow only. Nothing here signs, places orders or moves funds.

## What it does

With the owner's single authorization, the `trader-discovery` worker, on
every tick (60 s):

1. evaluates up to 2 traders of the pool (recent Nansen Top 100 plus the
   owner's follows) against the validated rule
   (`docs/specs/TRADER_SELECTION_RULE.md`), at most once a day per trader,
   from public Hyperliquid data: `portfolio` first at the lowest request
   priority (P3, work class `TRADER_SELECTION`, weight 20), then, only for a
   trader whose portfolio passes, `userFillsByTime` at P2 (work class
   `TRADER_SELECTION_FILLS`; a page reserves 120, more than the P3 ceiling
   leaves beside monitoring). A fills page refused because the window is full
   is retried after 15 s (up to 6 tries); any other refusal stops the tick;
2. ranks the traders that pass (score = 90-day return − ½ × 90-day drawdown;
   +10 for the owner's follows; +5 for traders already selected, against churn);
3. fills the monitoring slots the owner's own monitoring leaves free (10 at
   most): follow (if needed), monitoring consent, slot, activation. The
   position observer then confirms ACTIVE and the trader is in Shadow;
4. rotates: a trader that fails or is outranked gets a new-risk pause at once;
   its open Shadow positions keep following its exits; when none is open, its
   monitoring is released, and the follow removed if automatic selection
   created it. The owner's own follows are never unfollowed.

Every evaluation is stored (`trader_selection_evaluations`) with the measured
values and each failed filter. Missing data fails the filter
(`data_unavailable` is retried after 6 hours).

## Switches

| Switch | Where | Effect |
|---|---|---|
| Owner authorization | Base44 → `POST /service/auto-selection` (v2 owner signature, `explicitly_authorized: true`) | on / off; off winds every selected trader down |
| `SHADOW_PRIMARY_OWNER_ID` | `trader-discovery` service | whose selection runs; empty = nothing runs |
| `HYPERLIQUID_INFO_MAX_WEIGHT_PER_MINUTE` | `trader-discovery` service (reference to the API's value) | shared Hyperliquid budget; missing = every read refused (fail closed) |

`GET /service/auto-selection?owner_id=…` shows the state, the thresholds, the
selected traders and the latest evaluations.

## Evidence

- Logs: `Automatic selection evaluated=… passed=… actions=…` in `trader-discovery`.
- Audit: `AUTO_SELECTION_GRANTED` / `REVOKED`, `AUTO_SELECTION_TRADER_SELECTED`,
  `…_WINDING_DOWN`, `…_RETIRED`, `SHADOW_TRADER_NEW_RISK_PAUSED`.
