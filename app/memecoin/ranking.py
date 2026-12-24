"""What copying each followed Solana wallet would have returned. Read-only.

Per wallet and token, buys open lots and sells close them first in, first
out. A copied entry is one BUY; it counts once all of it is sold. Its copy
return is the trader's own return on that lot minus ``COPY_FRICTION`` on
each side: an ASSUMPTION for slippage and fees of a follower who buys and
sells after the trader, shown as such, never measured.

A lot is valued in the asset its buy was paid in: SOL, or USD for USDC (as
traders on Fomo pay). A sell paid in the other asset is converted with the
SOL price stored with it. Excluded, and counted so the report says so: sells
of tokens bought before the wallet was followed, trades paid in both SOL and
USDC without a SOL price, and sells in the other asset without one.
"""

from __future__ import annotations

from collections import defaultdict, deque
from datetime import UTC, datetime
from decimal import Decimal
from statistics import median

from sqlalchemy import text

from app.memecoin.parse import convert, quote_value

COPY_FRICTION = Decimal("0.02")
KEEP = 1 - COPY_FRICTION  # what is left after one side's friction
MIN_CLOSED_ENTRIES = 10
# A follower reads a swap after it is final and then trades: a trader who
# usually sells within a minute (a sniper bot) cannot be followed in time.
MIN_COPYABLE_HOLD_MINUTES = 1.0
EPS = Decimal("1e-12")


def _value(row) -> tuple[Decimal, str] | None:
    return quote_value(row["sol_amount"], row["usdc_amount"], row["sol_usd"])


_convert = convert


def wallet_report(rows: list) -> dict:
    lots: dict[str, deque] = defaultdict(deque)
    closed: list[dict] = []
    unmatched = unpriced = 0
    realized = {"SOL": Decimal(0), "USD": Decimal(0)}
    for row in rows:
        valued = _value(row)
        if valued is None:
            unpriced += 1
            continue
        value, unit = valued
        if row["side"] == "BUY":
            lots[row["mint"]].append({
                "left": row["token_amount"], "size": row["token_amount"],
                "cost": value, "unit": unit, "proceeds": Decimal(0),
                "opened": row["block_time"]})
            continue
        to_sell, price = row["token_amount"], value / row["token_amount"]
        queue = lots[row["mint"]]
        while to_sell > EPS and queue:
            lot = queue[0]
            lot_price = _convert(price, unit, lot["unit"], row["sol_usd"])
            if lot_price is None:  # quoted in another asset, no price stored
                unpriced += 1
                to_sell = Decimal(0)
                break
            take = min(lot["left"], to_sell)
            lot["left"] -= take
            lot["proceeds"] += take * lot_price
            to_sell -= take
            if lot["left"] <= lot["size"] * EPS:
                queue.popleft()
                trader_return = lot["proceeds"] / lot["cost"] - 1
                realized[lot["unit"]] += lot["proceeds"] - lot["cost"]
                closed.append({
                    "trader_return": trader_return,
                    "copy_return": KEEP * KEEP * lot["proceeds"]
                    / lot["cost"] - 1,
                    "hold_seconds": (row["block_time"]
                                     - lot["opened"]).total_seconds()})
        if to_sell > EPS:
            unmatched += 1
    copy = [c["copy_return"] for c in closed]
    hold = (round(median(c["hold_seconds"] for c in closed) / 60, 1)
            if closed else None)
    open_lots = sum(len(q) for q in lots.values())
    return {
        "trades": len(rows),
        "closed_entries": len(closed),
        "open_entries": open_lots,
        "win_rate": (round(sum(1 for c in copy if c > 0) / len(copy), 4)
                     if copy else None),
        "avg_copy_return": (str(round(sum(copy) / len(copy), 4))
                            if copy else None),
        "avg_trader_return": (str(round(sum(c["trader_return"] for c in closed)
                                        / len(closed), 4)) if closed else None),
        "trader_realized_pnl_sol": str(round(realized["SOL"], 6)),
        "trader_realized_pnl_usd": str(round(realized["USD"], 2)),
        "median_hold_minutes": hold,
        "too_fast_to_copy": (hold < MIN_COPYABLE_HOLD_MINUTES
                             if hold is not None else None),
        "unmatched_sells": unmatched,
        "unpriced_trades": unpriced,
        "enough_evidence": len(closed) >= MIN_CLOSED_ENTRIES,
    }


def ranking(connection, owner_id: str, *, now: datetime | None = None) -> dict:
    from app.memecoin import paper_report, strategy_lab
    from app.memecoin.ingest import DORMANT_AFTER, is_dormant
    from app.memecoin.paper import MAX_CHASE, MAX_DETECTION_LAG
    now = now or datetime.now(UTC)
    entries, _ = paper_report.load(connection, owner_id)
    by_wallet: dict[str, list[dict]] = defaultdict(list)
    for entry in entries:
        by_wallet[entry["wallet_address"]].append(entry)
    wallets = connection.execute(text("""
        SELECT wallet_address, label, source, active, last_read_at, last_error
        FROM memecoin_wallets WHERE owner_id = :o ORDER BY added_at
    """), {"o": owner_id}).mappings().all()
    reports = []
    for w in wallets:
        rows = connection.execute(text("""
            SELECT mint, side, token_amount, sol_amount, usdc_amount, sol_usd,
                   block_time
            FROM memecoin_trades WHERE wallet_address = :w
            ORDER BY block_time, slot, signature
        """), {"w": w["wallet_address"]}).mappings().all()
        last = rows[-1]["block_time"] if rows else None
        reports.append({**dict(w), "last_trade_at": last,
                        "dormant": is_dormant(w["last_read_at"], last, now),
                        **wallet_report(list(rows)),
                        "paper": paper_report.wallet_paper(
                            by_wallet[w["wallet_address"]])})
    # Measured paper evidence first, then the trader's own trades.
    reports.sort(key=lambda r: (r["dormant"],
                                not r["paper"]["enough_evidence"],
                                -Decimal(r["paper"]["avg_copy_return"] or "-1"),
                                not r["enough_evidence"],
                                bool(r["too_fast_to_copy"]),
                                -Decimal(r["avg_copy_return"] or "-1")))
    return {
        "mode": "SHADOW_ONLY",
        "notice": "SOLANA MEMECOINS - OBSERVATION ONLY - NO COPY POSSIBLE",
        "copy_friction_per_side_assumed": str(COPY_FRICTION),
        "min_closed_entries": MIN_CLOSED_ENTRIES,
        "min_copyable_hold_minutes": MIN_COPYABLE_HOLD_MINUTES,
        "dormant_after_days": DORMANT_AFTER.days,
        "paper_notice": ("PAPER COPY - SIMULATED - bought and sold at the "
                         "market price read when each swap was seen"),
        "paper_max_chase": str(MAX_CHASE),
        "paper_max_detection_lag_minutes": int(
            MAX_DETECTION_LAG.total_seconds() // 60),
        "paper_portfolio": paper_report.portfolio(entries),
        "strategy_lab": strategy_lab.report(connection, owner_id, entries),
        "wallets": reports,
    }
