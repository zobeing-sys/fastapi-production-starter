"""Read new swaps of followed Solana wallets into ``memecoin_trades``.

One pass reads, per active wallet, the signatures newer than the last one
read (at most ``SIGNATURE_LIMIT``), oldest first, and records the swaps
found. A wallet that fails is marked with its error and retried next pass;
the others go on. Nothing here signs or sends.
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import text

from app.memecoin import solana_rpc
from app.memecoin.parse import Swap, parse_transaction

LOG = logging.getLogger(__name__)

FLAG_ENV = "MEMECOIN_SHADOW_ENABLED"
SIGNATURE_LIMIT = 50
# A SOL price is stored with a swap only when it was read close to the
# swap; an older swap keeps no USD price rather than a wrong one.
PRICE_MAX_LAG = timedelta(minutes=5)
PRICE_SOURCE = "hyperliquid_mid_at_capture"
# Pause between two transaction reads: the public RPC answers 429 when it is
# called too fast (seen on 2026-12-23). A 429 fails the wallet for this pass;
# the next pass resumes from the same cursor, and swaps already stored are
# never stored twice.
RPC_PACING_SECONDS = 0.5
# A wallet with no memecoin trade in the last ``DORMANT_AFTER`` is dormant:
# it is read once every ``DORMANT_READ_INTERVAL`` instead of every pass, and
# is active again as soon as a new trade of it is read.
DORMANT_AFTER = timedelta(days=7)
DORMANT_READ_INTERVAL = timedelta(hours=6)


def enabled(environ=None) -> bool:
    env = os.environ if environ is None else environ
    return env.get(FLAG_ENV, "").strip().lower() == "true"


@dataclass
class IngestResult:
    wallets: int = 0
    transactions: int = 0
    swaps: int = 0
    failed_wallets: list[str] = field(default_factory=list)


def _record(connection, swap, sol_usd: Decimal | None, now: datetime) -> int:
    priced = sol_usd is not None and now - swap.block_time <= PRICE_MAX_LAG
    return connection.execute(text("""
        INSERT INTO memecoin_trades (signature, wallet_address, mint, side,
            token_amount, sol_amount, usdc_amount, fee_sol, slot, block_time,
            sol_usd, sol_usd_source)
        VALUES (:sig, :w, :mint, :side, :tok, :sol, :usdc, :fee, :slot, :bt,
                :px, :src)
        ON CONFLICT DO NOTHING
    """), {"sig": swap.signature, "w": swap.wallet, "mint": swap.mint,
           "side": swap.side, "tok": swap.token_amount,
           "sol": swap.sol_amount, "usdc": swap.usdc_amount,
           "fee": swap.fee_sol, "slot": swap.slot, "bt": swap.block_time,
           "px": sol_usd if priced else None,
           "src": PRICE_SOURCE if priced else None}).rowcount


def is_dormant(last_read_at: datetime | None,
               last_trade_at: datetime | None, now: datetime) -> bool:
    """True for a wallet already read whose last trade is older than
    ``DORMANT_AFTER``, or that has no trade at all."""
    if last_read_at is None:
        return False
    return last_trade_at is None or now - last_trade_at > DORMANT_AFTER


SwapHook = Callable[[Swap, datetime, str], None]


def _follow(on_swap: SwapHook | None, swap: Swap, detected_at: datetime,
            via: str) -> None:
    if on_swap is None:
        return
    try:
        on_swap(swap, detected_at, via)
    except Exception as exc:  # noqa: BLE001 - paper copy never blocks reading
        LOG.warning("Memecoin paper copy failed: %s", type(exc).__name__)


def ingest_wallet(engine, owner_id: str, wallet: str, last: str | None, *,
                  rpc, sol_usd: Decimal | None, now: datetime,
                  result: IngestResult, pause=time.sleep,
                  on_swap: SwapHook | None = None) -> None:
    entries = solana_rpc.signatures(rpc, wallet, until=last,
                                    limit=SIGNATURE_LIMIT)
    newest = entries[0]["signature"] if entries else last
    for entry in reversed(entries):
        if entry.get("err") is not None:
            continue
        signature = entry["signature"]
        if result.transactions:
            pause(RPC_PACING_SECONDS)
        tx = solana_rpc.transaction(rpc, signature)
        result.transactions += 1
        swaps = parse_transaction(tx, wallet, signature)
        if swaps:
            with engine.begin() as connection:
                for swap in swaps:
                    result.swaps += _record(connection, swap, sol_usd, now)
            for swap in swaps:
                _follow(on_swap, swap, now, "POLL")
    with engine.begin() as connection:
        connection.execute(text("""
            UPDATE memecoin_wallets SET last_signature = :s,
                last_read_at = :now, last_error = NULL
            WHERE owner_id = :o AND wallet_address = :w
        """), {"s": newest, "now": now, "o": owner_id, "w": wallet})


def ingest_pass(engine, owner_id: str, *, now: datetime, rpc=None,
                sol_price: Callable[[], Decimal | None] | None = None,
                environ=None, pause=time.sleep,
                on_swap: SwapHook | None = None) -> IngestResult | None:
    if not enabled(environ) or not owner_id:
        return None
    result = IngestResult()
    with engine.connect() as connection:
        wallets = connection.execute(text("""
            SELECT w.wallet_address, w.last_signature, w.last_read_at,
                   (SELECT max(t.block_time) FROM memecoin_trades t
                    WHERE t.wallet_address = w.wallet_address) AS last_trade_at
            FROM memecoin_wallets w
            WHERE w.owner_id = :o AND w.active ORDER BY w.added_at
        """), {"o": owner_id}).all()
    wallets = [(w, last) for w, last, read_at, traded_at in wallets
               if not (is_dormant(read_at, traded_at, now)
                       and now - read_at < DORMANT_READ_INTERVAL)]
    if not wallets:
        return result
    rpc = rpc or solana_rpc.http_transport(environ, pause=pause)
    try:
        price = sol_price() if sol_price else None
    except Exception:  # noqa: BLE001 - a missing price only leaves USD empty
        LOG.warning("SOL price unavailable; swaps recorded without USD price")
        price = None
    for index, (wallet, last) in enumerate(wallets):
        if index:
            pause(RPC_PACING_SECONDS)
        result.wallets += 1
        try:
            ingest_wallet(engine, owner_id, wallet, last, rpc=rpc,
                          sol_usd=price, now=now, result=result, pause=pause,
                          on_swap=on_swap)
        except Exception as exc:  # noqa: BLE001 - one wallet never stops the rest
            LOG.warning("Memecoin wallet read failed: %s", type(exc).__name__)
            result.failed_wallets.append(wallet)
            with engine.begin() as connection:
                connection.execute(text("""
                    UPDATE memecoin_wallets SET last_error = :e
                    WHERE owner_id = :o AND wallet_address = :w
                """), {"e": type(exc).__name__, "o": owner_id, "w": wallet})
    return result


LIVE_TX_ATTEMPTS = 4  # a just-confirmed transaction may not be readable yet
LIVE_TX_RETRY_SECONDS = 1.0


def read_notice(engine, wallet: str, signature: str, detected_at: datetime,
                *, rpc, sol_usd: Decimal | None, pause=time.sleep,
                on_swap: SwapHook | None = None) -> int:
    """Read the transaction a live notice named and record its swaps."""
    tx = None
    for attempt in range(LIVE_TX_ATTEMPTS):
        if attempt:
            pause(LIVE_TX_RETRY_SECONDS)
        tx = solana_rpc.transaction(rpc, signature, commitment="confirmed")
        if tx:
            break
    swaps = parse_transaction(tx, wallet, signature)
    recorded = 0
    if swaps:
        with engine.begin() as connection:
            for swap in swaps:
                recorded += _record(connection, swap, sol_usd, detected_at)
        for swap in swaps:
            _follow(on_swap, swap, detected_at, "STREAM")
    return recorded


def live_wallets(engine, owner_id: str, now: datetime) -> list[str]:
    """Active wallets not dormant: the ones worth watching live."""
    with engine.connect() as connection:
        rows = connection.execute(text("""
            SELECT w.wallet_address, w.last_read_at,
                   (SELECT max(t.block_time) FROM memecoin_trades t
                    WHERE t.wallet_address = w.wallet_address)
            FROM memecoin_wallets w
            WHERE w.owner_id = :o AND w.active ORDER BY w.added_at
        """), {"o": owner_id}).all()
    return [w for w, read_at, traded_at in rows
            if not is_dormant(read_at, traded_at, now)]
