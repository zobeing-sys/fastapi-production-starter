# Trader selection rule (validated by the owner)

Status: **validated as a rule, not yet implemented.** Nothing here enables trading.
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
- maximum drawdown under a set ceiling (to fix with the owner, proposal ≤ 35 %);
- average leverage reasonable (proposal ≤ 10x);
- concentration: no single trade above 50 % of total gains;
- copyable rhythm: no sub-minute strategies, sizes we can scale down to the
  exchange minimum (about $10 per order);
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
