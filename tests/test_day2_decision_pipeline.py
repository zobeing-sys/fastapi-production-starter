"""B2 Shadow decision pipeline on PostgreSQL. Synthetic data only.

SHADOW ONLY. No network, order or signing: prices and health are injected.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.decision import pipeline
from app.decision.pipeline import PipelineNotConfigured, default_health
from app.decision.scoring_policy import SCORING_ENGINE_VERSION
from app.services import market_snapshot
from app.workers import shadow_decision_worker as worker
from tests.asset_risk_review_helpers import fixture_meta
from tests.day2_pipeline_helpers import MARK, World, utcnow
from tests.helpers import make_settings
from tests.test_day2_asset_risk_shadow_gate import (  # noqa: F401 (fixtures)
    engine,
    factory,
    make_asset,
    set_authorization,
)

pytestmark = pytest.mark.integration
D = Decimal


@pytest.fixture
def world(engine, make_asset):  # noqa: F811
    world = World(engine, make_asset)
    yield world
    world.purge()


@pytest.fixture
def ready(world):
    """$1,000 / 10 units, STANDARD profile, one trader with a full history."""
    world.capital()
    world.wallet = world.trader()
    world.coin = world.asset()
    return world


def rejected(row, code, *internal):
    assert (row.decision_outcome, row.reject_reason_code) == ("REJECTED", code), (
        row.decision_detail["reasons"])
    assert set(internal) <= set(row.decision_detail["reasons"])
    state = row.decision_detail["attribution"]
    assert state["after"] == state["before"]


# --- an accepted OPEN ------------------------------------------------------


def test_good_open_is_accepted_and_fully_recorded(ready):
    event = ready.event(ready.wallet, ready.coin, "OPEN")
    result = ready.run()
    assert (result.decided, result.accepted, result.failed) == (1, 1, [])
    row = ready.decision(event)
    assert (row.decision_outcome, row.reject_reason_code) == ("ACCEPTED", None)
    assert row.copy_quality == "HIGH"
    assert row.trader_score["state"] == "ESTABLISHED"
    assert row.copyability["state"] == "MEASURING"
    assert D(row.opportunity_score["value"]) >= 75
    assert row.decision_engine_version == SCORING_ENGINE_VERSION
    assert row.risk_policy_version == "risk-v1.0.0"
    assert row.execution_mode == "SHADOW"
    assert row.live_eligible is False
    assert set(row.live_ineligible_reasons) == {
        "LIVE_NOT_AUTHORIZED_DAY2", "LIVE_INELIGIBLE_ASSET"}
    assert row.sizing["notional"] == "100.00000"
    assert row.decision_detail["scoring_policy_status"] == "PROVISIONAL"
    # B3: an accepted NEW OPEN opens nothing yet; it waits as a Pending Entry.
    assert row.decision_detail["pending_entry"] is True
    assert row.decision_detail["attribution"]["after"] is None
    entry = ready.entry(event)
    assert entry.execution_intent_id == row.execution_intent_id
    assert entry.reserved_notional == D("100")
    assert ready.scalar(
        "SELECT params ->> 'production_activation_approved' FROM policy_versions "
        "WHERE policy_version = :v", v=SCORING_ENGINE_VERSION) == "false"
    assert ready.scalar(
        "SELECT count(*) FROM audit_events WHERE target = :t",
        t=f"execution_intent:{row.execution_intent_id}") == 1


# --- existing blockers stay in charge --------------------------------------


@pytest.mark.parametrize("state", [
    "RISK_UNKNOWN", "RISK_CAUTION", "RISK_HIGH", "RISK_BLOCKED"])
def test_perfect_scores_never_override_asset_risk(ready, state):
    event = ready.event(ready.wallet, ready.asset(state), "OPEN")
    ready.run()
    row = ready.decision(event)
    rejected(row, f"ASSET_{state}", f"ASSET_{state}")
    assert row.trader_score["band"] == "HIGH"
    assert row.copy_quality == "REJECT"
    assert row.opportunity_score["value"] is None


def test_unregistered_and_revoked_assets(ready):
    ready.prices["NOPE"] = MARK
    unknown = ready.event(ready.wallet, "NOPE", "OPEN")
    asset_id = ready.scalar("SELECT id FROM asset_registry WHERE asset_symbol = :c",
                            c=ready.coin)
    set_authorization(ready.engine, asset_id, "LIVE_AUTHORIZATION_REVOKED")
    revoked = ready.event(ready.wallet, ready.coin, "OPEN")
    ready.run()
    rejected(ready.decision(unknown), "ASSET_NOT_AUTHORIZED", "ASSET_NOT_REGISTERED")
    rejected(ready.decision(revoked), "ASSET_NOT_AUTHORIZED",
             "ASSET_AUTHORIZATION_REVOKED")


def test_normal_asset_with_an_unresolved_warning_is_not_normal(ready):
    asset_id = ready.scalar("SELECT id FROM asset_registry WHERE asset_symbol = :c",
                            c=ready.coin)
    # Bypass the state producer: the stored state stays RISK_NORMAL.
    ready.make_asset.warn(asset_id, "LIQUIDITY", "HIGH")
    ready.execute("UPDATE asset_registry SET risk_state = 'RISK_NORMAL' WHERE id = :a",
                  a=asset_id)
    event = ready.event(ready.wallet, ready.coin, "OPEN")
    ready.run()
    row = ready.decision(event)
    rejected(row, "ASSET_RISK_BLOCKED")
    assert row.decision_detail["asset_gate"]["risk_state"] == "RISK_NORMAL"


def test_stale_trader_or_market_signal_blocks(ready):
    ready.signal(ready.wallet, age=600)
    first = ready.event(ready.wallet, ready.coin, "OPEN")
    ready.run()
    rejected(ready.decision(first), "SIGNAL_UNRELIABLE", "SIGNAL_UNRELIABLE")
    ready.signal(ready.wallet)
    ready.execute("UPDATE market_feed_freshness SET last_message_at = "
                  "now() - interval '10 minutes'")
    second = ready.event(ready.wallet, ready.asset(), "OPEN")
    ready.run()
    rejected(ready.decision(second), "SIGNAL_UNRELIABLE", "SIGNAL_UNRELIABLE")


@pytest.mark.parametrize("health", [
    {}, {"state": "WATCH", "new_risk_gate": "BLOCKED"}])
def test_global_health_blocks_new_risk(ready, health):
    ready.health = health
    event = ready.event(ready.wallet, ready.coin, "OPEN")
    ready.run()
    rejected(ready.decision(event), "SIGNAL_UNRELIABLE", "GLOBAL_HEALTH_BLOCKED")


def test_real_global_health_fails_closed_without_foundation_evidence(ready):
    event = ready.event(ready.wallet, ready.coin, "OPEN")
    ready.run(health_provider=default_health)
    rejected(ready.decision(event), "SIGNAL_UNRELIABLE", "GLOBAL_HEALTH_BLOCKED")


def test_pause_stops_entries_but_not_exits(ready):
    ready.open_position(ready.wallet, ready.coin)
    ready.pause(ready.wallet)
    increase = ready.event(ready.wallet, ready.coin, "INCREASE")
    close = ready.event(ready.wallet, ready.coin, "FULL_CLOSE", age=0)
    ready.run()
    rejected(ready.decision(increase), "NEW_RISK_PAUSED", "NEW_RISK_PAUSED")
    row = ready.decision(close)
    assert row.decision_outcome == "ACCEPTED"
    assert row.decision_detail["attribution"]["after"] is None


@pytest.mark.parametrize("sql,reason", [
    ("UPDATE trader_follows SET status = 'UNFOLLOWED', unfollowed_at = now() "
     "WHERE trader_candidate_id = :c", "TRADER_NOT_FOLLOWED"),
    ("UPDATE trader_watchlist SET status = 'RELEASING', monitoring_authorized = false, "
     "consent_revoked_at = now() WHERE trader_candidate_id = :c",
     "TRADER_NOT_AUTHORIZED"),
])
def test_unfollowed_or_unauthorized_trader(ready, sql, reason):
    ready.execute(sql, c=ready.traders[ready.wallet])
    event = ready.event(ready.wallet, ready.coin, "OPEN")
    ready.run()
    row = ready.decision(event)
    assert row.decision_outcome == "REJECTED"
    assert reason in row.decision_detail["reasons"]


@pytest.mark.parametrize("values,reason", [
    ({"age": 16}, "EVENT_TOO_OLD"),
    ({"age": None}, "EVENT_AGE_UNKNOWN"),
    ({"age": -60}, "EVENT_AGE_UNKNOWN"),  # source clock ahead: never "fresh"
    ({"entry": D("98000")}, "ENTRY_DEVIATION"),
    ({"entry": None}, "ENTRY_DEVIATION_UNKNOWN"),
    ({"held": False}, "SOURCE_POSITION_CHANGED"),
    ({"status": "RECOVERED"}, "HISTORICAL_NOT_ACTIONABLE"),
])
def test_late_or_unverifiable_entries_are_too_late(ready, values, reason):
    event = ready.event(ready.wallet, ready.coin, "OPEN", **values)
    ready.run()
    rejected(ready.decision(event), "TOO_LATE", reason)


def test_missing_or_old_market_data_rejects_new_risk(ready):
    def broken():
        raise RuntimeError("synthetic outage")

    first = ready.event(ready.wallet, ready.coin, "OPEN")
    ready.run(market_provider=broken)
    rejected(ready.decision(first), "TOO_LATE", "ENTRY_DEVIATION_UNKNOWN",
             "EXECUTION_CONSTRAINTS_UNKNOWN")
    ready.market_age = 16
    second = ready.event(ready.wallet, ready.asset(), "OPEN")
    ready.run()
    rejected(ready.decision(second), "TOO_LATE", "ENTRY_DEVIATION_UNKNOWN")


# --- scores and profiles ---------------------------------------------------


def test_trader_without_history_is_rejected_not_assumed(ready):
    event = ready.event(ready.trader(history=False), ready.coin, "OPEN")
    ready.run()
    row = ready.decision(event)
    rejected(row, "COPY_QUALITY_REJECT", "COPY_QUALITY_REJECT")
    assert row.trader_score["state"] == row.copyability["state"] == "INSUFFICIENT_DATA"
    assert row.trader_score["value"] is None


def test_trader_score_ignores_nansen_roi(ready):
    """S8: ROI is stored for audit; the Return component uses PnL / account."""
    event = ready.event(ready.trader(roi="40"), ready.coin, "OPEN")
    ready.run()
    row = ready.decision(event)
    assert row.trader_score["state"] != "INSUFFICIENT_DATA"
    assert row.trader_score["inputs"]["return_on_account"] == "0.32"


def test_profile_minimum_is_enforced(world):
    world.capital(profile="BEST_OPPORTUNITIES_ONLY")
    wallet, coin = world.trader(days=5), world.asset()  # PROVISIONAL: MEDIUM quality
    event = world.event(wallet, coin, "OPEN")
    world.run()
    row = world.decision(event)
    rejected(row, "OPPORTUNITY_NOT_SELECTED")
    assert "copy_quality" in row.opportunity_score["profile_misses"]


def test_best_profile_takes_only_the_top_ranked_open_of_a_pass(world):
    world.capital(profile="BEST_OPPORTUNITIES_ONLY")
    wallet = world.trader()
    moved, best, good = (world.asset() for _ in range(3))
    events = {
        moved: world.event(wallet, moved, "OPEN", entry=D("99800")),
        best: world.event(wallet, best, "OPEN"),
        good: world.event(wallet, good, "OPEN", entry=D("99900")),
    }
    result = world.run()
    assert (result.accepted, result.rejected) == (1, 2)
    rows = {coin: world.decision(event) for coin, event in events.items()}
    assert rows[best].decision_outcome == "ACCEPTED"
    assert [rows[c].opportunity_score["rank"] for c in (best, good, moved)] == [1, 2, 3]
    for coin in (good, moved):
        rejected(rows[coin], "OPPORTUNITY_NOT_SELECTED")
        assert rows[coin].opportunity_score["profile_misses"] == ["not_top_ranked"]


def test_standard_profile_accepts_in_rank_order_up_to_the_limits(ready):
    coins = [ready.coin, *(ready.asset() for _ in range(3))]
    events = [
        ready.event(ready.wallet, coin, "OPEN", entry=MARK - 100 * index)
        for index, coin in enumerate(coins)
    ]
    result = ready.run()
    assert (result.accepted, result.rejected) == (3, 1)  # D3: three positions
    rejected(ready.decision(events[3]), "RISK_BLOCKED", "MAX_POSITIONS_REACHED")


# --- capital and exposure --------------------------------------------------


def test_conflict_concentration_and_asset_exposure(ready):
    others = [ready.trader() for _ in range(3)]
    ready.open_position(ready.wallet, ready.coin)
    short = ready.event(others[0], ready.coin, "OPEN", side="SHORT")
    ready.run()
    row = ready.decision(short)
    rejected(row, "DIRECTION_CONFLICT")
    assert "LIVE_INELIGIBLE_DIRECTION_CONFLICT" in row.live_ineligible_reasons
    second = ready.open_position(others[1], ready.coin)
    assert second.opportunity_score["value"] < "90"
    third = ready.event(others[2], ready.coin, "OPEN")
    ready.run()
    rejected(ready.decision(third), "CONCENTRATION_LIMIT")


def test_hundred_dollar_units_respect_the_exchange_minimum(world):
    world.capital("100.00", "STANDARD_10", 10)
    wallet, coin = world.trader(), world.asset()
    world.prices[coin] = D("100001")  # $10 rounds down below the $10 minimum
    event = world.event(wallet, coin, "OPEN", entry=D("100001"))
    world.run()
    row = world.decision(event)
    rejected(row, "UNIT_TOO_SMALL", "UNIT_TOO_SMALL_FOR_ASSET")
    assert row.decision_detail["base_unit_executable"] is False


def test_daily_loss_limit_and_unknown_loss(ready):
    ready.open_position(ready.wallet, ready.coin)
    ready.prices[ready.coin] = D("1000")  # $100 position at -99 %: -$99
    other = ready.asset()
    event = ready.event(ready.wallet, other, "OPEN")
    ready.run()
    # -$99 plus $0.095 simulated fee and slippage (B4) < $100 (10 % of capital)
    assert ready.decision(event).decision_outcome == "ACCEPTED"
    ready.override(event)
    ready.pending()
    assert ready.entry_status(event) == "EXECUTED_SHADOW"
    ready.prices[other] = D("99000")
    third = ready.event(ready.wallet, ready.asset(), "OPEN")
    ready.run()
    rejected(ready.decision(third), "RISK_BLOCKED", "DAILY_LOSS_LIMIT")
    del ready.prices[ready.coin]
    fourth = ready.event(ready.wallet, ready.asset(), "OPEN")
    ready.run()
    rejected(ready.decision(fourth), "RISK_BLOCKED", "DAILY_LOSS_UNKNOWN")


# --- INCREASE, REDUCE, FULL_CLOSE, REVERSAL --------------------------------


def test_increase_is_proportional_and_uses_no_scores(ready):
    ready.open_position(ready.wallet, ready.coin)
    event = ready.event(ready.wallet, ready.coin, "INCREASE", before=2, after=3)
    ready.run()
    row = ready.decision(event)
    assert row.decision_outcome == "ACCEPTED", row.decision_detail
    assert row.requested_notional == 50
    assert row.trader_score is row.copy_quality is row.opportunity_score is None
    assert D(row.decision_detail["attribution"]["after"]["notional"]) == 150


def test_increase_is_priced_at_the_added_fill_not_the_average(ready):
    ready.open_position(ready.wallet, ready.coin)
    # 1 @ 98,000 then +1 at 100,000: average 99,000 looks 101 bps away.
    event = ready.event(ready.wallet, ready.coin, "INCREASE", entry=D("99000"),
                        entry_before=D("98000"))
    ready.run()
    row = ready.decision(event)
    assert D(row.decision_detail["source_price"]) == MARK
    assert row.entry_quality == "GOOD"


def test_increase_without_a_mapped_position_is_rejected(ready):
    event = ready.event(ready.wallet, ready.coin, "INCREASE")
    ready.run()
    rejected(ready.decision(event), "RISK_BLOCKED", "NO_MAPPED_POSITION")


def test_small_reductions_are_deferred_and_accumulate(ready):
    ready.open_position(ready.wallet, ready.coin)
    steps = [(D("0.95"), "0", "5"), (D("0.9025"), "0", "9.75"),
             (D("0.857375"), "14.2625", "0")]
    before = D(1)
    for after, reduced, deferred in steps:
        event = ready.event(ready.wallet, ready.coin, "REDUCE", before=before,
                            after=after)
        ready.run()
        row = ready.decision(event)
        assert row.decision_outcome == "ACCEPTED"
        assert D(row.decision_detail["exit_plan"]["reduce_notional"]) == D(reduced)
        assert D(row.decision_detail["attribution"]["after"]["deferred"]) == D(deferred)
        before = after
    kept = D(row.decision_detail["attribution"]["after"]["notional"])
    assert kept == D("85.7375")  # exactly the trader's remaining share


def test_reduce_with_unknown_size_is_flagged_for_reconciliation(ready):
    ready.open_position(ready.wallet, ready.coin)
    event = ready.event(ready.wallet, ready.coin, "REDUCE", before=D("0"))
    ready.run()
    row = ready.decision(event)
    assert row.decision_outcome == "ACCEPTED"  # exits are never blocked
    assert "SOURCE_SIZE_UNKNOWN" in row.decision_detail["notes"]
    assert row.decision_detail["reconciliation_required"] is True


def test_exits_pass_every_blocker_and_work_without_prices(ready):
    ready.open_position(ready.wallet, ready.coin)
    ready.health = {}
    ready.signal(ready.wallet, age=900)
    ready.execute("UPDATE asset_registry SET risk_state = 'RISK_BLOCKED' "
                  "WHERE asset_symbol = :c", c=ready.coin)
    ready.prices.clear()
    event = ready.event(ready.wallet, ready.coin, "FULL_CLOSE", age=3600)
    ready.run()
    row = ready.decision(event)
    assert (row.decision_outcome, row.risk_result) == ("ACCEPTED", "PASS")
    assert row.decision_detail["attribution"]["after"] is None
    assert row.decision_detail["realized_pnl_status"] == "UNKNOWN"


def test_exit_without_a_mapped_position_is_recorded_as_zero(ready):
    event = ready.event(ready.wallet, ready.coin, "FULL_CLOSE")
    ready.run()
    row = ready.decision(event)
    assert (row.decision_outcome, row.requested_notional) == ("ACCEPTED", 0)
    assert row.decision_detail["notes"] == ["NO_MAPPED_POSITION"]


def test_reversal_closes_before_it_opens(ready):
    ready.open_position(ready.wallet, ready.coin)
    ready.prices[ready.coin] = D("101000")
    event = ready.event(ready.wallet, ready.coin, "REVERSAL", side="SHORT",
                        entry=D("101000"))
    ready.run()
    close, reopened = ready.decisions(event)
    assert (close.normalized_event_type, close.direction) == ("FULL_CLOSE", "LONG")
    assert D(close.decision_detail["realized_pnl"]) == 1
    assert (reopened.normalized_event_type, reopened.direction) == ("OPEN", "SHORT")
    assert reopened.decision_outcome == "ACCEPTED", reopened.decision_detail
    assert reopened.decision_detail["attribution"]["before"] is None
    assert ready.entry(event).direction == "SHORT"  # a new Pending Entry


def test_rejected_reversal_entry_still_closes(ready):
    ready.open_position(ready.wallet, ready.coin)
    ready.pause(ready.wallet)
    event = ready.event(ready.wallet, ready.coin, "REVERSAL", side="SHORT")
    ready.run()
    close, reopened = ready.decisions(event)
    assert close.decision_detail["attribution"]["after"] is None
    rejected(reopened, "NEW_RISK_PAUSED")


# --- restart safety --------------------------------------------------------


def test_repeated_passes_decide_nothing_twice(ready):
    ready.event(ready.wallet, ready.coin, "OPEN")
    assert ready.run().decided == 1
    ready.capital("500.00", profile="SELECTIVE")
    calls = ready.market_calls
    assert ready.run().decided == 0
    assert ready.market_calls == calls  # idle passes make no market request
    assert len(ready.decisions()) == 1


def test_crash_between_the_reversal_parts_resumes_with_the_open(ready, monkeypatch):
    ready.open_position(ready.wallet, ready.coin)
    event = ready.event(ready.wallet, ready.coin, "REVERSAL", side="SHORT")

    def crash(self):
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(pipeline._Pass, "_open_batch", crash)
        with pytest.raises(KeyboardInterrupt):
            ready.run()
    assert [r.normalized_event_type for r in ready.decisions(event)] == ["FULL_CLOSE"]
    ready.run()
    assert [r.normalized_event_type for r in ready.decisions(event)] == [
        "FULL_CLOSE", "OPEN"]


def test_crash_while_storing_a_batch_stores_none_of_it(world, monkeypatch):
    world.capital(profile="BEST_OPPORTUNITIES_ONLY")
    wallet = world.trader()
    for coin in (world.asset(), world.asset()):
        world.event(wallet, coin, "OPEN")
    real, calls = pipeline.persist_decision_once, []

    def crash_on_second(*args, **kwargs):
        calls.append(1)
        if len(calls) == 2:
            raise KeyboardInterrupt
        return real(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(pipeline, "persist_decision_once", crash_on_second)
        with pytest.raises(KeyboardInterrupt):
            world.run()
    assert world.decisions() == []
    result = world.run()
    assert (result.accepted, result.rejected) == (1, 1)  # still one top pick


def test_events_after_downtime_expire_but_exits_are_kept(ready):
    ready.open_position(ready.wallet, ready.coin)
    late = ready.event(ready.wallet, ready.asset(), "OPEN", age=3600)
    close = ready.event(ready.wallet, ready.coin, "FULL_CLOSE", age=3600)
    ready.run()
    rejected(ready.decision(late), "TOO_LATE", "EVENT_TOO_OLD")
    assert ready.decision(close).decision_detail["attribution"]["after"] is None


def test_concurrent_consumers_decide_each_event_once(ready):
    for coin in (ready.coin, ready.asset(), ready.asset(), ready.asset()):
        ready.event(ready.wallet, coin, "OPEN")
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(lambda _: ready.run(), range(4)))
    assert sum(r.decided for r in results) == 4
    assert sum(r.accepted for r in results) == 3  # limits hold across consumers
    assert all(not r.failed for r in results)
    assert len(ready.decisions()) == 4


def test_one_failing_entry_does_not_block_others_or_a_later_exit(ready, monkeypatch):
    ready.open_position(ready.wallet, ready.coin)
    bad = ready.event(ready.wallet, ready.coin, "INCREASE", age=3)
    close = ready.event(ready.wallet, ready.coin, "FULL_CLOSE", age=2)
    other = ready.event(ready.wallet, ready.asset(), "OPEN")
    real = pipeline._gather

    def failing(connection, part, **kwargs):
        if part.event.id == bad:
            connection.execute(text("SELECT 1 / 0"))
        return real(connection, part, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(pipeline, "_gather", failing)
        result = ready.run()
    assert [(f[0], f[1]) for f in result.failed] == [(bad, "INCREASE")]
    assert ready.decisions(bad) == []
    assert ready.decision(close).decision_outcome == "ACCEPTED"
    assert ready.decision(other).decision_outcome == "ACCEPTED"
    assert ready.run().decided == 1  # retried: there is nothing left to increase
    rejected(ready.decision(bad), "TOO_LATE", "NO_MAPPED_POSITION",
             "SOURCE_POSITION_CHANGED")


def test_failing_open_in_a_batch_is_isolated(ready, monkeypatch):
    bad = ready.event(ready.wallet, ready.coin, "OPEN")
    good = ready.event(ready.wallet, ready.asset(), "OPEN")
    real = pipeline._gather

    def failing(connection, part, **kwargs):
        if part.event.id == bad:
            connection.execute(text("SELECT 1 / 0"))
        return real(connection, part, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(pipeline, "_gather", failing)
        assert len(ready.run().failed) == 1
    assert ready.decision(good).decision_outcome == "ACCEPTED"
    assert ready.run().decided == 1
    assert ready.decisions(bad)


# --- scope -----------------------------------------------------------------


def test_events_before_the_first_capital_setup_are_never_decided(ready):
    event = ready.event(ready.wallet, ready.coin, "OPEN",
                        created_at=utcnow() - timedelta(days=1))
    assert ready.run().decided == 0
    assert ready.decisions(event) == []


def test_owner_without_capital_or_mapping(world):
    assert world.run().decided == 0
    for options in ({"owner_id": ""}, {"follow_owner": None}):
        with pytest.raises(PipelineNotConfigured):
            world.run(**options)


def test_wallets_of_other_owners_are_ignored(ready, engine, make_asset):  # noqa: F811
    other = World(engine, make_asset)
    try:
        other.capital()
        wallet = other.trader()
        other.event(wallet, other.asset(), "OPEN")
        assert ready.run().decided == 0
        assert other.run().decided == 1
    finally:
        other.purge()


def test_decision_columns_stay_append_only(ready):
    row = ready.open_position(ready.wallet, ready.coin)
    with pytest.raises(DBAPIError):
        ready.execute("UPDATE execution_intents SET decision_detail = NULL "
                      "WHERE execution_intent_id = :i", i=row.execution_intent_id)


# --- worker, configuration and market data ---------------------------------


def test_worker_refuses_without_the_flag_and_settings_refuse_production(world):
    assert make_settings().shadow_decision_engine_enabled is False
    stop = worker.threading.Event()
    with pytest.raises(worker.ConsumerRefused):
        worker.consume(world.engine, make_settings(), stop, once=True)
    production = {
        "environment": "production", "database_ssl_mode": "require",
        "jwt_secret": "x" * 40, "backend_service_token": "y" * 40,
    }
    assert make_settings(**production).shadow_decision_engine_enabled is False
    with pytest.raises(ValidationError, match="SHADOW_DECISION_ENGINE_ENABLED"):
        make_settings(**production, shadow_decision_engine_enabled=True)


def test_worker_runs_one_consumer_at_a_time(ready, monkeypatch):
    settings = make_settings(
        shadow_decision_engine_enabled=True, shadow_primary_owner_id=ready.owner)
    monkeypatch.setattr(worker, "run_once", lambda *_: ready.run())
    event = ready.event(ready.wallet, ready.coin, "OPEN")
    with ready.engine.connect() as holder:
        holder.execute(text("SELECT pg_advisory_lock(:k)"), {"k": worker.LOCK_KEY})
        with pytest.raises(worker.ConsumerRefused):
            worker.consume(ready.engine, settings, worker.threading.Event(), once=True)
        holder.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": worker.LOCK_KEY})
    for _ in range(5):  # an immediate restart is never refused
        worker.consume(ready.engine, settings, worker.threading.Event(), once=True)
    assert ready.decision(event)


def test_worker_pass_uses_the_configured_owner(ready):
    settings = make_settings(
        shadow_decision_engine_enabled=True, shadow_primary_owner_id=ready.owner)
    event = ready.event(ready.wallet, ready.coin, "OPEN")
    assert worker.run_once(
        ready.engine, settings, market_provider=ready.market).decided == 1
    rejected(ready.decision(event), "SIGNAL_UNRELIABLE", "GLOBAL_HEALTH_BLOCKED")


def test_market_snapshot_is_one_public_info_request(monkeypatch):
    requests = []

    def post(body):
        requests.append(body)
        return fixture_meta("SYN", mark="12.5", szDecimals=2)

    monkeypatch.setattr(market_snapshot, "post_info_request", post)
    snapshot = market_snapshot.fetch_market_snapshot()
    assert requests == [{"type": "metaAndAssetCtxs"}]
    assert snapshot.price("SYN") == D("12.5")
    assert snapshot.constraints("SYN").sz_decimals == 2
    assert snapshot.price("xyz:OTHER") is snapshot.constraints("xyz:OTHER") is None


@pytest.mark.parametrize("change", [
    {"markPx": None}, {"markPx": "0"}, {"markPx": "NaN"}, {"markPx": "x"}])
def test_invalid_mark_price_is_no_price(world, change):
    world.prices["SYN"] = MARK
    snapshot = world.market()
    snapshot.entries["SYN"][0]["ctx"].update(change)
    assert snapshot.price("SYN") is None
    world.prices["SYN"] = MARK
    listed = world.market()
    listed.entries["SYN"][0]["meta"]["isDelisted"] = True
    assert listed.price("SYN") is listed.constraints("SYN") is None
    doubled = world.market()
    doubled.entries["SYN"] *= 2
    assert doubled.price("SYN") is None


def test_testnet_mirror_failure_never_stops_shadow(ready, monkeypatch):
    """05:27Z on 2026-12-23: a missing Testnet table crashed the whole worker."""
    settings = make_settings(
        shadow_decision_engine_enabled=True, shadow_primary_owner_id=ready.owner)

    def broken(*_args, **_kwargs):
        raise RuntimeError("relation testnet_reconciliations does not exist")

    monkeypatch.setattr(worker, "mirror_testnet", broken)
    event = ready.event(ready.wallet, ready.coin, "OPEN")
    assert worker.run_once(
        ready.engine, settings, market_provider=ready.market).decided == 1
    assert ready.decision(event)
