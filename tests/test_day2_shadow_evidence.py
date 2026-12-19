"""B4b Shadow evidence on PostgreSQL. Synthetic data. SHADOW ONLY.

Prompt 3 Sections 54-57: counterfactuals, Copy Fidelity, Shadow performance
and Copyability evidence. Read-only computations over stored rows.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from app.decision import shadow_evidence as V
from tests.day2_pipeline_helpers import MARK, World
from tests.test_day2_asset_risk_shadow_gate import (  # noqa: F401 (fixtures)
    engine,
    factory,
    make_asset,
)

pytestmark = pytest.mark.integration
D = Decimal
COSTS_250 = D("0.2375")  # fee 0.1125 + slippage 0.125 on $250


@pytest.fixture
def world(engine, make_asset):  # noqa: F811
    world = World(engine, make_asset)
    world.capital()
    world.wallet = world.trader()
    world.coin = world.asset()
    yield world
    world.purge()


def executed(world, wallet=None, coin=None, **override):
    wallet, coin = wallet or world.wallet, coin or world.coin
    event_id = world.event(wallet, coin, "OPEN")
    world.run()
    if override:
        world.override(event_id, **override)
    else:
        world.expire_timer(event_id)
    world.pending()
    assert world.entry_status(event_id) == "EXECUTED_SHADOW"
    return event_id


def now():
    return datetime.now(UTC)


def recent():
    """The test's own window: the World seeds scoring history 20 days back."""
    return now() - timedelta(hours=1)


def perf(world, market=True):
    with world.engine.connect() as connection:
        return V.performance(connection, world.owner, since=recent(), now=now(),
                             market=world.market() if market else None,
                             authorized_capital=D("1000"))


def fidelity(world, at=None, **kwargs):
    with world.engine.connect() as connection:
        return V.copy_fidelity(connection, world.owner, since=recent(),
                               now=at or now(), **kwargs)


def counterfactuals(world):
    with world.engine.connect() as connection:
        return V.counterfactuals(connection, world.owner, since=recent(),
                                 market=world.market())


# --- Section 56: performance ------------------------------------------------


def test_winning_round_trip(world):
    executed(world)
    world.prices[world.coin] = MARK * D("1.1")
    world.event(world.wallet, world.coin, "REDUCE")
    world.run()
    world.event(world.wallet, world.coin, "FULL_CLOSE")
    world.run()
    report = perf(world)
    assert report["label"] == "SIMULATED"
    assert D(report["gross_realized_pnl"]) == D("25")  # +10 % on $250
    fees, slippage = D(report["estimated_fees"]), D(report["estimated_slippage"])
    # exits are charged on the value executed: 2 x 0.00125 at 110,000 = $275
    assert fees == D("0.1125") + D("275") * D("0.00045")
    assert slippage == D("0.125") + D("275") * D("0.0005")
    assert D(report["net_realized_pnl"]) == D("25") - fees - slippage
    assert D(report["unrealized_pnl"]) == 0
    assert D(report["net_simulated_pnl"]) == D(report["net_realized_pnl"])
    assert (report["wins"], report["losses"], report["outcome_unknown"]) == (1, 0, 0)
    assert D(report["max_drawdown"]) == COSTS_250  # the entry costs came first
    assert report["closed_positions"] == 1
    assert D(report["avg_position_duration_seconds"]) >= 0
    assert D(report["capital_utilization"]) == 0
    assert (report["opportunity_count"], report["rejected_opportunity_count"]) == (1, 0)
    assert (report["executed_entries"], report["canceled_entries"]) == (1, 0)
    assert report["copy_fidelity"]["label"] == "COPY_FIDELITY_NOT_PROFITABILITY"


def test_open_loss_is_unrealized_and_needs_a_price(world):
    executed(world)
    world.prices[world.coin] = MARK * D("0.9")
    report = perf(world)
    assert D(report["unrealized_pnl"]) == D("-25")
    assert D(report["net_simulated_pnl"]) == D("-25") - COSTS_250
    assert D(report["capital_utilization"]) == D("0.25")  # $250 of $1,000
    unpriced = perf(world, market=False)
    assert unpriced["unrealized_pnl"] is None
    assert unpriced["net_simulated_pnl"] is None  # never a favourable guess
    assert D(unpriced["net_realized_pnl"]) == -COSTS_250


def test_losing_close_and_unknown_exit(world):
    executed(world)
    world.prices[world.coin] = MARK * D("0.8")
    world.event(world.wallet, world.coin, "FULL_CLOSE")
    world.run()
    other = world.asset()
    executed(world, coin=other)
    world.prices.pop(other)
    world.event(world.wallet, other, "FULL_CLOSE")
    world.run()
    report = perf(world)
    assert (report["wins"], report["losses"], report["outcome_unknown"]) == (0, 1, 1)
    assert report["exits_without_price"] == 1
    assert D(report["max_drawdown"]) > D("50")
    assert D(report["max_drawdown_share"]) == D(report["max_drawdown"]) / 1000


def test_rejected_opportunities_are_counted(world):
    world.pause(world.wallet)
    world.event(world.wallet, world.coin, "OPEN")
    world.run()
    report = perf(world)
    assert (report["opportunity_count"], report["rejected_opportunity_count"]) == (1, 1)


# --- Section 54: counterfactuals --------------------------------------------


def test_rejected_open_is_observed_without_changing_the_decision(world):
    world.pause(world.wallet)
    event_id = world.event(world.wallet, world.coin, "OPEN")
    world.run()
    decision_before = world.decision(event_id)
    world.event(world.wallet, world.coin, "FULL_CLOSE", detected=str(MARK * D("1.1")))
    world.run()
    report = counterfactuals(world)
    assert (report["label"], report["costs_included"]) == ("HYPOTHETICAL", False)
    [item] = report["items"]
    assert (item["outcome"], item["reason"], item["status"]) == (
        "REJECTED", "NEW_RISK_PAUSED", "CLOSED_OBSERVED")
    assert D(item["hypothetical_entry_price"]) == MARK
    assert D(item["hypothetical_gross_pnl"]) == D("10")  # +10 % on the $100 unit
    assert (report["rejected"]["count"], report["rejected"]["priced"]) == (1, 1)
    assert D(report["rejected"]["hypothetical_gross_pnl"]) == D("10")
    assert world.decision(event_id) == decision_before  # never altered


def test_canceled_entry_is_marked_to_market_while_open(world):
    event_id = world.event(world.wallet, world.coin, "OPEN")
    world.run()
    world.pause(world.wallet)
    world.pending()  # canceled during the timer
    assert world.entry_status(event_id) == "CANCELED_RISK"
    world.prices[world.coin] = MARK * D("0.95")
    [item] = counterfactuals(world)["items"]
    assert (item["outcome"], item["reason"], item["status"]) == (
        "CANCELED_ENTRY", "CANCELED_RISK", "OPEN_MARKED")
    assert D(item["hypothetical_gross_pnl"]) == D("-5")


def test_close_without_an_observed_price_stays_unpriced(world):
    world.pause(world.wallet)
    world.event(world.wallet, world.coin, "OPEN")
    world.run()
    world.event(world.wallet, world.coin, "FULL_CLOSE")
    world.run()
    [item] = counterfactuals(world)["items"]
    assert (item["status"], item["hypothetical_gross_pnl"]) == (
        "CLOSED_PRICE_UNKNOWN", None)


def test_copied_side_is_reported_for_comparison(world):
    executed(world)
    report = counterfactuals(world)
    assert report["rejected"]["count"] == 0
    assert report["copied"]["mappings"] == 1
    assert D(report["copied"]["unrealized_pnl"]) == 0


# --- Section 55: Copy Fidelity ----------------------------------------------


def test_fidelity_measures_mirroring_timing_and_consistency(world):
    executed(world, choice="BASE_UNIT")
    world.event(world.wallet, world.coin, "INCREASE", after=D("1.5"))
    world.run()
    world.event(world.wallet, world.coin, "REDUCE")
    world.run()
    world.event(world.wallet, world.coin, "FULL_CLOSE")
    world.run()
    report = fidelity(world)
    for key in ("increase_sync", "reduce_sync", "full_close_sync"):
        assert report[key]["mirrored"] == report[key]["mapped_events"] == 1
        assert D(report[key]["rate"]) == 1
    assert report["duplicate_events"] == 0
    assert report["source_event_detection"]["missed_events"] == 0
    assert D(report["source_event_detection"]["avg_detection_delay_seconds"]) >= 0
    timing = report["entry_timing_divergence"]
    assert timing["executed_opens"] == 1
    assert D(timing["avg_seconds"]) >= 0  # override before the T+60 timer
    assert D(report["sizing_divergence"]["avg_share"]) == 0
    assert report["mapping_consistency"]["rate"] == "1"


def test_deferred_reduction_is_a_sizing_divergence(world):
    event_id = world.event(world.wallet, world.coin, "OPEN")
    world.run()
    world.override(event_id, choice="CUSTOM", amount="15.00")
    world.pending()
    world.event(world.wallet, world.coin, "REDUCE")  # $7.50 deferred
    world.run()
    report = fidelity(world)
    assert report["sizing_divergence"] == {"measured": 1, "avg_share": "1"}
    assert D(report["reduce_sync"]["rate"]) == 1  # mirrored in the ledger


def test_rejected_events_are_not_expected_to_be_mirrored(world):
    executed(world)  # $250: an increase would breach the per-trade cap
    world.event(world.wallet, world.coin, "INCREASE", after=D("1.2"))
    world.run()
    report = fidelity(world)
    assert report["increase_sync"] == {"mapped_events": 0, "mirrored": 0,
                                       "rate": None}


def test_missed_events_and_lifecycle_mismatches_lower_fidelity(world):
    executed(world)
    world.event(world.wallet, world.coin, "REDUCE", before=D("0"))  # size unknown
    world.run()
    stored = now()
    with world.engine.begin() as connection:  # stored, never decided
        world._event(connection, world.wallet, world.coin, "INCREASE", at=stored,
                     created_at=stored)
    assert fidelity(world)["source_event_detection"]["missed_events"] == 0  # grace
    report = fidelity(world, at=now() + timedelta(seconds=31))
    assert report["source_event_detection"]["missed_events"] == 1
    consistency = report["mapping_consistency"]
    assert (consistency["reconciliations"], consistency["matched"]) == (2, 1)


def test_fidelity_per_trader(world):
    other = world.trader()
    executed(world)
    report = fidelity(world, wallet=other)
    assert report["source_event_detection"]["decided_events"] == 0
    assert report["mapping_consistency"]["reconciliations"] == 0


# --- Section 57: Copyability evidence ---------------------------------------


def test_open_decisions_record_shadow_evidence_without_scoring_it(world):
    executed(world)
    world.event(world.wallet, world.coin, "FULL_CLOSE")
    world.run()
    event_id = world.event(world.wallet, world.coin, "OPEN")
    world.run()
    evidence = world.decision(event_id).decision_detail["shadow_evidence"]
    assert (evidence["label"], evidence["applied_to_score"]) == (
        "SHADOW_EVIDENCE_NOT_MAINNET_PROOF", False)
    assert evidence["slippage_sensitivity"]["fills"] == 2
    assert D(evidence["slippage_sensitivity"]["avg_bps"]) == 5
    assert evidence["shadow_mapping_reliability"] == "1"
    assert D(evidence["small_unit_feasibility"]) == 1
    assert evidence["detection_quality"]["missed_events"] == 0
    assert D(evidence["event_frequency_per_day"]) > 0


# --- pure helpers -----------------------------------------------------------


def test_max_drawdown():
    assert V.max_drawdown([]) == 0
    assert V.max_drawdown([D(-1), D(3), D(-2), D(-2), D(5)]) == D(4)
    assert V.max_drawdown([D(1), D(2)]) == 0


def test_hypothetical_pnl_short():
    assert V.hypothetical_pnl("SHORT", D(100), D(90), D(50)) == D(5)
    assert V.hypothetical_pnl("LONG", D(100), D(90), D(50)) == D(-5)
