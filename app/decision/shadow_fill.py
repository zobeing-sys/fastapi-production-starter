"""Shadow fill model (Prompt 3 Sections 29-30). Pure. SHADOW ONLY.

Simulates the fill of a sized Shadow order from an OBSERVED market snapshot:
the reference price is the mark price the order was sized at; the simulated
price moves against the order by the estimated slippage; the fee is the taker
fee on the filled amount. Nothing here can reach an exchange: no network, no
key, no order endpoint.

Estimated slippage is the larger of a floor and the half spread between the
mid price and the impact price on the order's side (``impactPxs``), so a thin
book never looks cheaper than the floor. Depth beyond the impact notional and
partial fills are not modelled: the snapshot does not carry the book, and the
fill records ``partial_fill_modeled: false``.

The snapshot must have been fetched before the decision, so a historical fill
is never priced with later information.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal

from app.decision.evidence import MarketSnapshot

FILL_MODEL_VERSION = "shadow-fill-v1.1.0"
BPS = Decimal(10_000)
ZERO = Decimal(0)
COST_QUANTUM = Decimal("0.0000000001")
BUY, SELL = "BUY", "SELL"
ENTRY_ACTIONS = ("OPEN", "INCREASE")


@dataclass(frozen=True)
class FillPolicy:
    """PROVISIONAL, development only. Hyperliquid perps base-tier taker fee."""

    version: str = FILL_MODEL_VERSION
    taker_fee_rate: Decimal = Decimal("0.00045")
    min_slippage_bps: Decimal = Decimal("5")


@dataclass(frozen=True)
class SimulatedFill:
    side: str
    price_status: str  # KNOWN or UNKNOWN
    reference_price: Decimal | None
    simulated_price: Decimal | None
    slippage_bps: Decimal | None
    slippage_usd: Decimal | None
    fee_rate: Decimal
    fee_usd: Decimal | None
    market_observed_at: datetime | None
    detail: dict

    @property
    def cost(self) -> Decimal | None:
        if self.fee_usd is None or self.slippage_usd is None:
            return None
        return self.fee_usd + self.slippage_usd


def side_for(action: str, direction: str) -> str:
    """Entries buy a LONG and sell a SHORT; exits do the opposite."""
    buys = (direction == "LONG") == (action in ENTRY_ACTIONS)
    return BUY if buys else SELL


def _cost(value: Decimal) -> Decimal:
    return value.quantize(COST_QUANTUM, rounding=ROUND_HALF_UP)


def spread_bps(side: str, mid: Decimal | None, impact) -> Decimal | None:
    if mid is None or impact is None:
        return None
    bid, ask = impact
    move = ask - mid if side == BUY else mid - bid
    return max(ZERO, move / mid * BPS)


def simulate(
    *,
    action: str,
    direction: str,
    notional: Decimal,
    asset: str,
    market: MarketSnapshot | None,
    decided_at: datetime,
    policy: FillPolicy | None = None,
    size: Decimal | None = None,
) -> SimulatedFill:
    """Simulate one fill. Costs are charged on the value executed: an entry's
    notional (entry value at the reference price), or for an exit the closed
    size at the reference price, never the stale entry value."""
    policy = policy or FillPolicy()
    side = side_for(action, direction)
    reference = market.price(asset) if market is not None else None
    if market is not None and market.fetched_at > decided_at:
        reference = None  # later information: never used for a past fill
    if reference is None:
        return SimulatedFill(
            side, "UNKNOWN", None, None, None, None, policy.taker_fee_rate, None,
            None, {"partial_fill_modeled": False, "reason": "NO_MARKET_PRICE"},
        )
    spread = spread_bps(side, market.mid(asset), market.impact(asset))
    slippage = max(policy.min_slippage_bps, spread or ZERO)
    move = slippage / BPS
    simulated = reference * (1 + move) if side == BUY else reference * (1 - move)
    executed = notional
    if action not in ENTRY_ACTIONS and size is not None and size > 0:
        executed = size * reference
    return SimulatedFill(
        side=side,
        price_status="KNOWN",
        reference_price=reference,
        simulated_price=simulated,
        slippage_bps=slippage,
        slippage_usd=_cost(executed * move),
        fee_rate=policy.taker_fee_rate,
        fee_usd=_cost(executed * policy.taker_fee_rate),
        market_observed_at=market.fetched_at,
        detail={
            "partial_fill_modeled": False,
            "cost_basis_usd": str(executed),
            "slippage_basis": "IMPACT_SPREAD" if spread is not None
            and spread > policy.min_slippage_bps else "FLOOR",
            "observed": {"mark": str(reference), "mid": None
                         if market.mid(asset) is None else str(market.mid(asset))},
        },
    )
