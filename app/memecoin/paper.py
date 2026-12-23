"""Paper copy of followed swaps at prices a follower could really get.

When a followed wallet's BUY is seen, a paper entry is opened at the market
price readable on the chain at that moment (``market.market_quote``), not at
the trader's price: the follower acts after the trader, and on a memecoin
the price may already have moved. When the wallet sells, the same share of
the entry is closed at the market price read when that sell is seen.

Rules (assumptions, shown as such):
- a BUY seen more than ``MAX_DETECTION_LAG`` after it happened is not
  followed (a first read of a wallet, or a restart, finds old swaps);
- an entry is skipped when the market is already ``MAX_CHASE`` above the
  trader's price (a follower does not chase a pump);
- a sell first closes the oldest paper entries of that wallet and token,
  in proportion of the trader's tokens sold.

Every write is idempotent: a swap seen twice (live notice, then the poll)
opens or closes nothing twice. Simulated only: nothing here is an order.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import text

from app.memecoin.market import Quote
from app.memecoin.parse import Swap, convert, quote_value

MAX_DETECTION_LAG = timedelta(minutes=15)
MAX_CHASE = Decimal("0.25")
EPS = Decimal("1e-12")

QuoteFn = Callable[[str, datetime], Quote | None]


def _trader_price(swap: Swap, sol_usd: Decimal | None):
    valued = quote_value(swap.sol_amount, swap.usdc_amount, sol_usd)
    if valued is None:
        return None
    value, unit = valued
    return value / swap.token_amount, unit


def on_swap(engine, owner_id: str, swap: Swap, *, detected_at: datetime,
            via: str, quote: QuoteFn, sol_usd: Decimal | None) -> str:
    """Follow one swap on paper. Returns what was done, for logs and tests."""
    if swap.side == "BUY":
        return _open(engine, owner_id, swap, detected_at=detected_at, via=via,
                     quote=quote, sol_usd=sol_usd)
    return _close(engine, owner_id, swap, detected_at=detected_at, via=via,
                  quote=quote, sol_usd=sol_usd)


def _open(engine, owner_id, swap, *, detected_at, via, quote, sol_usd) -> str:
    if detected_at - swap.block_time > MAX_DETECTION_LAG:
        return "TOO_LATE"
    trader = _trader_price(swap, sol_usd)
    if trader is None:
        return "TRADER_UNPRICED"
    trader_price, trader_unit = trader
    with engine.connect() as connection:
        seen = connection.execute(text("""
            SELECT 1 FROM memecoin_paper_entries
            WHERE owner_id = :o AND wallet_address = :w
              AND trader_signature = :s AND mint = :m
        """), {"o": owner_id, "w": swap.wallet, "s": swap.signature,
               "m": swap.mint}).first()
    if seen:
        return "ALREADY"
    market = quote(swap.mint, detected_at)
    status, chase = "NO_PRICE", None
    if market is not None:
        in_trader_unit = convert(market.price, market.unit, trader_unit,
                                 sol_usd)
        if in_trader_unit is not None:
            chase = in_trader_unit / trader_price - 1
            status = "SKIPPED_CHASE" if chase > MAX_CHASE else "OPEN"
    with engine.begin() as connection:
        inserted = connection.execute(text("""
            INSERT INTO memecoin_paper_entries (owner_id, wallet_address, mint,
                trader_signature, trader_block_time, trader_price, trader_unit,
                trader_tokens, trader_tokens_left, detected_at, detected_via,
                status, entry_price, entry_unit, entry_sol_usd,
                entry_price_signature, entry_price_time, chase)
            VALUES (:o, :w, :m, :s, :bt, :tp, :tu, :tok, :tok, :at, :via,
                    :st, :ep, :eu, :px, :es, :et, :chase)
            ON CONFLICT DO NOTHING
        """), {"o": owner_id, "w": swap.wallet, "m": swap.mint,
               "s": swap.signature, "bt": swap.block_time, "tp": trader_price,
               "tu": trader_unit, "tok": swap.token_amount, "at": detected_at,
               "via": via, "st": status,
               "ep": market.price if status == "OPEN" else None,
               "eu": market.unit if status == "OPEN" else None,
               "px": sol_usd if status == "OPEN" else None,
               "es": market.signature if market else None,
               "et": market.block_time if market else None,
               "chase": chase}).rowcount
    return status if inserted else "ALREADY"


def _close(engine, owner_id, swap, *, detected_at, via, quote, sol_usd) -> str:
    with engine.connect() as connection:
        entries = connection.execute(text("""
            SELECT e.id, e.trader_tokens, e.trader_tokens_left
            FROM memecoin_paper_entries e
            WHERE e.owner_id = :o AND e.wallet_address = :w AND e.mint = :m
              AND e.status = 'OPEN' AND e.trader_block_time < :bt
              AND NOT EXISTS (SELECT 1 FROM memecoin_paper_exits x
                              WHERE x.entry_id = e.id
                                AND x.trader_signature = :s)
            ORDER BY e.trader_block_time, e.id
        """), {"o": owner_id, "w": swap.wallet, "m": swap.mint,
               "bt": swap.block_time, "s": swap.signature}).all()
    if not entries:
        return "NOTHING_OPEN"
    market = quote(swap.mint, detected_at)
    left = swap.token_amount
    closed = 0
    with engine.begin() as connection:
        for entry_id, tokens, tokens_left in entries:
            if left <= EPS:
                break
            take = min(tokens_left, left)
            left -= take
            inserted = connection.execute(text("""
                INSERT INTO memecoin_paper_exits (entry_id, trader_signature,
                    trader_block_time, fraction, detected_at, detected_via,
                    exit_price, exit_unit, exit_sol_usd, exit_price_signature,
                    exit_price_time)
                VALUES (:e, :s, :bt, :f, :at, :via, :p, :u, :px, :ps, :pt)
                ON CONFLICT DO NOTHING
            """), {"e": entry_id, "s": swap.signature, "bt": swap.block_time,
                   "f": take / tokens, "at": detected_at, "via": via,
                   "p": market.price if market else None,
                   "u": market.unit if market else None, "px": sol_usd,
                   "ps": market.signature if market else None,
                   "pt": market.block_time if market else None}).rowcount
            if not inserted:
                continue
            remaining = tokens_left - take
            done = remaining <= tokens * EPS
            connection.execute(text("""
                UPDATE memecoin_paper_entries
                SET trader_tokens_left = :left,
                    status = CASE WHEN :done THEN 'CLOSED' ELSE status END,
                    closed_at = CASE WHEN :done THEN :at ELSE closed_at END
                WHERE id = :e
            """), {"left": 0 if done else remaining, "done": done,
                   "at": detected_at, "e": entry_id})
            closed += 1
    return "CLOSED" if closed else "ALREADY"
