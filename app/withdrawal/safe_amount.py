"""Safe Withdrawable Amount and capital impact (Prompt 6 Sections 9-15).

Pure and conservative. The account balance is never taken as the safe
amount: the safe amount is the smallest of what the exchange says can be
withdrawn and what is left after margin (with a lifecycle buffer), the
Management Reserve, active Withdrawal Holds and known fees. Any unresolved
balance-affecting state gives zero and WITHDRAWAL_REQUIRES_REVIEW.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import ROUND_DOWN, Decimal

from app.decision.policy import CapitalPolicy

CENT = Decimal("0.01")
ZERO = Decimal("0")
# Margin kept above the exchange's figure so open positions can still be
# managed (reduced, closed, recovered) after the withdrawal.
LIFECYCLE_MARGIN_BUFFER = Decimal("0.5")
READY = "READY"
REQUIRES_REVIEW = "WITHDRAWAL_REQUIRES_REVIEW"


def cents(value: Decimal) -> Decimal:
    return Decimal(value).quantize(CENT, rounding=ROUND_DOWN)


@dataclass(frozen=True)
class AccountState:
    """Current Mainnet state; ``fresh`` is False when it is too old."""

    account_equity: Decimal
    exchange_withdrawable: Decimal
    used_margin: Decimal
    pending_order_margin: Decimal = ZERO
    fresh: bool = True
    unresolved: tuple[str, ...] = ()  # ORDER_STATUS_UNKNOWN, ledger_mismatch…


@dataclass(frozen=True)
class SafeWithdrawable:
    status: str
    amount: Decimal
    reasons: tuple[str, ...] = ()
    breakdown: dict = field(default_factory=dict)


def safe_withdrawable(state: AccountState, *, management_reserve: Decimal,
                      active_holds: Decimal, known_fees: Decimal
                      ) -> SafeWithdrawable:
    reasons = list(state.unresolved)
    if not state.fresh:
        reasons.append("account_state_stale")
    if reasons:
        return SafeWithdrawable(REQUIRES_REVIEW, ZERO, tuple(reasons))
    margin_kept = (state.used_margin * (1 + LIFECYCLE_MARGIN_BUFFER)
                   + state.pending_order_margin)
    after_obligations = state.account_equity - margin_kept - management_reserve
    candidate = min(state.exchange_withdrawable, after_obligations)
    amount = cents(max(ZERO, candidate - active_holds - known_fees))
    return SafeWithdrawable(READY, amount, (), {
        "account_equity": str(state.account_equity),
        "exchange_withdrawable": str(state.exchange_withdrawable),
        "margin_kept": str(margin_kept),
        "management_reserve": str(management_reserve),
        "active_holds": str(active_holds),
        "known_fees": str(known_fees),
    })


@dataclass(frozen=True)
class CapitalImpact:
    projected_equity: Decimal
    adjustment_required: bool
    current_authorized_capital: Decimal
    proposed_authorized_capital: Decimal | None
    current_base_unit: Decimal
    projected_base_unit: Decimal | None


def capital_impact(*, account_equity: Decimal, authorized_capital: Decimal,
                   allocation_units: int, requested: Decimal,
                   policy: CapitalPolicy | None = None) -> CapitalImpact:
    """Sections 9-11: a withdrawal leaves the Authorized Trading Capital alone
    unless the projected equity can no longer support it; then the largest
    approved amount the projected equity supports is proposed for review
    (None when not even the smallest is supported)."""
    policy = policy or CapitalPolicy()
    projected = account_equity - requested
    current_unit = cents(authorized_capital / allocation_units)
    if projected >= authorized_capital:
        return CapitalImpact(cents(projected), False, authorized_capital,
                             authorized_capital, current_unit, current_unit)
    supported = [a for a in policy.approved_capital_amounts if a <= projected]
    proposed = max(supported) if supported else None
    return CapitalImpact(
        cents(projected), True, authorized_capital, proposed, current_unit,
        cents(proposed / allocation_units) if proposed is not None else None)


def above_safe_options(requested: Decimal, safe: SafeWithdrawable) -> dict:
    """Section 13: never close positions to make room; offer the safe amount."""
    if safe.status != READY:
        return {"status": safe.status, "reasons": list(safe.reasons)}
    if requested <= safe.amount:
        return {"status": "WITHIN_SAFE_AMOUNT", "amount": str(requested)}
    return {"status": "REQUEST_EXCEEDS_SAFE_WITHDRAWABLE_AMOUNT",
            "requested": str(requested), "safe": str(safe.amount),
            "options": ["WITHDRAW_SAFE_AMOUNT", "CHANGE_AMOUNT", "CANCEL"]}
