"""Day-2 gate: controlled tests for Prompt 3 Sections 64-76 (level 4 evidence).

Each test fills a gap the batch suites leave open; the full map from every
Section 64-76 item to its test is docs/reports/day2-gate-test-map.md.
SHADOW ONLY: prices and health are injected; nothing reaches an exchange.
"""

from __future__ import annotations

import socket
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError

from app.decision.capital import derive
from app.decision.pending import process_pending
from app.decision.pipeline import run_pass
from tests.day2_helpers import capital_config
from tests.day2_pipeline_helpers import World
from tests.test_day2_asset_risk_shadow_gate import (  # noqa: F401 (fixtures)
    engine,
    factory,
    make_asset,
)
from tests.test_day2_shadow_executor import fills, mappings, positions, reconciliations

pytestmark = pytest.mark.integration
D = Decimal


def make_world(engine, make_asset, atc="1000.00", profile="STANDARD"):  # noqa: F811
    world = World(engine, make_asset)
    world.capital(atc, profile=profile)
    world.wallet = world.trader()
    world.coin = world.asset()
    return world


@pytest.fixture
def world(engine, make_asset):  # noqa: F811
    world = make_world(engine, make_asset)
    yield world
    world.purge()


def opened(world, coin=None, wallet=None, **override):
    coin, wallet = coin or world.coin, wallet or world.wallet
    event_id = world.event(wallet, coin, "OPEN")
    world.run()
    if override:
        world.override(event_id, **override)
    else:
        world.expire_timer(event_id)
    world.pending()
    return event_id


def options(world, engine=None):  # noqa: F811
    return {"owner_id": world.owner, "follow_owner": "primary",
            "market_provider": world.market,
            "health_provider": lambda connection, now: world.health}


def all_matched(world):
    return all(check.result == "MATCHED" for check in reconciliations(world))


# --- Sections 64-66: the three capital configurations, end to end -------------


@pytest.mark.parametrize(("atc", "profile", "base", "reserve", "fallback"), [
    ("100.00", "BEST_OPPORTUNITIES_ONLY", "10", "10", "25"),
    ("500.00", "STANDARD", "50", "50", "125"),
    ("1000.00", "STANDARD", "100", "100", "250"),
])
def test_capital_configuration_runs_every_day2_workflow(
        engine, make_asset, atc, profile, base, reserve, fallback):  # noqa: F811
    snapshot = derive(capital_config(atc, "STANDARD_10", 10, profile))
    assert (snapshot.base_unit, snapshot.management_reserve,
            snapshot.fallback_maximum) == (D(base), D(reserve), D(fallback))
    assert snapshot.max_positions == 3
    world = make_world(engine, make_asset, atc, profile)
    try:
        # OPEN at T+60 (Auto Fallback) at the final fallback amount.
        event_id = opened(world)
        assert world.entry_status(event_id) == "EXECUTED_SHADOW"
        [entry_fill] = fills(world)
        assert entry_fill.notional == D(fallback)  # min of every term
        # Already at the 25 % cap: an INCREASE is rejected, exits are mirrored.
        increase = world.event(world.wallet, world.coin, "INCREASE", after=D("1.1"))
        world.run()
        assert world.decision(increase).decision_outcome == "REJECTED"
        for kind in ("REDUCE", "FULL_CLOSE"):
            world.event(world.wallet, world.coin, kind)
            world.run()
        assert positions(world)[0].status == "CLOSED_CONFIRMED"
        # A user override of one Base Unit, then a mirrored INCREASE.
        coin = world.asset()
        second = opened(world, coin=coin, choice="BASE_UNIT")
        assert world.entry_status(second) == "EXECUTED_SHADOW"
        assert fills(world)[-1].notional == D(base)
        world.event(world.wallet, coin, "INCREASE", after=D("2"))  # +100 %: one unit
        world.run()
        assert [f.action for f in fills(world)] == [
            "OPEN", "REDUCE", "FULL_CLOSE", "OPEN", "INCREASE"]
        assert fills(world)[-1].notional == D(base)  # $100: the exchange minimum
        assert all_matched(world)
    finally:
        world.purge()


# --- Section 67: timer matrix gaps --------------------------------------------


@pytest.mark.parametrize("seconds", [10, 59])
def test_user_response_inside_the_timer_executes_once(world, seconds):
    event_id = world.event(world.wallet, world.coin, "OPEN")
    world.run()
    world.expire_timer(event_id, seconds=seconds)  # the user answers at T+s
    world.override(event_id, choice="BASE_UNIT")
    world.pending()
    world.pending()
    assert world.entry_status(event_id) == "EXECUTED_SHADOW"
    assert [f.notional for f in fills(world)] == [D("100")]


def test_database_unavailable_during_the_timer_loses_nothing(world):
    event_id = world.event(world.wallet, world.coin, "OPEN")
    world.run()
    world.expire_timer(event_id)
    broken = create_engine(world.engine.url.set(port=1))
    with pytest.raises(OperationalError):
        process_pending(broken, **options(world))
    broken.dispose()
    assert world.entry_status(event_id) is None  # still pending, durable
    assert fills(world) == []
    world.pending()  # database back
    assert world.entry_status(event_id) == "EXECUTED_SHADOW"
    assert len(fills(world)) == 1


def test_worker_restart_during_the_timer_resolves_once(world):
    event_id = world.event(world.wallet, world.coin, "OPEN")
    world.run()
    world.engine.dispose()  # the process holding the timer is gone
    restarted = create_engine(world.engine.url)
    try:
        process_pending(restarted, **options(world))  # timer still running
        assert world.entry_status(event_id) is None
        world.expire_timer(event_id)
        process_pending(restarted, **options(world))
        process_pending(world.engine, **options(world))  # a second worker
    finally:
        restarted.dispose()
    assert world.entry_status(event_id) == "EXECUTED_SHADOW"
    assert len(fills(world)) == 1 and len(positions(world)) == 1


# --- Section 68: existing position turning RISK_HIGH ---------------------------


def test_position_turning_risk_high_blocks_increase_keeps_exits(world):
    opened(world, choice="BASE_UNIT")
    world.execute("UPDATE asset_registry SET risk_state = 'RISK_HIGH' "
                  "WHERE asset_symbol = :c", c=world.coin)
    increase = world.event(world.wallet, world.coin, "INCREASE", after=D("1.5"))
    world.run()
    assert world.decision(increase).decision_outcome == "REJECTED"
    reduce = world.event(world.wallet, world.coin, "REDUCE")
    world.run()
    close = world.event(world.wallet, world.coin, "FULL_CLOSE")
    world.run()
    assert [world.decision(e).decision_outcome for e in (reduce, close)] == [
        "ACCEPTED", "ACCEPTED"]
    assert positions(world)[0].status == "CLOSED_CONFIRMED"
    assert all_matched(world)


# --- Section 69: post-entry actions never start a timer ------------------------


def test_post_entry_actions_start_no_timer(world):
    opened(world, choice="BASE_UNIT")
    count = world.scalar("SELECT count(*) FROM shadow_pending_entries "
                         "WHERE owner_id = :o", o=world.owner)
    for kind in ("INCREASE", "REDUCE", "FULL_CLOSE"):
        world.event(world.wallet, world.coin, kind,
                    **({"after": D("1.2")} if kind == "INCREASE" else {}))
        world.run()
    assert world.scalar("SELECT count(*) FROM shadow_pending_entries "
                        "WHERE owner_id = :o", o=world.owner) == count
    assert all_matched(world)


# --- Section 70: Alpha, Beta, then Gamma on the other side -----------------------


def test_same_asset_attribution_then_opposite_direction(world):
    alpha, beta, gamma = world.wallet, world.trader(), world.trader()
    opened(world, wallet=alpha, choice="BASE_UNIT")
    opened(world, wallet=beta, choice="BASE_UNIT")
    world.event(alpha, world.coin, "REDUCE")
    world.run()
    world.event(alpha, world.coin, "FULL_CLOSE")
    world.run()
    by_wallet = {m.source_wallet: m for m in mappings(world)}
    assert by_wallet[beta].attribution_notional == D("100")
    assert by_wallet[alpha].mapping_status == "CLOSED"
    assert positions(world)[0].status == "OPEN"  # Beta remains
    short = world.event(gamma, world.coin, "OPEN", side="SHORT")
    world.run()
    row = world.decision(short)
    assert row.reject_reason_code == "DIRECTION_CONFLICT"
    assert "LIVE_INELIGIBLE_DIRECTION_CONFLICT" in row.live_ineligible_reasons
    assert all_matched(world)


# --- Section 71: state recovery ------------------------------------------------


def test_state_recovery_keeps_exits_and_never_replays_entries(world):
    opened(world, choice="BASE_UNIT")
    pending_open = world.event(world.wallet, world.asset(), "OPEN")
    world.run()
    world.health = {}  # the source signal is interrupted
    world.expire_timer(pending_open)
    world.pending()
    assert world.entry_status(pending_open) == "CANCELED_SIGNAL_UNRELIABLE"
    during = world.event(world.wallet, world.asset(), "OPEN")
    world.run()
    assert world.decision(during).decision_outcome == "REJECTED"  # no new risk
    # Recovery: events seen during the outage are old by now.
    missed_increase = world.event(world.wallet, world.coin, "INCREASE",
                                  after=D("1.2"), age=600)
    missed_reduce = world.event(world.wallet, world.coin, "REDUCE", age=600)
    world.health = {"state": "HEALTHY", "new_risk_gate": "OPEN_EVIDENCE_ONLY"}
    world.run()
    world.pending()
    assert world.decision(missed_increase).decision_outcome == "REJECTED"
    assert world.decision(missed_reduce).decision_outcome == "ACCEPTED"
    assert world.entry_status(pending_open) == "CANCELED_SIGNAL_UNRELIABLE"
    assert [f.action for f in fills(world)] == ["OPEN", "REDUCE"]
    assert all_matched(world)


# --- Section 72: backend restart with durable state ------------------------------


def test_restart_with_position_mapping_and_pending_entry(world):
    opened(world, choice="BASE_UNIT")
    pending = world.event(world.wallet, world.asset(), "OPEN")
    world.run()
    before = (positions(world), mappings(world), fills(world))
    world.engine.dispose()
    restarted = create_engine(world.engine.url)
    try:
        run_pass(restarted, **options(world))
        process_pending(restarted, **options(world))
    finally:
        restarted.dispose()
    assert (positions(world), mappings(world), fills(world)) == before
    assert world.entry_status(pending) is None  # timer still running, re-evaluated
    world.expire_timer(pending)
    world.pending()
    assert world.entry_status(pending) == "EXECUTED_SHADOW"
    assert len(positions(world)) == 2 and all_matched(world)


# --- Section 73: PostgreSQL lost during an open lifecycle --------------------------


def test_database_failure_blocks_risk_and_resumes_consistently(world):
    opened(world, choice="BASE_UNIT")
    world.event(world.wallet, world.coin, "INCREASE", after=D("1.2"))
    broken = create_engine(world.engine.url.set(port=1))
    with pytest.raises(OperationalError):
        run_pass(broken, **options(world))
    broken.dispose()
    assert [f.action for f in fills(world)] == ["OPEN"]  # nothing trusted in memory
    world.run()  # database restored: reload, decide, reconcile
    assert [f.action for f in fills(world)] == ["OPEN", "INCREASE"]
    assert all_matched(world)


# --- Section 76: runtime proof of Shadow isolation --------------------------------


def test_full_lifecycle_opens_no_outbound_connection(world, monkeypatch):
    real_connect, attempts = socket.socket.connect, []

    def guarded(self, address):
        host = address[0] if isinstance(address, tuple) else address
        if isinstance(address, tuple) and host not in ("127.0.0.1", "::1", "localhost"):
            attempts.append(address)
            raise ConnectionRefusedError("outbound connection in a Shadow test")
        return real_connect(self, address)

    monkeypatch.setattr(socket.socket, "connect", guarded)
    world.engine.dispose()  # new database connections go through the guard
    opened(world, choice="BASE_UNIT")
    for kind in ("INCREASE", "REDUCE", "FULL_CLOSE"):
        world.event(world.wallet, world.coin, kind,
                    **({"after": D("1.1")} if kind == "INCREASE" else {}))
        world.run()
    assert attempts == []
    assert len(fills(world)) == 4 and positions(world)[0].status == "CLOSED_CONFIRMED"
    with world.engine.connect() as connection:
        labels = connection.execute(text(
            "SELECT DISTINCT label FROM shadow_fills WHERE owner_id = :o"),
            {"o": world.owner}).scalars().all()
        tables = connection.execute(text(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'public' AND (table_name LIKE '%order%' "
            "OR table_name LIKE '%wallet_key%' OR table_name LIKE '%signature%')"
        )).scalars().all()
        testnet_orders = connection.execute(text(
            "SELECT count(*) FROM execution_orders")).scalar_one()
    assert labels == ["SIMULATED"]
    # Prompt 4 batch 1: the Testnet order ledger exists but the Shadow
    # lifecycle never writes it; no signing or key storage exists.
    # The owner's real-money trend trial keeps its own order record.
    assert sorted(tables) == ["execution_orders", "trend_trial_orders"]
    assert testnet_orders == 0
