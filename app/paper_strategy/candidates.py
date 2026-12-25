"""Forward paper test of two candidate strategies, beside the real trial.

Both were found by backtest on 2026-12-25 and are judged only on days after
``START``, which did not exist when they were chosen. Nothing is stored and
no order exists: every run recomputes the paper result from public candles
and funding, like the trend paper test.

* ``ensemble``: BTC and ETH, each weighted by the average sign of its 20, 60,
  120 and 250-day momentum (from -1 to +1), scaled to a 40 % yearly
  volatility from the last 30 daily returns, at most 2x. Decided on a closed
  daily candle, filled at the next open, costs on every change of weight.
* ``carry``: buy BTC and ETH and short the same amount of perpetual, so the
  price cancels out and the hourly funding is collected (paid when it is
  negative). One entry cost on both legs; the spot/perp basis is ignored.
"""

from __future__ import annotations

import math
import time

from app.paper_strategy.trend import (
    COST,
    DAY_MS,
    FUNDING_PAGE,
    HOUR_MS,
    PAUSE_SECONDS,
    START,
)

COINS = ("BTC", "ETH")
LOOKBACKS = (20, 60, 120, 250)
VOL_TARGET = 0.40
VOL_DAYS = 30
MAX_WEIGHT = 2.0
HISTORY_DAYS = max(LOOKBACKS) + 10


def ensemble_weight(closes: list[float], i: int) -> float:
    """Weight after the close of day ``i`` (needs ``i >= 250``)."""
    sign = sum(1 if closes[i] > closes[i - n] else -1 for n in LOOKBACKS)
    rets = [closes[j] / closes[j - 1] - 1 for j in range(i - VOL_DAYS + 1, i + 1)]
    vol = math.sqrt(sum(r * r for r in rets) / VOL_DAYS) * math.sqrt(365)
    return sign / len(LOOKBACKS) * min(MAX_WEIGHT, VOL_TARGET / max(vol, 1e-9))


def ensemble_result(candles: list[dict], funding: dict[int, float],
                    start_ms: int) -> dict | None:
    t = [int(c["t"]) for c in candles]
    o = [float(c["o"]) for c in candles]
    c = [float(x["c"]) for x in candles]
    first = next((i for i, ts in enumerate(t) if ts >= start_ms), None)
    if first is None or first - 1 < max(LOOKBACKS):
        return None
    rets, held, changes = [], 0.0, 0
    for i in range(first, len(t) - 1):
        want = ensemble_weight(c, i - 1)
        r = -COST * abs(want - held)
        if abs(want - held) > 1e-9:
            changes += 1
        held = want
        r += held * (o[i + 1] / o[i] - 1)
        hour = t[i] // HOUR_MS
        r -= held * sum(funding.get(hour + k, 0.0) for k in range(24))
        rets.append(r)
    return {"days": len(rets), "returns": rets, "changes": changes,
            "weight": round(ensemble_weight(c, len(c) - 2), 3)}


def carry_result(funding: dict[int, float], start_ms: int,
                 now_ms: int) -> dict:
    days = max(0, (now_ms - start_ms) // DAY_MS)
    rets = []
    for d in range(days):
        hour = (start_ms + d * DAY_MS) // HOUR_MS
        rets.append(sum(funding.get(hour + k, 0.0) for k in range(24)))
    if rets:
        rets[0] -= 2 * COST          # buy spot and short perp once
    return {"days": days, "returns": rets}


def _summary(results: dict[str, dict | None]) -> dict:
    ready = {k: v for k, v in results.items() if v}
    days = min((v["days"] for v in ready.values()), default=0)
    equity, peak, drawdown = 1.0, 1.0, 0.0
    for k in range(days):
        equity *= 1 + sum(v["returns"][k] for v in ready.values()) / len(ready)
        peak = max(peak, equity)
        drawdown = max(drawdown, 1 - equity / peak)
    return {"days": days, "coins": len(ready), "return": round(equity - 1, 4),
            "max_drawdown": round(drawdown, 4)}


def evaluate(info, now, pause=time.sleep) -> dict:
    start_ms = int(START.timestamp() * 1000)
    now_ms = int(now.timestamp() * 1000)
    since = start_ms - HISTORY_DAYS * DAY_MS
    ens, carry = {}, {}
    for coin in COINS:
        candles = info({"type": "candleSnapshot", "req": {
            "coin": coin, "interval": "1d", "startTime": since,
            "endTime": now_ms}}) or []
        rates, since_rate = [], start_ms
        while True:
            page = info({"type": "fundingHistory", "coin": coin,
                         "startTime": since_rate}) or []
            rates += page
            if len(page) < FUNDING_PAGE:
                break
            since_rate = int(page[-1]["time"]) + 1
        funding = {int(x["time"]) // HOUR_MS: float(x["fundingRate"])
                   for x in rates}
        ens[coin] = ensemble_result(candles, funding, start_ms)
        carry[coin] = carry_result(funding, start_ms, now_ms)
        pause(PAUSE_SECONDS)
    ensemble = _summary(ens)
    ensemble["weights"] = {k: v["weight"] for k, v in ens.items() if v}
    ensemble["changes"] = sum(v["changes"] for v in ens.values() if v)
    return {"mode": "PAPER", "start": START.date().isoformat(),
            "ensemble": ensemble, "carry": _summary(carry)}
