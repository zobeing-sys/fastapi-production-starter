"""Prompt 4 blockers B3 and B5: Testnet reconciliation and emergency controls.

On PostgreSQL, with fake Testnet transports: nothing reaches a network.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal as D

import pytest
from sqlalchemy import text

from app.execution import manual_orders, testnet_safety
from app.main import create_app
from app.workers import shadow_decision_worker
from tests.test_day2_asset_risk_shadow_gate import (  # noqa: F401 (fixtures)
    engine,
    factory,
    make_asset,
)
from tests.test_testnet_mirror import (  # noqa: F401 (fixture)
    MIRROR_ENV,
    TraderInfo,
    executed,
    filled,
    info,
    mirror,
    now,
    order_body,
    records,
    world,
)

pytestmark = pytest.mark.integration


def _drop_reconciliations(world):  # noqa: F811
    with world.engine.begin() as db:
        db.execute(text("DELETE FROM testnet_reconciliations "
                        "WHERE account_id = :a"), {"a": world.account})


def _opened(world):  # noqa: F811
    """A mirrored OPEN: one Testnet order the ledger knows about."""
    executed(world)
    assert mirror(world, filled(), info(world)).submitted == 1
    [record] = records(world)
    return record.client_order_id


def _fill(cloid, coin, size, side="B"):
    return {"coin": coin, "sz": size, "side": side, "cloid": cloid,
            "px": "100000", "time": 1}


def _incidents(world):  # noqa: F811
    with world.engine.connect() as db:
        return db.execute(text("""
            SELECT lifecycle_status, severity FROM service_incidents
            WHERE incident_key = 'backend:TESTNET_LEDGER_MISMATCH'
            ORDER BY created_at
        """)).all()


@pytest.fixture(autouse=True)
def _no_open_incident(engine):  # noqa: F811
    with engine.begin() as db:
        db.execute(text("DELETE FROM service_incidents WHERE incident_key = "
                        "'backend:TESTNET_LEDGER_MISMATCH'"))
    yield


# --- reconciliation (B3) ----------------------------------------------------


def test_account_matching_the_ledger_is_a_match(world):  # noqa: F811
    cloid = _opened(world)
    fake = info(world, position="0.00099",
                fills=[_fill(cloid, world.coin, "0.00099")])
    result = testnet_safety.reconcile(world.engine, world.account, now=now(),
                                      transport=fake)
    assert result.status == "MATCH"
    assert result.detail["ledger"] == {world.coin: "0.00099"}


def test_position_fomocopy_did_not_open_is_a_mismatch_and_an_incident(world):  # noqa: F811
    fake = info(world, position="0.5")  # no FomoCopy order at all
    result = testnet_safety.reconcile(world.engine, world.account, now=now(),
                                      transport=fake)
    assert result.status == "MISMATCH"
    assert result.detail["differences"][world.coin] == {
        "account": "0.5", "ledger": "0"}
    assert _incidents(world) == [("OPEN", "HIGH")]


def test_missed_fill_is_a_mismatch(world):  # noqa: F811
    cloid = _opened(world)
    fake = info(world, position="0.00198",  # twice what FomoCopy filled
                fills=[_fill(cloid, world.coin, "0.00099")])
    result = testnet_safety.reconcile(world.engine, world.account, now=now(),
                                      transport=fake)
    assert result.status == "MISMATCH"


def test_fills_of_other_orders_are_not_in_the_ledger(world):  # noqa: F811
    cloid = _opened(world)
    fake = info(world, position="0.00099",
                fills=[_fill(cloid, world.coin, "0.00099"),
                       _fill("0x" + "f" * 32, world.coin, "0.3")])
    result = testnet_safety.reconcile(world.engine, world.account, now=now(),
                                      transport=fake)
    assert result.status == "MATCH"


def test_next_match_resolves_the_incident(world):  # noqa: F811
    testnet_safety.reconcile(world.engine, world.account, now=now(),
                             transport=info(world, position="0.5"))
    testnet_safety.reconcile(world.engine, world.account, now=now(),
                             transport=info(world))
    assert _incidents(world) == [("RESOLVED", "HIGH")]


def test_unreadable_account_is_unverified_never_a_match(world):  # noqa: F811
    fake = info(world, fail=("clearinghouseState",))
    result = testnet_safety.reconcile(world.engine, world.account, now=now(),
                                      transport=fake)
    assert result.status == "UNVERIFIED"
    assert result.reason == "account_state_unavailable"


def test_order_in_flight_makes_a_difference_unverified(world):  # noqa: F811
    cloid = _opened(world)
    with world.engine.begin() as db:
        db.execute(text("UPDATE execution_orders SET status = 'SUBMITTED' "
                        "WHERE client_order_id = :c"), {"c": cloid})
    fake = info(world, position="0.00099")  # fill not listed yet
    result = testnet_safety.reconcile(world.engine, world.account, now=now(),
                                      transport=fake)
    assert result.status == "UNVERIFIED"
    assert result.reason == "orders_in_flight"


def test_sells_reduce_the_ledger(world):  # noqa: F811
    cloid = _opened(world)
    fake = info(world, fills=[_fill(cloid, world.coin, "0.00099"),
                              _fill(cloid, world.coin, "0.00099", side="A")])
    result = testnet_safety.reconcile(world.engine, world.account, now=now(),
                                      transport=fake)
    assert result.status == "MATCH"


# --- new risk gate ----------------------------------------------------------


def test_entry_is_skipped_without_a_current_match(world):  # noqa: F811
    _drop_reconciliations(world)
    executed(world)
    exchange = filled()
    result = mirror(world, exchange, info(world))
    assert result.skipped == 1 and exchange.calls == []
    assert records(world)[-1].reason == "reconciliation_not_current"


def test_entry_is_skipped_after_a_mismatch(world):  # noqa: F811
    testnet_safety.reconcile(world.engine, world.account, now=now(),
                             transport=info(world, position="0.5"))
    executed(world)
    exchange = filled()
    assert mirror(world, exchange, info(world)).skipped == 1
    assert records(world)[-1].reason == "reconciliation_mismatch"
    assert exchange.calls == []


def test_old_match_is_not_current(world):  # noqa: F811
    _drop_reconciliations(world)
    with world.engine.begin() as db:
        db.execute(text("""
            INSERT INTO testnet_reconciliations (account_id, status, checked_at)
            VALUES (:a, 'MATCH', :t)
        """), {"a": world.account,
               "t": now() - testnet_safety.RECONCILIATION_MAX_AGE
               - timedelta(seconds=1)})
    executed(world)
    assert mirror(world, filled(), info(world)).skipped == 1


def test_exits_go_through_without_a_current_match(world):  # noqa: F811
    _opened(world)
    _drop_reconciliations(world)
    world.event(world.wallet, world.coin, "FULL_CLOSE")
    world.run()
    exchange = filled()
    result = mirror(world, exchange, info(world, position="0.00099"))
    assert result.submitted == 1
    assert order_body(exchange)["r"] is True


def test_worker_reconciles_before_mirroring(world):  # noqa: F811
    _drop_reconciliations(world)
    executed(world)
    exchange = filled()
    result = shadow_decision_worker.mirror_testnet(
        world.engine, world.owner, environ=MIRROR_ENV, clock=now,
        info_transport=info(world), exchange_transport=exchange,
        trader_info=TraderInfo(coin=world.coin),
        health_provider=lambda connection, at: world.health)
    assert result.submitted == 1  # the flat account matched the empty ledger
    with world.engine.connect() as db:
        assert db.execute(text(
            "SELECT status FROM testnet_reconciliations WHERE account_id = :a"),
            {"a": world.account}).scalar_one() == "MATCH"


def test_worker_reconciles_at_most_once_a_minute(world):  # noqa: F811
    with world.engine.connect() as db:
        assert not testnet_safety.reconcile_due(db, world.account, now())
        assert testnet_safety.reconcile_due(
            db, world.account, now() + testnet_safety.RECONCILE_EVERY)


@pytest.mark.parametrize("state", ["SAFE_MODE", "REQUIRES_REVIEW", "DEGRADED"])
def test_entry_is_skipped_while_global_health_is_not_healthy(world, state):  # noqa: F811
    executed(world)
    world.health = {"state": state, "new_risk_gate": "BLOCKED"}
    exchange = filled()
    assert mirror(world, exchange, info(world)).skipped == 1
    assert records(world)[-1].reason == f"global_health_{state.lower()}"
    assert exchange.calls == []


def test_exit_goes_through_in_safe_mode(world):  # noqa: F811
    _opened(world)
    world.health = {"state": "SAFE_MODE", "new_risk_gate": "BLOCKED"}
    world.event(world.wallet, world.coin, "FULL_CLOSE")
    world.run()
    exchange = filled()
    assert mirror(world, exchange,
                  info(world, position="0.00099")).submitted == 1
    assert order_body(exchange)["r"] is True


def test_unknown_health_blocks_entries(world):  # noqa: F811
    with world.engine.connect() as db:
        assert testnet_safety.entry_block_reason(
            db, world.account, world.wallet, now(),
            health_provider=lambda connection, at: {}) == "global_health_unknown"


# --- emergency controls (B5) ------------------------------------------------


def test_stop_new_risk_skips_entries(world):  # noqa: F811
    with world.engine.begin() as db:
        testnet_safety.set_stop_new_risk(db, world.account, stopped=True,
                                         actor="test", reason="drill")
    executed(world)
    exchange = filled()
    assert mirror(world, exchange, info(world)).skipped == 1
    assert records(world)[-1].reason == "new_risk_stopped"
    assert exchange.calls == []


def test_stop_new_risk_still_lets_exits_out(world):  # noqa: F811
    _opened(world)
    with world.engine.begin() as db:
        testnet_safety.set_stop_new_risk(db, world.account, stopped=True,
                                         actor="test", reason="drill")
    world.event(world.wallet, world.coin, "FULL_CLOSE")
    world.run()
    exchange = filled()
    assert mirror(world, exchange,
                  info(world, position="0.00099")).submitted == 1


def test_close_all_closes_every_position_and_stops_new_risk(world):  # noqa: F811
    exchange = filled()
    result = testnet_safety.close_all(
        world.engine, world.account, actor="test", clock=now,
        environ=MIRROR_ENV, info_transport=info(world, position="-0.002"),
        exchange_transport=exchange)
    assert result["stop_new_risk"] is True
    [close] = result["closes"]
    assert close["outcome"] == "SUBMITTED"
    body = order_body(exchange)
    assert body["b"] is True and body["r"] is True  # buys back the short
    assert D(body["s"]) == D("0.002")
    assert D(body["p"]) == D("105000")  # 5 % through the mid
    executed(world)
    assert mirror(world, filled(), info(world)).skipped == 1


def test_close_all_is_never_capped_by_the_entry_notional(world):  # noqa: F811
    exchange = filled()
    result = testnet_safety.close_all(
        world.engine, world.account, actor="test", clock=now,
        environ=MIRROR_ENV, info_transport=info(world, position="0.01"),
        exchange_transport=exchange)  # 1 000 USD, ten times the entry cap
    assert result["closes"][0]["outcome"] == "SUBMITTED"


def test_close_all_reports_a_gate_instead_of_failing(world):  # noqa: F811
    off = {k: v for k, v in MIRROR_ENV.items()
           if k != "TESTNET_ORDER_SUBMISSION_ENABLED"}
    result = testnet_safety.close_all(
        world.engine, world.account, actor="test", clock=now, environ=off,
        info_transport=info(world, position="0.01"),
        exchange_transport=filled())
    assert result["closes"][0] == {"asset": world.coin, "size": "0.01",
                                   "outcome": "REFUSED",
                                   "reason": "submission_flag_off"}


def test_close_and_stop_trader_closes_only_that_traders_share(world):  # noqa: F811
    cloid = _opened(world)
    exchange = filled()
    fake = info(world, position="0.005",  # another trader holds the rest
                fills=[_fill(cloid, world.coin, "0.00099")])
    result = testnet_safety.close_and_stop_trader(
        world.engine, world.account, world.wallet, actor="test", clock=now,
        environ=MIRROR_ENV, info_transport=fake, exchange_transport=exchange)
    assert result["trader_stopped"] is True
    assert D(order_body(exchange)["s"]) == D("0.00099")
    assert order_body(exchange)["r"] is True


def test_stopped_trader_entries_are_skipped_and_can_resume(world):  # noqa: F811
    with world.engine.begin() as db:
        testnet_safety.stop_trader(db, world.account, world.wallet, actor="t")
    executed(world)
    assert mirror(world, filled(), info(world)).skipped == 1
    assert records(world)[-1].reason == "trader_stopped"
    with world.engine.begin() as db:
        assert testnet_safety.resume_trader(db, world.account, world.wallet,
                                            actor="t")
        assert testnet_safety.entry_block_reason(
            db, world.account, world.wallet, now(),
            health_provider=lambda connection, at: world.health) is None


def test_emergency_close_allows_only_full_close():
    assert manual_orders.place_emergency_close.__doc__
    with pytest.raises(manual_orders.ManualOrderRefused) as refused:
        manual_orders._place(
            None, manual_orders.ManualOrderRequest(
                account_id=None, asset="BTC", is_buy=True, size=D(1),
                limit_price=D(1), event_type="OPEN"),
            intent=None, source_event_id=None,
            allowed_events=frozenset({"FULL_CLOSE"}),
            clamp_exit_to_position=True, cap_exits=False,
            holder_prefix="emergency", clock=now,
            environ={**MIRROR_ENV}, info_transport=None,
            exchange_transport=None)
    assert refused.value.reason == "event_type_not_allowed"


# --- routes -----------------------------------------------------------------


def test_safety_routes(migrated_postgres, world):  # noqa: F811
    from fastapi.testclient import TestClient

    app = create_app(migrated_postgres)
    token = {"X-Service-Token": migrated_postgres.backend_service_token}
    with TestClient(app) as client:
        app.state.testnet_info_transport = info(world)
        base = f"/service/testnet/accounts/{world.account}"
        assert client.get(f"{base}/safety").status_code == 401
        body = client.get(f"{base}/safety", headers=token).json()
        assert body["reconciliation"]["status"] == "MATCH"
        assert body["stop_new_risk"] is False
        assert client.post(f"{base}/stop-new-risk", headers=token,
                           json={"stopped": True}).json()["stop_new_risk"]
        wallet = {"wallet_address": world.wallet}
        stopped = client.post(f"{base}/traders/close-and-stop", headers=token,
                              json=wallet).json()
        assert stopped["trader_stopped"] is True
        body = client.get(f"{base}/safety", headers=token).json()
        assert body["stop_new_risk"] is True
        assert [t["wallet_address"] for t in body["stopped_traders"]] == [
            world.wallet.lower()]
        assert client.post(f"{base}/traders/resume", headers=token,
                           json=wallet).json()["resumed"] is True
        unknown = "/service/testnet/accounts/" + \
            "00000000-0000-0000-0000-000000000000/safety"
        assert client.get(unknown, headers=token).status_code == 404


# --- evidence (B6) --------------------------------------------------------------


def test_evidence_counts_only_what_happened(world):  # noqa: F811
    from app.execution import testnet_evidence

    _opened(world)
    with world.engine.begin() as db:
        testnet_safety.set_stop_new_risk(db, world.account, stopped=True,
                                         actor="test", reason="drill")
    with world.engine.connect() as db:
        report = testnet_evidence.evidence(db, world.account, now=now())
    assert report["mirrored_fills"] == {"OPEN": {"SUBMITTED": 1}}
    assert report["orders"] == {"OPEN": {"FILLED": 1}}
    assert report["reconciliations"]["MATCH"]["count"] == 1
    assert report["emergency_controls"] == {"TESTNET_STOP_NEW_RISK_ON": 1}
    assert report["actions_with_filled_order"] == ["OPEN"]
    assert report["actions_missing_evidence"] == [
        "INCREASE", "REDUCE", "FULL_CLOSE"]
    assert report["unknown_results"] == {"became_unknown": 0, "still_unknown": 0}


def test_evidence_route(migrated_postgres, world):  # noqa: F811
    from fastapi.testclient import TestClient

    app = create_app(migrated_postgres)
    token = {"X-Service-Token": migrated_postgres.backend_service_token}
    with TestClient(app) as client:
        base = f"/service/testnet/accounts/{world.account}/evidence"
        assert client.get(base).status_code == 401
        body = client.get(base, headers=token).json()
        assert body["environment"] == "TESTNET"
        assert body["actions_missing_evidence"] == [
            "OPEN", "INCREASE", "REDUCE", "FULL_CLOSE"]
