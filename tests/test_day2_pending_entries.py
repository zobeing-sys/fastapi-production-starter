"""B3 Pending Entry and durable 60-second timer on PostgreSQL. Synthetic data.

Prompt 3 Sections 31-40. SHADOW ONLY: prices and health are injected, nothing
reaches a network, an exchange or a signer.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.decision import pending as P
from app.decision import pending_store as S
from app.services.shadow_pending_entries import OverrideRefused
from tests.day2_pipeline_helpers import World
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
    """$1,000 / 10 units: Base Unit $100, Fallback Maximum $250."""
    world.capital()
    world.wallet = world.trader()
    world.coin = world.asset()
    return world


@pytest.fixture
def waiting(ready):
    """One accepted NEW OPEN, waiting on its timer."""
    ready.open_event = ready.event(ready.wallet, ready.coin, "OPEN")
    ready.run()
    assert ready.decision(ready.open_event).decision_outcome == "ACCEPTED"
    assert ready.entry_status(ready.open_event) is None
    return ready


def no_market():
    raise RuntimeError("market data unavailable")


def terminal(world, event):
    return [e for e in world.entry_events(world.entry(event).pending_entry_id)
            if e.status != S.USER_OVERRIDE_RECEIVED]


# --- Sections 31-32: durable entry, server-side timer -----------------------


def test_accepted_open_creates_a_durable_pending_entry(waiting):
    entry = waiting.entry(waiting.open_event)
    decision = waiting.decision(waiting.open_event)
    assert entry.execution_intent_id == decision.execution_intent_id
    assert entry.timer_expires_at - entry.timer_started_at == S.TIMER
    assert entry.timer_started_at == decision.t2_decided_at
    assert (entry.base_unit, entry.fallback_maximum) == (D("100"), D("250"))
    assert entry.reserved_notional == D("100")
    assert (entry.asset_risk_state, entry.signal_status) == ("RISK_NORMAL", "LIVE")
    assert entry.entry_quality == "GOOD" and entry.execution_mode == "SHADOW"
    assert waiting.revalidation(waiting.open_event) is None  # nothing opened


def test_a_running_timer_changes_nothing(waiting):
    for _ in range(3):  # a worker restart or repeated pass
        result = waiting.pending()
        assert (result.executed, result.canceled, result.expired) == (0, 0, 0)
    assert waiting.entry_status(waiting.open_event) is None
    assert waiting.revalidation(waiting.open_event) is None


def test_pending_entry_holds_its_slot_and_capacity(waiting):
    again = waiting.event(waiting.wallet, waiting.coin, "OPEN")
    waiting.run()
    row = waiting.decision(again)
    assert row.decision_outcome == "REJECTED"
    assert "PENDING_ENTRY_EXISTS" in row.decision_detail["reasons"]
    other = waiting.trader()
    coin = waiting.asset()
    event = waiting.event(other, coin, "OPEN")
    waiting.run()
    assert waiting.decision(event).risk_reasons == []  # capacity left for it


# --- Sections 34-35: no response, T+60 revalidation -------------------------


def test_no_response_revalidates_at_t60_with_auto_fallback(waiting):
    waiting.expire_timer(waiting.open_event)
    result = waiting.pending()
    assert (result.executed, result.canceled, result.failed) == (1, 0, [])
    assert waiting.entry_status(waiting.open_event) == S.EXECUTED_SHADOW
    child = waiting.revalidation(waiting.open_event)
    entry = waiting.entry(waiting.open_event)
    assert child.parent_intent_id == entry.execution_intent_id
    assert child.decision_outcome == "ACCEPTED"
    assert child.requested_notional == D("250")  # the Fallback Maximum
    assert child.decision_detail["sizing_source"] == "AUTO_FALLBACK"
    assert child.decision_detail["stage"] == "T60_REVALIDATION"
    assert D(child.sizing["notional"]) == D("250")
    assert child.decision_detail["attribution"]["after"]["direction"] == "LONG"
    assert child.execution_mode == "SHADOW" and child.live_eligible is False
    [event] = terminal(waiting, waiting.open_event)
    assert event.result_intent_id == child.execution_intent_id
    assert event.detail["final_notional"] == child.sizing["notional"]
    # The executed entry is the position: later source changes mirror it.
    reduce = waiting.event(waiting.wallet, waiting.coin, "REDUCE")
    waiting.run()
    assert waiting.decision(reduce).requested_notional == D("125")


def test_revalidation_is_fresh_not_the_initial_decision(waiting):
    waiting.health = {}  # Global Health lost after the entry was accepted
    waiting.expire_timer(waiting.open_event)
    waiting.pending()
    assert waiting.entry_status(waiting.open_event) == S.CANCELED_SIGNAL_UNRELIABLE
    child = waiting.revalidation(waiting.open_event)
    assert child.decision_outcome == "REJECTED"
    assert "GLOBAL_HEALTH_BLOCKED" in child.decision_detail["reasons"]


def test_an_amount_above_an_allowance_is_reduced_never_exceeded(waiting):
    waiting.override(waiting.open_event, choice="CUSTOM", amount="900.00")
    waiting.pending()
    child = waiting.revalidation(waiting.open_event)
    assert child.decision_outcome == "ACCEPTED"
    assert child.requested_notional == D("900")
    assert D(child.sizing["notional"]) == D("250")  # 25% asset exposure limit
    assert "ASSET_EXPOSURE_LIMIT" in child.risk_reasons
    assert child.risk_result == "PASS_WITH_REDUCED_SIZE"


# --- Section 33: user override ---------------------------------------------


def test_custom_amount_executes_now_through_every_check(waiting):
    data = waiting.override(waiting.open_event, choice="CUSTOM", amount="30.00")
    assert data == {"status": "USER_OVERRIDE_RECEIVED",
                    "accepted_amount_requested": "30.00", "final_amount": None}
    waiting.pending()
    child = waiting.revalidation(waiting.open_event)
    assert child.decision_outcome == "ACCEPTED"
    assert child.user_override_amount == D("30")
    assert child.decision_detail["sizing_source"] == "USER_OVERRIDE"
    assert D(child.sizing["notional"]) == D("30")
    assert waiting.scalar(
        "SELECT count(*) FROM audit_events WHERE target = :t AND action IN "
        "('USER_OVERRIDE_RECEIVED', 'USER_OVERRIDE_SIMULATED')",
        t=f"pending_entry:{waiting.entry(waiting.open_event).pending_entry_id}") == 2


def test_override_does_not_bypass_safety(waiting):
    waiting.override(waiting.open_event, choice="PRESET", preset="FALLBACK_MAX")
    waiting.pause(waiting.wallet)
    waiting.pending()
    assert waiting.entry_status(waiting.open_event) == S.CANCELED_RISK
    assert waiting.revalidation(waiting.open_event).decision_outcome == "REJECTED"


def test_override_without_execute_now_waits_for_the_timer(waiting):
    waiting.override(waiting.open_event, choice="PRESET", preset="FALLBACK_MAX",
                     execute_now=False)
    waiting.pending()
    assert waiting.entry_status(waiting.open_event) is None
    waiting.expire_timer(waiting.open_event)
    waiting.pending()
    child = waiting.revalidation(waiting.open_event)
    assert child.decision_detail["sizing_source"] == "USER_OVERRIDE"
    assert child.requested_notional == D("250")


def test_only_one_override_and_only_while_pending(waiting):
    waiting.override(waiting.open_event, execute_now=False)
    with pytest.raises(OverrideRefused) as second:
        waiting.override(waiting.open_event)
    assert second.value.code == "OVERRIDE_ALREADY_RECEIVED"
    waiting.expire_timer(waiting.open_event)
    waiting.pending()
    with pytest.raises(OverrideRefused) as late:
        waiting.override(waiting.open_event)
    assert late.value.code == "ENTRY_NOT_PENDING"


def test_override_after_the_timer_is_refused(waiting):
    waiting.expire_timer(waiting.open_event)
    with pytest.raises(OverrideRefused) as refused:
        waiting.override(waiting.open_event)
    assert (refused.value.status_code, refused.value.code) == (409, "TIMER_EXPIRED")


@pytest.mark.parametrize(("amount", "code"), [
    ("9.99", "AMOUNT_BELOW_EXCHANGE_MINIMUM"),
    ("1000.01", "AMOUNT_ABOVE_AUTHORIZED_CAPITAL"),
])
def test_custom_amount_limits(waiting, amount, code):
    with pytest.raises(OverrideRefused) as refused:
        waiting.override(waiting.open_event, choice="CUSTOM", amount=amount)
    assert (refused.value.status_code, refused.value.code) == (422, code)
    entry_id = waiting.entry(waiting.open_event).pending_entry_id
    assert waiting.entry_events(entry_id) == []


# --- Sections 36-38: changes during the timer -------------------------------


def test_signal_loss_cancels_and_recovery_never_revives(waiting):
    waiting.signal(waiting.wallet, age=900)
    waiting.pending()
    assert waiting.entry_status(waiting.open_event) == S.CANCELED_SIGNAL_UNRELIABLE
    waiting.signal(waiting.wallet, age=0)
    waiting.expire_timer(waiting.open_event)
    for _ in range(2):
        waiting.pending()
    assert len(terminal(waiting, waiting.open_event)) == 1
    assert waiting.revalidation(waiting.open_event) is None  # no fallback


def test_asset_risk_change_cancels(waiting):
    waiting.execute("UPDATE asset_registry SET risk_state = 'RISK_HIGH' "
                    "WHERE asset_symbol = :c", c=waiting.coin)
    waiting.pending()
    assert waiting.entry_status(waiting.open_event) == S.CANCELED_ASSET_RISK_CHANGED


def test_revoked_authorization_cancels(waiting):
    asset_id = waiting.scalar(
        "SELECT id FROM asset_registry WHERE asset_symbol = :c", c=waiting.coin)
    set_authorization(waiting.engine, asset_id, "LIVE_AUTHORIZATION_REVOKED")
    waiting.pending()
    assert waiting.entry_status(waiting.open_event) == S.CANCELED_ASSET_NOT_AUTHORIZED


def test_source_full_close_cancels(waiting):
    waiting.event(waiting.wallet, waiting.coin, "FULL_CLOSE")
    waiting.run()
    waiting.pending()
    assert waiting.entry_status(waiting.open_event) == S.CANCELED_SOURCE_CLOSED


def test_source_direction_change_cancels(waiting):
    waiting.execute(
        "UPDATE trader_position_snapshots SET side = 'SHORT' "
        "WHERE trader_candidate_id = :c AND asset = :a",
        c=waiting.traders[waiting.wallet], a=waiting.coin)
    waiting.pending()
    assert waiting.entry_status(waiting.open_event) == S.CANCELED_SOURCE_CHANGED


def test_entry_deterioration_cancels_too_late(waiting):
    waiting.prices[waiting.coin] = D("101500")  # 150 bps against a LONG
    waiting.pending()
    assert waiting.entry_status(waiting.open_event) == S.CANCELED_TOO_LATE


def test_risk_failure_cancels(waiting):
    waiting.pause(waiting.wallet)
    waiting.pending()
    assert waiting.entry_status(waiting.open_event) == S.CANCELED_RISK
    [event] = terminal(waiting, waiting.open_event)
    assert event.detail["stage"] == "DURING_TIMER"
    assert "NEW_RISK_PAUSED" in event.detail["reasons"]


# --- Section 40 and stale timers ---------------------------------------------


def test_fresh_evaluation_after_cancellation(waiting):
    waiting.pause(waiting.wallet)
    waiting.pending()
    first = waiting.entry(waiting.open_event)
    waiting.pause(waiting.wallet, paused=False)
    event = waiting.event(waiting.wallet, waiting.coin, "OPEN")
    waiting.run()
    second = waiting.entry(event)
    assert second is not None
    assert second.pending_entry_id != first.pending_entry_id
    assert second.execution_intent_id != first.execution_intent_id
    assert waiting.entry_status(waiting.open_event) == S.CANCELED_RISK


def test_an_old_timer_never_executes_late(waiting):
    waiting.expire_timer(waiting.open_event, seconds=60 + 31)
    result = waiting.pending()
    assert result.expired == 1
    assert waiting.entry_status(waiting.open_event) == S.EXPIRED
    assert waiting.revalidation(waiting.open_event) is None


def test_no_market_data_waits_then_expires(waiting):
    waiting.expire_timer(waiting.open_event)
    waiting.pending(market_provider=no_market)
    assert waiting.entry_status(waiting.open_event) is None  # retried
    waiting.expire_timer(waiting.open_event, seconds=31)
    waiting.pending(market_provider=no_market)
    assert waiting.entry_status(waiting.open_event) == S.EXPIRED
    [event] = terminal(waiting, waiting.open_event)
    assert event.detail["reasons"] == [P.MARKET_DATA_UNAVAILABLE]


def test_no_market_data_during_the_timer_cancels_nothing(waiting):
    waiting.signal(waiting.wallet, age=900)
    waiting.pending(market_provider=no_market)
    assert waiting.entry_status(waiting.open_event) is None


# --- restart and concurrency safety ------------------------------------------


def test_concurrent_processors_resolve_an_entry_once(waiting):
    waiting.expire_timer(waiting.open_event)
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(lambda _: waiting.pending(), range(4)))
    assert sum(r.executed for r in results) == 1
    assert all(not r.failed for r in results)
    assert len(terminal(waiting, waiting.open_event)) == 1


def test_entries_are_append_only_and_resolve_once(waiting):
    entry = waiting.entry(waiting.open_event)
    for statement in (
        "UPDATE shadow_pending_entries SET reserved_notional = 1",
        "DELETE FROM shadow_pending_entries",
    ):
        with pytest.raises(DBAPIError):
            waiting.execute(f"{statement} WHERE pending_entry_id = :p",
                            p=entry.pending_entry_id)
    insert = text("""
        INSERT INTO shadow_pending_entry_events (pending_entry_id, owner_id, status)
        VALUES (:p, :o, :s)
    """)
    with waiting.engine.begin() as connection:
        connection.execute(insert, {"p": entry.pending_entry_id, "o": waiting.owner,
                                    "s": S.CANCELED_RISK})
    with pytest.raises(IntegrityError), waiting.engine.begin() as connection:
        connection.execute(insert, {"p": entry.pending_entry_id, "o": waiting.owner,
                                    "s": S.EXPIRED})
    with pytest.raises(IntegrityError), waiting.engine.begin() as connection:
        connection.execute(insert, {"p": entry.pending_entry_id, "o": waiting.owner,
                                    "s": S.EXECUTED_SHADOW})  # needs its result


def test_timer_is_exactly_sixty_seconds_in_the_database(waiting):
    entry = waiting.entry(waiting.open_event)
    with pytest.raises(IntegrityError), waiting.engine.begin() as connection:
        connection.execute(text("""
            INSERT INTO shadow_pending_entries
                (owner_id, execution_intent_id, source_event_id,
                 trader_candidate_id, source_wallet, asset, direction,
                 timer_started_at, timer_expires_at, base_unit, fallback_maximum,
                 reserved_notional, asset_risk_state, asset_risk_evaluated_at,
                 signal_status, risk_result)
            SELECT owner_id, gen_random_uuid(), source_event_id, trader_candidate_id,
                   source_wallet, asset, direction, timer_started_at,
                   timer_started_at + interval '120 seconds', base_unit,
                   fallback_maximum, reserved_notional, asset_risk_state,
                   asset_risk_evaluated_at, signal_status, risk_result
            FROM shadow_pending_entries WHERE pending_entry_id = :p
        """), {"p": entry.pending_entry_id})


def test_cancel_status_priority():
    assert P.cancel_status(["SIGNAL_UNRELIABLE", "ASSET_RISK_HIGH"], "LONG") == (
        S.CANCELED_SIGNAL_UNRELIABLE)
    assert P.cancel_status(["SOURCE_POSITION_CHANGED"], None) == (
        S.CANCELED_SOURCE_CLOSED)
    assert P.cancel_status(["SOURCE_POSITION_CHANGED"], "SHORT") == (
        S.CANCELED_SOURCE_CHANGED)
    assert P.cancel_status(["UNIT_TOO_SMALL_FOR_ASSET"], "LONG") == (
        S.CANCELED_UNIT_TOO_SMALL)
    assert P.cancel_status(["DAILY_LOSS_LIMIT"], "LONG") == S.CANCELED_RISK
