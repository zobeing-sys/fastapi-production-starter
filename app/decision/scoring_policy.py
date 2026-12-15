"""Scoring policy for the Shadow decision pipeline. PROVISIONAL.

Approved by the product owner on 2026-12-15 for development and synthetic
testing only, not for production activation. Formulas and reasons:
docs/architecture/b2-scoring-policy-proposal.md. The numbers are judgement and
have not been backtested. ``decision-engine-v1.0.0`` is unchanged; any change
to a value below needs a new version.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import ClassVar

from app.decision.policy import SHADOW, _Policy

SCORING_ENGINE_VERSION = "decision-engine-v1.1.0-provisional"

D = Decimal


@dataclass(frozen=True)
class ScoringPolicy(_Policy):
    approved_on: ClassVar[str] = "2026-12-15"

    kind: str = "decision_engine"
    version: str = SCORING_ENGINE_VERSION
    approved_scope: str = SHADOW
    status: str = "PROVISIONAL"
    production_activation_approved: bool = False

    band_high_min: Decimal = D("70")
    band_medium_min: Decimal = D("50")

    # Trader Score (S1, S2): weights, then ramps as (zero at, full at).
    trader_weights: tuple[tuple[str, Decimal], ...] = (
        ("return", D("30")),
        ("realized_quality", D("15")),
        ("consistency", D("30")),
        ("track_record", D("10")),
        ("account_size", D("15")),
    )
    return_ramp: tuple[Decimal, Decimal] = (D("0"), D("0.50"))
    consistency_ramp: tuple[Decimal, Decimal] = (D("0.50"), D("0.90"))
    track_record_ramp: tuple[Decimal, Decimal] = (D("30"), D("200"))
    account_size_log10_ramp: tuple[Decimal, Decimal] = (D("4"), D("6"))
    trader_lookback_days: int = 30
    trader_consistency_days: int = 14
    trader_max_snapshot_age_hours: int = 48
    trader_min_trades: int = 30
    trader_min_days: int = 3
    trader_established_trades: int = 100
    trader_established_days: int = 14

    # Nansen perp-leaderboard ``roi``: a fraction (0.15 = 15%) of total PnL
    # over traded notional plus open notional. Values computed before the
    # provider's 2026-08-24 correction mixed coin units and are never used.
    roi_unit: str = "FRACTION"
    roi_definition: str = "PNL_PER_TRADED_NOTIONAL"
    roi_valid_from: str = "2026-08-25"
    roi_crosscheck_tolerance: Decimal = D("0.05")
    roi_source: str = (
        "https://docs.nansen.ai/api/changelog/24-08-2026-perp-leaderboard-roi-corrections"
    )

    # Copyability (S3).
    copyability_weights: tuple[tuple[str, Decimal], ...] = (
        ("on_time", D("30")),
        ("detection_delay", D("20")),
        ("small_unit_fit", D("20")),
        ("holding_time", D("15")),
        ("complexity", D("15")),
    )
    on_time_ramp: tuple[Decimal, Decimal] = (D("0.50"), D("0.95"))
    on_time_max_seconds: Decimal = D("15")
    detection_delay_ramp: tuple[Decimal, Decimal] = (D("5"), D("15"))
    detection_delay_percentile: int = 90
    holding_seconds_ramp: tuple[Decimal, Decimal] = (D("600"), D("14400"))
    complexity_ramp: tuple[Decimal, Decimal] = (D("4"), D("20"))
    max_reversal_share: Decimal = D("0.30")
    copyability_window_days: int = 30
    copyability_min_opens: int = 10
    copyability_min_days: int = 7
    copyability_measuring_opens: int = 30
    copyability_established_opens: int = 100
    copyability_established_days: int = 30

    # Opportunity Score (S5).
    opportunity_weights: tuple[tuple[str, Decimal], ...] = (
        ("trader_score", D("0.35")),
        ("copyability", D("0.35")),
        ("entry", D("0.15")),
        ("freshness", D("0.15")),
    )
    freshness_window_seconds: Decimal = D("15")
    provisional_factor: Decimal = D("0.90")
    same_asset_penalty: Decimal = D("10")

    # AUTO profiles (S6): (profile, copy qualities, entry qualities, minimum
    # score, accept only the top-ranked candidate of a pass).
    auto_profiles: tuple[
        tuple[str, tuple[str, ...], tuple[str, ...], Decimal, bool], ...
    ] = (
        ("STANDARD", ("MEDIUM", "HIGH"), ("GOOD", "MOVED"), D("50"), False),
        ("SELECTIVE", ("MEDIUM", "HIGH"), ("GOOD",), D("65"), False),
        ("BEST_OPPORTUNITIES_ONLY", ("HIGH",), ("GOOD",), D("75"), True),
    )

    def __post_init__(self) -> None:
        self._check_scope()
        if self.production_activation_approved:
            raise ValueError("The provisional scoring policy cannot be activated")
