"""Prompt 4 batch 4: manual single Testnet order and order evidence.

The exchange and info transports are always fakes: no test opens a network
connection. The key is the public Hyperliquid SDK test key, never a wallet.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal as D

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.db.session import create_engine_from_settings
from app.execution import manual_orders, orders, testnet_exchange
from app.execution.credentials import TESTNET_AGENT_KEY_ENV
from app.main import create_app

TEST_KEY = "0x0123456789012345678901234567890123456789012345678901234567890123"
TEST_SIGNER = "0x14791697260e4c9a71f18484c9f997b308e59325"
MASTER = "0x" + "a1" * 20
NOW = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)
TESTNET_EXCHANGE_URL = "https://api.hyperliquid-testnet.xyz/exchange"
TESTNET_INFO_URL = "https://api.hyperliquid-testnet.xyz/info"
ENV = {testnet_exchange.SUBMISSION_FLAG_ENV: "true", TESTNET_AGENT_KEY_ENV: TEST_KEY}
TABLES = (
    "execution_orders", "financial_worker_leases", "execution_locks",
    "execution_nonces", "testnet_agent_wallets", "testnet_accounts",
)
META = {"universe": [{"name": "BTC", "szDecimals": 5},
                     {"name": "OLD", "szDecimals": 2, "isDelisted": True},
                     {"name": "ETH", "szDecimals": 4}]}
NO_MATCH = {"error": "Order could not immediately match against any resting "
                     "orders. asset=2"}


def _ok(entry):
    return {"status": "ok", "response": {"type": "order",
                                         "data": {"statuses": [entry]}}}


class FakeInfo:
    def __init__(self, *, meta=META, mids=None, order_status=None, fills=None,
                 positions=None, fail=()):
        self.answers = {"meta": meta, "allMids": mids or {"ETH": "3000.5"},
                        "clearinghouseState": {"assetPositions": [
                            {"type": "oneWay",
                             "position": {"coin": coin, "szi": szi}}
                            for coin, szi in (positions or {}).items()]},
                        "orderStatus": order_status or {"status": "unknownOid"},
                        "userFillsByTime": [] if fills is None else fills}
        self.fail = set(fail)
        self.calls = []

    def __call__(self, url, body):
        self.calls.append((url, body))
        if body["type"] in self.fail:
            raise manual_orders.TestnetInfoError("URLError")
        return self.answers[body["type"]]


class FakeExchange:
    def __init__(self, answer=None, error=None):
        self.answer, self.error, self.calls = answer, error, []

    def __call__(self, url, body):
        self.calls.append((url, body))
        if self.error:
            raise testnet_exchange.ExchangeTransportError(self.error)
        return self.answer


def _clock_evidence(db, when):
    db.execute(text("""
        INSERT INTO critical_evidence_checks
            (evidence_key, status, producer, checked_at, updated_at)
        VALUES ('clock', 'VERIFIED', 'test', :t, :t)
        ON CONFLICT (evidence_key) DO UPDATE SET
            status = 'VERIFIED', checked_at = :t, updated_at = :t
    """), {"t": when})


class World:
    def __init__(self, engine):
        self.engine = engine
        with engine.begin() as db:
            self.account = db.execute(text("""
                INSERT INTO testnet_accounts (owner_id, testnet_master_address)
                VALUES ('owner-1', :m) RETURNING account_id
            """), {"m": MASTER}).scalar_one()
            db.execute(text("""
                INSERT INTO testnet_agent_wallets
                    (account_id, testnet_agent_address, status,
                     last_verification, last_verified_at)
                VALUES (:a, :agent, 'ACTIVE', 'APPROVED', :now)
            """), {"a": self.account, "agent": TEST_SIGNER, "now": NOW})
            _clock_evidence(db, NOW)
            self.enable(True, db)

    def enable(self, on, db=None):
        sql = text("UPDATE execution_environments SET execution_enabled = :on "
                   "WHERE environment = 'TESTNET'")
        if db is not None:
            db.execute(sql, {"on": on})
            return
        with self.engine.begin() as conn:
            conn.execute(sql, {"on": on})

    def request(self, **kwargs):
        args = {"account_id": self.account, "asset": "eth", "is_buy": True,
                "size": D("0.01"), "limit_price": D("2100"),
                "event_type": "OPEN"}
        args.update(kwargs)
        return manual_orders.ManualOrderRequest(**args)

    def place(self, exchange, info=None, *, environ=ENV, clock=NOW, **kwargs):
        return manual_orders.place_manual_order(
            self.engine, self.request(**kwargs), clock=lambda: clock,
            environ=environ, info_transport=info or FakeInfo(),
            exchange_transport=exchange)

    def count(self, table):
        with self.engine.connect() as db:
            return db.execute(text(f"SELECT count(*) FROM {table}")).scalar_one()


@pytest.fixture
def world(migrated_postgres):
    eng = create_engine_from_settings(migrated_postgres)
    with eng.begin() as db:
        db.execute(text(f"TRUNCATE {', '.join(TABLES)} CASCADE"))
    yield World(eng)
    with eng.begin() as db:
        db.execute(text(
            "UPDATE execution_environments SET execution_enabled = false "
            "WHERE environment = 'TESTNET'"))
    eng.dispose()


# --- no database ------------------------------------------------------------


@pytest.mark.parametrize("raw,folded", [
    ("open", "open"), ("filled", "filled"), ("canceled", "canceled"),
    ("rejected", "rejected"), ("unknownOid", "unknownOid"),
    ("marginCanceled", "canceled"), ("reduceOnlyCanceled", "canceled"),
    ("scheduledCancel", "canceled"), ("iocCancelRejected", "rejected"),
    ("minTradeNtlRejected", "rejected"), ("triggered", "triggered"),
    (None, None), (3, None),
])
def test_order_statuses_are_folded_conservatively(raw, folded):
    assert manual_orders.normalise_order_status(raw) == folded


def test_asset_lookup_uses_the_universe_slot_and_refuses_the_rest():
    info = FakeInfo()
    eth = manual_orders.load_asset("eth", transport=info)
    assert (eth.index, eth.name, eth.sz_decimals) == (2, "ETH", 4)
    assert info.calls == [(TESTNET_INFO_URL, {"type": "meta"})]
    for name, reason in (("DOGE", "unknown_asset"), ("old", "asset_delisted")):
        with pytest.raises(manual_orders.ManualOrderRefused, match=reason):
            manual_orders.load_asset(name, transport=info)
    for broken in (FakeInfo(fail={"meta"}), FakeInfo(meta=["x"]),
                   FakeInfo(meta={"universe": [{"name": "ETH"}]})):
        with pytest.raises(manual_orders.ManualOrderRefused,
                           match="market_data_unavailable"):
            manual_orders.load_asset("ETH", transport=broken)


def test_market_snapshot_reads_public_data_only():
    snapshot = manual_orders.market_snapshot("ETH", transport=FakeInfo())
    assert snapshot == {"asset": "ETH", "index": 2, "sz_decimals": 4,
                        "mid": "3000.5"}
    assert manual_orders.market_snapshot(
        "ETH", transport=FakeInfo(fail={"allMids"}))["mid"] is None


# --- manual order on PostgreSQL ---------------------------------------------


def test_unfilled_ioc_is_sent_once_to_testnet_and_leaves_nothing_open(world):
    exchange = FakeExchange(_ok(NO_MATCH))
    row = world.place(exchange)
    assert row["status"] == "REJECTED"
    assert row["exchange_detail"]["reason"] == "order_rejected"
    assert row["event_type"] == "OPEN" and row["asset"] == "ETH"
    [(url, body)] = exchange.calls
    assert url == TESTNET_EXCHANGE_URL
    [wire] = body["action"]["orders"]
    assert wire["a"] == 2 and wire["t"] == {"limit": {"tif": "Ioc"}}
    assert wire["c"] == row["client_order_id"] and wire["r"] is False
    # The lease and the execution lock are given back.
    assert world.count("financial_worker_leases") == 0
    assert world.count("execution_locks") == 0


def test_filled_order_and_reduce_only_close(world):
    filled = FakeExchange(_ok({"filled": {"totalSz": "0.01", "avgPx": "3001",
                                          "oid": 9}}))
    assert world.place(filled)["status"] == "FILLED"
    close = FakeExchange(_ok({"filled": {"totalSz": "0.01", "avgPx": "3000",
                                         "oid": 10}}))
    long_eth = FakeInfo(positions={"ETH": "0.01"})
    row = world.place(close, long_eth, is_buy=False, limit_price=D("2900"),
                      event_type="FULL_CLOSE")
    assert row["status"] == "FILLED" and row["event_type"] == "FULL_CLOSE"
    assert close.calls[0][1]["action"]["orders"][0]["r"] is True
    reads = [body for _, body in long_eth.calls
             if body["type"] == "clearinghouseState"]
    assert reads == [{"type": "clearinghouseState", "user": MASTER}]


@pytest.mark.parametrize("positions,is_buy,size,reason", [
    # The 2026-12-21 Testnet case: a close sent as a BUY on a long.
    ({"ETH": "0.01"}, True, D("0.01"), "side_does_not_reduce_position"),
    ({"ETH": "-0.02"}, False, D("0.01"), "side_does_not_reduce_position"),
    ({}, False, D("0.01"), "no_open_position"),
    ({"BTC": "0.5"}, False, D("0.01"), "no_open_position"),
    ({"ETH": "0.01"}, False, D("0.02"), "size_above_position"),
    ({"ETH": "not-a-number"}, False, D("0.01"), "position_unavailable"),
])
@pytest.mark.parametrize("event", ["FULL_CLOSE", "REDUCE"])
def test_reducing_orders_must_go_against_the_open_position(
        world, positions, is_buy, size, reason, event):
    exchange = FakeExchange(_ok(NO_MATCH))
    with pytest.raises(manual_orders.ManualOrderRefused, match=reason):
        world.place(exchange, FakeInfo(positions=positions), is_buy=is_buy,
                    size=size, limit_price=D("2900"), event_type=event)
    assert exchange.calls == []
    assert world.count("execution_orders") == 0
    assert world.count("financial_worker_leases") == 0


def test_reducing_order_refused_when_the_position_cannot_be_read(world):
    exchange = FakeExchange(_ok(NO_MATCH))
    with pytest.raises(manual_orders.ManualOrderRefused,
                       match="position_unavailable"):
        world.place(exchange, FakeInfo(fail={"clearinghouseState"}),
                    is_buy=False, limit_price=D("2900"),
                    event_type="FULL_CLOSE")
    assert exchange.calls == []


def test_short_is_closed_by_a_buy_and_partly_reduced(world):
    short = FakeInfo(positions={"ETH": "-0.03"})
    exchange = FakeExchange(_ok(NO_MATCH))
    world.place(exchange, short, is_buy=True, size=D("0.01"),
                limit_price=D("3100"), event_type="REDUCE")
    assert len(exchange.calls) == 1


def test_open_orders_do_not_read_the_position(world):
    info = FakeInfo()
    world.place(FakeExchange(_ok(NO_MATCH)), info)
    assert all(body["type"] != "clearinghouseState" for _, body in info.calls)


def test_each_request_is_its_own_intent_and_client_order_id(world):
    first = world.place(FakeExchange(_ok(NO_MATCH)))
    second = world.place(FakeExchange(_ok(NO_MATCH)))
    assert first["client_order_id"] != second["client_order_id"]
    assert world.count("execution_orders") == 2


@pytest.mark.parametrize("change,reason", [
    ({"environ": {TESTNET_AGENT_KEY_ENV: TEST_KEY}}, "submission_flag_off"),
    ({"environ": {testnet_exchange.SUBMISSION_FLAG_ENV: "TRUE",
                  TESTNET_AGENT_KEY_ENV: TEST_KEY}}, "submission_flag_off"),
    ({"environ": {testnet_exchange.SUBMISSION_FLAG_ENV: "true"}},
     "agent_key_missing"),
    ({"environ": {testnet_exchange.SUBMISSION_FLAG_ENV: "true",
                  TESTNET_AGENT_KEY_ENV: "0x1234"}}, "agent_key_invalid"),
    ({"environ": {testnet_exchange.SUBMISSION_FLAG_ENV: "true",
                  TESTNET_AGENT_KEY_ENV: "0x" + "11" * 32}},
     "agent_key_mismatch"),
    ({"event_type": "INCREASE"}, "event_type_not_allowed"),
    ({"event_type": "REVERSAL"}, "event_type_not_allowed"),
    ({"size": D("0.1"), "limit_price": D("3000")}, "notional_above_cap"),
    ({"asset": "DOGE"}, "unknown_asset"),
    ({"size": D("0.00001")}, "order_invalid"),
    ({"limit_price": D("2100.123")}, "order_invalid"),
])
def test_refusals_write_and_send_nothing(world, change, reason):
    exchange = FakeExchange(_ok(NO_MATCH))
    with pytest.raises(manual_orders.ManualOrderRefused, match=reason):
        world.place(exchange, **change)
    assert exchange.calls == []
    assert world.count("execution_orders") == 0
    assert world.count("financial_worker_leases") == 0


def test_operator_switch_and_agent_status_are_required(world):
    exchange = FakeExchange(_ok(NO_MATCH))
    world.enable(False)
    with pytest.raises(manual_orders.ManualOrderRefused,
                       match="testnet_execution_disabled"):
        world.place(exchange)
    world.enable(True)
    with world.engine.begin() as db:
        db.execute(text("UPDATE testnet_agent_wallets SET status = 'EXPIRED'"))
    with pytest.raises(manual_orders.ManualOrderRefused,
                       match="agent_not_approved"):
        world.place(exchange)
    assert exchange.calls == [] and world.count("execution_orders") == 0


def test_a_live_lease_held_elsewhere_blocks_the_request(world):
    with world.engine.begin() as db:
        assert manual_orders.locks.acquire_worker_lease(
            db, account_id=world.account, holder="other-worker", now=NOW,
            ttl=timedelta(minutes=5))
    exchange = FakeExchange(_ok(NO_MATCH))
    with pytest.raises(manual_orders.ManualOrderRefused,
                       match="worker_lease_busy"):
        world.place(exchange)
    assert exchange.calls == []
    with world.engine.connect() as db:
        assert manual_orders.locks.lease_holder(db, world.account, NOW) == \
            "other-worker"


def test_stale_clock_blocks_new_risk_and_releases_the_lease(world):
    exchange = FakeExchange(_ok(NO_MATCH))
    with pytest.raises(manual_orders.ManualOrderRefused, match="clock_"):
        world.place(exchange, clock=NOW + timedelta(hours=1))
    assert exchange.calls == []
    assert world.count("financial_worker_leases") == 0
    with world.engine.connect() as db:
        assert db.execute(text("SELECT status FROM execution_orders")
                          ).scalar_one() == "PREPARED"


# --- unknown results and refresh --------------------------------------------


def _unknown(world):
    row = world.place(FakeExchange(error="TIMEOUT"))
    assert row["status"] == orders.ORDER_STATUS_UNKNOWN
    assert row["unknown_reason"] == "TIMEOUT"
    return row["client_order_id"]


def _refresh(world, cloid, info, clock=NOW):
    return manual_orders.refresh_order(world.engine, cloid,
                                       clock=lambda: clock, transport=info)


def test_unknown_order_confirmed_not_executed_from_public_evidence(world):
    cloid = _unknown(world)
    info = FakeInfo(fills=[{"coin": "BTC", "sz": "1", "cloid": None}])
    view = _refresh(world, cloid, info)
    assert view["status"] == "CONFIRMED_NOT_EXECUTED"
    assert view["resolution_attempt"]["reason"] == "non_execution_confirmed"
    sent = [body for _, body in info.calls]
    assert {"type": "orderStatus", "user": MASTER, "oid": cloid} in sent
    assert all(url == TESTNET_INFO_URL for url, _ in info.calls)


@pytest.mark.parametrize("info,status", [
    (FakeInfo(order_status={"status": "order", "order": {
        "order": {"origSz": "0.01", "sz": "0"}, "status": "filled"}}),
     "FILLED"),
    (FakeInfo(order_status={"status": "order", "order": {
        "order": {"origSz": "0.01", "sz": "0.004"},
        "status": "iocCancelRejected"}}), "PARTIALLY_FILLED"),
    (FakeInfo(order_status={"status": "order", "order": {
        "order": {"origSz": "0.01", "sz": "0.01"}, "status": "marginCanceled"}}),
     "CANCELLED"),
    (FakeInfo(fills=[{"coin": "ETH", "sz": "0.01", "cloid": None}]),
     orders.ORDER_STATUS_UNKNOWN),
    (FakeInfo(fail={"orderStatus"}), orders.ORDER_STATUS_UNKNOWN),
    (FakeInfo(fail={"userFillsByTime"}), orders.ORDER_STATUS_UNKNOWN),
    (FakeInfo(order_status={"status": "order", "order": {
        "order": {"origSz": "0.01", "sz": "0"}, "status": "triggered"}}),
     orders.ORDER_STATUS_UNKNOWN),
])
def test_refresh_applies_only_evidence_it_can_trust(world, info, status):
    cloid = _unknown(world)
    assert _refresh(world, cloid, info)["status"] == status


def test_a_stuck_submission_becomes_unknown_then_is_resolved(world):
    exchange = FakeExchange(_ok(NO_MATCH))
    cloid = world.place(exchange)["client_order_id"]
    with world.engine.begin() as db:  # simulate a crash after the commit
        db.execute(text("""
            UPDATE execution_orders SET status = 'SUBMITTED',
                exchange_oid = NULL, exchange_detail = NULL
            WHERE client_order_id = :c"""), {"c": cloid})
    fresh = _refresh(world, cloid, FakeInfo(), clock=NOW + timedelta(seconds=30))
    assert fresh["status"] == "SUBMITTED" and fresh["resolution_attempt"] is None
    later = _refresh(world, cloid, FakeInfo(), clock=NOW + timedelta(minutes=5))
    assert later["status"] == "CONFIRMED_NOT_EXECUTED"
    assert later["unknown_reason"] == "WORKER_CRASH"


def test_refresh_leaves_final_orders_alone_and_never_sends(world):
    exchange = FakeExchange(_ok(NO_MATCH))
    cloid = world.place(exchange)["client_order_id"]
    info = FakeInfo()
    view = _refresh(world, cloid, info)
    assert view["status"] == "REJECTED" and view["resolution_attempt"] is None
    assert info.calls == [] and len(exchange.calls) == 1
    with pytest.raises(LookupError):
        _refresh(world, "0x" + "0" * 32, info)


# --- routes -----------------------------------------------------------------


@pytest.fixture
def api(migrated_postgres, world, monkeypatch):
    monkeypatch.setenv(testnet_exchange.SUBMISSION_FLAG_ENV, "true")
    monkeypatch.setenv(TESTNET_AGENT_KEY_ENV, TEST_KEY)
    app = create_app(migrated_postgres)
    app.state.testnet_info_transport = FakeInfo()
    app.state.order_transport = FakeExchange(_ok(NO_MATCH))
    with TestClient(app) as client:
        client.headers["X-Service-Token"] = migrated_postgres.backend_service_token
        with world.engine.begin() as db:  # routes use the real reference clock
            _clock_evidence(db, datetime.now(UTC))
        yield app, client, world


def _body(world, **kwargs):
    body = {"account_id": str(world.account), "asset": "ETH", "side": "BUY",
            "size": "0.01", "limit_price": "2100"}
    body.update(kwargs)
    return body


def test_order_routes_require_the_service_token(api):
    _, client, world = api
    bad = {"X-Service-Token": "wrong"}
    assert client.post("/service/testnet/orders", json=_body(world),
                       headers=bad).status_code in (401, 403)
    assert client.get("/service/testnet/orders",
                      headers=bad).status_code in (401, 403)
    assert client.get("/service/testnet/markets/ETH",
                      headers=bad).status_code in (401, 403)


def test_place_list_and_refresh_through_the_routes(api):
    app, client, world = api
    placed = client.post("/service/testnet/orders", json=_body(world))
    assert placed.status_code == 201
    body = placed.json()
    assert body["notice"] == "TESTNET - NO REAL MAINNET FUNDS"
    order = body["order"]
    assert order["status"] == "REJECTED"
    assert order["account_id"] == str(world.account)
    assert "signature" not in str(body) and TEST_KEY[2:] not in str(body)
    assert len(app.state.order_transport.calls) == 1

    listed = client.get("/service/testnet/orders").json()["orders"]
    assert [o["client_order_id"] for o in listed] == [order["client_order_id"]]

    refreshed = client.post(
        f"/service/testnet/orders/{order['client_order_id']}/refresh")
    assert refreshed.status_code == 200
    assert refreshed.json()["order"]["status"] == "REJECTED"
    assert client.post(f"/service/testnet/orders/{'0x' + '0' * 32}/refresh"
                       ).status_code == 404
    assert client.post("/service/testnet/orders/nope/refresh").status_code == 422


def test_route_refusals_name_the_gate(api, monkeypatch):
    app, client, world = api
    monkeypatch.setenv(testnet_exchange.SUBMISSION_FLAG_ENV, "false")
    off = client.post("/service/testnet/orders", json=_body(world))
    assert off.status_code == 409 and off.json()["detail"] == "submission_flag_off"
    monkeypatch.setenv(testnet_exchange.SUBMISSION_FLAG_ENV, "true")
    invalid = client.post("/service/testnet/orders",
                          json=_body(world, limit_price="2100.123"))
    assert invalid.status_code == 422
    for bad in ({"side": "LONG"}, {"size": "-1"}, {"size": "1e3"},
                {"event_type": "INCREASE"}, {"asset": "ETH/USD"}):
        assert client.post("/service/testnet/orders",
                           json=_body(world, **bad)).status_code == 422
    assert app.state.order_transport.calls == []


def test_market_route(api):
    _, client, _ = api
    snapshot = client.get("/service/testnet/markets/eth").json()
    assert snapshot["index"] == 2 and snapshot["mid"] == "3000.5"
    assert client.get("/service/testnet/markets/DOGE").status_code == 404


def test_routes_never_import_the_signer_or_exchange_directly():
    source = (manual_orders.__file__.replace(
        "execution/manual_orders.py", "api/routes/testnet.py"))
    with open(source) as handle:
        code = handle.read()
    for needle in ("testnet_signer", "testnet_exchange", "eth_account",
                   "submit_testnet_order", "reveal_for_signing"):
        assert needle not in code
