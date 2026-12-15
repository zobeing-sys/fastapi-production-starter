"""Versioned Day-2 policies (D1, D2, D3, OD-1 to OD-6), SHADOW ONLY.

Every value below was approved by the product owner on 2026-12-11 for
Shadow testing only; none is approved for Testnet or Mainnet. Values live
in code (OD-4): nothing here reads the environment. ``register_policies``
persists each policy once to ``policy_versions`` and fails closed when a
stored row with the same version carries different parameters.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from decimal import Decimal
from typing import Any, ClassVar

from sqlalchemy import text

from app.decision.versions import (
    CAPITAL_POLICY_VERSION,
    DECISION_ENGINE_VERSION,
    ORDER_SIZING_POLICY_VERSION,
    RISK_POLICY_VERSION,
)

SHADOW = "SHADOW"
APPROVED_BY = "product-owner"
APPROVED_ON = "2026-12-11"

NEW_RISK_ACTIONS = frozenset({"OPEN", "INCREASE"})
RISK_REDUCING_ACTIONS = frozenset({"REDUCE", "FULL_CLOSE"})
ACTIONS = NEW_RISK_ACTIONS | RISK_REDUCING_ACTIONS


class PolicyIntegrityError(RuntimeError):
    """A stored policy row does not match the code. Fail closed."""


def canonical_json(value: Any) -> str:
    """Deterministic JSON: sorted keys, no whitespace, Decimals as strings."""

    def default(obj: Any) -> Any:
        if isinstance(obj, Decimal):
            return str(obj)
        if isinstance(obj, (frozenset, set)):
            return sorted(obj)
        if isinstance(obj, tuple):
            return list(obj)
        raise TypeError(f"Not canonical-JSON serializable: {type(obj)!r}")

    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=default)


def sha256_hex(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


class _Policy:
    kind: str
    version: str
    approved_scope: str
    approved_on: ClassVar[str] = APPROVED_ON  # not part of the parameters

    def params(self) -> dict[str, Any]:
        raw = asdict(self)  # type: ignore[call-overload]
        return json.loads(canonical_json(raw))

    def params_hash(self) -> str:
        return sha256_hex(self.params())

    def _check_scope(self) -> None:
        if self.approved_scope != SHADOW:
            raise ValueError("Day-2 policies are approved for SHADOW only")


@dataclass(frozen=True)
class DecisionEnginePolicy(_Policy):
    kind: str = "decision_engine"
    version: str = DECISION_ENGINE_VERSION
    approved_scope: str = SHADOW
    execution_modes: tuple[str, ...] = (SHADOW,)

    def __post_init__(self) -> None:
        self._check_scope()
        if self.execution_modes != (SHADOW,):
            raise ValueError("Only SHADOW execution is approved")


@dataclass(frozen=True)
class CapitalPolicy(_Policy):
    kind: str = "capital"
    version: str = CAPITAL_POLICY_VERSION
    approved_scope: str = SHADOW
    # A1: exactly these Authorized Trading Capital amounts.
    approved_capital_amounts: tuple[Decimal, ...] = (
        Decimal("100.00"),
        Decimal("500.00"),
        Decimal("1000.00"),
    )
    # D1 / OD-2: STANDARD_10 = 10 units (default), CUSTOM = 8 units only.
    allocation_units: tuple[tuple[str, int], ...] = (("STANDARD_10", 10), ("CUSTOM", 8))
    default_allocation_mode: str = "STANDARD_10"
    # D1: the 8-unit custom setup is approved for $100 only.
    custom_capital_amounts: tuple[Decimal, ...] = (Decimal("100.00"),)
    reserve_units: int = 1
    fallback_max_pct: Decimal = Decimal("25")
    max_positions: int = 3  # D3: every setup
    auto_profiles: tuple[str, ...] = (
        "STANDARD",
        "SELECTIVE",
        "BEST_OPPORTUNITIES_ONLY",
    )
    default_auto_profile: str = "BEST_OPPORTUNITIES_ONLY"
    reserve_auto_use: bool = False  # OD-1

    def __post_init__(self) -> None:
        self._check_scope()
        if self.reserve_auto_use:
            raise ValueError("OD-1: the Management Reserve is never used automatically")

    def units_for(self, allocation_mode: str) -> int | None:
        return dict(self.allocation_units).get(allocation_mode)


@dataclass(frozen=True)
class RiskPolicy(_Policy):
    kind: str = "risk"
    version: str = RISK_POLICY_VERSION
    approved_scope: str = SHADOW
    daily_loss_pct: Decimal = Decimal("10")  # of ATC, UTC day
    portfolio_gross_pct: Decimal = Decimal("90")
    asset_gross_pct: Decimal = Decimal("25")
    max_traders_per_asset: int = 2
    max_leverage: int = 3
    margin_mode: str = "ISOLATED"
    new_risk_max_event_age_s: Decimal = Decimal("15")
    event_age_actions: tuple[str, ...] = ("INCREASE", "OPEN")  # OD-5
    entry_good_max_bps: Decimal = Decimal("30")
    entry_moved_max_bps: Decimal = Decimal("100")
    # OD-3 / OD-6: only RISK_NORMAL may take new risk in risk-v1.0.0.
    new_risk_asset_states: tuple[str, ...] = ("RISK_NORMAL",)
    block_unknown_and_caution: bool = True
    live_signal_status: str = "LIVE"

    def __post_init__(self) -> None:
        self._check_scope()
        if not self.block_unknown_and_caution or self.new_risk_asset_states != (
            "RISK_NORMAL",
        ):
            raise ValueError("risk-v1.0.0 blocks every asset state except RISK_NORMAL")


@dataclass(frozen=True)
class OrderSizingPolicy(_Policy):
    kind: str = "order_sizing"
    version: str = ORDER_SIZING_POLICY_VERSION
    approved_scope: str = SHADOW
    # Minimum executable notional per venue (T10: no universal constant).
    # Hyperliquid perps: "Order must have minimum value of $10" (MinTradeNtl).
    venue_min_notional: tuple[tuple[str, Decimal], ...] = (
        ("HYPERLIQUID_PERP", Decimal("10")),
    )
    # Asset-specific minimums that differ from the venue's, (venue, asset, min).
    asset_min_notional_overrides: tuple[tuple[str, str, Decimal], ...] = ()
    round_down: bool = True
    round_up: bool = False  # D1: never increase an order automatically
    price_max_significant_figures: int = 5
    price_max_decimals_base: int = 6  # perps: <= 6 - szDecimals decimals
    margin_mode: str = "ISOLATED"
    sources: tuple[str, ...] = field(
        default=(
            "https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/tick-and-lot-size",
            "https://hyperliquid.gitbook.io/hyperliquid-docs/for-developers/api/error-responses",
        )
    )

    def __post_init__(self) -> None:
        self._check_scope()
        if self.round_up or not self.round_down:
            raise ValueError("D1: order sizing rounds down only")


CURRENT_POLICIES: tuple[_Policy, ...] = (
    DecisionEnginePolicy(),
    CapitalPolicy(),
    RiskPolicy(),
    OrderSizingPolicy(),
)


def register_policies(
    connection, policies: tuple[_Policy, ...] = CURRENT_POLICIES
) -> int:
    """Insert missing policy rows; refuse any stored row that differs.

    Returns the number of rows inserted. Safe to call concurrently.
    """
    inserted = 0
    for policy in policies:
        params = policy.params()
        digest = policy.params_hash()
        result = connection.execute(
            text("""
            INSERT INTO policy_versions
                (policy_kind, policy_version, approved_scope, params, params_hash,
                 approved_by, approved_on)
            VALUES (:kind, :version, :scope, CAST(:params AS jsonb), :hash,
                    :approved_by, CAST(:approved_on AS date))
            ON CONFLICT (policy_version) DO NOTHING
        """),
            {
                "kind": policy.kind,
                "version": policy.version,
                "scope": policy.approved_scope,
                "params": canonical_json(params),
                "hash": digest,
                "approved_by": APPROVED_BY,
                "approved_on": policy.approved_on,
            },
        )
        inserted += result.rowcount or 0
        row = connection.execute(
            text("""
            SELECT policy_kind, approved_scope, params, params_hash
            FROM policy_versions WHERE policy_version = :version
        """),
            {"version": policy.version},
        ).one()
        if (
            row.policy_kind != policy.kind
            or row.approved_scope != policy.approved_scope
            or row.params_hash != digest
            or sha256_hex(row.params) != digest
        ):
            raise PolicyIntegrityError(
                f"policy_versions row {policy.version!r} does not match the code"
            )
    return inserted
