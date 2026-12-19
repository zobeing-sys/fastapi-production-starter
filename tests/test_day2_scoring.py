"""B2 scoring policy (PROVISIONAL): pure calculations, no database.

Golden values come from docs/architecture/b2-scoring-policy-proposal.md
Section 7. Every number is synthetic. SHADOW ONLY.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from app.decision import reasons as R
from app.decision.policy import CURRENT_POLICIES
from app.decision.scoring import (
    CompletedPosition,
    MetricsSnapshot,
    ObservedOpen,
    Score,
    auto_profile,
    copy_quality,
    copyability,
    inverse,
    opportunity_score,
    ramp,
    trader_score,
)
from app.decision.scoring_policy import ScoringPolicy
from app.decision.versions import DECISION_ENGINE_VERSION

D = Decimal
NOW = datetime(2026, 12, 15, 12, tzinfo=UTC)
TRADER_A = MetricsSnapshot(
    observed_at=NOW,
    total_pnl=D("80000"),
    realized_pnl=D("60000"),
    unrealized_pnl=D("20000"),
    roi=D("0.40"),
    volume=D("200000"),
    trades=150,
    account_value=D("250000"),
)
TRADER_B = replace(
    TRADER_A,
    total_pnl=D("30000"),
    realized_pnl=D("9000"),
    unrealized_pnl=D("21000"),
    roi=D("0.12"),
    volume=D("250000"),
    trades=60,
    account_value=D("40000"),
)


def history(latest: MetricsSnapshot, days: int, positive: int, now=NOW):
    """One snapshot per day, newest last; the newest days are the positive ones."""
    return [
        replace(
            latest,
            observed_at=now - timedelta(days=age),
            total_pnl=latest.total_pnl if age < positive else D("-1"),
        )
        for age in reversed(range(days))
    ]


def opens(count=50, on_time=43, fits=45, delay="8"):
    return [
        ObservedOpen(
            detection_delay=D(delay),
            decision_delay=D("9") if i < on_time else D("15.01"),
            entry_quality="GOOD",
            base_unit_executable=i < fits,
        )
        for i in range(count)
    ]


def positions(minutes=180, changes=6, count=10, reversed_count=0):
    return [
        CompletedPosition(D(minutes * 60), changes, i < reversed_count)
        for i in range(count)
    ]


def established(score: Score) -> Score:
    return replace(score, state="ESTABLISHED")


def a_scores():
    return (
        established(trader_score(history(TRADER_A, 10, 8), NOW)),
        established(copyability(opens(), positions(), 40)),
    )


# --- formulas --------------------------------------------------------------


def test_ramp_and_inverse_bounds():
    assert [ramp(D(v), D(10), D(20)) for v in (9, 10, 15, 20, 21)] == [
        0, 0, 50, 100, 100,
    ]
    assert inverse(D(15), D(5), D(15)) == 0
    assert inverse(D(5), D(5), D(15)) == 100


def test_trader_a_matches_the_approved_worked_example():
    score = trader_score(history(TRADER_A, 10, 8), NOW)
    assert (score.value, score.band, score.state) == (D("81.29"), "HIGH", "PROVISIONAL")
    assert score.components["return"] == 30  # 80,000 / 250,000 = 32%, above 25%
    assert score.components["realized_quality"] == D("11.25")
    assert score.components["consistency"] == D("22.5")
    assert score.notes["drawdown"] == "NOT_AVAILABLE"


def test_trader_b_matches_the_approved_worked_example():
    score = trader_score(history(TRADER_B, 10, 6), NOW)
    assert (score.value, score.band, score.usable) == (D("48.28"), "LOW", False)


def test_copyability_matches_the_approved_worked_examples():
    a = copyability(opens(), positions(), 20)
    assert (a.value, a.band, a.state) == (D("80.21"), "HIGH", "MEASURING")
    b = copyability(
        opens(on_time=34, fits=30, delay="12"), positions(minutes=45, changes=12), 20
    )
    assert (b.value, b.band) == (D("39.78"), "LOW")


def test_opportunity_score_matches_the_approved_worked_examples():
    trader, copyable = a_scores()
    args = (D("12"), D("6"))
    score = opportunity_score(trader, copyable, *args, position_on_asset=False)
    assert score == D("78.72")
    provisional = replace(trader, state="PROVISIONAL")
    assert opportunity_score(
        provisional, copyable, *args, position_on_asset=False
    ) == D("70.85")
    assert opportunity_score(trader, copyable, *args, position_on_asset=True) == D(
        "68.72"
    )


def test_favourable_move_earns_no_more_than_an_unchanged_price():
    trader, copyable = a_scores()
    flat, better, worst = (
        opportunity_score(trader, copyable, D(bps), D(0), position_on_asset=False)
        for bps in ("0", "-500", "100")
    )
    assert flat == better
    assert flat - worst == 15


# --- Return component (S8): 30-day PnL over account value -----------------


def test_return_is_pnl_over_account_value_capped_at_the_ramp():
    def points(pnl, account):
        snapshot = replace(TRADER_A, total_pnl=D(pnl), account_value=D(account))
        rows = history(snapshot, 10, 8)
        return trader_score(rows, NOW).components["return"]

    assert points("25000", "250000") == D("12")  # 10% of a 25% ramp (S9)
    assert points("62500", "250000") == 30  # 25%: full points
    assert points("500000", "250000") == 30  # nothing extra above 25%


def test_losing_trader_earns_no_return_points():
    loser = replace(TRADER_A, total_pnl=D("-5000"))
    rows = [*history(TRADER_A, 10, 8)[:-1], replace(loser, observed_at=NOW)]
    assert trader_score(rows, NOW).components["return"] == 0


def test_nansen_roi_is_recorded_but_never_scored():
    """ROI is PnL per dollar traded, not return on capital (S8)."""
    base = trader_score(history(TRADER_A, 10, 8), NOW)
    for roi in (None, D("0.004"), D("40")):
        score = trader_score(history(replace(TRADER_A, roi=roi), 10, 8), NOW)
        assert (score.value, score.components) == (base.value, base.components)
    assert base.inputs["return_on_account"] == D("0.32")
    assert base.notes["roi"] == "AUDIT_ONLY"


@pytest.mark.parametrize("change,problem", [
    ({"total_pnl": None}, "total_pnl"),
    ({"account_value": D("0")}, "account_value:not_positive"),
    ({"account_value": D("-1")}, "account_value:not_positive"),
])
def test_return_without_a_usable_denominator_is_insufficient_data(change, problem):
    rows = history(TRADER_A, 10, 8)
    score = trader_score([*rows[:-1], replace(rows[-1], **change)], NOW)
    assert (score.state, score.value, score.band) == ("INSUFFICIENT_DATA", None, None)
    assert problem in score.missing


# --- missing data ----------------------------------------------------------


@pytest.mark.parametrize(
    "name", ["realized_pnl", "unrealized_pnl", "trades", "account_value"]
)
def test_missing_trader_input_is_insufficient_data(name):
    rows = history(TRADER_A, 20, 20)
    score = trader_score([*rows[:-1], replace(rows[-1], **{name: None})], NOW)
    assert score.state == "INSUFFICIENT_DATA"
    assert score.value is None
    assert name in score.missing


def test_older_snapshot_never_fills_a_gap_in_the_newest():
    rows = history(TRADER_A, 20, 20)
    newest = replace(rows[-1], observed_at=NOW, account_value=None)
    earlier_today = replace(rows[-1], observed_at=NOW - timedelta(hours=1))
    assert trader_score([*rows[:-1], earlier_today, newest], NOW).value is None


@pytest.mark.parametrize("days,trades,age_hours,state", [
    (2, 150, 0, "INSUFFICIENT_DATA"),
    (3, 150, 0, "PROVISIONAL"),
    (13, 150, 0, "PROVISIONAL"),
    (14, 100, 0, "ESTABLISHED"),
    (14, 99, 0, "PROVISIONAL"),
    (14, 29, 0, "INSUFFICIENT_DATA"),
    (14, 100, 48, "ESTABLISHED"),
    (14, 100, 49, "INSUFFICIENT_DATA"),
])
def test_trader_state_boundaries(days, trades, age_hours, state):
    latest = replace(TRADER_A, trades=trades)
    now = NOW + timedelta(hours=age_hours)
    assert trader_score(history(latest, days, days), now).state == state


def test_days_without_pnl_future_and_old_snapshots_do_not_count():
    rows = history(TRADER_A, 3, 3)
    assert trader_score(rows, NOW).usable
    assert "days:below_minimum" in trader_score(
        [replace(rows[0], total_pnl=None), *rows[1:]], NOW
    ).missing
    outside = [
        replace(TRADER_A, observed_at=NOW + timedelta(seconds=1)),
        replace(TRADER_A, observed_at=NOW - timedelta(days=31)),
    ]
    assert trader_score(outside, NOW).missing == ("snapshot",)


@pytest.mark.parametrize("count,days,state", [
    (9, 30, "INSUFFICIENT_DATA"),
    (10, 6, "INSUFFICIENT_DATA"),
    (10, 7, "PROVISIONAL"),
    (29, 30, "PROVISIONAL"),
    (30, 30, "MEASURING"),
    (100, 29, "MEASURING"),
    (100, 30, "ESTABLISHED"),
    (100, None, "INSUFFICIENT_DATA"),
])
def test_copyability_state_boundaries(count, days, state):
    assert copyability(opens(count, count, count), positions(), days).state == state


def test_copyability_needs_a_completed_position():
    score = copyability(opens(), [], 30)
    assert score.missing == ("completed_positions",)
    assert score.value is None


def test_unknown_timing_price_or_size_counts_against_the_trader():
    unknown = [ObservedOpen(None, None, None, None)] * 20
    score = copyability(unknown, positions(), 10)
    for name in ("on_time", "detection_delay", "small_unit_fit"):
        assert score.components[name] == 0
    negative = [ObservedOpen(D(-1), D(-1), "GOOD", True)] * 20
    score = copyability(negative, positions(), 10)
    assert score.components["on_time"] == score.components["detection_delay"] == 0


def test_mostly_reversing_trader_gets_no_complexity_points():
    at_limit = copyability(opens(), positions(changes=4, reversed_count=3), 10)
    over = copyability(opens(), positions(changes=4, reversed_count=4), 10)
    assert at_limit.components["complexity"] == 15
    assert over.components["complexity"] == 0


# --- Copy Quality and profiles ---------------------------------------------


def test_copy_quality_rules():
    trader, copyable = a_scores()
    quality = copy_quality(trader, copyable, "GOOD", blocked=False)
    assert quality == "HIGH"
    assert copy_quality(trader, copyable, "GOOD", blocked=True) == "REJECT"
    assert copy_quality(trader, copyable, "MOVED", blocked=False) == "MEDIUM"
    for entry in ("TOO_LATE", "ENTRY_QUALITY_UNAVAILABLE"):
        assert copy_quality(trader, copyable, entry, blocked=False) == "REJECT"
    for weaker in ({"state": "PROVISIONAL"}, {"band": "MEDIUM"}):
        assert copy_quality(
            replace(trader, **weaker), copyable, "GOOD", blocked=False
        ) == "MEDIUM"
        assert copy_quality(
            trader, replace(copyable, **weaker), "GOOD", blocked=False
        ) == "MEDIUM"
    for bad in (Score("INSUFFICIENT_DATA"), replace(trader, band="LOW")):
        assert copy_quality(bad, copyable, "GOOD", blocked=False) == "REJECT"
        assert copy_quality(trader, bad, "GOOD", blocked=False) == "REJECT"
        with pytest.raises(ValueError):
            opportunity_score(bad, copyable, D(0), D(0), position_on_asset=False)


@pytest.mark.parametrize("name,minimum,qualities,entries,top_only", [
    ("STANDARD", "50", {"MEDIUM", "HIGH"}, {"GOOD", "MOVED"}, False),
    ("SELECTIVE", "65", {"MEDIUM", "HIGH"}, {"GOOD"}, False),
    ("BEST_OPPORTUNITIES_ONLY", "75", {"HIGH"}, {"GOOD"}, True),
])
def test_auto_profiles(name, minimum, qualities, entries, top_only):
    profile = auto_profile(name)
    assert profile.top_ranked_only is top_only
    for quality in ("HIGH", "MEDIUM", "REJECT"):
        for entry in ("GOOD", "MOVED", "TOO_LATE"):
            expected = quality in qualities and entry in entries
            assert (not profile.misses(quality, entry, D(minimum))) is expected
    below = D(minimum) - D("0.01")
    assert profile.misses("HIGH", "GOOD", below) == ["minimum_score"]


def test_unknown_profile_is_refused():
    with pytest.raises(ValueError):
        auto_profile("AGGRESSIVE")


# --- policy ----------------------------------------------------------------


def test_policy_is_provisional_and_cannot_be_marked_for_production():
    policy = ScoringPolicy()
    assert policy.version == "decision-engine-v1.3.0-provisional"
    assert policy.status == "PROVISIONAL"
    assert policy.params()["production_activation_approved"] is False
    assert policy.version not in {p.version for p in CURRENT_POLICIES}
    assert DECISION_ENGINE_VERSION == "decision-engine-v1.0.0"
    for change in (
        {"production_activation_approved": True},
        {"approved_scope": "OTHER"},
    ):
        with pytest.raises(ValueError):
            ScoringPolicy(**change)


def test_weights_add_up():
    policy = ScoringPolicy()
    assert sum(w for _, w in policy.trader_weights) == 100
    assert sum(w for _, w in policy.copyability_weights) == 100
    assert sum(w for _, w in policy.opportunity_weights) == 1


def test_scores_are_deterministic_and_json_safe():
    first, second = (
        trader_score(history(TRADER_A, 10, 8), NOW).record() for _ in range(2)
    )
    assert first == second
    assert first["value"] == "81.29"
    assert all(isinstance(v, str) for v in first["components"].values())


# --- stored reason code ----------------------------------------------------


@pytest.mark.parametrize("reasons,code", [
    ([], None),
    ([R.OPPORTUNITY_NOT_SELECTED], "OPPORTUNITY_NOT_SELECTED"),
    ([R.COPY_QUALITY_REJECT, R.CAPITAL_UNAVAILABLE], "COPY_QUALITY_REJECT"),
    ([R.COPY_QUALITY_REJECT, R.ASSET_RISK_HIGH], "ASSET_RISK_HIGH"),
    ([R.ASSET_NOT_REGISTERED, R.ASSET_RISK_UNKNOWN], "ASSET_NOT_AUTHORIZED"),
    ([R.NEW_RISK_PAUSED, R.EVENT_TOO_OLD], "NEW_RISK_PAUSED"),
    ([R.GLOBAL_HEALTH_BLOCKED, R.NEW_RISK_PAUSED], "SIGNAL_UNRELIABLE"),
    ([R.HISTORICAL_NOT_ACTIONABLE], "TOO_LATE"),
    ([R.ASSET_EXPOSURE_LIMIT, R.UNIT_TOO_SMALL_FOR_ASSET], "CAPITAL_UNAVAILABLE"),
    ([R.UNIT_TOO_SMALL_FOR_ASSET], "UNIT_TOO_SMALL"),
    ([R.MAX_POSITIONS_REACHED], "RISK_BLOCKED"),
    ([R.DAILY_LOSS_LIMIT], "RISK_BLOCKED"),
    (["SOMETHING_NEW"], "RISK_BLOCKED"),  # unknown causes still reject
])
def test_stored_code_priority(reasons, code):
    assert R.stored_code(reasons) == code
