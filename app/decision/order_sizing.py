"""Order Sizing Engine (Prompt 3 Section 28, D1), pure.

Strict round-down: the size is rounded DOWN to the asset's ``szDecimals``
and the resulting notional is never above the target. Below the exchange
minimum notional the order is refused (``UNIT_TOO_SMALL_FOR_ASSET``); it is
never padded up to the minimum. Leverage is capped (policy and asset) and
never changes notional. Margin mode is always isolated.

Reduction plans are notional-based and pure; persistence arrives in B4.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_DOWN, Decimal

from app.decision.capital import ZERO, money
from app.decision.policy import OrderSizingPolicy, RiskPolicy
from app.decision.reasons import (
    EXIT_BELOW_MINIMUM_UNVERIFIED,
    REDUCE_DEFERRED_BELOW_MINIMUM,
    UNIT_TOO_SMALL_FOR_ASSET,
)

ACCEPTED = "ACCEPTED"
EXECUTABLE = "EXECUTABLE"


@dataclass(frozen=True)
class SizedOrder:
    status: str  # ACCEPTED | UNIT_TOO_SMALL_FOR_ASSET
    target_notional: Decimal
    price: Decimal
    size: Decimal
    notional: Decimal
    sz_decimals: int
    leverage: int
    margin_mode: str
    order_sizing_policy_version: str

    def record(self) -> dict[str, str | int]:
        return {
            "status": self.status,
            "target_notional": str(self.target_notional),
            "price": str(self.price),
            "size": str(self.size),
            "notional": str(self.notional),
            "szDecimals": self.sz_decimals,
            "leverage": self.leverage,
            "margin_mode": self.margin_mode,
            "order_sizing_policy_version": self.order_sizing_policy_version,
        }


@dataclass(frozen=True)
class ReducePlan:
    # EXECUTABLE | REDUCE_DEFERRED_BELOW_MINIMUM | EXIT_BELOW_MINIMUM_UNVERIFIED
    status: str
    reduce_notional: Decimal
    deferred_notional: Decimal
    full_close: bool


def _meta_fields(meta_entry: dict) -> tuple[int, int]:
    meta = meta_entry.get("meta", meta_entry) if isinstance(meta_entry, dict) else None
    if not isinstance(meta, dict):
        raise ValueError("Invalid meta entry")
    sz, lev = meta.get("szDecimals"), meta.get("maxLeverage")
    for value in (sz, lev):
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("szDecimals and maxLeverage must be integers")
    if not 0 <= sz <= 6 or lev < 1:
        raise ValueError("Invalid szDecimals or maxLeverage")
    return sz, lev


def normalize_price(
    price, sz_decimals: int, policy: OrderSizingPolicy | None = None
) -> Decimal:
    """<= 5 significant figures and <= (6 - szDecimals) decimals; integers allowed."""
    policy = policy or OrderSizingPolicy()
    value = Decimal(str(price))
    if not value.is_finite() or value <= 0:
        raise ValueError("Price must be positive")
    if value == value.to_integral_value():
        return value.quantize(Decimal(1))
    sig_exponent = value.adjusted() - (policy.price_max_significant_figures - 1)
    dec_exponent = -(policy.price_max_decimals_base - sz_decimals)
    # Integers are always valid, so never round to tens or more.
    quantum = Decimal(1).scaleb(min(0, max(sig_exponent, dec_exponent)))
    normalized = value.quantize(quantum, rounding=ROUND_DOWN)
    if normalized <= 0:
        raise ValueError("Price rounds to zero")
    return normalized


def capped_leverage(
    requested: int, max_leverage_asset: int, risk_policy: RiskPolicy | None = None
) -> int:
    risk_policy = risk_policy or RiskPolicy()
    if isinstance(requested, bool) or not isinstance(requested, int) or requested < 1:
        raise ValueError("Leverage must be a positive integer")
    return min(requested, risk_policy.max_leverage, max_leverage_asset)


def normalize(
    target_notional,
    mark_price,
    meta_entry: dict,
    *,
    requested_leverage: int = 3,
    policy: OrderSizingPolicy | None = None,
    risk_policy: RiskPolicy | None = None,
) -> SizedOrder:
    """Size an order for ``target_notional``. Never returns more than the target."""
    policy = policy or OrderSizingPolicy()
    target = Decimal(str(target_notional))
    if not target.is_finite() or target <= 0:
        raise ValueError("Target notional must be positive")
    sz_decimals, max_leverage_asset = _meta_fields(meta_entry)
    price = normalize_price(mark_price, sz_decimals, policy)
    lot = Decimal(1).scaleb(-sz_decimals)
    size = (target / price).quantize(lot, rounding=ROUND_DOWN)
    notional = size * price
    status = (
        ACCEPTED
        if size > 0 and notional >= policy.min_notional_usd
        else (UNIT_TOO_SMALL_FOR_ASSET)
    )
    return SizedOrder(
        status=status,
        target_notional=target,
        price=price,
        size=size,
        notional=notional,
        sz_decimals=sz_decimals,
        leverage=capped_leverage(requested_leverage, max_leverage_asset, risk_policy),
        margin_mode=policy.margin_mode,
        order_sizing_policy_version=policy.version,
    )


def reduce_plan(
    remaining_notional,
    reduce_notional,
    deferred_notional=ZERO,
    policy: OrderSizingPolicy | None = None,
) -> ReducePlan:
    """Partial REDUCE (D1): defer and accumulate below the exchange minimum."""
    policy = policy or OrderSizingPolicy()
    remaining = Decimal(str(remaining_notional))
    cumulative = min(
        remaining, Decimal(str(reduce_notional)) + Decimal(str(deferred_notional))
    )
    if cumulative <= 0:
        return ReducePlan(
            REDUCE_DEFERRED_BELOW_MINIMUM, ZERO, money(max(ZERO, cumulative)), False
        )
    if cumulative >= remaining:
        return full_close_plan(remaining, policy=policy)
    if cumulative < policy.min_notional_usd:
        return ReducePlan(REDUCE_DEFERRED_BELOW_MINIMUM, ZERO, cumulative, False)
    return ReducePlan(EXECUTABLE, cumulative, ZERO, False)


def full_close_plan(
    remaining_notional, deferred_notional=ZERO, policy: OrderSizingPolicy | None = None
) -> ReducePlan:
    """FULL_CLOSE has priority: the whole remaining amount, never more.

    A below-minimum close is flagged; exchange acceptance is unverified.
    Any deferred partial reduction is absorbed by the close.
    """
    policy = policy or OrderSizingPolicy()
    remaining = Decimal(str(remaining_notional))
    status = (
        EXECUTABLE
        if remaining >= policy.min_notional_usd
        else (EXIT_BELOW_MINIMUM_UNVERIFIED)
    )
    return ReducePlan(status, remaining, ZERO, True)
