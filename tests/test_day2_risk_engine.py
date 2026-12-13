"""Day-2 B1 Risk Engine (T7, T9-T17). Pure, no database. SHADOW ONLY.

Note on T10: the approved acceptance criterion is "PASS_WITH_REDUCED_SIZE
down to the allowance, or BLOCK if the allowance < $10" (D1: an order is
never sent below the exchange minimum, never padded up to it).
"""

from __future__ import annotations

import itertools
import random
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from app.decision import reasons as R
from app.decision.policy import RiskPolicy
from app.decision.risk_engine import (
    BLOCK,
    PASS,
    PASS_WITH_REDUCED_SIZE,
    RiskInput,
    daily_window,
    evaluate,
)
from tests.day2_helpers import SETUPS, risk_input, snapshot

SETUP_IDS = list(SETUPS)
ASSET_STATES = (
    "RISK_NORMAL",
    "RISK_UNKNOWN",
    "RISK_CAUTION",
    "RISK_HIGH",
    "RISK_BLOCKED",
)
D = Decimal


def test_default_input_passes() -> None:
    result = evaluate(risk_input())
    assert result.result == PASS
    assert result.reasons == ()
    assert result.max_notional == D("10.00")


@pytest.mark.parametrize("setup_id", SETUP_IDS)
def test_fourth_open_blocked_at_three_positions(setup_id: str) -> None:
    snap = snapshot(setup_id)
    result = evaluate(
        risk_input(
            setup_id,
            open_positions=3,
            open_gross_notional=snap.base_unit * 3,
            target_notional=snap.base_unit,
        )
    )
    assert result.result == BLOCK
    assert result.reasons == (R.MAX_POSITIONS_REACHED,)
    assert result.max_notional == D("0.00")


def test_three_positions_not_nine() -> None:
    assert (
        evaluate(risk_input(open_positions=2, open_gross_notional=D("20"))).result
        == PASS
    )
    assert snapshot().max_positions == 3
    assert snapshot().allocation_units == 10


def test_increase_is_not_limited_by_position_count() -> None:
    result = evaluate(
        risk_input(action="INCREASE", open_positions=3, open_gross_notional=D("30"))
    )
    assert result.result == PASS


def test_total_gross_reduces_size_to_allowance() -> None:
    result = evaluate(
        risk_input(
            "1000-STANDARD_10-10",
            open_gross_notional=D("860"),
            target_notional=D("100"),
        )
    )
    assert result.result == PASS_WITH_REDUCED_SIZE
    assert result.max_notional == D("40.00")
    assert R.PORTFOLIO_EXPOSURE_LIMIT in result.reasons


def test_total_gross_allowance_below_minimum_blocks() -> None:
    result = evaluate(risk_input(open_gross_notional=D("85"), target_notional=D("10")))
    assert result.result == BLOCK
    assert result.max_notional == D("0.00")
    assert R.PORTFOLIO_EXPOSURE_LIMIT in result.reasons
    assert R.UNIT_TOO_SMALL_FOR_ASSET in result.reasons


def test_total_gross_binding_limit_for_custom8_is_normal_capacity() -> None:
    result = evaluate(
        risk_input("100-CUSTOM-8", open_gross_notional=D("70"), target_notional=D("20"))
    )
    assert result.result == PASS_WITH_REDUCED_SIZE
    assert result.max_notional == D("17.50")  # min(90% x 100 = 90, normal 87.50) - 70
    assert R.CAPITAL_UNAVAILABLE in result.reasons
    assert R.RESERVE_NOT_AUTO_USED in result.reasons
    assert R.PORTFOLIO_EXPOSURE_LIMIT not in result.reasons


def test_total_gross_at_limit_blocks() -> None:
    result = evaluate(risk_input(open_gross_notional=D("90.00")))
    assert result.result == BLOCK
    assert R.PORTFOLIO_EXPOSURE_LIMIT in result.reasons


def test_per_asset_gross_reduces_then_blocks() -> None:
    reduced = evaluate(
        risk_input(
            "500-STANDARD_10-10", asset_gross_notional=D("100"), target_notional=D("50")
        )
    )
    assert reduced.result == PASS_WITH_REDUCED_SIZE
    assert reduced.max_notional == D("25.00")
    assert reduced.reasons == (R.ASSET_EXPOSURE_LIMIT,)
    small = evaluate(risk_input(asset_gross_notional=D("20")))
    assert small.result == BLOCK
    assert R.ASSET_EXPOSURE_LIMIT in small.reasons
    full = evaluate(risk_input(asset_gross_notional=D("25")))
    assert full.result == BLOCK
    assert R.ASSET_EXPOSURE_LIMIT in full.reasons


def test_two_custom8_units_on_one_asset_fit_exactly() -> None:
    result = evaluate(
        risk_input(
            "100-CUSTOM-8",
            asset_gross_notional=D("12.50"),
            open_gross_notional=D("12.50"),
            target_notional=D("12.50"),
            traders_on_asset=1,
        )
    )
    assert result.result == PASS
    assert result.max_notional == D("12.50")


@pytest.mark.parametrize("leverage", [1, 3, 5])
def test_leverage_does_not_change_exposure_result(leverage: int) -> None:
    baseline = evaluate(
        risk_input(
            "500-STANDARD_10-10",
            asset_gross_notional=D("100"),
            target_notional=D("50"),
            leverage=1,
        )
    )
    result = evaluate(
        risk_input(
            "500-STANDARD_10-10",
            asset_gross_notional=D("100"),
            target_notional=D("50"),
            leverage=leverage,
        )
    )
    assert (result.result, result.max_notional, result.reasons, result.allowances) == (
        baseline.result,
        baseline.max_notional,
        baseline.reasons,
        baseline.allowances,
    )


@pytest.mark.parametrize(
    ("setup_id", "asset", "total"),
    [
        ("100-STANDARD_10-10", "25.00", "90.00"),
        ("100-CUSTOM-8", "25.00", "87.50"),
        ("500-STANDARD_10-10", "125.00", "450.00"),
        ("1000-STANDARD_10-10", "250.00", "900.00"),
    ],
)
def test_exposure_limits_scale(setup_id: str, asset: str, total: str) -> None:
    allowances = dict(evaluate(risk_input(setup_id)).allowances)
    assert allowances[R.ASSET_EXPOSURE_LIMIT] == D(asset)
    assert min(
        allowances[R.CAPITAL_UNAVAILABLE], allowances[R.PORTFOLIO_EXPOSURE_LIMIT]
    ) == D(total)


def test_third_trader_on_same_asset_blocked() -> None:
    assert evaluate(risk_input(traders_on_asset=1)).result == PASS
    result = evaluate(risk_input(traders_on_asset=2))
    assert result.result == BLOCK
    assert result.reasons == (R.CONCENTRATION_LIMIT,)


@pytest.mark.parametrize("setup_id", SETUP_IDS)
@pytest.mark.parametrize("action", ["OPEN", "INCREASE"])
def test_daily_loss_limit_blocks_new_risk(setup_id: str, action: str) -> None:
    limit = snapshot(setup_id).authorized_trading_capital / 10
    result = evaluate(risk_input(setup_id, action=action, daily_simulated_loss=limit))
    assert result.result == BLOCK
    assert R.DAILY_LOSS_LIMIT in result.reasons
    below = evaluate(
        risk_input(setup_id, action=action, daily_simulated_loss=limit - D("0.01"))
    )
    assert R.DAILY_LOSS_LIMIT not in below.reasons


@pytest.mark.parametrize("action", ["REDUCE", "FULL_CLOSE"])
def test_daily_loss_limit_never_blocks_reduce_or_close(action: str) -> None:
    result = evaluate(risk_input(action=action, daily_simulated_loss=D("50")))
    assert result.result == PASS
    assert result.reasons == ()


def test_daily_loss_window_is_utc_day() -> None:
    late = daily_window(datetime(2026, 12, 11, 23, 59, 59, tzinfo=UTC))
    midnight = daily_window(datetime(2026, 12, 12, 0, 0, 0, tzinfo=UTC))
    assert late != midnight
    with pytest.raises(ValueError):
        daily_window(datetime(2026, 12, 12))


@pytest.mark.parametrize("action", ["OPEN", "INCREASE"])
def test_new_risk_event_age_boundary(action: str) -> None:
    assert (
        evaluate(risk_input(action=action, event_age_seconds=D("15.000"))).result
        == PASS
    )
    result = evaluate(risk_input(action=action, event_age_seconds=D("15.001")))
    assert result.result == BLOCK
    assert result.reasons == (R.EVENT_TOO_OLD,)


@pytest.mark.parametrize("action", ["OPEN", "INCREASE"])
def test_new_risk_with_unknown_event_age_blocked(action: str) -> None:
    result = evaluate(risk_input(action=action, event_age_seconds=None))
    assert result.result == BLOCK
    assert result.reasons == (R.EVENT_AGE_UNKNOWN,)


@pytest.mark.parametrize("action", ["REDUCE", "FULL_CLOSE"])
@pytest.mark.parametrize("age", [D("60"), None])
def test_event_age_never_blocks_risk_reduction(action: str, age) -> None:
    result = evaluate(risk_input(action=action, event_age_seconds=age))
    assert result.result == PASS
    assert result.reasons == ()


def test_too_late_blocks_open() -> None:
    result = evaluate(risk_input(entry_adverse_bps=D("101")))
    assert result.result == BLOCK
    assert result.reasons == (R.ENTRY_DEVIATION,)
    assert evaluate(risk_input(entry_adverse_bps=D("100"))).result == PASS
    unknown = evaluate(risk_input(entry_adverse_bps=None))
    assert unknown.reasons == (R.ENTRY_DEVIATION_UNKNOWN,)


@pytest.mark.parametrize(
    "state", ["RISK_UNKNOWN", "RISK_CAUTION", "RISK_HIGH", "RISK_BLOCKED"]
)
@pytest.mark.parametrize("action", ["OPEN", "INCREASE"])
def test_asset_risk_blocks_new_risk(state: str, action: str) -> None:
    result = evaluate(risk_input(action=action, asset_risk_state=state))
    assert result.result == BLOCK
    assert result.reasons == (R.ASSET_RISK_REASON[state],)


def test_only_risk_normal_allows_new_risk() -> None:
    for state in ASSET_STATES + ("RISK_SOMETHING_NEW", ""):
        for action in ("OPEN", "INCREASE"):
            result = evaluate(risk_input(action=action, asset_risk_state=state))
            assert (result.result == PASS) == (state == "RISK_NORMAL")
    assert evaluate(risk_input(asset_risk_state="RISK_SOMETHING_NEW")).reasons == (
        R.ASSET_RISK_UNKNOWN,
    )


def test_caution_simulation_policy_not_active(monkeypatch) -> None:
    assert RiskPolicy().block_unknown_and_caution is True
    assert RiskPolicy().new_risk_asset_states == ("RISK_NORMAL",)
    with pytest.raises(ValueError):
        RiskPolicy(new_risk_asset_states=("RISK_NORMAL", "RISK_CAUTION"))
    monkeypatch.setenv("FOMOCOPY_DAY2_ALLOW_CAUTION", "true")
    result = evaluate(
        risk_input(
            asset_risk_state="RISK_CAUTION", target_notional=snapshot().base_unit
        )
    )
    assert result.result == BLOCK


@pytest.mark.parametrize("state", ASSET_STATES)
@pytest.mark.parametrize("action", ["REDUCE", "FULL_CLOSE"])
def test_asset_risk_never_blocks_risk_reduction(state: str, action: str) -> None:
    result = evaluate(risk_input(action=action, asset_risk_state=state))
    assert (result.result, result.reasons) == (PASS, ())


def test_risk_reducing_actions_never_blocked_exhaustive() -> None:
    snap = snapshot()
    grid = itertools.product(
        (D("0"), D("10")),  # daily loss: none / at limit
        (D("0"), D("90"), D("200")),  # open gross
        (D("0"), D("25"), D("100")),  # asset gross
        (0, 2, 5),  # traders on asset
        (0, 3, 9),  # open positions
        ASSET_STATES,
        ("LIVE", "DISCONNECTED"),
        (D("1"), None),  # event age
        (1, 3, 10),  # leverage
        (False, True),  # direction conflict
    )
    count = 0
    for (
        loss,
        gross,
        asset,
        traders,
        positions,
        state,
        signal,
        age,
        lev,
        conflict,
    ) in grid:
        for action in ("REDUCE", "FULL_CLOSE"):
            result = evaluate(
                RiskInput(
                    capital=snap,
                    action=action,
                    target_notional=D("10"),
                    open_gross_notional=gross,
                    asset_gross_notional=asset,
                    traders_on_asset=traders,
                    open_positions=positions,
                    daily_simulated_loss=loss,
                    leverage=lev,
                    event_age_seconds=age,
                    entry_adverse_bps=None,
                    signal_status=signal,
                    asset_risk_state=state,
                    direction_conflict=conflict,
                )
            )
            assert result.result == PASS and result.reasons == ()
            count += 1
    assert count == 19440 * 2


def test_increase_never_uses_reserve() -> None:
    result = evaluate(
        risk_input(
            action="INCREASE", open_gross_notional=D("90.00"), target_notional=D("5.00")
        )
    )
    assert result.result == BLOCK
    assert R.CAPITAL_UNAVAILABLE in result.reasons
    assert R.RESERVE_NOT_AUTO_USED in result.reasons
    assert dict(result.allowances)[R.CAPITAL_UNAVAILABLE] == D("0.00")


@pytest.mark.parametrize("setup_id", SETUP_IDS)
@pytest.mark.parametrize("action", ["OPEN", "INCREASE"])
def test_reserve_never_counted_in_new_risk_capacity(setup_id: str, action: str) -> None:
    snap = snapshot(setup_id)
    result = evaluate(
        risk_input(
            setup_id,
            action=action,
            open_gross_notional=snap.normal_capacity,
            target_notional=snap.management_reserve,
        )
    )
    assert result.result == BLOCK
    assert R.RESERVE_NOT_AUTO_USED in result.reasons
    assert dict(result.allowances)[R.CAPITAL_UNAVAILABLE] == D("0.00")


def test_auto_fallback_capped_at_fallback_maximum() -> None:
    result = evaluate(
        risk_input(sizing_source="AUTO_FALLBACK", target_notional=D("60"))
    )
    assert result.result == PASS_WITH_REDUCED_SIZE
    assert result.max_notional == D("25.00")
    assert R.FALLBACK_MAXIMUM_LIMIT in result.reasons


def test_direction_conflict_blocks_open() -> None:
    result = evaluate(risk_input(direction_conflict=True))
    assert (result.result, result.reasons) == (BLOCK, (R.DIRECTION_CONFLICT,))


def test_unreliable_signal_blocks_new_risk() -> None:
    for signal in ("DISCONNECTED", "STALE", "RECOVERING", ""):
        result = evaluate(risk_input(signal_status=signal))
        assert (result.result, result.reasons) == (BLOCK, (R.SIGNAL_UNRELIABLE,))


@pytest.mark.parametrize("target", [D("0"), D("-1"), D("NaN")])
def test_invalid_target_blocks(target) -> None:
    result = evaluate(risk_input(target_notional=target))
    assert result.result == BLOCK
    assert R.INVALID_TARGET_NOTIONAL in result.reasons


def test_identical_input_identical_output_and_hashes() -> None:
    first = evaluate(risk_input(open_gross_notional=D("85"), traders_on_asset=2))
    for _ in range(100):
        again = evaluate(risk_input(open_gross_notional=D("85"), traders_on_asset=2))
        assert again == first
    assert len(first.input_hash) == 64 and len(first.output_hash) == 64


def test_reason_order_is_canonical() -> None:
    kwargs = {
        "capital": snapshot(),
        "action": "OPEN",
        "target_notional": D("10"),
        "signal_status": "DISCONNECTED",
        "event_age_seconds": None,
        "direction_conflict": True,
        "asset_risk_state": "RISK_HIGH",
        "open_positions": 3,
        "min_executable_notional": D("10"),
    }
    results = set()
    items = list(kwargs.items())
    for seed in range(20):
        random.Random(seed).shuffle(items)
        results.add(evaluate(RiskInput(**dict(items))))
    assert len(results) == 1
    result = results.pop()
    assert list(result.reasons) == sorted(result.reasons)
    assert len(result.reasons) == 5


def test_result_carries_policy_version() -> None:
    result = evaluate(risk_input())
    assert result.risk_policy_version == "risk-v1.0.0"
    other = evaluate(risk_input(), RiskPolicy(version="risk-v9.9.9-test"))
    assert other.output_hash != result.output_hash
    assert other.input_hash == result.input_hash


def test_unsupported_action_refused() -> None:
    with pytest.raises(ValueError):
        risk_input(action="REVERSAL")
    with pytest.raises(ValueError):
        risk_input(sizing_source="RESERVE")


# --- T10 regression (product owner decision, 2026-12-13) -------------------
# Conflicting spec examples: B1-TEST-SPEC expected PASS_WITH_REDUCED_SIZE at
# $5.00; the final T10 criterion and the owner decision say BLOCK with
# UNIT_TOO_SMALL_FOR_ASSET, keeping the calculated $5.00 for audit.


def test_t10_reduced_below_minimum_blocks_and_keeps_calculated_amount() -> None:
    result = evaluate(risk_input(open_gross_notional=D("85"), target_notional=D("10")))
    assert result.result == BLOCK
    assert R.UNIT_TOO_SMALL_FOR_ASSET in result.reasons
    assert result.max_notional == D("0.00")  # nothing executable
    assert result.calculated_notional == D("5.00")  # preserved for audit
    assert result.min_executable_notional == D("10")


def test_t10_per_asset_reduction_below_minimum_blocks() -> None:
    result = evaluate(risk_input(asset_gross_notional=D("20")))
    assert (result.result, result.calculated_notional) == (BLOCK, D("5.00"))
    assert set(result.reasons) == {R.ASSET_EXPOSURE_LIMIT, R.UNIT_TOO_SMALL_FOR_ASSET}


def test_t10_never_rounds_up_and_never_exceeds_allowance() -> None:
    for gross in (D("80.01"), D("81"), D("85"), D("89.99")):
        result = evaluate(risk_input(open_gross_notional=gross))
        assert result.result == BLOCK and result.max_notional == D("0.00")
        assert result.calculated_notional == D("90") - gross
        assert result.calculated_notional < D("10")
    edge = evaluate(risk_input(open_gross_notional=D("80"), target_notional=D("20")))
    assert (edge.result, edge.max_notional) == (PASS_WITH_REDUCED_SIZE, D("10.00"))


def test_t10_minimum_is_asset_specific() -> None:
    reduced = {"open_gross_notional": D("85"), "target_notional": D("10")}
    low = evaluate(risk_input(min_executable_notional=D("5"), **reduced))
    assert (low.result, low.max_notional) == (PASS_WITH_REDUCED_SIZE, D("5.00"))
    high = evaluate(
        risk_input(
            "100-CUSTOM-8",
            min_executable_notional=D("20"),
            open_gross_notional=D("70"),
            target_notional=D("20"),
        )
    )
    assert high.result == BLOCK and high.calculated_notional == D("17.50")
    assert R.UNIT_TOO_SMALL_FOR_ASSET in high.reasons


def test_t10_target_below_minimum_blocks_without_any_limit() -> None:
    result = evaluate(risk_input(action="INCREASE", target_notional=D("6.00")))
    assert result.result == BLOCK
    assert result.reasons == (R.UNIT_TOO_SMALL_FOR_ASSET,)
    assert result.calculated_notional == D("6.00")


@pytest.mark.parametrize("minimum", [None, D("0"), D("-1")])
def test_t10_unknown_minimum_fails_closed(minimum) -> None:
    result = evaluate(risk_input(min_executable_notional=minimum))
    assert result.result == BLOCK
    assert R.EXECUTION_CONSTRAINTS_UNKNOWN in result.reasons


def test_t10_risk_reduction_ignores_minimum() -> None:
    for action in ("REDUCE", "FULL_CLOSE"):
        result = evaluate(
            risk_input(
                action=action, target_notional=D("3"), min_executable_notional=None
            )
        )
        assert (result.result, result.max_notional) == (PASS, D("3.00"))


def test_t10_engine_has_no_execution_mode_input() -> None:
    import inspect

    from app.decision import order_sizing

    for func in (evaluate, order_sizing.normalize, order_sizing.constraints_from_meta):
        assert "execution_mode" not in inspect.signature(func).parameters
    assert "execution_mode" not in RiskInput.__dataclass_fields__
