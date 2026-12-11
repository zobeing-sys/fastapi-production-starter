"""Hyperliquid fills -> ActivityEvent (perps only in this prototype).

Input shape is the documented ``userFills`` / ``userFillsByTime`` item:
coin, px, sz, side ('B' buy / 'A' sell), time (ms), startPosition, dir, closedPnl,
hash, oid, crossed, fee, feeToken, tid, optional builderFee.

Exposure before/after is derived from ``startPosition`` and the signed size, not
from the free-text ``dir`` (which is kept only as a cross-check). A disagreement
between the two is reported, not silently resolved.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from .events import Action, ActivityEvent, SourceTxRef, classify
from .evidence import Evidence
from .identity import Chain, InstrumentRef, WalletRef

_DIR_EXPECT = {
    "Open Long": (Action.OPEN, Action.INCREASE),
    "Open Short": (Action.OPEN, Action.INCREASE),
    "Close Long": (Action.REDUCE, Action.CLOSE),
    "Close Short": (Action.REDUCE, Action.CLOSE),
    "Long > Short": (Action.FLIP,),
    "Short > Long": (Action.FLIP,),
}


class FillNormalizationError(ValueError):
    pass


def normalize_fill(wallet_address: str, fill: dict, evidence: Evidence) -> ActivityEvent:
    wallet = WalletRef.of(Chain.HYPERCORE_MAINNET, wallet_address)
    coin = fill["coin"]
    if coin.startswith("@") or "/" in coin:
        raise FillNormalizationError(f"spot fill {coin!r} not supported in prototype")
    sz = Decimal(fill["sz"])
    if sz <= 0:
        raise FillNormalizationError("non-positive fill size")
    side = fill["side"]
    if side not in ("A", "B"):
        raise FillNormalizationError(f"unknown side {side!r}")
    before = Decimal(fill["startPosition"])
    after = before + sz if side == "B" else before - sz
    action, direction = classify(before, after)

    warnings: list[str] = []
    expected = _DIR_EXPECT.get(fill.get("dir", ""))
    if expected is not None and action not in expected:
        warnings.append(
            f"dir={fill.get('dir')!r} disagrees with startPosition-derived {action.value}"
        )

    px = Decimal(fill["px"])
    return ActivityEvent(
        wallet=wallet,
        instrument=InstrumentRef(Chain.HYPERCORE_MAINNET, "perp", coin),
        action=action,
        direction=direction,
        size_delta=sz,
        position_before=before,
        position_after=after,
        price=px,
        notional_quote=px * sz,
        quote_asset=fill.get("feeToken", "USDC"),
        fee_quote=Decimal(fill["fee"]) if "fee" in fill else None,
        occurred_at=datetime.fromtimestamp(int(fill["time"]) / 1000, tz=UTC),
        source=SourceTxRef(
            chain_value=Chain.HYPERCORE_MAINNET.value,
            tx_id=fill["hash"],
            component=f"tid:{fill['tid']}",
        ),
        evidence=evidence,
        protocol="hyperliquid-perp",
        extra={
            "oid": fill.get("oid"),
            "builder_fee": fill.get("builderFee"),
            "crossed": fill.get("crossed"),
            "warnings": warnings,
        },
    )
