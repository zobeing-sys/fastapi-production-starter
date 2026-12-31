"""Forward paper copy of Hyperliquid leaders, each group judged from its start.

The leaders were picked on 2026-12-28 from the public leaderboard (account
between $10k and $5M, positive month and all-time, at most 100x the account
traded in a month, 4+ months of history, 60 %+ winning months, worst drop
under 35 %). Nothing is stored and no order exists: every run recomputes the
result from public data, like the other paper tests.

A second group (``LARGE_LEADERS``, from ``LARGE_START``) was picked on
2026-12-31: the wallet the owner asked for (@volatoms on Invo), then the ten
best others of the same kind by perp profit over worst perp drop. Filter:
account over $1M, over $3M won all-time, positive month, monthly volume at
most 25x the account, 120+ days of perp history with over $2M won, 7+ winning
months out of the last 12, best month at most 35 % of the perp profit, at most
60 orders a day, a trade in the last 7 days, no vault. It starts after the choice, so
the gains that got a leader picked never count.

For each leader the copier is sized to the leader's account at ``START``, so
returns compare directly:

* ``trader``: the leader's own PnL since ``START`` (Hyperliquid's portfolio
  history) over the account value then.
* ``copy``: the leader's perp fills since ``START`` replayed ``DELAY_MS``
  later at the 5-minute candle close, paying ``COST`` per side. The copier
  only holds exposure built after ``START``: a reduction of an older
  position is followed only down to zero. Funding is the leader's hourly
  funding scaled to the copier's share of the position. Open positions are
  marked at the current mid.
"""

from __future__ import annotations

import bisect
import time
from datetime import UTC, datetime

from app.paper_strategy.trend import COST, PAUSE_SECONDS

START = datetime(2026, 12, 29, tzinfo=UTC)
LEADERS = (
    "0xf215c807672f168f6894bb2f5154000de11b4d85",
    "0x94b227df8fe384dfa9273334c72e5efbf934599e",
    "0x2eaca7c0b93064c8f5c9c67cd2415cf68724bcef",
    "0x5db22b067c3ec6a8435ec37555abeab44cd58a21",
    "0x83d66b34c20d177c035edef859bf6bcbb174afeb",
    "0x6c00ba1a0840b99dfb4f6d1bc7a68cd462a21261",
    "0x4c926934f5d1b42e2226c2fe3b516890886c4f17",
    "0x169ba96d963e77a87dbe58922ecdcdd0f0cf3315",
)
LARGE_START = datetime(2027, 1, 1, tzinfo=UTC)
LARGE_LEADERS = (
    "0xca4903c207a0df58bf37d4bc8bbc5210726f53c8",  # @volatoms, owner's choice
    "0x8bae3527e5a33fa0cf184f37bc112d071463ab6d",
    "0x015354106478dda69c4aae3c0cf801290b738052",
    "0x8e096995c3e4a3f0bc5b3ea1cba94de2aa4d70c9",
    "0x5f94a51948d2376ad34a6fadfa2544e651b74b96",
    "0x7a6d5fc57f6906f337c48fe2763c3a501304f79c",
    "0x2fcb6898d5a0623de19c3691904927685014c4d8",
    "0x67fcc46ed2a63971697dad2fc7bb0091fe89e51d",
    "0x6859da14835424957a1e6b397d8026b1d9ff7e1e",
    "0xaf0fdd39e5d92499b0ed9f68693da99c0ec1e92e",
    "0x2d99fe0f36c1aebd28a1a2c0e82e8ca13c2ea351",
)
# (name in the log line, leaders, start)
GROUPS = (
    ("Leader copy paper", LEADERS, START),
    ("Leader copy paper large", LARGE_LEADERS, LARGE_START),
)
DELAY_MS = 120_000
CANDLE_MS = 300_000
FILL_PAGE = 2000
FUNDING_PAGE = 500
CANDLE_PAGE = 5000
WINDOWS = ("day", "week", "month", "allTime")


def _is_perp(coin: str) -> bool:
    return not coin.startswith("@") and "/" not in coin and ":" not in coin


def _paged(info, body: dict, page: int, key=lambda x: int(x["time"])) -> list:
    rows, since = [], body["startTime"]
    while True:
        got = info({**body, "startTime": since}) or []
        rows += got
        if len(got) < page:
            return rows
        since = key(got[-1]) + 1


def _candles(info, coin: str, start_ms: int, end_ms: int) -> list[dict]:
    rows, since = [], start_ms
    while since < end_ms:
        got = info({"type": "candleSnapshot", "req": {
            "coin": coin, "interval": "5m", "startTime": since,
            "endTime": end_ms}}) or []
        rows += got
        if len(got) < CANDLE_PAGE:
            break
        since = int(got[-1]["t"]) + CANDLE_MS
    return rows


def trader_return(portfolio: dict, start_ms: int) -> tuple[float, float] | None:
    """(PnL since start, account value at start) from the narrowest window
    whose history begins at or before ``start_ms``."""
    for name in WINDOWS:
        window = portfolio.get(name) or {}
        pnl = [(int(t), float(v)) for t, v in window.get("pnlHistory", [])]
        value = [(int(t), float(v))
                 for t, v in window.get("accountValueHistory", [])]
        if not pnl or not value or pnl[0][0] > start_ms:
            continue
        pnl_start = [v for t, v in pnl if t <= start_ms][-1]
        value_start = [v for t, v in value if t <= start_ms][-1]
        if value_start <= 0:
            return None
        return pnl[-1][1] - pnl_start, value_start
    return None


def price_at(candles: list[dict], t_ms: int,
             times: list[int] | None = None) -> float | None:
    """Close of the 5-minute candle holding ``t_ms`` (last close if later)."""
    if times is None:
        times = [int(c["t"]) for c in candles]
    i = bisect.bisect_right(times, t_ms)
    return float(candles[i - 1]["c"]) if i else None


def copy_pnl(fills: list[dict], funding: list[dict],
             candles: dict[str, list[dict]], mids: dict[str, float]) -> dict:
    """Copier PnL in dollars (sized like the leader) and trades copied."""
    events = [(int(f["time"]), 0, f) for f in fills if _is_perp(f["coin"])]
    events += [(int(x["time"]), 1, x["delta"]) for x in funding
               if x.get("delta", {}).get("type") == "funding"
               and _is_perp(x["delta"]["coin"])]
    events.sort(key=lambda e: (e[0], e[1]))
    times = {c: [int(x["t"]) for x in rows] for c, rows in candles.items()}
    pos: dict[str, float] = {}
    cash = fees = 0.0
    trades = 0
    for t, kind, e in events:
        coin = e["coin"]
        held = pos.get(coin, 0.0)
        if kind == 1:
            szi = float(e["szi"])
            if szi and held * szi > 0:
                cash += float(e["usdc"]) * held / szi
            continue
        delta = float(e["sz"]) * (1 if e["side"] == "B" else -1)
        after = float(e["startPosition"]) + delta
        want = held + delta
        if after == 0 or want * after <= 0:
            want = 0.0
        elif abs(want) > abs(after):
            want = after
        trade = want - held
        if abs(trade) < 1e-12:
            continue
        px = price_at(candles.get(coin, []), t + DELAY_MS,
                      times.get(coin, [])) or float(e["px"])
        cash -= trade * px
        fees += abs(trade) * px * COST
        pos[coin] = want
        trades += 1
    open_value = sum(q * mids.get(c, 0.0) for c, q in pos.items())
    return {"pnl": cash + open_value - fees, "trades": trades,
            "open": sum(1 for q in pos.values() if abs(q) > 1e-12)}


def leader_result(info, user: str, start_ms: int, now_ms: int,
                  mids: dict[str, float]) -> dict | None:
    base = trader_return(dict(info({"type": "portfolio", "user": user}) or []),
                         start_ms)
    if base is None:
        return None
    pnl, value = base
    fills = _paged(info, {"type": "userFillsByTime", "user": user,
                          "startTime": start_ms}, FILL_PAGE)
    funding = _paged(info, {"type": "userFunding", "user": user,
                            "startTime": start_ms}, FUNDING_PAGE)
    candles = {coin: _candles(info, coin, start_ms, now_ms)
               for coin in sorted({f["coin"] for f in fills
                                   if _is_perp(f["coin"])})}
    copy = copy_pnl(fills, funding, candles, mids)
    return {"trader": pnl / value, "copy": copy["pnl"] / value,
            "trades": copy["trades"], "open": copy["open"]}


def evaluate(info, now: datetime, pause=time.sleep,
             users: tuple[str, ...] = LEADERS,
             start: datetime = START) -> dict:
    start_ms = int(start.timestamp() * 1000)
    now_ms = int(now.timestamp() * 1000)
    mids = {k: float(v) for k, v in (info({"type": "allMids"}) or {}).items()}
    leaders = {}
    for user in users:
        leaders[user] = leader_result(info, user, start_ms, now_ms, mids)
        pause(PAUSE_SECONDS)
    ready = [v for v in leaders.values() if v]
    def avg(k):
        return (round(sum(v[k] for v in ready) / len(ready), 4)
               if ready else None)
    return {"mode": "PAPER", "start": start.date().isoformat(),
            "days": max(0, (now_ms - start_ms) // 86_400_000),
            "leaders": len(ready), "trader": avg("trader"), "copy": avg("copy"),
            "copy_positive": sum(1 for v in ready if v["copy"] > 0),
            "detail": {u[:6]: v for u, v in leaders.items() if v}}
