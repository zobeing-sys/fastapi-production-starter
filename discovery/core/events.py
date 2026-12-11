"""Normalized activity events shared by every chain adapter.

One event = one wallet's change of exposure in one instrument, produced by one
source transaction component. The identity of the source component is explicit
(``SourceTxRef``) so that dedup and recovery never depend on timestamps.

Hyperliquid note: buyer and seller fills of one trade share the same ``tid``.
The event id therefore always includes the wallet, never only the tid.
Ingestion must not use ``aggregateByTime`` because it merges fills.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from .evidence import Evidence
from .identity import InstrumentRef, WalletRef

NORMALIZATION_VERSION = "mcd-norm-0.1.0"


class Action(StrEnum):
    OPEN = "OPEN"
    INCREASE = "INCREASE"
    REDUCE = "REDUCE"
    CLOSE = "CLOSE"
    FLIP = "FLIP"


class Direction(StrEnum):
    LONG = "LONG"
    SHORT = "SHORT"


@dataclass(frozen=True)
class SourceTxRef:
    """Chain-qualified identity of the source component that produced an event.

    * Hyperliquid: tx_id = L1 tx hash of the fill, component = 'tid:<tid>'.
    * Solana: tx_id = signature, component = 'ix:<outer>.<inner>:ev:<ordinal>'.
    """

    chain_value: str
    tx_id: str
    component: str
    block_ref: str | None = None  # HL: none; Solana: 'slot:<n>'


@dataclass(frozen=True)
class ActivityEvent:
    wallet: WalletRef
    instrument: InstrumentRef
    action: Action
    direction: Direction
    size_delta: Decimal  # absolute base units changed by this event
    position_before: Decimal  # signed (short < 0)
    position_after: Decimal  # signed
    price: Decimal | None  # quote per base unit, if known
    notional_quote: Decimal | None
    quote_asset: str
    fee_quote: Decimal | None
    occurred_at: datetime  # chain / venue time
    source: SourceTxRef
    evidence: Evidence
    protocol: str  # 'hyperliquid-perp' | 'pump.fun-bonding-curve' | 'pumpswap-amm' | ...
    order_hint: int = 0  # tie-break within the same instant / slot when known
    extra: dict = field(default_factory=dict, compare=False, hash=False)
    normalization_version: str = NORMALIZATION_VERSION

    @property
    def event_id(self) -> str:
        head = "|".join(
            [
                self.source.chain_value,
                self.source.tx_id,
                self.source.component,
                self.wallet.key,
            ]
        )
        return "evt_" + hashlib.sha256(head.encode()).hexdigest()[:32]

    @property
    def opens_or_adds(self) -> bool:
        return self.action in (Action.OPEN, Action.INCREASE, Action.FLIP)

    @property
    def reduces(self) -> bool:
        return self.action in (Action.REDUCE, Action.CLOSE)

    @property
    def reduce_fraction(self) -> Decimal | None:
        if not self.reduces or self.position_before == 0:
            return None
        return min(Decimal(1), abs(self.size_delta) / abs(self.position_before))


def classify(before: Decimal, after: Decimal) -> tuple[Action, Direction]:
    """Exposure change -> (action, direction of the resulting / affected position)."""
    if before == after:
        raise ValueError("no exposure change")
    if before == 0:
        return Action.OPEN, Direction.LONG if after > 0 else Direction.SHORT
    if after == 0:
        return Action.CLOSE, Direction.LONG if before > 0 else Direction.SHORT
    if (before > 0) != (after > 0):
        return Action.FLIP, Direction.LONG if after > 0 else Direction.SHORT
    direction = Direction.LONG if after > 0 else Direction.SHORT
    return (Action.INCREASE if abs(after) > abs(before) else Action.REDUCE), direction
