"""The price a follower could have traded a token at, read from the chain.

The market price of a token at a moment is the price of the newest swap of
it, by anyone, confirmed at or before that moment: the signer's own swap,
or else the trade of a pool the transaction went through (its token and
its wrapped SOL or USDC moving in opposite directions), as in the routed
and arbitrage transactions that fill busy tokens. It is read from the
token's own recent transactions with the same two read methods as the
wallets. No swap found among them: no price, never a guess.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from app.memecoin import solana_rpc
from app.memecoin.parse import (
    Swap,
    fee_payer,
    parse_transaction,
    pool_swap,
    quote_value,
    token_owners,
)

# Recent transactions of the token looked at: on a busy token most of them
# are failed bot attempts, skipped without being read.
MARKET_SIGNATURES = 100
MARKET_TX_READS = 10    # at most this many are read in full
PACING_SECONDS = 0.5


@dataclass(frozen=True)
class Quote:
    price: Decimal       # per token, in ``unit``
    unit: str            # SOL or USD
    signature: str       # the swap the price was read from
    block_time: datetime


def market_quote(rpc, mint: str, at: datetime, *, sol_usd: Decimal | None,
                 pause=time.sleep) -> Quote | None:
    entries = solana_rpc.signatures(rpc, mint, until=None,
                                    limit=MARKET_SIGNATURES,
                                    commitment="confirmed")
    reads = 0
    for entry in entries:  # newest first
        if entry.get("err") is not None:
            continue
        block_time = entry.get("blockTime")
        if block_time is not None and datetime.fromtimestamp(
                block_time, UTC) > at:
            continue  # after the moment priced: not knowable then
        if reads >= MARKET_TX_READS:
            break
        if reads:
            pause(PACING_SECONDS)
        signature = entry["signature"]
        tx = solana_rpc.transaction(rpc, signature, commitment="confirmed")
        reads += 1
        for swap in _swaps_of(tx, mint, signature):
            if swap.block_time > at:
                continue
            valued = quote_value(swap.sol_amount, swap.usdc_amount, sol_usd)
            if valued is None:
                continue
            value, unit = valued
            return Quote(value / swap.token_amount, unit, signature,
                         swap.block_time)
    return None


def _swaps_of(tx, mint: str, signature: str) -> list[Swap]:
    """The signer's swap of ``mint`` first, then the pools'."""
    payer = fee_payer(tx)
    found = [s for s in (parse_transaction(tx, payer, signature)
                         if payer else []) if s.mint == mint]
    for owner in token_owners(tx, mint):
        if owner == payer:
            continue
        swap = pool_swap(tx, owner, signature)
        if swap is not None and swap.mint == mint:
            found.append(swap)
    return found
