"""Initial capital profile (Prompt 5 Sections 18-20, 63). Constants only.

$100 of validation capital: it never grows on its own, from profits or
deposits (Section 63). Leverage follows the owner decision recorded on
2026-12-22 in docs/specs/TRADER_SELECTION_RULE.md: a copied position mirrors
the trader's own leverage and margin mode, which overrides Section 19's
"prefer 1x" for copied positions.
"""

from __future__ import annotations

from decimal import Decimal

AUTHORIZED_TRADING_CAPITAL = Decimal("100")
ALLOCATION_UNITS = 10
BASE_UNIT = Decimal("10")
MANAGEMENT_RESERVE = Decimal("10")
AUTO_FALLBACK_MAX = Decimal("25")
MAX_SIMULTANEOUS_POSITIONS = 3
AUTO_PROFILE = "BEST_OPPORTUNITIES_ONLY"
LEVERAGE_POLICY = "MIRROR_TRADER_LEVERAGE_AND_MARGIN_MODE"
CAPITAL_PURPOSE = "VALIDATION_CAPITAL"
INITIAL_ASSET_CANDIDATES = ("BTC", "ETH", "SOL")


def profile() -> dict:
    return {
        "authorized_trading_capital_usd": str(AUTHORIZED_TRADING_CAPITAL),
        "allocation_units": ALLOCATION_UNITS,
        "base_unit_usd": str(BASE_UNIT),
        "management_reserve_usd": str(MANAGEMENT_RESERVE),
        "auto_fallback_max_usd": str(AUTO_FALLBACK_MAX),
        "max_simultaneous_positions": MAX_SIMULTANEOUS_POSITIONS,
        "auto_profile": AUTO_PROFILE,
        "leverage_policy": LEVERAGE_POLICY,
        "purpose": CAPITAL_PURPOSE,
        "auto_scale": False,
    }


def entry_refusal(*, notional_usd: Decimal, open_positions: int,
                  committed_usd: Decimal, fallback: bool) -> str | None:
    """Why a new Mainnet entry breaks the profile; None when it fits."""
    if notional_usd <= 0:
        return "notional_not_positive"
    if open_positions >= MAX_SIMULTANEOUS_POSITIONS:
        return "max_positions_reached"
    if fallback and notional_usd > AUTO_FALLBACK_MAX:
        return "above_auto_fallback_max"
    spendable = AUTHORIZED_TRADING_CAPITAL - MANAGEMENT_RESERVE
    if committed_usd + notional_usd > spendable:
        return "above_authorized_capital"
    return None
