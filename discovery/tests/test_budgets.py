import pytest

from discovery.budget import (
    HELIUS_MAX_CREDITS_PER_DAY,
    BudgetDenied,
    HeliusCreditBudget,
    HyperliquidDiscoveryBudget,
)

from .helpers import HELIUS_ENV, Clock, store_at


def test_hl_budget_defaults_are_owner_limits(tmp_path):
    b = HyperliquidDiscoveryBudget(store_at(tmp_path), environ={})
    assert b.per_minute == 60 and b.per_day == 30_000
    assert b.window_limit == 120  # rolling 120 s, average <= 60 weight/min


@pytest.mark.parametrize("value", ["61", "100000", "abc", "-5", "0"])
def test_hl_env_can_never_raise_and_invalid_fails_closed(tmp_path, value):
    b = HyperliquidDiscoveryBudget(store_at(tmp_path),
                                   environ={"DISCOVERY_HL_MAX_WEIGHT_PER_MINUTE": value})
    assert b.per_minute == 0
    with pytest.raises(BudgetDenied, match="fail_closed"):
        b.reserve("userFillsByTime", 20)


def test_hl_env_may_lower(tmp_path):
    b = HyperliquidDiscoveryBudget(store_at(tmp_path),
                                   environ={"DISCOVERY_HL_MAX_WEIGHT_PER_MINUTE": "30"})
    assert b.per_minute == 30 and b.window_limit == 60
    with pytest.raises(BudgetDenied, match="exceeds"):
        b.reserve("userFillsByTime", 120)


def test_hl_rolling_window_and_daily_cap(tmp_path):
    clock = Clock()
    b = HyperliquidDiscoveryBudget(store_at(tmp_path), environ={}, clock=clock)
    b.reserve("userFillsByTime", 120)
    with pytest.raises(BudgetDenied, match="minute"):
        b.reserve("userFillsByTime", 20)
    clock.advance(121)
    b.reserve("userFillsByTime", 120)
    # Over a full day at the cap: 30,000 / 120 = 250 pages, then denied.
    used = 240
    while used + 120 <= 30_000:
        clock.advance(121)
        b.reserve("userFillsByTime", 120)
        used += 120
    clock.advance(121)
    with pytest.raises(BudgetDenied, match="daily"):
        b.reserve("userFillsByTime", 120)


def test_hl_settle_lowers_usage(tmp_path):
    clock = Clock()
    b = HyperliquidDiscoveryBudget(store_at(tmp_path), environ={}, clock=clock)
    uid = b.reserve("userFillsByTime", 120)
    b.settle(uid, 23, "OK")
    b.reserve("userFillsByTime", 97)


@pytest.mark.parametrize("plan", [None, "", "500000", "10000000", "x"])
def test_helius_unverified_plan_denies_everything(tmp_path, plan):
    env = {} if plan is None else {"HELIUS_PLAN_MONTHLY_CREDITS": plan}
    b = HeliusCreditBudget(store_at(tmp_path), environ=env)
    assert not b.plan_verified
    with pytest.raises(BudgetDenied, match="plan_limits_unverified"):
        b.reserve("getTransaction")


def test_helius_caps_are_60_percent_of_free_tier(tmp_path):
    b = HeliusCreditBudget(store_at(tmp_path), environ=HELIUS_ENV)
    assert b.plan_verified
    assert b.monthly_cap == 600_000
    assert b.per_day == HELIUS_MAX_CREDITS_PER_DAY == 20_000
    assert b.rps == 4


def test_helius_env_can_only_lower_month(tmp_path):
    env = {**HELIUS_ENV, "DISCOVERY_HELIUS_MAX_CREDITS_PER_MONTH": "700000"}
    b = HeliusCreditBudget(store_at(tmp_path), environ=env)
    assert b.monthly_cap == 0
    with pytest.raises(BudgetDenied):
        b.reserve("getTransaction")
    env["DISCOVERY_HELIUS_MAX_CREDITS_PER_MONTH"] = "3"
    clock = Clock()
    b = HeliusCreditBudget(store_at(tmp_path, "b.sqlite"), environ=env, clock=clock)
    for _ in range(3):
        clock.advance(1.1)
        b.reserve("getTransaction")
    clock.advance(1.1)
    with pytest.raises(BudgetDenied, match="monthly"):
        b.reserve("getTransaction")


def test_helius_rps_and_daily_and_unknown_method(tmp_path):
    clock = Clock()
    env = {**HELIUS_ENV, "DISCOVERY_HELIUS_MAX_CREDITS_PER_DAY": "6"}
    b = HeliusCreditBudget(store_at(tmp_path), environ=env, clock=clock)
    for _ in range(4):
        b.reserve("getSignaturesForAddress")
    with pytest.raises(BudgetDenied, match="rps"):
        b.reserve("getSignaturesForAddress")
    clock.advance(1.01)
    b.reserve("getTransaction")
    b.reserve("getTransaction")
    with pytest.raises(BudgetDenied, match="daily"):
        b.reserve("getTransaction")
    with pytest.raises(BudgetDenied, match="undocumented_method_cost"):
        b.reserve("getTransactionsForAddress")


def test_helius_settle_keeps_credits_on_error(tmp_path):
    b = HeliusCreditBudget(store_at(tmp_path), environ=HELIUS_ENV)
    uid = b.reserve("getTransaction")
    b.settle(uid, "RPC_ERROR")
    assert b.snapshot()["used_month"] == 1
