# Trader selection rule (validated by the owner)

Status: **validated; implemented in Shadow by Lot 6** (`app/selection/rule.py`,
`app/services/trader_selection.py`, runbook `docs/operations/auto-selection.md`).
Nothing here enables trading.
Live copying stays governed by Prompt 5 (strict Prompt-4 GO, separate funding and
live-authorization states, BTC/ETH/SOL only at first, $100 non-scaling capital).

## Principle

The Top 100 is a **candidate pool**, never a list to copy. The funnel is:

1. Top 100 pool, refreshed daily.
2. Automatic filters.
3. Shadow for every survivor.
4. Real copy of only the best **3 to 5** in Shadow.
5. Rotation.

## 1. Pool (refreshed daily)

| Source | How it is read | Status |
|---|---|---|
| Nansen Hyperliquid leaderboard | existing discovery worker (`TOP_TRADERS_LIMIT = 100`) | exists |
| Hyperliquid public leaderboard | public data, read only | to add |
| Fomo Perps / Invo traders | they are Hyperliquid accounts, so they appear in the two sources above when they qualify; owner's follows are added by Hyperliquid address | follows to add |
| pump.fun / Fomo Tokens | Solana wallets, on-chain | **Shadow only**, needs the separate Solana module |

The owner's own follows get a **priority bonus** in ranking. They still go through
every filter.

## 2. Automatic filters (all must pass)

Starting thresholds, adjustable later. No value is invented when data is missing:
a trader with missing data **fails** the filter.

- at least 90 days of history;
- PnL positive over **both** 30 and 90 days, not only cumulative;
- maximum drawdown over 90 days at most 35 % (measured on PnL, so deposits and
  withdrawals never count);
- concentration: no single order above 50 % of the realized gains over 90 days;
- copyable rhythm: at most 100 fills a day on average over 90 days (sizes are
  ours: our own allocation, never the trader's size);
- copyable assets: in live mode, only assets Prompt 5 authorizes.

## 3. Shadow

Every survivor is followed in Shadow (simulation, fees and copy delay included)
for at least 2 to 4 weeks before it can be ranked for live copying.

## 4. Real copy

- Only the best 3 to 5 traders by Shadow results, about $20 each out of $100.
- Prompt 5 caps, kill switches and stop conditions apply unchanged.
- The owner explicitly authorizes live mode. The system never self-authorizes.

## 5. Rotation

A trader who leaves the pool or fails a filter:
- gets **no new copied entries** immediately;
- has open copied positions closed under the existing exit rules;
- is replaced by the next best trader **already proven in Shadow**, never by a
  trader straight from the leaderboard.

## Owner decision: copy the trader's settings faithfully (2026-12-22)

FomoCopy **does not override a copied trader's own settings**. The owner's
words: the traders choose these settings on purpose.

- **Leverage**: each copied position uses the trader's leverage and margin
  mode (cross or isolated). FomoCopy never forces 1x/2x and never applies the
  account default in its place.
- **No leverage filter** in selection. The earlier proposal "≤ 10x" is removed.
- What still applies: the **size** of each copied position comes from our own
  capital allocation and the Prompt 5 caps. Mirroring the leverage changes the
  margin used and the liquidation distance, not the amount committed.
- This **overrides** Prompt 5 §19 "prefer low leverage, 1x where technically
  practical" for copied positions, by the owner's decision. Prompt 5's "do not
  automatically increase leverage" is read as: FomoCopy never raises leverage
  above what the trader uses.
- Manual Testnet orders from the control plane use the account setting. The
  first real fill ran at 20x cross, Hyperliquid's default.
