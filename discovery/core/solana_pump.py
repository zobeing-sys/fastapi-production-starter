"""Pump.fun bonding-curve trade decoding and normalization (read-only).

Program ids and the TradeEvent layout come from pump-fun/pump-public-docs (idl/pump.json,
program 6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P, TradeEvent discriminator
[189,219,127,211,78,230,97,238] = sha256("event:TradeEvent")[:8]).

Only the leading fixed-size fields are decoded. Pump appends fields over time, so the
decoder tolerates trailing bytes and never relies on field positions after ``creator_fee``.

Two independent views of each trade must agree before it is VERIFIED:
1. the program's TradeEvent (user, mint, token_amount, is_buy), and
2. the wallet's pre/post token balance delta for that mint (summed over all token accounts
   owned by the wallet).
If the logs were truncated or the two disagree, the trade is still recorded but flagged
``consistency=UNVERIFIED`` and excluded from copy-detection features.
"""

from __future__ import annotations

import base64
import struct
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from .events import ActivityEvent, SourceTxRef, classify
from .evidence import Evidence
from .identity import Chain, InstrumentRef, WalletRef, b58encode

PUMP_PROGRAM_ID = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"
PUMPSWAP_AMM_PROGRAM_ID = "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA"
PUMP_FEES_PROGRAM_ID = "pfeeUxB6jkeY1Hxd7CsFCAjcbHA9rWtchMGdZ6VojVZ"
TOKEN_PROGRAM_ID = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TOKEN_2022_PROGRAM_ID = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"

KNOWN_PROTOCOL_PROGRAMS = {
    PUMP_PROGRAM_ID: "pump.fun-bonding-curve",
    PUMPSWAP_AMM_PROGRAM_ID: "pumpswap-amm",
}

TRADE_EVENT_DISCRIMINATOR = bytes([189, 219, 127, 211, 78, 230, 97, 238])
_FIXED = struct.Struct("<32sQQ?32sqQQQQ32sQQ32sQQ")  # mint .. creator_fee
LAMPORTS_PER_SOL = Decimal(1_000_000_000)
SOL_QUOTE = "SOL"


@dataclass(frozen=True)
class PumpTradeEvent:
    mint: str
    sol_amount: int
    token_amount: int
    is_buy: bool
    user: str
    timestamp: int
    virtual_sol_reserves: int
    virtual_token_reserves: int
    real_sol_reserves: int
    real_token_reserves: int
    fee_recipient: str
    fee_basis_points: int
    fee: int
    creator: str
    creator_fee_basis_points: int
    creator_fee: int

    @property
    def total_fee_bps(self) -> int:
        return self.fee_basis_points + self.creator_fee_basis_points


def decode_trade_event(data: bytes) -> PumpTradeEvent | None:
    if not data.startswith(TRADE_EVENT_DISCRIMINATOR):
        return None
    body = data[len(TRADE_EVENT_DISCRIMINATOR) :]
    if len(body) < _FIXED.size:
        raise ValueError("truncated TradeEvent")
    f = _FIXED.unpack_from(body)
    return PumpTradeEvent(
        mint=b58encode(f[0]),
        sol_amount=f[1],
        token_amount=f[2],
        is_buy=f[3],
        user=b58encode(f[4]),
        timestamp=f[5],
        virtual_sol_reserves=f[6],
        virtual_token_reserves=f[7],
        real_sol_reserves=f[8],
        real_token_reserves=f[9],
        fee_recipient=b58encode(f[10]),
        fee_basis_points=f[11],
        fee=f[12],
        creator=b58encode(f[13]),
        creator_fee_basis_points=f[14],
        creator_fee=f[15],
    )


def extract_trade_events(log_messages: list[str]) -> tuple[list[PumpTradeEvent], bool]:
    """Return (events, logs_complete). Only 'Program data:' lines emitted while the pump
    program is the innermost invoked program are considered."""
    stack: list[str] = []
    events: list[PumpTradeEvent] = []
    complete = True
    for line in log_messages:
        if line.startswith("Log truncated"):
            complete = False
        parts = line.split()
        if len(parts) >= 3 and parts[0] == "Program" and parts[2] == "invoke":
            stack.append(parts[1])
        elif len(parts) >= 3 and parts[0] == "Program" and parts[2] in ("success", "failed:"):
            if stack:
                stack.pop()
        elif line.startswith("Program data: ") and stack and stack[-1] == PUMP_PROGRAM_ID:
            try:
                ev = decode_trade_event(base64.b64decode(line[len("Program data: ") :]))
            except ValueError:
                complete = False
                continue
            if ev is not None:
                events.append(ev)
    return events, complete


def _owner_balance(balances: list[dict], owner: str, mint: str) -> tuple[int, int | None]:
    total, decimals = 0, None
    for b in balances:
        if b.get("owner") == owner and b.get("mint") == mint:
            total += int(b["uiTokenAmount"]["amount"])
            decimals = int(b["uiTokenAmount"]["decimals"])
    return total, decimals


@dataclass
class NormalizedSolanaTx:
    signature: str
    slot: int
    events: list[ActivityEvent]
    failed: bool
    issues: list[str]
    pump_events: list[PumpTradeEvent]


def normalize_transaction(tx: dict, evidence: Evidence) -> NormalizedSolanaTx:
    sig = tx["transaction"]["signatures"][0]
    slot = int(tx["slot"])
    meta = tx["meta"]
    if meta.get("err") is not None:
        return NormalizedSolanaTx(sig, slot, [], True, ["transaction failed on chain"], [])

    pump_events, logs_complete = extract_trade_events(meta.get("logMessages") or [])
    issues: list[str] = [] if logs_complete else ["logs truncated or undecodable"]
    out: list[ActivityEvent] = []
    # Running balance per (user, mint) inside this tx, for multi-trade transactions.
    running: dict[tuple[str, str], int] = {}
    for ordinal, ev in enumerate(pump_events):
        pre, dec_pre = _owner_balance(meta.get("preTokenBalances") or [], ev.user, ev.mint)
        post, dec_post = _owner_balance(meta.get("postTokenBalances") or [], ev.user, ev.mint)
        decimals = dec_post if dec_post is not None else dec_pre
        key = (ev.user, ev.mint)
        before = running.get(key, pre)
        after = before + ev.token_amount if ev.is_buy else before - ev.token_amount
        running[key] = after
        consistent = True
        if ordinal == max(i for i, e in enumerate(pump_events) if (e.user, e.mint) == key):
            if after != post:
                consistent = False
                issues.append(f"balance delta mismatch for {ev.user[:6]}.. on {ev.mint[:6]}..")
        if decimals is None:
            consistent = False
            issues.append("token decimals unknown")
            decimals = 0
        scale = Decimal(10) ** decimals
        before_d, after_d = Decimal(before) / scale, Decimal(after) / scale
        if before_d == after_d:
            continue
        action, direction = classify(before_d, after_d)
        size = Decimal(ev.token_amount) / scale
        sol = Decimal(ev.sol_amount) / LAMPORTS_PER_SOL
        out.append(
            ActivityEvent(
                wallet=WalletRef.of(Chain.SOLANA_MAINNET, ev.user),
                instrument=InstrumentRef(Chain.SOLANA_MAINNET, "mint", ev.mint),
                action=action,
                direction=direction,
                size_delta=size,
                position_before=before_d,
                position_after=after_d,
                price=(sol / size) if size else None,
                notional_quote=sol,
                quote_asset=SOL_QUOTE,
                fee_quote=Decimal(ev.fee + ev.creator_fee) / LAMPORTS_PER_SOL,
                occurred_at=datetime.fromtimestamp(
                    int(tx.get("blockTime") or ev.timestamp), tz=UTC
                ),
                source=SourceTxRef(
                    chain_value=Chain.SOLANA_MAINNET.value,
                    tx_id=sig,
                    component=f"pump:ev:{ordinal}",
                    block_ref=f"slot:{slot}",
                ),
                evidence=evidence,
                protocol="pump.fun-bonding-curve",
                order_hint=int(tx.get("txIndexInBlock", -1)),
                extra={
                    "consistency": "VERIFIED" if (consistent and logs_complete) else "UNVERIFIED",
                    "token_decimals": decimals,
                    "fee_bps_total": ev.total_fee_bps,
                    "virtual_sol_reserves": ev.virtual_sol_reserves,
                    "virtual_token_reserves": ev.virtual_token_reserves,
                    "real_sol_reserves": ev.real_sol_reserves,
                    "slot": slot,
                },
            )
        )
    return NormalizedSolanaTx(sig, slot, out, False, issues, pump_events)
