"""Capital Engine (Prompt 3 Sections 7-12), pure and deterministic.

Money is ``Decimal`` only. Any value that adds risk is rounded DOWN to the
cent. The Management Reserve is never part of new-risk capacity (OD-1).
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_DOWN, Decimal

from app.decision.policy import CapitalPolicy

CENT = Decimal("0.01")
ZERO = Decimal("0.00")
HARD_ASSET_RISK_STATES = frozenset({"RISK_HIGH", "RISK_BLOCKED"})


class UnapprovedCapitalConfiguration(ValueError):
    """The configuration is outside the approved Shadow setups."""


class UnapprovedAllocationUnits(UnapprovedCapitalConfiguration):
    """OD-2: only STANDARD_10 = 10 and CUSTOM = 8."""


class UnapprovedCapitalAmount(UnapprovedCapitalConfiguration):
    """A1: only $100, $500 or $1,000."""


def money(value: Decimal | str | int) -> Decimal:
    """Exact cents, rounded down (never adds risk)."""
    return Decimal(value).quantize(CENT, rounding=ROUND_DOWN)


@dataclass(frozen=True)
class CapitalConfigInput:
    authorized_trading_capital: Decimal
    allocation_mode: str = "STANDARD_10"
    allocation_units: int = 10
    auto_profile: str = "BEST_OPPORTUNITIES_ONLY"


@dataclass(frozen=True)
class CapitalSnapshot:
    authorized_trading_capital: Decimal
    allocation_mode: str
    allocation_units: int
    base_unit: Decimal
    reserve_units: int
    management_reserve: Decimal
    normal_capacity: Decimal
    fallback_maximum: Decimal
    max_positions: int
    auto_profile: str
    reserve_auto_use: bool
    capital_policy_version: str


def validate(config: CapitalConfigInput, policy: CapitalPolicy | None = None) -> None:
    policy = policy or CapitalPolicy()
    atc = Decimal(config.authorized_trading_capital)
    if atc not in policy.approved_capital_amounts:
        raise UnapprovedCapitalAmount(f"Unapproved capital amount: {atc}")
    expected_units = policy.units_for(config.allocation_mode)
    if (
        expected_units is None
        or isinstance(config.allocation_units, bool)
        or config.allocation_units != expected_units
    ):
        raise UnapprovedAllocationUnits(
            f"Unapproved allocation: {config.allocation_mode}/{config.allocation_units}"
        )
    if config.allocation_mode == "CUSTOM" and atc not in policy.custom_capital_amounts:
        raise UnapprovedAllocationUnits("CUSTOM 8 units is approved for $100 only")
    if config.auto_profile not in policy.auto_profiles:
        raise UnapprovedCapitalConfiguration(
            f"Unknown auto profile: {config.auto_profile}"
        )


def derive(
    config: CapitalConfigInput, policy: CapitalPolicy | None = None
) -> CapitalSnapshot:
    policy = policy or CapitalPolicy()
    validate(config, policy)
    atc = money(config.authorized_trading_capital)
    base_unit = atc / config.allocation_units
    if base_unit != money(base_unit):
        raise UnapprovedCapitalConfiguration(
            "Base unit must be a whole number of cents"
        )
    reserve = base_unit * policy.reserve_units
    return CapitalSnapshot(
        authorized_trading_capital=atc,
        allocation_mode=config.allocation_mode,
        allocation_units=config.allocation_units,
        base_unit=money(base_unit),
        reserve_units=policy.reserve_units,
        management_reserve=money(reserve),
        normal_capacity=money(atc - reserve),
        fallback_maximum=money(atc * policy.fallback_max_pct / 100),
        max_positions=policy.max_positions,
        auto_profile=config.auto_profile,
        reserve_auto_use=policy.reserve_auto_use,
        capital_policy_version=policy.version,
    )


def available_capacity(
    snapshot: CapitalSnapshot,
    open_gross_notional: Decimal,
    pending_reserved_notional: Decimal = ZERO,
) -> Decimal:
    """New-risk capacity. Never includes the Management Reserve (OD-1)."""
    remaining = (
        snapshot.normal_capacity
        - Decimal(open_gross_notional)
        - Decimal(pending_reserved_notional)
    )
    return money(max(ZERO, remaining))


def final_auto_fallback(
    snapshot: CapitalSnapshot,
    *,
    available_trading_capacity: Decimal,
    asset_exposure_allowance: Decimal,
    portfolio_exposure_allowance: Decimal,
    concentration_allowance: Decimal,
    risk_engine_maximum: Decimal,
    asset_risk_state: str,
) -> Decimal:
    """Prompt 3 Section 12: MIN of the six terms; Asset Risk may make it $0."""
    if asset_risk_state in HARD_ASSET_RISK_STATES:
        return ZERO
    terms = (
        snapshot.fallback_maximum,
        available_trading_capacity,
        asset_exposure_allowance,
        portfolio_exposure_allowance,
        concentration_allowance,
        risk_engine_maximum,
    )
    return money(max(ZERO, min(Decimal(t) for t in terms)))
