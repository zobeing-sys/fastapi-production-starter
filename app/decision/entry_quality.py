"""Entry Quality (Prompt 3 Section 22, D2), pure and direction-aware.

Adverse move in basis points: a LONG is hurt when the price rises above
the source price, a SHORT when it falls below. Favourable moves are GOOD.
Missing or invalid prices fail closed (``ENTRY_QUALITY_UNAVAILABLE``).
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

from app.decision.policy import RiskPolicy
from app.decision.reasons import ENTRY_QUALITY_UNAVAILABLE

GOOD = "GOOD"
MOVED = "MOVED"
TOO_LATE = "TOO_LATE"
BPS = Decimal("10000")


def _price(value) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        price = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return price if price.is_finite() and price > 0 else None


def adverse_move_bps(direction: str, source_price, current_price) -> Decimal | None:
    source, current = _price(source_price), _price(current_price)
    if source is None or current is None or direction not in ("LONG", "SHORT"):
        return None
    move = (current - source) / source * BPS
    return move if direction == "LONG" else -move


def classify_bps(adverse_bps: Decimal | None, policy: RiskPolicy | None = None) -> str:
    policy = policy or RiskPolicy()
    if adverse_bps is None:
        return ENTRY_QUALITY_UNAVAILABLE
    if adverse_bps <= policy.entry_good_max_bps:
        return GOOD
    if adverse_bps <= policy.entry_moved_max_bps:
        return MOVED
    return TOO_LATE


def classify(
    direction: str, source_price, current_price, policy: RiskPolicy | None = None
) -> tuple[str, Decimal | None]:
    """Returns (GOOD | MOVED | TOO_LATE | ENTRY_QUALITY_UNAVAILABLE, adverse bps)."""
    bps = adverse_move_bps(direction, source_price, current_price)
    return classify_bps(bps, policy), bps
