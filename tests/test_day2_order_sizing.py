"""Day-2 B1 Order Sizing (T18-T23). Pure, synthetic meta, no network. SHADOW ONLY."""

from __future__ import annotations

import inspect
import itertools
from decimal import Decimal

import pytest

from app.decision import order_sizing as sizing
from app.decision.policy import OrderSizingPolicy
from app.decision.reasons import (
    EXIT_BELOW_MINIMUM_UNVERIFIED,
    REDUCE_DEFERRED_BELOW_MINIMUM,
    UNIT_TOO_SMALL_FOR_ASSET,
)
from tests.day2_helpers import (
    HL_PERP_MIN_NOTIONAL,
    SYNTHETIC_COINS,
    constraints,
    meta_entry,
)

MIN = HL_PERP_MIN_NOTIONAL

D = Decimal


def test_base_unit_10_on_btc_is_unit_too_small() -> None:
    order = sizing.normalize(D("10.00"), "97000", constraints("BTC_T"))
    assert order.status == UNIT_TOO_SMALL_FOR_ASSET
    assert order.size == D("0.00010")
    assert order.notional == D("9.70000")
    assert order.record() == {
        "status": UNIT_TOO_SMALL_FOR_ASSET,
        "target_notional": "10.00",
        "price": "97000",
        "size": "0.00010",
        "notional": "9.70000",
        "szDecimals": 5,
        "leverage": 3,
        "margin_mode": "ISOLATED",
        "min_notional": "10",
        "min_notional_source": "venue",
        "venue": "HYPERLIQUID_PERP",
        "order_sizing_policy_version": "order-sizing-v1.0.0",
    }


def test_custom8_unit_on_btc_is_accepted() -> None:
    order = sizing.normalize(D("12.50"), "97000", constraints("BTC_T"))
    assert order.status == sizing.ACCEPTED
    assert order.size == D("0.00012")
    assert order.notional == D("11.64")


def test_min_notional_boundary() -> None:
    sol = constraints("SOL_T")
    small = sizing.normalize(D("10.00"), "150", sol)
    assert (small.status, small.size, small.notional) == (
        UNIT_TOO_SMALL_FOR_ASSET,
        D("0.06"),
        D("9.00"),
    )
    ok = sizing.normalize(D("10.50"), "150", sol)
    assert (ok.status, ok.size, ok.notional) == (sizing.ACCEPTED, D("0.07"), D("10.50"))
    exact = sizing.normalize(D("10"), "1", constraints("LOWLEV_T", mark="1"))
    assert exact.status == sizing.ACCEPTED and exact.notional == D("10")
    below = sizing.normalize(D("9.99"), "1", constraints("LOWLEV_T", mark="1"))
    assert below.status == UNIT_TOO_SMALL_FOR_ASSET


def test_output_never_exceeds_target_grid() -> None:
    targets = [D(v) for v in ("9.99", "10", "10.01", "12.5", "25", "50", "125", "250")]
    for target, coin, factor in itertools.product(
        targets, SYNTHETIC_COINS, (D("0.5"), D("1"), D("1.7"))
    ):
        mark = D(SYNTHETIC_COINS[coin][0]) * factor
        order = sizing.normalize(target, mark, constraints(coin))
        lot = D(1).scaleb(-order.sz_decimals)
        assert order.notional <= target
        assert order.size % lot == 0
        assert (order.size + lot) * order.price > target  # floor, never floor + 1 lot
        if order.status == sizing.ACCEPTED:
            assert order.notional >= D("10")


def test_no_round_up_api_exists() -> None:
    parameters = set(inspect.signature(sizing.normalize).parameters)
    assert not {p for p in parameters if "round" in p or "pad" in p or "min" in p}
    assert OrderSizingPolicy().round_up is False
    with pytest.raises(ValueError):
        OrderSizingPolicy(round_up=True)
    with pytest.raises(ValueError):
        OrderSizingPolicy(round_down=False)


def test_price_precision_rules() -> None:
    assert sizing.normalize_price("97123.4", 5) == D("97123")
    assert sizing.normalize_price("97000", 5) == D("97000")
    assert sizing.normalize_price("150.12345", 2) == D("150.12")
    assert sizing.normalize_price("123456", 2) == D("123456")  # integers always allowed
    assert sizing.normalize_price("123456.7", 2) == D("123456")
    assert sizing.normalize_price("0.0123456", 0) == D("0.012345")
    assert sizing.normalize_price("0.0123456", 2) == D("0.0123")  # <= 6 - 2 decimals
    for bad in ("0", "-1", "NaN"):
        with pytest.raises(ValueError):
            sizing.normalize_price(bad, 2)
    order = sizing.normalize(D("50"), "97123.4", constraints("BTC_T"))
    assert order.price == D("97123")
    assert order.notional <= D("50")


@pytest.mark.parametrize(
    ("coin", "requested", "expected"),
    [("BTC_T", 5, 3), ("LOWLEV_T", 3, 2), ("BTC_T", 3, 3), ("BTC_T", 1, 1)],
)
def test_leverage_capped_at_policy_and_asset(
    coin: str, requested: int, expected: int
) -> None:
    order = sizing.normalize(
        D("25"),
        SYNTHETIC_COINS[coin][0],
        constraints(coin),
        requested_leverage=requested,
    )
    assert order.leverage == expected
    assert order.margin_mode == "ISOLATED"


def test_leverage_never_changes_notional() -> None:
    one = sizing.normalize(D("25"), "3500", constraints("ETH_T"), requested_leverage=1)
    three = sizing.normalize(
        D("25"), "3500", constraints("ETH_T"), requested_leverage=3
    )
    assert (one.size, one.notional) == (three.size, three.notional)


def test_invalid_inputs_refused() -> None:
    with pytest.raises(ValueError):
        sizing.normalize(D("0"), "100", constraints("SOL_T"))
    with pytest.raises(ValueError):
        sizing.normalize(D("10"), "100", constraints("SOL_T"), requested_leverage=0)
    with pytest.raises(TypeError):
        sizing.normalize(D("10"), "100", {"meta": {"szDecimals": 2, "maxLeverage": 3}})
    with pytest.raises(ValueError):
        sizing.constraints_from_meta(
            {"meta": {"name": "X", "szDecimals": "2", "maxLeverage": 3}}
        )


def test_increase_below_minimum_rejected() -> None:
    order = sizing.normalize(D("6.00"), "150", constraints("SOL_T"))
    assert order.status == UNIT_TOO_SMALL_FOR_ASSET
    assert order.notional <= D("6.00")


def test_partial_reduce_below_minimum_deferred_then_executable() -> None:
    first = sizing.reduce_plan(D("10.00"), D("5.00"), D("0"), MIN)
    assert first.status == REDUCE_DEFERRED_BELOW_MINIMUM
    assert (first.reduce_notional, first.deferred_notional) == (D("0.00"), D("5.00"))
    second = sizing.reduce_plan(D("10.00"), D("5.00"), first.deferred_notional, MIN)
    assert second.status == sizing.EXECUTABLE
    assert (second.reduce_notional, second.deferred_notional) == (D("10.00"), D("0"))


def test_partial_reduce_above_minimum_executes_immediately() -> None:
    plan = sizing.reduce_plan(D("50.00"), D("25.00"), D("0"), MIN)
    assert (plan.status, plan.reduce_notional, plan.full_close) == (
        sizing.EXECUTABLE,
        D("25.00"),
        False,
    )


def test_full_close_below_minimum_flagged_never_enlarged() -> None:
    plan = sizing.full_close_plan(D("7.00"), D("0"), MIN)
    assert plan.status == EXIT_BELOW_MINIMUM_UNVERIFIED
    assert plan.reduce_notional == D("7.00")
    assert plan.full_close is True
    big = sizing.full_close_plan(D("40.00"), D("0"), MIN)
    assert (big.status, big.reduce_notional) == (sizing.EXECUTABLE, D("40.00"))


def test_full_close_supersedes_deferred_reduce() -> None:
    plan = sizing.full_close_plan(D("20.00"), D("5.00"), MIN)
    assert plan.reduce_notional == D("20.00")
    assert plan.deferred_notional == D("0")
    capped = sizing.reduce_plan(D("8.00"), D("6.00"), D("5.00"), MIN)
    assert capped.full_close is True
    assert capped.reduce_notional == D("8.00")  # never more than remaining


# --- T10 regression (product owner decision, 2026-12-13) -------------------


def test_minimum_comes_from_asset_constraints_not_a_constant() -> None:
    """Rule 3/4: the minimum is per venue / asset, never a universal $10."""
    policy = OrderSizingPolicy(
        asset_min_notional_overrides=(("HYPERLIQUID_PERP", "SOL_T", D("20")),)
    )
    sol = constraints("SOL_T", policy=policy)
    assert (sol.min_notional, sol.min_notional_source) == (D("20"), "asset_override")
    eth = constraints("ETH_T", policy=policy)
    assert (eth.min_notional, eth.min_notional_source) == (D("10"), "venue")
    order = sizing.normalize(D("15.00"), "150", sol, policy=policy)
    assert order.status == UNIT_TOO_SMALL_FOR_ASSET  # $15 is fine at $10, not at $20
    assert order.notional == D("15.00") and order.min_notional == D("20")
    lower = OrderSizingPolicy(
        asset_min_notional_overrides=(("HYPERLIQUID_PERP", "SOL_T", D("5")),)
    )
    small = sizing.normalize(D("6.00"), "150", constraints("SOL_T", policy=lower))
    assert small.status == sizing.ACCEPTED and small.notional == D("6.00")


def test_unknown_venue_fails_closed() -> None:
    with pytest.raises(ValueError):
        sizing.constraints_from_meta(meta_entry("BTC_T"), venue="OTHER_VENUE")


def test_no_universal_ten_dollar_constant_in_sizing_or_risk() -> None:
    import ast
    from pathlib import Path

    decision = Path(sizing.__file__).parent
    for name in ("order_sizing.py", "risk_engine.py", "intents.py"):
        tree = ast.parse((decision / name).read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and node.value in (10, "10", 10.0):
                raise AssertionError(f"{name}: hard-coded minimum {node.value!r}")


def test_sizing_never_rounds_up_to_minimum_at_any_minimum() -> None:
    for minimum in (D("1"), D("5"), D("10"), D("20"), D("100")):
        policy = OrderSizingPolicy(
            asset_min_notional_overrides=(("HYPERLIQUID_PERP", "ETH_T", minimum),)
        )
        limits = constraints("ETH_T", policy=policy)
        for target in (minimum - D("0.01"), minimum, minimum * 3):
            if target <= 0:
                continue
            order = sizing.normalize(target, "3500", limits, policy=policy)
            assert order.notional <= target
            assert (order.status == sizing.ACCEPTED) == (order.notional >= minimum)
