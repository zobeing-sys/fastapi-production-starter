# Day-2 B1 decision T10: reduced orders below the asset minimum

| Field | Value |
| --- | --- |
| Status | **DECIDED** by the product owner, 2026-12-13 (PR 27). SHADOW ONLY |
| Applies to | `risk-v1.0.0`, `order-sizing-v1.0.0` (`app/decision/`) |
| Scope | All execution modes share this normalization; only SHADOW is enabled |

## Conflict being resolved

The B1 test specification contained two examples that contradicted its own
final acceptance criterion T10:

| Source | Example | Expected |
| --- | --- | --- |
| B1-TEST-SPEC `test_total_gross_reduces_size_to_allowance` | $100 setup, open gross $85, target $10 | `PASS_WITH_REDUCED_SIZE`, $5.00 |
| B1-TEST-SPEC `test_per_asset_gross_reduces_then_blocks` | asset gross $20, target $10 | `PASS_WITH_REDUCED_SIZE`, $5.00 |
| B1-CHECKLIST T10 (final criterion) | any reduction below the minimum | `BLOCK` |

## Decision

If the Risk Engine reduces an order below the asset's minimum executable
notional, the result is **BLOCK** with reason **`UNIT_TOO_SMALL_FOR_ASSET`**.
The two spec examples are superseded; their regression tests now expect BLOCK.

Rules:

1. Never round an order up to meet the exchange minimum.
2. Never exceed the Risk Engine allowance.
3. Use asset-specific execution constraints.
4. Do not hard-code $10 as a universal minimum.
5. Keep the calculated amount (e.g. $5.00) for audit, but block execution.
6. Apply the same normalization in Shadow and in any future execution mode.
7. Cover these cases with regression tests.
8. Document this resolution (this file).

## Implementation

- `AssetExecutionConstraints` (`order_sizing.py`) carries `szDecimals`,
  `maxLeverage` and the minimum notional of one asset on one venue. The
  minimum comes from `OrderSizingPolicy.venue_min_notional` (Hyperliquid perps:
  $10, from the exchange's "Order must have minimum value of $10" rule) unless
  `asset_min_notional_overrides` names that asset. An unknown venue fails closed.
- `RiskInput.min_executable_notional` is that asset minimum. Missing or
  non-positive values block new risk (`EXECUTION_CONSTRAINTS_UNKNOWN`).
- `RiskResult.calculated_notional` is what the limits allow before the minimum
  check; `max_notional` is the executable amount (0 when blocked). The same
  applies when the target itself is below the minimum.
- REDUCE and FULL_CLOSE are never blocked by the minimum (Master 41); partial
  reductions are deferred, and a below-minimum FULL_CLOSE is flagged
  `EXIT_BELOW_MINIMUM_UNVERIFIED`.
- `execution_intents` stores `calculated_notional` and
  `min_executable_notional`; `reject_reason_code` is `UNIT_TOO_SMALL_FOR_ASSET`.
  A CHECK keeps `maximum_allowed_notional <= calculated_notional`.
- Neither the Risk Engine nor Order Sizing takes an execution mode.

Regression tests: `test_t10_*` in `tests/test_day2_risk_engine.py`,
`tests/test_day2_order_sizing.py` and `tests/test_day2_intents.py`.

## Follow-up

The Shadow API contract v1 (section 3.6) still names a fixed `10.00` for
`AMOUNT_BELOW_EXCHANGE_MINIMUM`. Its B3 implementation must use the asset's
minimum from `AssetExecutionConstraints`; the contract text should be amended
when B3 starts.
