"""Prompt 4 lot 5a: Testnet mirror of Shadow fills, on PostgreSQL.

Real Shadow fills come from the Shadow engine (synthetic traders and prices);
the Testnet info and exchange transports are fakes, so nothing reaches a
network. The key is the public Hyperliquid SDK test key, never a wallet.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

import pytest
from sqlalchemy import text

from app.execution import testnet_exchange, testnet_mirror
from app.workers import shadow_decision_worker
from tests.day2_pipeline_helpers import World
from tests.test_day2_asset_risk_shadow_gate import (  # noqa: F401 (fixtures)
    engine,
    factory,
    make_asset,
)
from tests.test_day2_shadow_executor import executed
from tests.test_testnet_manual_orders import (
    ENV,
    MASTER,
    NO_MATCH,
    TABLES,
    TEST_SIGNER,
    FakeExchange,
    FakeInfo,
    _clock_evidence,
    _ok,
)

pytestmark = pytest.mark.integration
MIRROR_ENV = {**ENV, testnet_mirror.MIRROR_FLAG_ENV: "true"}


def now():
    return datetime.now(UTC)


LEVERAGE_OK = {"status": "ok", "response": {"type": "default"}}
TRADER_SETTING = {"type": "isolated", "value": 7}


class MirrorExchange(FakeExchange):
    """Answers ``updateLeverage`` (kept apart in ``leverage_calls``) and
    sends every order to the base fake."""

    def __init__(self, answer=None, error=None, leverage_answer=LEVERAGE_OK,
                 leverage_error=None):
        super().__init__(answer, error)
        self.leverage_answer, self.leverage_error = leverage_answer, leverage_error
        self.leverage_calls = []

    def __call__(self, url, body):
        if body["action"]["type"] == "updateLeverage":
            self.leverage_calls.append(body["action"])
            self.leverage_signature = body["signature"]
            if self.leverage_error:
                raise testnet_exchange.ExchangeTransportError(self.leverage_error)
            return self.leverage_answer
        return super().__call__(url, body)


class TraderInfo:
    """The copied trader's public clearinghouse state (Mainnet stand-in)."""

    def __init__(self, setting=TRADER_SETTING, coin=None, fail=False):
        self.setting, self.coin, self.fail, self.calls = setting, coin, fail, []

    def __call__(self, body):
        self.calls.append(body)
        if self.fail:
            raise RuntimeError("unreachable")
        positions = [] if self.setting is None else [{"type": "oneWay", "position": {
            "coin": self.coin, "szi": "1.5", "leverage": self.setting}}]
        return {"assetPositions": positions}


def filled(size="0.00099", px="100000", **kwargs):
    return MirrorExchange(_ok({"filled": {"totalSz": size, "avgPx": px,
                                          "oid": 7}}), **kwargs)


@pytest.fixture
def world(engine, make_asset):  # noqa: F811
    with engine.begin() as db:
        db.execute(text("TRUNCATE testnet_mirror_records, "
                        f"{', '.join(TABLES)} CASCADE"))
        # Signal states persisted by earlier test modules (an open market
        # feed outage) would block every new Shadow entry.
        db.execute(text("DELETE FROM signal_states"))
    world = World(engine, make_asset)
    world.capital()
    world.wallet = world.trader()
    world.coin = world.asset()
    with engine.begin() as db:
        world.account = db.execute(text("""
            INSERT INTO testnet_accounts (owner_id, testnet_master_address)
            VALUES (:o, :m) RETURNING account_id
        """), {"o": world.owner, "m": MASTER}).scalar_one()
        db.execute(text("""
            INSERT INTO testnet_agent_wallets
                (account_id, testnet_agent_address, status, last_verification,
                 last_verified_at)
            VALUES (:a, :agent, 'ACTIVE', 'APPROVED', now())
        """), {"a": world.account, "agent": TEST_SIGNER})
        _clock_evidence(db, now())
        db.execute(text("UPDATE execution_environments SET execution_enabled "
                        "= true WHERE environment = 'TESTNET'"))
        # A current MATCH: new Testnet risk is allowed (blocker B3).
        db.execute(text("""
            INSERT INTO testnet_reconciliations (account_id, status, checked_at)
            VALUES (:a, 'MATCH', :t)
        """), {"a": world.account, "t": now()})
    yield world
    with engine.begin() as db:
        db.execute(text("UPDATE execution_environments SET execution_enabled "
                        "= false WHERE environment = 'TESTNET'"))
        db.execute(text("TRUNCATE testnet_mirror_records, "
                        f"{', '.join(TABLES)} CASCADE"))
    world.purge()


def info(world, *, position=None, position_setting=TRADER_SETTING,
         max_leverage=50, **kwargs):
    meta = {"universe": [{"name": "BTC", "szDecimals": 5, "maxLeverage": 50},
                         {"name": world.coin, "szDecimals": 5,
                          "maxLeverage": max_leverage}]}
    positions = {world.coin: position} if position is not None else None
    fake = FakeInfo(meta=meta, mids={world.coin: "100000"},
                    positions=positions, **kwargs)
    for entry in fake.answers["clearinghouseState"]["assetPositions"]:
        entry["position"]["leverage"] = position_setting
    return fake


def mirror(world, exchange, info_transport, *, environ=MIRROR_ENV, clock=now,
           trader_info=None):
    return testnet_mirror.mirror_pass(
        world.engine, owner_id=world.owner, clock=clock, environ=environ,
        info_transport=info_transport, exchange_transport=exchange,
        trader_info=trader_info or TraderInfo(coin=world.coin),
        health_provider=lambda connection, at: world.health)


def records(world):
    with world.engine.connect() as db:
        return db.execute(text(
            "SELECT * FROM testnet_mirror_records ORDER BY fill_sequence")).all()


def orders(world):
    with world.engine.connect() as db:
        return db.execute(text(
            "SELECT * FROM execution_orders ORDER BY created_at")).all()


def order_body(exchange):
    [(_, body)] = exchange.calls
    return body["action"]["orders"][0]


# --- off by default ---------------------------------------------------------


def test_mirror_does_nothing_without_its_flag(world):
    executed(world)
    exchange = filled()
    result = mirror(world, exchange, info(world), environ=ENV)
    assert result.stopped_reason == "mirror_flag_off"
    assert exchange.calls == [] and records(world) == []
    assert shadow_decision_worker.mirror_testnet(world.engine, world.owner,
                                                 environ=ENV) is None


def test_mirror_waits_for_every_order_gate(world):
    executed(world)
    exchange = filled()
    off = {k: v for k, v in MIRROR_ENV.items()
           if k != testnet_exchange.SUBMISSION_FLAG_ENV}
    result = mirror(world, exchange, info(world), environ=off)
    assert result.stopped_reason == "submission_flag_off"
    assert exchange.calls == [] and records(world) == []  # kept for later


def test_mirror_needs_an_approved_testnet_account(world):
    executed(world)
    with world.engine.begin() as db:
        db.execute(text("UPDATE testnet_agent_wallets SET status = "
                        "'DEREGISTERED'"))
    result = mirror(world, filled(), info(world))
    assert result.stopped_reason == "no_testnet_account"


# --- entries ----------------------------------------------------------------


def test_shadow_open_becomes_one_capped_ioc_buy(world):
    executed(world)
    exchange = filled()
    result = mirror(world, exchange, info(world))
    assert result.submitted == 1 and result.stopped_reason is None
    body = order_body(exchange)
    # $100 Shadow unit at a 1% IOC limit is cut down to the $100 cap.
    assert body["b"] is True and body["r"] is False
    assert D(body["p"]) == D("101000") and D(body["s"]) == D("0.00099")
    assert body["t"] == {"limit": {"tif": "Ioc"}}
    [record] = records(world)
    assert record.outcome == "SUBMITTED" and record.action == "OPEN"
    assert record.order_status == "FILLED"
    assert record.detail["capped_to_max_notional"] is True
    [order] = orders(world)
    assert order.execution_intent_id == record.execution_intent_id
    assert order.client_order_id == record.client_order_id


def test_a_fill_is_never_sent_twice(world):
    executed(world)
    first = filled()
    mirror(world, first, info(world))
    again = filled()
    result = mirror(world, again, info(world))
    assert result.submitted == 0 and again.calls == []
    assert len(records(world)) == 1 and len(orders(world)) == 1


def test_stale_entry_is_skipped_not_replayed(world):
    executed(world, choice="BASE_UNIT")
    mirror(world, filled(), info(world))
    world.event(world.wallet, world.coin, "INCREASE", after=D("1.5"))
    world.run()
    later = lambda: now() + timedelta(minutes=5)  # noqa: E731
    with world.engine.begin() as db:
        _clock_evidence(db, later())
    exchange = filled()
    result = mirror(world, exchange, info(world), clock=later)
    assert result.skipped == 1 and exchange.calls == []
    assert records(world)[-1].reason == "stale_entry"
    assert records(world)[-1].action == "INCREASE"


def test_fresh_increase_is_mirrored(world):
    executed(world, choice="BASE_UNIT")
    mirror(world, filled(), info(world))
    world.event(world.wallet, world.coin, "INCREASE", after=D("1.5"))
    world.run()
    exchange = filled()
    result = mirror(world, exchange, info(world))
    assert result.submitted == 1
    assert order_body(exchange)["b"] is True
    assert records(world)[-1].action == "INCREASE"


def test_turning_the_mirror_on_ignores_shadow_history(world):
    executed(world)
    later = lambda: now() + timedelta(minutes=5)  # noqa: E731
    exchange = filled()
    result = mirror(world, exchange, info(world), clock=later)
    assert result.submitted == result.skipped == 0 and records(world) == []


def test_unmatched_ioc_is_recorded_as_submitted(world):
    executed(world)
    exchange = MirrorExchange(_ok(NO_MATCH))
    mirror(world, exchange, info(world))
    [record] = records(world)
    assert record.outcome == "SUBMITTED"
    assert record.order_status == "REJECTED"  # as on the manual path


# --- exits ------------------------------------------------------------------


def _open_and_close(world):
    executed(world)
    mirror(world, filled(), info(world))
    world.event(world.wallet, world.coin, "FULL_CLOSE")
    world.run()


def test_shadow_close_sells_the_testnet_position_reduce_only(world):
    _open_and_close(world)
    exchange = filled()
    result = mirror(world, exchange, info(world, position="0.00099"))
    assert result.submitted == 1
    body = order_body(exchange)
    assert body["b"] is False and body["r"] is True
    assert D(body["s"]) == D("0.00099")  # cut down to the open position
    assert D(body["p"]) == D("99000")
    assert records(world)[-1].action == "FULL_CLOSE"


def test_exit_without_position_data_waits_and_blocks_later_fills(world):
    _open_and_close(world)
    exchange = filled()
    result = mirror(world, exchange,
                    info(world, fail=("clearinghouseState",)))
    assert result.stopped_reason == "position_unavailable"
    assert exchange.calls == [] and len(records(world)) == 1  # exit kept
    retry = filled()
    result = mirror(world, retry, info(world, position="0.00099"))
    assert result.submitted == 1 and len(records(world)) == 2


def test_exit_with_no_testnet_position_is_refused_and_recorded(world):
    _open_and_close(world)
    exchange = filled()
    result = mirror(world, exchange, info(world))  # flat on Testnet
    assert result.refused == 1 and exchange.calls == []
    assert records(world)[-1].reason == "no_open_position"


# --- leverage and margin mode (lot 5b) --------------------------------------


def _audits(world, prefix):
    with world.engine.connect() as db:
        return db.execute(text(
            "SELECT action, after_state FROM audit_events WHERE action LIKE :p "
            "ORDER BY id"), {"p": prefix + "%"}).all()


def test_entry_sets_the_traders_leverage_and_margin_mode_first(world):
    from app.execution.testnet_signer import recover_testnet_signer

    executed(world)
    exchange = filled()
    trader = TraderInfo(setting={"type": "cross", "value": 12}, coin=world.coin)
    result = mirror(world, exchange, info(world), trader_info=trader)
    assert result.submitted == 1
    assert trader.calls == [{"type": "clearinghouseState", "user": world.wallet}]
    [action] = exchange.leverage_calls
    assert action == {"type": "updateLeverage", "asset": 1, "isCross": True,
                      "leverage": 12}
    [record] = records(world)
    assert record.detail["leverage"] == 12
    assert record.detail["margin_mode"] == "cross"
    submitted, outcome = _audits(world, "TESTNET_LEVERAGE")[-2:]
    assert submitted.action == "TESTNET_LEVERAGE_SUBMITTED"
    assert outcome.after_state["accepted"] is True
    assert outcome.after_state["margin_mode"] == "cross"
    # The leverage action is signed by the approved agent, like an order.
    assert recover_testnet_signer(action, submitted.after_state["nonce"],
                                  exchange_signature(world, exchange)) == TEST_SIGNER


def exchange_signature(world, exchange):
    return exchange.leverage_signature


def test_isolated_mode_is_kept_isolated(world):
    executed(world)
    exchange = filled()
    mirror(world, exchange, info(world),
           trader_info=TraderInfo(setting={"type": "isolated", "value": 3,
                                           "rawUsd": "-10"}, coin=world.coin))
    [action] = exchange.leverage_calls
    assert action["isCross"] is False and action["leverage"] == 3


def test_unknown_trader_leverage_skips_the_entry_without_a_guess(world):
    executed(world)
    for trader in (TraderInfo(fail=True), TraderInfo(setting=None, coin="x"),
                   TraderInfo(setting={"type": "weird", "value": 3})):
        with world.engine.begin() as db:
            db.execute(text("TRUNCATE testnet_mirror_records"))
        exchange = filled()
        result = mirror(world, exchange, info(world), trader_info=trader)
        assert result.skipped == 1 and result.submitted == 0
        assert exchange.calls == [] and exchange.leverage_calls == []
        assert records(world)[-1].reason == "trader_leverage_unavailable"


def test_setting_above_the_testnet_maximum_is_refused_never_lowered(world):
    executed(world)
    exchange = filled()
    result = mirror(world, exchange, info(world, max_leverage=10),
                    trader_info=TraderInfo(setting={"type": "cross", "value": 20},
                                           coin=world.coin))
    assert result.refused == 1
    assert exchange.calls == [] and exchange.leverage_calls == []
    assert records(world)[-1].reason == "leverage_above_testnet_max"
    assert records(world)[-1].detail["leverage"] == 20


def test_an_open_position_with_another_setting_is_never_overridden(world):
    executed(world, choice="BASE_UNIT")
    mirror(world, filled(), info(world))
    world.event(world.wallet, world.coin, "INCREASE", after=D("1.5"))
    world.run()
    exchange = filled()
    result = mirror(world, exchange,
                    info(world, position="0.00099",
                         position_setting={"type": "cross", "value": 25}))
    assert result.refused == 1
    assert exchange.calls == [] and exchange.leverage_calls == []
    assert records(world)[-1].reason == "leverage_conflict_open_position"


def test_an_open_position_with_the_same_setting_is_increased(world):
    executed(world, choice="BASE_UNIT")
    mirror(world, filled(), info(world))
    world.event(world.wallet, world.coin, "INCREASE", after=D("1.5"))
    world.run()
    exchange = filled()
    result = mirror(world, exchange, info(world, position="0.00099"))
    assert result.submitted == 1 and len(exchange.calls) == 1


def test_a_refused_or_lost_leverage_change_sends_no_order(world):
    executed(world)
    refused = filled(leverage_answer={"status": "err",
                                      "response": "Leverage too high"})
    result = mirror(world, refused, info(world))
    assert result.refused == 1 and refused.calls == []
    assert records(world)[-1].reason == "leverage_update_refused"
    assert orders(world) == []
    assert _audits(world, "TESTNET_LEVERAGE_RESULT")[-1].after_state[
        "accepted"] is False

    with world.engine.begin() as db:
        db.execute(text("TRUNCATE testnet_mirror_records"))
    lost = filled(leverage_error="TIMEOUT")
    result = mirror(world, lost, info(world))
    assert result.refused == 1 and lost.calls == []
    assert records(world)[-1].reason == "leverage_update_unknown"

    # The account lease was released both times: the next entry goes out.
    with world.engine.begin() as db:
        db.execute(text("TRUNCATE testnet_mirror_records"))
    result = mirror(world, filled(), info(world))
    assert result.submitted == 1


def test_exits_never_change_the_setting(world):
    _open_and_close(world)
    exchange = filled()
    trader = TraderInfo(coin=world.coin)
    result = mirror(world, exchange, info(world, position="0.00099"),
                    trader_info=trader)
    assert result.submitted == 1
    assert exchange.leverage_calls == [] and trader.calls == []


def test_leverage_parsing_and_action_shape():
    from app.execution.leverage import (
        LeverageSetting,
        parse_leverage,
        update_leverage_action,
    )

    assert parse_leverage({"leverage": {"type": "cross", "value": 5}}) == \
        LeverageSetting(5, True)
    assert parse_leverage({"leverage": {"type": "isolated", "value": 2,
                                        "rawUsd": "-3"}}) == LeverageSetting(2, False)
    for bad in ({}, {"leverage": None}, {"leverage": {"type": "cross"}},
                {"leverage": {"type": "cross", "value": 0}},
                {"leverage": {"type": "cross", "value": True}},
                {"leverage": {"type": "cross", "value": "5"}}):
        assert parse_leverage(bad) is None
    assert list(update_leverage_action(3, LeverageSetting(4, False))) == [
        "type", "asset", "isCross", "leverage"]


# --- worker wiring ----------------------------------------------------------


def test_worker_runs_the_mirror_when_its_flag_is_on(world):
    executed(world)
    exchange = filled()
    result = shadow_decision_worker.mirror_testnet(
        world.engine, world.owner, environ=MIRROR_ENV, clock=now,
        info_transport=info(world), exchange_transport=exchange,
        trader_info=TraderInfo(coin=world.coin),
        health_provider=lambda connection, at: world.health)
    assert result.submitted == 1


def test_only_the_manual_and_mirror_paths_place_testnet_orders():
    from pathlib import Path

    app = Path(testnet_mirror.__file__).parents[1]
    callers = sorted(p.relative_to(app).as_posix() for p in app.rglob("*.py")
                     if "place_mirror_order(" in p.read_text()
                     and p.name != "manual_orders.py")
    assert callers == ["execution/testnet_mirror.py"]


# --- Shadow worker start-up: capital bootstrap and missing capital ----------


def _settings(owner, capital=""):
    from tests.helpers import make_settings

    return make_settings(shadow_decision_engine_enabled=True,
                         shadow_primary_owner_id=owner,
                         shadow_bootstrap_capital=capital)


def _capitals(engine, owner):  # noqa: F811
    with engine.connect() as db:
        return db.execute(text(
            "SELECT authorized_trading_capital, created_by_actor "
            "FROM capital_configurations WHERE owner_id = :o"),
            {"o": owner}).all()


def _drop_owner(engine, owner):  # noqa: F811
    with engine.begin() as db:
        db.execute(text("SET LOCAL session_replication_role = replica"))
        db.execute(text("DELETE FROM capital_configurations WHERE owner_id = :o"),
                   {"o": owner})


def test_bootstrap_records_the_owner_capital_once(engine):  # noqa: F811
    from uuid import uuid4

    owner = f"boot-{uuid4().hex[:12]}"
    settings = _settings(owner, "500.00")
    try:
        assert shadow_decision_worker.bootstrap_capital(engine, settings)
        assert not shadow_decision_worker.bootstrap_capital(engine, settings)
        [row] = _capitals(engine, owner)
        assert row.authorized_trading_capital == D("500.00")
        assert row.created_by_actor == "operator:SHADOW_BOOTSTRAP_CAPITAL"
    finally:
        _drop_owner(engine, owner)


def test_bootstrap_refuses_an_unapproved_amount(engine):  # noqa: F811
    from uuid import uuid4

    from app.decision.capital import UnapprovedCapitalConfiguration

    owner = f"boot-{uuid4().hex[:12]}"
    with pytest.raises(UnapprovedCapitalConfiguration):
        shadow_decision_worker.bootstrap_capital(engine, _settings(owner, "750.00"))
    assert _capitals(engine, owner) == []


def test_bootstrap_does_nothing_without_an_amount(engine):  # noqa: F811
    assert not shadow_decision_worker.bootstrap_capital(
        engine, _settings("boot-none"))


def test_engine_waits_instead_of_failing_without_capital(engine):  # noqa: F811
    from uuid import uuid4

    settings = _settings(f"boot-{uuid4().hex[:12]}")
    assert shadow_decision_worker.run_once(engine, settings) is None
