"""Read one Solana transaction (``getTransaction``, ``jsonParsed``) as swaps.

A swap is a change of the wallet's balance in exactly one token that is not
a quote asset, paid for or received in SOL (native or wrapped) and/or USDC,
in the opposite direction. Anything else (failed transaction, plain
transfer, token-to-token swap, airdrop) gives no swap: nothing is guessed.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

WSOL = "So11111111111111111111111111111111111111112"
USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
LAMPORTS = Decimal(1_000_000_000)
# Native SOL moves under this size are rent and fees, not a price paid.
SOL_DUST = Decimal("0.00001")


@dataclass(frozen=True)
class Swap:
    signature: str
    wallet: str
    mint: str
    side: str            # BUY (token in) or SELL (token out)
    token_amount: Decimal
    sol_amount: Decimal  # SOL paid or received, network fee excluded
    usdc_amount: Decimal
    fee_sol: Decimal
    slot: int
    block_time: datetime


def _key(entry) -> str:
    return entry["pubkey"] if isinstance(entry, dict) else entry


def _token_deltas(meta: dict, wallet: str) -> dict[str, Decimal]:
    totals: dict[str, Decimal] = {}
    for sign, field in ((-1, "preTokenBalances"), (1, "postTokenBalances")):
        for balance in meta.get(field) or []:
            if balance.get("owner") != wallet:
                continue
            amount = (balance.get("uiTokenAmount") or {}).get("uiAmountString")
            if amount is None:
                continue
            mint = balance["mint"]
            totals[mint] = totals.get(mint, Decimal(0)) + sign * Decimal(amount)
    return {mint: d for mint, d in totals.items() if d != 0}


def parse_transaction(tx: dict | None, wallet: str, signature: str) -> list[Swap]:
    if not tx or not tx.get("meta") or tx.get("blockTime") is None:
        return []
    meta = tx["meta"]
    if meta.get("err") is not None:
        return []
    message = tx["transaction"]["message"]
    keys = [_key(k) for k in message["accountKeys"]]
    if wallet not in keys:
        return []
    index = keys.index(wallet)
    fee = Decimal(meta.get("fee") or 0) / LAMPORTS
    native = (Decimal(meta["postBalances"][index])
              - Decimal(meta["preBalances"][index])) / LAMPORTS
    if index == 0:  # the fee payer: put the network fee back
        native += fee
    if abs(native) < SOL_DUST:
        native = Decimal(0)
    deltas = _token_deltas(meta, wallet)
    sol = native + deltas.pop(WSOL, Decimal(0))
    usdc = deltas.pop(USDC, Decimal(0))
    if len(deltas) != 1:
        return []
    ((mint, change),) = deltas.items()
    side = "BUY" if change > 0 else "SELL"
    paid_sign = -1 if side == "BUY" else 1  # quote leaves on a BUY
    sol_q = sol * paid_sign + 0  # "+ 0" turns a negative zero into zero
    usdc_q = usdc * paid_sign + 0
    if sol_q < 0 or usdc_q < 0 or (sol_q == 0 and usdc_q == 0):
        return []
    return [Swap(signature=signature, wallet=wallet, mint=mint, side=side,
                 token_amount=abs(change), sol_amount=sol_q,
                 usdc_amount=usdc_q, fee_sol=fee if index == 0 else Decimal(0),
                 slot=int(tx["slot"]),
                 block_time=datetime.fromtimestamp(tx["blockTime"], UTC))]
