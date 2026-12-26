"""Exit lab: the same paper entries, sold by take-profit and stop-loss rules.

The paper copy sells when the copied wallet sells. Here each closed entry is
replayed with a rule instead: sell the rest of the position as soon as a
price seen after the entry reaches ``+take_profit`` (filled at that level, as
a resting sell would be) or falls to ``-stop_loss`` (filled at the price seen,
which may be worse). Otherwise the wallet's own sells close it as before.

There is no continuous price history for these tokens. The prices seen are
the swaps of every followed wallet on the same token, a sparse sample: a
level touched between two swaps is missed, so rules fire less often than
they would live. ``coverage`` says how many entries had at least one price
seen while open. The same ``COPY_FRICTION`` and fixed fees apply. Simulated
only, nothing new is read from the chain.
"""

from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
from decimal import Decimal

from sqlalchemy import text

from app.memecoin.parse import convert, quote_value
from app.memecoin.ranking import KEEP
from app.memecoin.strategy_lab import FIXED_FEE_USD, STAKE_USD

RULES = {
    "TP50": (Decimal("0.5"), None),
    "TP100": (Decimal("1"), None),
    "SL30": (None, Decimal("0.3")),
    "TP50_SL30": (Decimal("0.5"), Decimal("0.3")),
    "TP100_SL30": (Decimal("1"), Decimal("0.3")),
}


def load_prices(connection, owner_id: str) -> dict[str, list[tuple]]:
    """Per token, time-ordered (block_time, price, unit, sol_usd) seen in the
    swaps of the owner's followed wallets."""
    prices: dict[str, list[tuple]] = defaultdict(list)
    for r in connection.execute(text("""
        SELECT t.mint, t.block_time, t.token_amount, t.sol_amount,
               t.usdc_amount, t.sol_usd
        FROM memecoin_trades t
        JOIN memecoin_wallets w ON w.wallet_address = t.wallet_address
        WHERE w.owner_id = :o AND t.token_amount > 0
        ORDER BY t.block_time, t.signature
    """), {"o": owner_id}).mappings():
        valued = quote_value(r["sol_amount"], r["usdc_amount"], r["sol_usd"])
        if valued is None:
            continue
        prices[r["mint"]].append((r["block_time"], valued[0] / r["token_amount"],
                                  valued[1], r["sol_usd"]))
    return prices


def _ratio(entry: dict, price, unit, sol_usd) -> Decimal | None:
    p = convert(price, unit, entry["entry_unit"], sol_usd)
    return None if p is None or not entry["entry_price"] else p / entry["entry_price"]


def replay(entry: dict, exits: list[dict], seen: list[tuple],
           take_profit, stop_loss) -> tuple[Decimal, bool] | None:
    """Return after friction, and whether the rule fired. None if unpriced."""
    events = []
    for x in exits:
        r = _ratio(entry, x["exit_price"], x["exit_unit"], x["exit_sol_usd"])
        if r is None:
            return None
        events.append((x["detected_at"], 0, x["fraction"], r))
    end = max(x["detected_at"] for x in exits)
    times = [s[0] for s in seen]
    for t, price, unit, sol_usd in seen[bisect_right(times, entry["detected_at"]):]:
        if t >= end:
            break
        r = _ratio(entry, price, unit, sol_usd)
        if r is not None:
            events.append((t, 1, None, r))
    events.sort(key=lambda e: (e[0], e[1]))
    left, value, fired = Decimal(1), Decimal(0), False
    for _, kind, fraction, r in events:
        if left <= 0:
            break
        if kind == 0:
            part = min(fraction, left)
            value += part * r
            left -= part
        elif take_profit is not None and r >= 1 + take_profit:
            value += left * (1 + take_profit)
            left, fired = Decimal(0), True
        elif stop_loss is not None and r <= 1 - stop_loss:
            value += left * r
            left, fired = Decimal(0), True
    value += left * events[-1][3] if left > 0 and events else 0
    return KEEP * KEEP * value - 1, fired


def report(entries: list[dict], exits: dict, prices: dict) -> dict:
    closed = [e for e in entries if e["result"] and exits.get(e["id"])]
    covered = 0
    for e in closed:
        end = max(x["detected_at"] for x in exits[e["id"]])
        if any(e["detected_at"] < t < end for t, *_ in prices.get(e["mint"], [])):
            covered += 1
    fee = 2 * FIXED_FEE_USD / STAKE_USD
    rules = {}
    for key, (tp, sl) in RULES.items():
        results = [replay(e, exits[e["id"]], prices.get(e["mint"], []), tp, sl)
                   for e in closed]
        results = [r for r in results if r]
        returns = [r for r, _ in results]
        avg = sum(returns) / len(returns) if returns else None
        rules[key] = {
            "closed": len(returns),
            "fired": sum(1 for _, f in results if f),
            "avg_copy_return": None if avg is None else str(round(avg, 4)),
            "pnl_usd_after_fixed_fees": (
                None if avg is None
                else str(round((avg - fee) * STAKE_USD * len(returns), 2))),
        }
    base = [e["result"]["copy_return"] for e in closed]
    return {"mode": "SIMULATION", "closed": len(closed), "coverage": covered,
            "wallet_exit_avg": (str(round(sum(base) / len(base), 4))
                                if base else None),
            "rules": rules}


def evidence(connection, owner_id: str, entries: list[dict],
             exits: dict) -> dict:
    """For the hourly log: ``exit_<rule>=closed/avg/fired``."""
    r = report(entries, exits, load_prices(connection, owner_id))
    line = {"exit_coverage": f"{r['coverage']}/{r['closed']}",
            "exit_wallet": r["wallet_exit_avg"]}
    for key, s in r["rules"].items():
        line[f"exit_{key.lower()}"] = (f"{s['closed']}/{s['avg_copy_return']}"
                                       f"/{s['fired']}")
    return line
