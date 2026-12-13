"""Risk Engine (Prompt 3 Sections 18-27, D2, D3, OD-1 to OD-6), pure.

``evaluate`` is deterministic: the same input always yields the same
result, canonical (sorted) reasons and the same hashes. It never reads the
clock, the database or the network.

New risk (OPEN / INCREASE) passes only when every rule passes. Exposure
limits use gross notional and never depend on leverage. Risk-reducing
actions (REDUCE / FULL_CLOSE) are never blocked by any rule (Master 41).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime
from decimal import Decimal

from app.decision import reasons as R
from app.decision.capital import ZERO, CapitalSnapshot, available_capacity, money
from app.decision.entry_quality import TOO_LATE, classify_bps
from app.decision.policy import (
    ACTIONS,
    NEW_RISK_ACTIONS,
    RiskPolicy,
    sha256_hex,
)
from app.decision.reasons import ENTRY_QUALITY_UNAVAILABLE

PASS = "PASS"
PASS_WITH_REDUCED_SIZE = "PASS_WITH_REDUCED_SIZE"
BLOCK = "BLOCK"
SIZING_SOURCES = frozenset({"BASE_UNIT", "USER_OVERRIDE", "AUTO_FALLBACK"})


def daily_window(now: datetime) -> date:
    """The UTC calendar day used for the daily simulated loss limit."""
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    return now.astimezone(UTC).date()


@dataclass(frozen=True)
class RiskInput:
    capital: CapitalSnapshot
    action: str
    target_notional: Decimal
    sizing_source: str = "BASE_UNIT"
    open_gross_notional: Decimal = ZERO
    pending_reserved_notional: Decimal = ZERO
    asset_gross_notional: Decimal = ZERO
    open_positions: int = 0
    traders_on_asset: int = 0  # other traders already mapped on this asset
    daily_simulated_loss: Decimal = ZERO  # current UTC day, positive = loss
    leverage: int = 3
    event_age_seconds: Decimal | None = Decimal("1.0")
    entry_adverse_bps: Decimal | None = ZERO
    signal_status: str = "LIVE"
    asset_risk_state: str = "RISK_NORMAL"
    direction_conflict: bool = False
    # Asset-specific minimum executable notional, from
    # order_sizing.AssetExecutionConstraints. None fails closed for new risk.
    min_executable_notional: Decimal | None = None

    def __post_init__(self) -> None:
        if self.action not in ACTIONS:
            raise ValueError(f"Unsupported action: {self.action}")
        if self.sizing_source not in SIZING_SOURCES:
            raise ValueError(f"Unsupported sizing source: {self.sizing_source}")


@dataclass(frozen=True)
class RiskResult:
    result: str
    reasons: tuple[str, ...]
    max_notional: Decimal
    # The amount the limits allow before the minimum check. Kept for audit
    # even when the decision is BLOCK (e.g. $5.00 under a $10 minimum).
    calculated_notional: Decimal
    min_executable_notional: Decimal | None
    allowances: tuple[tuple[str, Decimal], ...]
    risk_policy_version: str
    input_hash: str
    output_hash: str


def _hash_input(risk_input: RiskInput) -> str:
    return sha256_hex(asdict(risk_input))


def _finish(
    result: str,
    reasons: set[str],
    max_notional: Decimal,
    allowances: dict[str, Decimal],
    policy: RiskPolicy,
    input_hash: str,
    calculated_notional: Decimal,
    min_executable_notional: Decimal | None,
) -> RiskResult:
    ordered = tuple(sorted(reasons))
    allowance_items = tuple(sorted(allowances.items()))
    body = {
        "result": result,
        "reasons": ordered,
        "max_notional": max_notional,
        "calculated_notional": calculated_notional,
        "min_executable_notional": min_executable_notional,
        "allowances": allowance_items,
        "risk_policy_version": policy.version,
        "input_hash": input_hash,
    }
    return RiskResult(
        result=result,
        reasons=ordered,
        max_notional=max_notional,
        calculated_notional=calculated_notional,
        min_executable_notional=min_executable_notional,
        allowances=allowance_items,
        risk_policy_version=policy.version,
        input_hash=input_hash,
        output_hash=sha256_hex(body),
    )


def evaluate(risk_input: RiskInput, policy: RiskPolicy | None = None) -> RiskResult:
    policy = policy or RiskPolicy()
    input_hash = _hash_input(risk_input)
    target = Decimal(risk_input.target_notional)
    minimum = risk_input.min_executable_notional
    minimum = None if minimum is None else Decimal(minimum)

    if risk_input.action not in NEW_RISK_ACTIONS:
        # REDUCE / FULL_CLOSE: no rule may block risk reduction.
        amount = money(max(ZERO, target))
        return _finish(PASS, set(), amount, {}, policy, input_hash, amount, minimum)

    capital = risk_input.capital
    atc = capital.authorized_trading_capital
    hard: set[str] = set()

    if not target.is_finite() or target <= 0:
        hard.add(R.INVALID_TARGET_NOTIONAL)
    if minimum is None or not minimum.is_finite() or minimum <= 0:
        hard.add(R.EXECUTION_CONSTRAINTS_UNKNOWN)
    if risk_input.signal_status != policy.live_signal_status:
        hard.add(R.SIGNAL_UNRELIABLE)
    if risk_input.action in policy.event_age_actions:
        age = risk_input.event_age_seconds
        if age is None:
            hard.add(R.EVENT_AGE_UNKNOWN)
        elif Decimal(age) > policy.new_risk_max_event_age_s:
            hard.add(R.EVENT_TOO_OLD)
    quality = classify_bps(risk_input.entry_adverse_bps, policy)
    if quality == ENTRY_QUALITY_UNAVAILABLE:
        hard.add(R.ENTRY_DEVIATION_UNKNOWN)
    elif quality == TOO_LATE:
        hard.add(R.ENTRY_DEVIATION)
    if risk_input.asset_risk_state not in policy.new_risk_asset_states:
        hard.add(
            R.ASSET_RISK_REASON.get(risk_input.asset_risk_state, R.ASSET_RISK_UNKNOWN)
        )
    if risk_input.direction_conflict:
        hard.add(R.DIRECTION_CONFLICT)
    if Decimal(risk_input.daily_simulated_loss) >= atc * policy.daily_loss_pct / 100:
        hard.add(R.DAILY_LOSS_LIMIT)
    if risk_input.action == "OPEN":
        if risk_input.open_positions >= capital.max_positions:
            hard.add(R.MAX_POSITIONS_REACHED)
        if risk_input.traders_on_asset >= policy.max_traders_per_asset:
            hard.add(R.CONCENTRATION_LIMIT)

    # Gross-notional allowances. Leverage is deliberately not an input here.
    open_gross = Decimal(risk_input.open_gross_notional)
    pending = Decimal(risk_input.pending_reserved_notional)
    allowances = {
        R.CAPITAL_UNAVAILABLE: available_capacity(capital, open_gross, pending),
        R.PORTFOLIO_EXPOSURE_LIMIT: money(
            max(ZERO, atc * policy.portfolio_gross_pct / 100 - open_gross - pending)
        ),
        R.ASSET_EXPOSURE_LIMIT: money(
            max(
                ZERO,
                atc * policy.asset_gross_pct / 100
                - Decimal(risk_input.asset_gross_notional),
            )
        ),
    }
    if risk_input.sizing_source == "AUTO_FALLBACK":
        allowances[R.FALLBACK_MAXIMUM_LIMIT] = capital.fallback_maximum

    soft: set[str] = set()
    requested = money(max(ZERO, target)) if target.is_finite() else ZERO
    max_notional = requested
    for code, allowance in allowances.items():
        if allowance < requested:
            soft.add(code)
            if code == R.CAPITAL_UNAVAILABLE:
                soft.add(R.RESERVE_NOT_AUTO_USED)
        max_notional = min(max_notional, allowance)

    calculated = max_notional

    def finish(result: str, codes: set[str], amount: Decimal) -> RiskResult:
        return _finish(
            result, codes, amount, allowances, policy, input_hash, calculated, minimum
        )

    if hard:
        return finish(BLOCK, hard | soft, ZERO)
    if calculated < minimum:
        # T10 (product owner, 2026-12-13): never round up to the minimum and
        # never exceed the allowance; block, keeping the calculated amount.
        return finish(BLOCK, soft | {R.UNIT_TOO_SMALL_FOR_ASSET}, ZERO)
    if soft:
        return finish(PASS_WITH_REDUCED_SIZE, soft, calculated)
    return finish(PASS, set(), calculated)
