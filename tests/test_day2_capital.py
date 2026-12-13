"""Day-2 B1 Capital Engine (T1-T8). Pure, no database. SHADOW ONLY."""

from __future__ import annotations

import itertools
from dataclasses import FrozenInstanceError
from decimal import Decimal

import pytest

from app.decision.capital import (
    UnapprovedAllocationUnits,
    UnapprovedCapitalAmount,
    available_capacity,
    derive,
    final_auto_fallback,
)
from tests.day2_helpers import EXPECTED_DERIVATION, SETUPS, capital_config, snapshot

SETUP_IDS = list(SETUPS)


@pytest.mark.parametrize("setup_id", SETUP_IDS)
def test_capital_derivation(setup_id: str) -> None:
    base, reserve, normal, fallback, max_positions = EXPECTED_DERIVATION[setup_id]
    snap = snapshot(setup_id)
    assert snap.base_unit == Decimal(base)
    assert snap.management_reserve == Decimal(reserve)
    assert snap.normal_capacity == Decimal(normal)
    assert snap.fallback_maximum == Decimal(fallback)
    assert snap.max_positions == max_positions
    assert snap.auto_profile == "BEST_OPPORTUNITIES_ONLY"
    assert snap.reserve_auto_use is False
    assert snap.capital_policy_version == "capital-v1.0.0"


@pytest.mark.parametrize("setup_id", SETUP_IDS)
def test_capital_conservation_holds_for_every_setup(setup_id: str) -> None:
    snap = snapshot(setup_id)
    atc = snap.authorized_trading_capital
    assert snap.base_unit * snap.allocation_units == atc
    assert snap.normal_capacity + snap.management_reserve == atc
    assert snap.management_reserve == snap.base_unit * 1


@pytest.mark.parametrize("units", [7, 9, 12, 0, -1, 10])
def test_unapproved_custom_units_refused(units: int) -> None:
    with pytest.raises(UnapprovedAllocationUnits):
        derive(capital_config("100.00", "CUSTOM", units))


def test_standard_requires_exactly_ten_units() -> None:
    with pytest.raises(UnapprovedAllocationUnits):
        derive(capital_config("100.00", "STANDARD_10", 8))
    with pytest.raises(UnapprovedAllocationUnits):
        derive(capital_config("100.00", "CUSTOM", 10))
    with pytest.raises(UnapprovedAllocationUnits):
        derive(capital_config("100.00", "OTHER", 10))
    derive(capital_config("100.00", "STANDARD_10", 10))
    derive(capital_config("100.00", "CUSTOM", 8))


@pytest.mark.parametrize("atc", ["500.00", "1000.00"])
def test_custom_eight_units_only_for_100(atc: str) -> None:
    with pytest.raises(UnapprovedAllocationUnits):
        derive(capital_config(atc, "CUSTOM", 8))


@pytest.mark.parametrize("atc", ["50.00", "99.99", "250.00", "1000.01", "10000.00"])
def test_unapproved_capital_amount_refused(atc: str) -> None:
    with pytest.raises(UnapprovedCapitalAmount):
        derive(capital_config(atc))


@pytest.mark.parametrize("setup_id", SETUP_IDS)
def test_available_capacity_excludes_reserve(setup_id: str) -> None:
    snap = snapshot(setup_id)
    available = available_capacity(snap, Decimal("0"), Decimal("0"))
    assert available == snap.normal_capacity
    assert available < snap.authorized_trading_capital


@pytest.mark.parametrize("setup_id", SETUP_IDS)
def test_capacity_never_draws_on_reserve_when_normal_exhausted(setup_id: str) -> None:
    snap = snapshot(setup_id)
    assert available_capacity(snap, snap.normal_capacity) == Decimal("0.00")
    assert available_capacity(snap, snap.normal_capacity + 1) == Decimal("0.00")
    half = snap.normal_capacity / 2
    assert available_capacity(snap, half, half) == Decimal("0.00")


def test_derivation_is_pure_function_of_config() -> None:
    first = snapshot("100-STANDARD_10-10")
    second = snapshot("100-CUSTOM-8")
    with pytest.raises(FrozenInstanceError):
        first.base_unit = Decimal("1")  # type: ignore[misc]
    assert first.base_unit == Decimal("10.00")
    assert second.base_unit == Decimal("12.50")
    assert snapshot("100-STANDARD_10-10") == first


TERMS = (
    "available_trading_capacity",
    "asset_exposure_allowance",
    "portfolio_exposure_allowance",
    "concentration_allowance",
    "risk_engine_maximum",
)


@pytest.mark.parametrize("smallest", ("fallback_maximum",) + TERMS)
def test_final_auto_fallback_is_min_of_all_terms(smallest: str) -> None:
    snap = snapshot("1000-STANDARD_10-10")  # fallback max 250
    terms = {name: Decimal("400") for name in TERMS}
    expected = Decimal("250.00")
    if smallest != "fallback_maximum":
        terms[smallest] = Decimal("12.34")
        expected = Decimal("12.34")
    assert (
        final_auto_fallback(snap, asset_risk_state="RISK_NORMAL", **terms) == expected
    )


@pytest.mark.parametrize("setup_id", SETUP_IDS)
def test_final_auto_fallback_never_exceeds_25_percent(setup_id: str) -> None:
    snap = snapshot(setup_id)
    grid = [Decimal(v) for v in ("0", "5", "10", "24.99", "25", "30", "90", "5000")]
    for values in itertools.product(grid, repeat=3):
        result = final_auto_fallback(
            snap,
            available_trading_capacity=values[0],
            asset_exposure_allowance=values[1],
            portfolio_exposure_allowance=values[2],
            concentration_allowance=Decimal("5000"),
            risk_engine_maximum=Decimal("5000"),
            asset_risk_state="RISK_NORMAL",
        )
        assert Decimal("0") <= result <= snap.fallback_maximum
        assert result <= snap.authorized_trading_capital * Decimal("0.25")
        assert result == min(snap.fallback_maximum, *values)


@pytest.mark.parametrize("state", ["RISK_HIGH", "RISK_BLOCKED"])
def test_final_auto_fallback_zero_for_hard_asset_risk(state: str) -> None:
    snap = snapshot("1000-STANDARD_10-10")
    big = Decimal("1000")
    assert final_auto_fallback(
        snap,
        available_trading_capacity=big,
        asset_exposure_allowance=big,
        portfolio_exposure_allowance=big,
        concentration_allowance=big,
        risk_engine_maximum=big,
        asset_risk_state=state,
    ) == Decimal("0.00")
