"""Deterministic fixture builders. Every address and transaction here is SYNTHETIC."""

from __future__ import annotations

import base64
import hashlib
import struct
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from discovery.core.events import ActivityEvent, SourceTxRef, classify
from discovery.core.evidence import Evidence, EvidenceSource
from discovery.core.identity import Chain, InstrumentRef, WalletRef, b58encode
from discovery.core.solana_pump import (
    PUMP_PROGRAM_ID,
    TOKEN_PROGRAM_ID,
    TRADE_EVENT_DISCRIMINATOR,
)
from discovery.core.solana_tx import UnreadableTransaction

T0 = datetime(2026, 11, 2, 12, 0, tzinfo=UTC)
RETRIEVED = datetime(2026, 12, 11, 10, 0, tzinfo=UTC)


def sol_addr(label: str) -> str:
    return b58encode(hashlib.sha256(label.encode()).digest())


def evm_addr(label: str) -> str:
    return "0x" + hashlib.sha256(label.encode()).hexdigest()[:40]


def fixture_evidence(stands_in_for: EvidenceSource, method: str, payload: dict) -> Evidence:
    return Evidence(
        source=EvidenceSource.FIXTURE,
        stands_in_for=stands_in_for,
        method=method,
        retrieved_at=RETRIEVED,
        payload=payload,
    )


# ------------------------------------------------------------------ Hyperliquid
def hl_fill(*, coin, side, sz, px, start, t, tid, dir_="", builder_fee=None, hash_=None):
    f = {
        "coin": coin,
        "px": str(px),
        "sz": str(sz),
        "side": side,
        "time": int(t.timestamp() * 1000),
        "startPosition": str(start),
        "dir": dir_,
        "closedPnl": "0.0",
        "hash": hash_ or ("0x" + hashlib.sha256(f"h{tid}".encode()).hexdigest()),
        "oid": tid * 7,
        "crossed": True,
        "fee": "0.01",
        "feeToken": "USDC",
        "tid": tid,
    }
    if builder_fee is not None:
        f["builderFee"] = builder_fee
    return f


_seq = [0]


def perp_event(
    wallet: WalletRef,
    coin: str,
    t: datetime,
    before,
    after,
    px=100,
    *,
    block_ref=None,
    order_hint=0,
    chain=Chain.HYPERCORE_MAINNET,
) -> ActivityEvent:
    _seq[0] += 1
    before, after = Decimal(str(before)), Decimal(str(after))
    action, direction = classify(before, after)
    size = abs(after - before)
    kind = "perp" if chain is not Chain.SOLANA_MAINNET else "mint"
    return ActivityEvent(
        wallet=wallet,
        instrument=InstrumentRef(chain, kind, coin),
        action=action,
        direction=direction,
        size_delta=size,
        position_before=before,
        position_after=after,
        price=Decimal(str(px)),
        notional_quote=size * Decimal(str(px)),
        quote_asset="USDC",
        fee_quote=None,
        occurred_at=t,
        source=SourceTxRef(chain.value, f"tx{_seq[0]}", f"tid:{_seq[0]}", block_ref),
        evidence=fixture_evidence(EvidenceSource.HYPERLIQUID_INFO_API, "fixture", {"n": _seq[0]}),
        protocol="hyperliquid-perp",
        order_hint=order_hint,
    )


# ------------------------------------------------------------------ Solana / pump.fun
_FIXED = struct.Struct("<32sQQ?32sqQQQQ32sQQ32sQQ")


def encode_trade_event(
    *,
    mint,
    sol_amount,
    token_amount,
    is_buy,
    user,
    timestamp,
    vsol,
    vtok,
    rsol,
    rtok,
    fee_bps=95,
    creator_fee_bps=30,
    trailing=b"\x00" * 40,
) -> bytes:
    from discovery.core.identity import b58decode

    fee = sol_amount * fee_bps // 10_000
    cfee = sol_amount * creator_fee_bps // 10_000
    body = _FIXED.pack(
        b58decode(mint),
        sol_amount,
        token_amount,
        is_buy,
        b58decode(user),
        timestamp,
        vsol,
        vtok,
        rsol,
        rtok,
        b58decode(sol_addr("fee_recipient")),
        fee_bps,
        fee,
        b58decode(sol_addr("creator")),
        creator_fee_bps,
        cfee,
    )
    return TRADE_EVENT_DISCRIMINATOR + body + trailing


def token_balance(owner, mint, amount, decimals=6, idx=1):
    return {
        "accountIndex": idx,
        "mint": mint,
        "owner": owner,
        "programId": TOKEN_PROGRAM_ID,
        "uiTokenAmount": {"amount": str(amount), "decimals": decimals},
    }


def pump_tx(
    *,
    sig_label,
    slot,
    t,
    user,
    mint,
    is_buy,
    token_amount,
    sol_amount,
    pre,
    post,
    vsol=40_000_000_000,
    vtok=900_000_000_000_000,
    rsol=10_000_000_000,
    rtok=600_000_000_000_000,
    err=None,
    truncate=False,
    extra_accounts=None,
    tx_index=-1,
    decimals=6,
    version="legacy",
):
    data = base64.b64encode(
        encode_trade_event(
            mint=mint,
            sol_amount=sol_amount,
            token_amount=token_amount,
            is_buy=is_buy,
            user=user,
            timestamp=int(t.timestamp()),
            vsol=vsol,
            vtok=vtok,
            rsol=rsol,
            rtok=rtok,
        )
    ).decode()
    logs = [
        "Program ComputeBudget111111111111111111111111111111 invoke [1]",
        "Program ComputeBudget111111111111111111111111111111 success",
        f"Program {PUMP_PROGRAM_ID} invoke [1]",
        "Program log: Instruction: " + ("Buy" if is_buy else "Sell"),
        f"Program data: {data}",
        f"Program {PUMP_PROGRAM_ID} consumed 50000 of 200000 compute units",
        f"Program {PUMP_PROGRAM_ID} success",
    ]
    if version == 1:
        # SIMD-0385 v1: compute budget lives in message.transactionConfig, so there are no
        # ComputeBudget program instructions (and no ComputeBudget log lines).
        logs = [ln for ln in logs if "ComputeBudget" not in ln]
    if truncate:
        logs = logs[:4] + ["Log truncated"]
    pre_b = [token_balance(user, mint, pre, decimals)] if pre is not None else []
    post_b = [token_balance(user, mint, post, decimals)] if post is not None else []
    for acc in extra_accounts or []:
        pre_b.append(token_balance(user, mint, acc[0], decimals, idx=2))
        post_b.append(token_balance(user, mint, acc[1], decimals, idx=2))
    sig = b58encode(hashlib.sha512(sig_label.encode()).digest())
    message: dict = {"accountKeys": [{"pubkey": user, "signer": True}]}
    if version == 1:
        message["transactionConfig"] = {"computeUnitLimit": 200_000, "heapSize": None,
                                        "loadedAccountsDataSizeLimit": None,
                                        "priorityFee": 5_000}
    if version in (0, 1):
        message["addressTableLookups"] = []
    out = {
        "slot": slot,
        "blockTime": int(t.timestamp()),
        "txIndexInBlock": tx_index,
        "transaction": {
            "signatures": [sig],
            "message": message,
        },
        "meta": {
            "err": err,
            "logMessages": logs,
            "preTokenBalances": pre_b,
            "postTokenBalances": post_b,
        },
    }
    if version != "legacy":
        out["version"] = version
    return out


class FixtureSolanaSource:
    """In-memory finalized ledger. Implements SolanaReadSource (read-only)."""

    def __init__(self) -> None:
        self.txs: dict[str, dict] = {}
        self.by_address: dict[str, list[str]] = {}  # newest first
        self.accounts: dict[str, dict] = {}
        self.hidden: set[str] = set()
        self.unreadable: dict[str, str] = {}  # signature -> reason (e.g. RPC -32015)
        self.calls: list[str] = []

    def add_tx(self, address: str, tx: dict) -> str:
        sig = tx["transaction"]["signatures"][0]
        self.txs[sig] = tx
        self.by_address.setdefault(address, []).insert(0, sig)
        return sig

    def get_signatures_for_address(self, address, *, before, until, limit):
        self.calls.append("getSignaturesForAddress")
        sigs = self.by_address.get(address, [])
        start = sigs.index(before) + 1 if before else 0
        out = []
        for s in sigs[start:]:
            if s == until:
                break
            tx = self.txs[s]
            out.append({"signature": s, "slot": tx["slot"], "blockTime": tx.get("blockTime"),
                        "err": tx["meta"].get("err")})
            if len(out) == limit:
                break
        return out

    def add_everywhere(self, tx: dict, *addresses: str) -> str:
        """Index one transaction under several addresses (user, mint). Add oldest first."""
        sig = ""
        for a in addresses:
            sig = self.add_tx(a, tx)
        return sig

    def get_transaction(self, signature):
        self.calls.append("getTransaction")
        if signature in self.unreadable:
            raise UnreadableTransaction(signature, self.unreadable[signature])
        return None if signature in self.hidden else self.txs.get(signature)

    def get_account_info(self, address):
        self.calls.append("getAccountInfo")
        return self.accounts.get(address)


def mint_account(
    *,
    decimals=6,
    mint_authority=None,
    freeze_authority=None,
    extensions=None,
    program=TOKEN_PROGRAM_ID,
    symbol="FAKE",
):
    info = {
        "decimals": decimals,
        "mintAuthority": mint_authority,
        "freezeAuthority": freeze_authority,
    }
    if extensions:
        info["extensions"] = [{"extension": e} for e in extensions]
    return {
        "owner": program,
        "data": {"parsed": {"info": info}},
        "symbol_display": symbol,
    }


def at(minutes: float = 0, seconds: float = 0, days: int = 0) -> datetime:
    return T0 + timedelta(days=days, minutes=minutes, seconds=seconds)
