"""Forward paper test of a daily trend strategy on Hyperliquid perps.

Chosen by backtest on 2026-12-24 (fast/slow moving averages of daily closes,
20/50, long when fast > slow, short otherwise, ten coins, equal weight, 1x).
It is judged only on days after ``START``, which did not exist when it was
chosen. Nothing is stored and no order exists: every run recomputes the
paper result from public candles and funding, so it is reproducible.

Costs as in the backtest: decided on a closed daily candle, filled at the
next candle's open, 0.045 % taker fee plus 0.05 % slippage per side, and
hourly funding paid or received on the position.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta

START = datetime(2026, 12, 25, tzinfo=UTC)
COINS = ("BTC", "ETH", "SOL", "HYPE", "XRP", "DOGE", "AVAX", "LINK", "SUI",
         "BNB")
FAST, SLOW = 20, 50
COST = 0.00045 + 0.0005
DAY_MS = 86_400_000
HOUR_MS = 3_600_000
FUNDING_PAGE = 500
PAUSE_SECONDS = 2.0     # between coins, to spread the low-priority reads


def _sma(values: list[float], n: int, i: int) -> float:
    return sum(values[i - n + 1:i + 1]) / n


def coin_result(candles: list[dict], funding: dict[int, float],
                start_ms: int) -> dict | None:
    """Paper result of one coin from ``start_ms``. ``candles`` are daily
    Hyperliquid candles (t, o, c) in time order; ``funding`` maps an hour
    (ms // HOUR_MS) to its funding rate."""
    t = [int(c["t"]) for c in candles]
    o = [float(c["o"]) for c in candles]
    c = [float(x["c"]) for x in candles]
    first = next((i for i, ts in enumerate(t) if ts >= start_ms), None)
    if first is None or first < SLOW:
        return None
    rets, held, trades = [], 0, 0
    for i in range(first, len(t) - 1):         # day i is complete once i+1 opens
        want = 1 if _sma(c, FAST, i - 1) > _sma(c, SLOW, i - 1) else -1
        r = 0.0
        if want != held:
            r -= COST * abs(want - held)
            trades += 1
            held = want
        r += held * (o[i + 1] / o[i] - 1)
        hour = t[i] // HOUR_MS
        r -= held * sum(funding.get(hour + k, 0.0) for k in range(24))
        rets.append(r)
    want_now = 1 if _sma(c, FAST, len(c) - 2) > _sma(c, SLOW, len(c) - 2) else -1
    return {"days": len(rets), "returns": rets, "trades": trades,
            "position": want_now, "hold_return": o[-1] / o[first] - 1}


def portfolio(results: dict[str, dict | None]) -> dict:
    ready = {k: v for k, v in results.items() if v}
    days = min((v["days"] for v in ready.values()), default=0)
    equity, peak, drawdown = 1.0, 1.0, 0.0
    for k in range(days):
        day = sum(v["returns"][k] for v in ready.values()) / len(ready)
        equity *= 1 + day
        peak = max(peak, equity)
        drawdown = max(drawdown, 1 - equity / peak)
    hold = (sum(v["hold_return"] for v in ready.values()) / len(ready)
            if ready else None)
    return {
        "mode": "PAPER",
        "start": START.date().isoformat(),
        "days": days,
        "coins": len(ready),
        "return": round(equity - 1, 4),
        "max_drawdown": round(drawdown, 4),
        "buy_and_hold_return": None if hold is None else round(hold, 4),
        "trades": sum(v["trades"] for v in ready.values()),
        "positions": {k: ("LONG" if v["position"] > 0 else "SHORT")
                      for k, v in ready.items()},
    }


def evaluate(info, now: datetime, pause=time.sleep) -> dict:
    """Read public candles and funding with ``info`` (one Hyperliquid /info
    request per call) and return the paper result so far."""
    start_ms = int(START.timestamp() * 1000)
    since = start_ms - (SLOW + 5) * DAY_MS
    end = int(now.timestamp() * 1000)
    results = {}
    for coin in COINS:
        candles = info({"type": "candleSnapshot", "req": {
            "coin": coin, "interval": "1d", "startTime": since,
            "endTime": end}}) or []
        rates, since_rate = [], start_ms
        while True:                      # 500 rates per page at most
            page = info({"type": "fundingHistory", "coin": coin,
                         "startTime": since_rate}) or []
            rates += page
            if len(page) < FUNDING_PAGE:
                break
            since_rate = int(page[-1]["time"]) + 1
        funding = {int(x["time"]) // HOUR_MS: float(x["fundingRate"])
                   for x in rates}
        results[coin] = coin_result(candles, funding, start_ms)
        pause(PAUSE_SECONDS)
    return portfolio(results)


def due(now: datetime, last_day) -> bool:
    """Once a day, after the daily candle closed (00:10 UTC)."""
    return now >= START and (now - timedelta(minutes=10)).date() != last_day
