"""Testnet order wire format (Prompt 4 batch 3).

Builds the Hyperliquid ``order`` action for one Execution Intent:

- prices and sizes are Decimals written the way the exchange expects (at most
  8 decimals, no trailing zeros); a value that would need rounding is
  refused, never rounded silently;
- sizes are rounded down to the asset's ``szDecimals``; prices keep at most 5
  significant figures and ``6 - szDecimals`` decimals (perpetuals);
- only IOC limit orders exist in this batch: an order that does not fill
  immediately is cancelled by the exchange, so nothing rests on the book;
- risk-reducing events (REDUCE, FULL_CLOSE, RECOVERY_CLOSE) are always
  reduce-only; OPEN and INCREASE never are; REVERSAL is refused (it needs two
  legs, which this batch does not build).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import ROUND_DOWN, ROUND_HALF_EVEN, Decimal
from typing import Any

MAX_WIRE_DECIMALS = 8
MAX_PRICE_SIGNIFICANT = 5
PERP_MAX_DECIMALS = 6
REDUCE_ONLY_EVENTS = frozenset({"REDUCE", "FULL_CLOSE", "RECOVERY_CLOSE"})
OPENING_EVENTS = frozenset({"OPEN", "INCREASE"})
_CLOID = re.compile(r"^0x[0-9a-f]{32}$")


class OrderWireError(ValueError):
    """The order cannot be expressed exactly on the wire."""


@dataclass(frozen=True)
class AssetSpec:
    """One Testnet perpetual from the exchange ``meta`` universe."""

    index: int
    name: str
    sz_decimals: int

    def __post_init__(self) -> None:
        if self.index < 0 or not 0 <= self.sz_decimals <= PERP_MAX_DECIMALS:
            raise OrderWireError("Invalid asset specification")


@dataclass(frozen=True)
class TestnetOrder:
    asset: AssetSpec
    is_buy: bool
    size: Decimal
    limit_price: Decimal
    reduce_only: bool
    cloid: str


def decimal_to_wire(value: Decimal) -> str:
    if not isinstance(value, Decimal) or not value.is_finite():
        raise OrderWireError("Wire values must be finite Decimals")
    if value != value.quantize(Decimal(1).scaleb(-MAX_WIRE_DECIMALS)):
        raise OrderWireError("Value has more than 8 decimals")
    text = f"{value.normalize():f}"
    return "0" if text in ("-0", "0") else text


def round_size(size: Decimal, sz_decimals: int) -> Decimal:
    return size.quantize(Decimal(1).scaleb(-sz_decimals), rounding=ROUND_DOWN)


def round_price(price: Decimal, sz_decimals: int) -> Decimal:
    """5 significant figures, then at most ``6 - szDecimals`` decimals."""
    if price <= 0:
        raise OrderWireError("Price must be positive")
    exponent = price.adjusted() - (MAX_PRICE_SIGNIFICANT - 1)
    significant = price.quantize(Decimal(1).scaleb(exponent),
                                 rounding=ROUND_HALF_EVEN)
    decimals = PERP_MAX_DECIMALS - sz_decimals
    return significant.quantize(Decimal(1).scaleb(-decimals),
                                rounding=ROUND_HALF_EVEN).normalize()


def aggressive_limit_price(mid: Decimal, *, is_buy: bool, slippage: Decimal,
                           sz_decimals: int) -> Decimal:
    """IOC limit price: the mid moved by ``slippage`` against us."""
    if not Decimal(0) < slippage < Decimal("0.5"):
        raise OrderWireError("Slippage must be between 0 and 0.5")
    factor = 1 + slippage if is_buy else 1 - slippage
    return round_price(mid * factor, sz_decimals)


def build_order(event_type: str, *, asset: AssetSpec, is_buy: bool,
                size: Decimal, limit_price: Decimal, cloid: str) -> TestnetOrder:
    if event_type == "REVERSAL":
        raise OrderWireError("REVERSAL needs two legs; not built in this batch")
    if event_type not in REDUCE_ONLY_EVENTS | OPENING_EVENTS:
        raise OrderWireError(f"Unknown event type {event_type!r}")
    if not _CLOID.fullmatch(cloid or ""):
        raise OrderWireError("Invalid client order id")
    rounded = round_size(size, asset.sz_decimals)
    if rounded <= 0:
        raise OrderWireError("Size rounds to zero")
    if round_price(limit_price, asset.sz_decimals) != limit_price:
        raise OrderWireError("Limit price breaks the tick rules")
    return TestnetOrder(asset=asset, is_buy=is_buy, size=rounded,
                        limit_price=limit_price,
                        reduce_only=event_type in REDUCE_ONLY_EVENTS,
                        cloid=cloid)


def order_action(order: TestnetOrder) -> dict[str, Any]:
    """The exact action dict that is signed and sent (key order matters)."""
    wire = {
        "a": order.asset.index,
        "b": order.is_buy,
        "p": decimal_to_wire(order.limit_price),
        "s": decimal_to_wire(order.size),
        "r": order.reduce_only,
        "t": {"limit": {"tif": "Ioc"}},
        "c": order.cloid,
    }
    return {"type": "order", "orders": [wire], "grouping": "na"}
