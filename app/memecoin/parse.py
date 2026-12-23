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


def fee_payer(tx: dict | None) -> str | None:
    """The first account key: the signer who paid for the transaction."""
    try:
        return _key(tx["transaction"]["message"]["accountKeys"][0])
    except (KeyError, IndexError, TypeError):
        return None


def quote_value(sol_amount: Decimal, usdc_amount: Decimal,
                sol_usd: Decimal | None) -> tuple[Decimal, str] | None:
    """What a swap was worth, in the asset it was quoted in.

    Paid only in SOL: valued in SOL; only in USDC: in USD; so neither needs
    a price. Paid in both: in USD with the SOL price given, or not at all.
    """
    if usdc_amount == 0:
        return sol_amount, "SOL"
    if sol_amount == 0:
        return usdc_amount, "USD"
    if not sol_usd:
        return None
    return usdc_amount + sol_amount * sol_usd, "USD"


def convert(amount: Decimal, unit: str, to: str,
            sol_usd: Decimal | None) -> Decimal | None:
    """An amount in SOL or USD expressed in the other, with a SOL price."""
    if unit == to:
        return amount
    if not sol_usd:
        return None
    return amount * sol_usd if to == "USD" else amount / sol_usd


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


def token_owners(tx: dict | None, mint: str) -> list[str]:
    """Owners whose balance of ``mint`` changed in the transaction."""
    if not tx or not tx.get("meta"):
        return []
    deltas: dict[str, Decimal] = {}
    for sign, field in ((-1, "preTokenBalances"), (1, "postTokenBalances")):
        for balance in tx["meta"].get(field) or []:
            amount = (balance.get("uiTokenAmount") or {}).get("uiAmountString")
            if balance.get("mint") != mint or amount is None:
                continue
            owner = balance.get("owner")
            deltas[owner] = deltas.get(owner, Decimal(0)) + sign * Decimal(amount)
    return [owner for owner, d in deltas.items() if owner and d != 0]


def pool_swap(tx: dict | None, owner: str, signature: str) -> Swap | None:
    """A swap seen from an owner that only holds token accounts (a pool):
    its ``mint`` and its wrapped SOL or USDC moved in opposite directions."""
    if not tx or not tx.get("meta") or tx.get("blockTime") is None:
        return None
    if tx["meta"].get("err") is not None:
        return None
    deltas = _token_deltas(tx["meta"], owner)
    sol = deltas.pop(WSOL, Decimal(0))
    usdc = deltas.pop(USDC, Decimal(0))
    if len(deltas) != 1:
        return None
    ((mint, change),) = deltas.items()
    side = "BUY" if change > 0 else "SELL"
    paid_sign = -1 if side == "BUY" else 1
    sol_q, usdc_q = sol * paid_sign + 0, usdc * paid_sign + 0
    if sol_q < 0 or usdc_q < 0 or (sol_q == 0 and usdc_q == 0):
        return None
    return Swap(signature=signature, wallet=owner, mint=mint, side=side,
                token_amount=abs(change), sol_amount=sol_q, usdc_amount=usdc_q,
                fee_sol=Decimal(0), slot=int(tx["slot"]),
                block_time=datetime.fromtimestamp(tx["blockTime"], UTC))
