"""Order Sizing Engine (Prompt 3 Section 28, D1, T10), pure.

Strict round-down: the size is rounded DOWN to the asset's ``szDecimals``
and the resulting notional is never above the target. Below the asset's
minimum executable notional the order is refused
(``UNIT_TOO_SMALL_FOR_ASSET``); it is never padded up to the minimum.

The minimum is asset-specific (T10): it comes from
``AssetExecutionConstraints``, built from the venue's metadata and the
versioned venue / asset table in ``OrderSizingPolicy``. There is no
universal constant. The same normalization applies to every execution
mode: nothing here knows which mode will consume the result.

Leverage is capped (policy and asset) and never changes notional. Margin
mode is always isolated. Reduction plans are notional-based and pure;
persistence arrives in B4.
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
HYPERLIQUID_PERP = "HYPERLIQUID_PERP"


@dataclass(frozen=True)
class AssetExecutionConstraints:
    """Execution constraints of one asset on one venue."""

    venue: str
    asset: str
    sz_decimals: int
    max_leverage: int
    min_notional: Decimal
    min_notional_source: str  # "venue" or "asset_override"

    def __post_init__(self) -> None:
        if isinstance(self.sz_decimals, bool) or not 0 <= self.sz_decimals <= 6:
            raise ValueError("Invalid szDecimals")
        if isinstance(self.max_leverage, bool) or self.max_leverage < 1:
            raise ValueError("Invalid maxLeverage")
        minimum = Decimal(self.min_notional)
        if not minimum.is_finite() or minimum <= 0:
            raise ValueError("Minimum notional must be positive")


def min_notional_for(
    venue: str, asset: str, policy: OrderSizingPolicy | None = None
) -> tuple[Decimal, str]:
    """(minimum, source) for an asset. Unknown venue fails closed."""
    policy = policy or OrderSizingPolicy()
    for o_venue, o_asset, o_min in policy.asset_min_notional_overrides:
        if (o_venue, o_asset) == (venue, asset):
            return Decimal(o_min), "asset_override"
    venues = dict(policy.venue_min_notional)
    if venue not in venues:
        raise ValueError(f"No minimum notional configured for venue {venue!r}")
    return Decimal(venues[venue]), "venue"


def constraints_from_meta(
    meta_entry: dict,
    *,
    venue: str = HYPERLIQUID_PERP,
    policy: OrderSizingPolicy | None = None,
) -> AssetExecutionConstraints:
    """Build constraints from a parsed ``metaAndAssetCtxs`` entry."""
    meta = meta_entry.get("meta", meta_entry) if isinstance(meta_entry, dict) else None
    if not isinstance(meta, dict) or not isinstance(meta.get("name"), str):
        raise ValueError("Invalid meta entry")
    sz, lev = meta.get("szDecimals"), meta.get("maxLeverage")
    for value in (sz, lev):
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("szDecimals and maxLeverage must be integers")
    minimum, source = min_notional_for(venue, meta["name"], policy)
    return AssetExecutionConstraints(
        venue=venue,
        asset=meta["name"],
        sz_decimals=sz,
        max_leverage=lev,
        min_notional=minimum,
        min_notional_source=source,
    )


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
    min_notional: Decimal
    min_notional_source: str
    venue: str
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
            "min_notional": str(self.min_notional),
            "min_notional_source": self.min_notional_source,
            "venue": self.venue,
            "order_sizing_policy_version": self.order_sizing_policy_version,
        }


@dataclass(frozen=True)
class ReducePlan:
    # EXECUTABLE | REDUCE_DEFERRED_BELOW_MINIMUM | EXIT_BELOW_MINIMUM_UNVERIFIED
    status: str
    reduce_notional: Decimal
    deferred_notional: Decimal
    full_close: bool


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
    constraints: AssetExecutionConstraints,
    *,
    requested_leverage: int = 3,
    policy: OrderSizingPolicy | None = None,
    risk_policy: RiskPolicy | None = None,
) -> SizedOrder:
    """Size an order for ``target_notional``. Never returns more than the target."""
    if not isinstance(constraints, AssetExecutionConstraints):
        raise TypeError("normalize() needs AssetExecutionConstraints")
    policy = policy or OrderSizingPolicy()
    target = Decimal(str(target_notional))
    if not target.is_finite() or target <= 0:
        raise ValueError("Target notional must be positive")
    price = normalize_price(mark_price, constraints.sz_decimals, policy)
    lot = Decimal(1).scaleb(-constraints.sz_decimals)
    size = (target / price).quantize(lot, rounding=ROUND_DOWN)
    notional = size * price
    accepted = size > 0 and notional >= constraints.min_notional
    return SizedOrder(
        status=ACCEPTED if accepted else UNIT_TOO_SMALL_FOR_ASSET,
        target_notional=target,
        price=price,
        size=size,
        notional=notional,
        sz_decimals=constraints.sz_decimals,
        leverage=capped_leverage(
            requested_leverage, constraints.max_leverage, risk_policy
        ),
        margin_mode=policy.margin_mode,
        min_notional=constraints.min_notional,
        min_notional_source=constraints.min_notional_source,
        venue=constraints.venue,
        order_sizing_policy_version=policy.version,
    )


def reduce_plan(
    remaining_notional, reduce_notional, deferred_notional, min_notional
) -> ReducePlan:
    """Partial REDUCE (D1): defer and accumulate below the asset minimum."""
    remaining = Decimal(str(remaining_notional))
    minimum = Decimal(str(min_notional))
    cumulative = min(
        remaining, Decimal(str(reduce_notional)) + Decimal(str(deferred_notional))
    )
    if cumulative <= 0:
        return ReducePlan(
            REDUCE_DEFERRED_BELOW_MINIMUM, ZERO, money(max(ZERO, cumulative)), False
        )
    if cumulative >= remaining:
        return full_close_plan(remaining, ZERO, minimum)
    if cumulative < minimum:
        return ReducePlan(REDUCE_DEFERRED_BELOW_MINIMUM, ZERO, cumulative, False)
    return ReducePlan(EXECUTABLE, cumulative, ZERO, False)


def full_close_plan(remaining_notional, deferred_notional, min_notional) -> ReducePlan:
    """FULL_CLOSE has priority: the whole remaining amount, never more.

    A below-minimum close is flagged; exchange acceptance is unverified.
    Any deferred partial reduction is absorbed by the close.
    """
    remaining = Decimal(str(remaining_notional))
    status = (
        EXECUTABLE
        if remaining >= Decimal(str(min_notional))
        else EXIT_BELOW_MINIMUM_UNVERIFIED
    )
    return ReducePlan(status, remaining, ZERO, True)
