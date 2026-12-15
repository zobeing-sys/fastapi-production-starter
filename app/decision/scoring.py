"""Trader Score, Copyability, Copy Quality, Opportunity Score, AUTO profiles.

Pure and deterministic: no clock, database or network. ``Decimal`` only, and
every score is rounded DOWN to 0.01 before it is compared with a threshold.
Missing evidence never becomes a number: a missing required input gives
``INSUFFICIENT_DATA``, which rejects the copy. Scores rank and filter NEW OPEN
candidates only; they never override a blocker and are not a probability of
profit. Policy: ``scoring_policy.ScoringPolicy`` (PROVISIONAL).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_DOWN, Decimal, localcontext
from statistics import median
from typing import Any

from app.decision.entry_quality import GOOD, MOVED
from app.decision.scoring_policy import ScoringPolicy

INSUFFICIENT_DATA = "INSUFFICIENT_DATA"
PROVISIONAL = "PROVISIONAL"
MEASURING = "MEASURING"
ESTABLISHED = "ESTABLISHED"
HIGH, MEDIUM, LOW, REJECT = "HIGH", "MEDIUM", "LOW", "REJECT"

ZERO, ONE, HUNDRED = Decimal(0), Decimal(1), Decimal(100)
CENT = Decimal("0.01")


def ramp(value: Decimal, low: Decimal, high: Decimal) -> Decimal:
    """0 at or below ``low``, 100 at or above ``high``, linear between."""
    if value <= low:
        return ZERO
    if value >= high:
        return HUNDRED
    return (value - low) / (high - low) * HUNDRED


def inverse(value: Decimal, low: Decimal, high: Decimal) -> Decimal:
    return HUNDRED - ramp(value, low, high)


def seconds(delta: timedelta) -> Decimal:
    return Decimal(delta // timedelta(microseconds=1)) / Decimal(1_000_000)


def _round(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_DOWN)


@dataclass(frozen=True)
class Score:
    state: str
    value: Decimal | None = None
    band: str | None = None
    components: dict[str, Decimal] = field(default_factory=dict)
    inputs: dict[str, Any] = field(default_factory=dict)
    missing: tuple[str, ...] = ()
    notes: dict[str, str] = field(default_factory=dict)

    @property
    def usable(self) -> bool:
        return self.value is not None and self.band in (HIGH, MEDIUM)

    def record(self) -> dict[str, Any]:
        """JSON for the decision row (Decimals as strings)."""
        return {
            "state": self.state,
            "value": None if self.value is None else str(self.value),
            "band": self.band,
            "components": {k: str(_round(v)) for k, v in self.components.items()},
            "inputs": {
                k: v if v is None or isinstance(v, (int, bool)) else str(v)
                for k, v in self.inputs.items()
            },
            "missing": list(self.missing),
            "notes": self.notes,
        }


def _weighted(
    parts: dict[str, Decimal], weights: tuple[tuple[str, Decimal], ...]
) -> dict[str, Decimal]:
    if set(parts) != {name for name, _ in weights}:
        raise ValueError("Score components do not match the policy weights")
    return {name: parts[name] * weight / HUNDRED for name, weight in weights}


def _finish(state, parts, weights, inputs, notes, policy) -> Score:
    components = _weighted(parts, weights)
    value = _round(sum(components.values(), ZERO))
    if value >= policy.band_high_min:
        band = HIGH
    elif value >= policy.band_medium_min:
        band = MEDIUM
    else:
        band = LOW
    return Score(state, value, band, components, inputs, (), notes)


# --------------------------------------------------------------------------
# Trader Score
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class MetricsSnapshot:
    """One stored Nansen snapshot (30-day window). None means unavailable."""

    observed_at: datetime
    total_pnl: Decimal | None = None
    realized_pnl: Decimal | None = None
    unrealized_pnl: Decimal | None = None
    roi: Decimal | None = None
    volume: Decimal | None = None
    trades: int | None = None
    account_value: Decimal | None = None


def roi_problem(snapshot: MetricsSnapshot, policy: ScoringPolicy) -> str | None:
    """Why this ROI cannot be used as a fraction; None when it can.

    ROI is total PnL over a denominator that is at least the traded volume, so
    its size can never exceed |PnL| / volume. A percentage (100 times larger)
    or a value in coin units fails that check instead of scoring well.
    """
    if snapshot.roi is None:
        return "roi"
    if snapshot.observed_at.astimezone(UTC).date() < date.fromisoformat(
        policy.roi_valid_from
    ):
        return "roi:before_provider_correction"
    if snapshot.total_pnl is None or snapshot.volume is None or snapshot.volume <= 0:
        return "roi:unit_not_verifiable"
    limit = abs(snapshot.total_pnl) / snapshot.volume
    if abs(snapshot.roi) > limit * (ONE + policy.roi_crosscheck_tolerance):
        return "roi:unit_mismatch"
    if snapshot.roi * snapshot.total_pnl < 0:
        return "roi:sign_mismatch"
    return None


def trader_score(
    snapshots: Sequence[MetricsSnapshot],
    now: datetime,
    policy: ScoringPolicy | None = None,
) -> Score:
    policy = policy or ScoringPolicy()
    notes = {
        "drawdown": "NOT_AVAILABLE",
        "roi_unit": policy.roi_unit,
        "roi_definition": policy.roi_definition,
    }
    oldest = now - timedelta(days=policy.trader_lookback_days)
    usable = sorted(
        (s for s in snapshots if oldest <= s.observed_at <= now),
        key=lambda s: s.observed_at,
    )
    if not usable:
        return Score(INSUFFICIENT_DATA, missing=("snapshot",), notes=notes)
    latest = usable[-1]
    by_day = {s.observed_at.astimezone(UTC).date(): s for s in usable}
    # A day without a PnL value is not evidence, so it is not a day.
    daily_pnl = [
        s.total_pnl for _, s in sorted(by_day.items()) if s.total_pnl is not None
    ]
    days = len(daily_pnl)
    inputs = {
        "roi": latest.roi,
        "total_pnl": latest.total_pnl,
        "realized_pnl": latest.realized_pnl,
        "unrealized_pnl": latest.unrealized_pnl,
        "volume": latest.volume,
        "trades": latest.trades,
        "account_value": latest.account_value,
        "days": days,
        "observed_at": latest.observed_at,
    }
    missing = [
        name
        for name in ("realized_pnl", "unrealized_pnl", "trades", "account_value")
        if getattr(latest, name) is None
    ]
    problem = roi_problem(latest, policy)
    if problem:
        missing.append(problem)
    max_age = timedelta(hours=policy.trader_max_snapshot_age_hours)
    if now - latest.observed_at > max_age:
        missing.append("snapshot:stale")
    if latest.trades is not None and latest.trades < policy.trader_min_trades:
        missing.append("trades:below_minimum")
    if days < policy.trader_min_days:
        missing.append("days:below_minimum")
    if missing:
        return Score(
            INSUFFICIENT_DATA, inputs=inputs, missing=tuple(missing), notes=notes
        )

    recent = daily_pnl[-policy.trader_consistency_days :]
    positive_share = Decimal(sum(p > 0 for p in recent)) / len(recent)
    inputs["positive_day_share"] = positive_share
    realized, unrealized = latest.realized_pnl, latest.unrealized_pnl
    realized_quality = (
        ZERO if realized <= 0 else realized / (realized + abs(unrealized)) * HUNDRED
    )
    account_size = ZERO
    if latest.account_value > 0:
        with localcontext() as context:
            context.prec = 28
            account_size = ramp(
                latest.account_value.log10(), *policy.account_size_log10_ramp
            )
    established = (
        days >= policy.trader_established_days
        and latest.trades >= policy.trader_established_trades
    )
    return _finish(
        ESTABLISHED if established else PROVISIONAL,
        {
            "return": ramp(latest.roi, *policy.return_ramp),
            "realized_quality": realized_quality,
            "consistency": ramp(positive_share, *policy.consistency_ramp),
            "track_record": ramp(Decimal(latest.trades), *policy.track_record_ramp),
            "account_size": account_size,
        },
        policy.trader_weights,
        inputs,
        notes,
        policy,
    )


# --------------------------------------------------------------------------
# Copyability
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class ObservedOpen:
    """One OPEN FomoCopy already decided, accepted or not."""

    detection_delay: Decimal | None  # T1 - T0 seconds; None when T0 is unknown
    decision_delay: Decimal | None  # T2 - T0 seconds
    entry_quality: str | None
    base_unit_executable: bool | None


@dataclass(frozen=True)
class CompletedPosition:
    duration: Decimal  # seconds
    size_changes: int
    reversed: bool


def _percentile(values: Sequence[Decimal | None], percent: int) -> Decimal | None:
    """Nearest rank; an unknown value ranks slowest and returns None."""
    ordered = sorted(values, key=lambda v: (v is None, v or ZERO))
    rank = -(-len(ordered) * percent // 100)
    return ordered[max(rank, 1) - 1]


def copyability(
    opens: Sequence[ObservedOpen],
    positions: Sequence[CompletedPosition],
    monitored_days: int | None,
    policy: ScoringPolicy | None = None,
) -> Score:
    """Unknown timing or sizing on an OPEN counts against the trader."""
    policy = policy or ScoringPolicy()
    notes = {
        "real_execution_slippage": "PENDING_DATA",
        "real_fill_rate": "PENDING_DATA",
        # T0 is the source snapshot time, not the trader's fill time.
        "detection_delay": "LOWER_BOUND",
    }
    count = len(opens)
    inputs: dict[str, Any] = {
        "opens": count,
        "completed_positions": len(positions),
        "monitored_days": monitored_days,
    }
    missing = []
    if monitored_days is None:
        missing.append("monitored_days")
    elif monitored_days < policy.copyability_min_days:
        missing.append("monitored_days:below_minimum")
    if count < policy.copyability_min_opens:
        missing.append("opens:below_minimum")
    if not positions:
        missing.append("completed_positions")
    if missing:
        return Score(
            INSUFFICIENT_DATA, inputs=inputs, missing=tuple(missing), notes=notes
        )

    on_time = sum(
        o.decision_delay is not None
        and ZERO <= o.decision_delay <= policy.on_time_max_seconds
        and o.entry_quality in (GOOD, MOVED)
        for o in opens
    )
    delay = _percentile(
        [
            o.detection_delay
            if o.detection_delay is not None and o.detection_delay >= 0
            else None
            for o in opens
        ],
        policy.detection_delay_percentile,
    )
    duration = median(p.duration for p in positions)
    changes = median(Decimal(p.size_changes) for p in positions)
    on_time_share = Decimal(on_time) / count
    unit_share = Decimal(sum(o.base_unit_executable is True for o in opens)) / count
    reversal_share = Decimal(sum(p.reversed for p in positions)) / len(positions)
    inputs.update(
        on_time_share=on_time_share,
        detection_delay_p90=delay,
        small_unit_share=unit_share,
        median_duration_seconds=duration,
        median_size_changes=changes,
        reversal_share=reversal_share,
    )
    if (
        count >= policy.copyability_established_opens
        and monitored_days >= policy.copyability_established_days
    ):
        state = ESTABLISHED
    elif count >= policy.copyability_measuring_opens:
        state = MEASURING
    else:
        state = PROVISIONAL
    return _finish(
        state,
        {
            "on_time": ramp(on_time_share, *policy.on_time_ramp),
            "detection_delay": ZERO
            if delay is None
            else inverse(delay, *policy.detection_delay_ramp),
            "small_unit_fit": unit_share * HUNDRED,
            "holding_time": ramp(duration, *policy.holding_seconds_ramp),
            "complexity": ZERO
            if reversal_share > policy.max_reversal_share
            else inverse(changes, *policy.complexity_ramp),
        },
        policy.copyability_weights,
        inputs,
        notes,
        policy,
    )


# --------------------------------------------------------------------------
# Copy Quality, Opportunity Score, AUTO profile
# --------------------------------------------------------------------------


def copy_quality(
    trader: Score, copyable: Score, entry_quality: str, *, blocked: bool
) -> str:
    """REJECT, HIGH or MEDIUM for one NEW OPEN. ``blocked`` is any hard blocker."""
    if blocked or not trader.usable or not copyable.usable:
        return REJECT
    if entry_quality not in (GOOD, MOVED):
        return REJECT
    if (
        trader.band == HIGH
        and trader.state == ESTABLISHED
        and copyable.band == HIGH
        and copyable.state in (MEASURING, ESTABLISHED)
        and entry_quality == GOOD
    ):
        return HIGH
    return MEDIUM


def opportunity_score(
    trader: Score,
    copyable: Score,
    adverse_bps: Decimal,
    event_age_seconds: Decimal,
    *,
    position_on_asset: bool,
    policy: ScoringPolicy | None = None,
) -> Decimal:
    """Ranks eligible OPENs for limited capital; not a probability of profit."""
    policy = policy or ScoringPolicy()
    if not trader.usable or not copyable.usable:
        raise ValueError("Only usable scores can be ranked")
    weights = dict(policy.opportunity_weights)
    age_share = event_age_seconds / policy.freshness_window_seconds
    score = (
        weights["trader_score"] * trader.value
        + weights["copyability"] * copyable.value
        # A favourable price move earns no more than an unchanged price.
        + weights["entry"] * max(ZERO, HUNDRED - max(ZERO, adverse_bps))
        + weights["freshness"] * min(HUNDRED, max(ZERO, HUNDRED * (ONE - age_share)))
    )
    if PROVISIONAL in (trader.state, copyable.state):
        score *= policy.provisional_factor
    if position_on_asset:
        score -= policy.same_asset_penalty
    return _round(min(HUNDRED, max(ZERO, score)))


@dataclass(frozen=True)
class AutoProfile:
    name: str
    copy_qualities: tuple[str, ...]
    entry_qualities: tuple[str, ...]
    minimum_score: Decimal
    top_ranked_only: bool

    def misses(self, quality: str, entry_quality: str, score: Decimal) -> list[str]:
        """Why a candidate does not qualify; empty when it does."""
        result = []
        if quality not in self.copy_qualities:
            result.append("copy_quality")
        if entry_quality not in self.entry_qualities:
            result.append("entry_quality")
        if score < self.minimum_score:
            result.append("minimum_score")
        return result


def auto_profile(name: str, policy: ScoringPolicy | None = None) -> AutoProfile:
    policy = policy or ScoringPolicy()
    for row in policy.auto_profiles:
        if row[0] == name:
            return AutoProfile(*row)
    raise ValueError(f"Unknown AUTO profile: {name}")
