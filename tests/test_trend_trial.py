"""Trend trial: signals, alerts, one-click execution under hard caps."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.core.config import get_settings
from app.db.session import create_engine_from_settings
from app.trend_trial import exchange, service
from app.trend_trial.signer import TrendSigner, recover

OWNER = "owner-trend"
MASTER = "0x" + "aa" * 20
KEY = "0x" + "11" * 32
AGENT = TrendSigner(KEY).address
TOKEN = "t" * 40
SECRET = "s" * 40
ON = {"TREND_TRIAL_MAINNET_ENABLED": "true"}
TABLES = ("trend_trial_orders", "trend_trial_alerts", "trend_trial_signals",
          "trend_trial_settings")


def test_signer_matches_the_official_sdk_vector():
    """Signature computed with hyperliquid-python-sdk 0.24.1
    ``sign_l1_action(wallet, action, None, nonce, None, is_mainnet=True)``."""
    action = {"type": "order", "orders": [{
        "a": 0, "b": False, "p": "49000", "s": "0.0005", "r": False,
        "t": {"limit": {"tif": "Ioc"}}, "c": "0x" + "ab" * 16}],
        "grouping": "na"}
    signature = TrendSigner(KEY).sign(action, 1798185600000)
    assert signature == {
        "r": "0x86322a8fda0af6b9fc19711b80557500d12f8efd18f4ec72afe566afb1422369",
        "s": "0x6b4ced8569fb9ab4a18c13ef39c079206824d5c46db066419368a1b9ad9bed20",
        "v": 27}
    assert recover(action, 1798185600000, signature) == AGENT
    assert "11" * 32 not in repr(TrendSigner(KEY))


class World:
    """Fake Hyperliquid Mainnet: positions move when orders fill."""

    def __init__(self, value="50", positions=None, approved=True,
                 fill=True):
        self.value = Decimal(value)
        self.positions = {"BTC": Decimal(0), "ETH": Decimal(0),
                          **(positions or {})}
        self.approved, self.fill = approved, fill
        self.sent: list[dict] = []

    def info(self, body):
        kind = body["type"]
        if kind == "meta":
            return {"universe": [{"name": "BTC", "szDecimals": 5},
                                 {"name": "ETH", "szDecimals": 4}]}
        if kind == "allMids":
            return {"BTC": "50000", "ETH": "2000"}
        if kind == "extraAgents":
            return [{"address": AGENT, "name": "fomo",
                     "validUntil": 4_000_000_000_000}] if self.approved else []
        if kind == "clearinghouseState":
            return {"marginSummary": {"accountValue": str(self.value)},
                    "assetPositions": [
                        {"position": {"coin": c, "szi": str(s)}}
                        for c, s in self.positions.items() if s != 0]}
        raise AssertionError(kind)

    def send(self, payload):
        self.sent.append(payload)
        action = payload["action"]
        assert recover(action, payload["nonce"], payload["signature"]) == AGENT
        if action["type"] == "updateLeverage":
            return {"status": "ok", "response": {"type": "default"}}
        wire = action["orders"][0]
        if not self.fill:
            return {"status": "ok", "response": {"type": "order", "data": {
                "statuses": [{"error": "Order could not immediately match"}]}}}
        coin = "BTC" if wire["a"] == 0 else "ETH"
        size = Decimal(wire["s"])
        self.positions[coin] += size if wire["b"] else -size
        return {"status": "ok", "response": {"type": "order", "data": {
            "statuses": [{"filled": {"totalSz": wire["s"], "avgPx": wire["p"],
                                     "oid": 1}}]}}}


def run(world, fn, *args, environ=ON, **kw):
    return fn(*args, info=world.info, send=world.send, environ=environ,
              signer_loader=lambda env: TrendSigner(KEY), **kw)


@pytest.fixture
def db(migrated_postgres):
    engine = create_engine_from_settings(migrated_postgres)
    with engine.begin() as c:
        c.execute(text("TRUNCATE " + ", ".join(TABLES) + " CASCADE"))
    yield engine
    engine.dispose()


def enrolled(db, side="SHORT"):
    service.enroll(db, OWNER, MASTER)
    return service.record_signals(db, date(2026, 12, 25),
                                  {"BTC": side, "ETH": side, "SOL": side})


def test_alerts_are_raised_on_first_signal_and_on_changes_only(db):
    first = enrolled(db)
    assert len(first) == 2
    assert service.record_signals(db, date(2026, 12, 26),
                                  {"BTC": "SHORT", "ETH": "SHORT"}) == []
    flip = service.record_signals(db, date(2026, 12, 27),
                                  {"BTC": "LONG", "ETH": "SHORT"})
    with db.connect() as c:
        alerts = c.execute(text(
            "SELECT coin, target_side, previous_side, status FROM "
            "trend_trial_alerts ORDER BY id")).all()
    assert len(flip) == 1
    assert [tuple(a) for a in alerts] == [
        ("BTC", "SHORT", None, "SUPERSEDED"), ("ETH", "SHORT", None, "PENDING"),
        ("BTC", "LONG", "SHORT", "PENDING")]


def test_click_opens_25_usd_at_1x_isolated(db):
    btc, _eth = enrolled(db)
    world = World()
    alert = run(world, service.execute_alert, db, OWNER, btc)
    assert alert["status"] == "EXECUTED"
    lev, opened = world.sent
    assert lev["action"] == {"type": "updateLeverage", "asset": 0,
                             "isCross": False, "leverage": 1}
    wire = opened["action"]["orders"][0]
    assert wire["b"] is False and wire["r"] is False
    assert wire["t"] == {"limit": {"tif": "Ioc"}}
    assert Decimal(wire["s"]) * Decimal(wire["p"]) <= Decimal("27")
    assert world.positions["BTC"] == Decimal("-0.0005")
    # one click, once
    with pytest.raises(service.Refused, match="alert_not_pending"):
        run(world, service.execute_alert, db, OWNER, btc)


def test_flip_closes_reduce_only_then_opens_the_other_side(db):
    enrolled(db)
    (btc,) = service.record_signals(db, date(2026, 12, 27),
                                    {"BTC": "LONG", "ETH": "SHORT"})
    world = World(positions={"BTC": Decimal("-0.0005")})
    alert = run(world, service.execute_alert, db, OWNER, btc)
    assert alert["status"] == "EXECUTED"
    close = world.sent[0]["action"]["orders"][0]
    assert close["r"] is True and close["b"] is True and close["s"] == "0.0005"
    assert world.positions["BTC"] == Decimal("0.0005")


def test_nothing_is_sent_when_disabled_unapproved_or_not_the_owner(db):
    btc, _ = enrolled(db)
    world = World()
    with pytest.raises(service.Refused, match="sending_disabled"):
        run(world, service.execute_alert, db, OWNER, btc, environ={})
    with pytest.raises(service.Refused, match="not_the_trial_owner"):
        run(world, service.execute_alert, db, "someone-else", btc)
    unapproved = World(approved=False)
    alert = run(unapproved, service.execute_alert, db, OWNER, btc)
    assert alert["status"] == "FAILED"
    assert alert["result"]["reason"] == "agent_not_approved"
    assert world.sent == [] and unapproved.sent == []


def test_stop_level_refuses_new_risk_and_pauses(db):
    btc, eth = enrolled(db)
    world = World(value="34")
    alert = run(world, service.execute_alert, db, OWNER, btc)
    assert alert["result"]["reason"] == "stop_level_reached"
    assert world.sent == []
    with db.connect() as c:
        assert service.settings(c)["paused"] is True
    with pytest.raises(service.Refused, match="trial_paused"):
        run(world, service.execute_alert, db, OWNER, eth)


def test_unfilled_order_fails_and_is_recorded(db):
    btc, _ = enrolled(db)
    world = World(fill=False)
    alert = run(world, service.execute_alert, db, OWNER, btc)
    assert alert["status"] == "FAILED"
    with db.connect() as c:
        statuses = c.execute(text(
            "SELECT purpose, status FROM trend_trial_orders ORDER BY id")).all()
    assert [tuple(s) for s in statuses] == [("LEVERAGE", "OK"),
                                            ("OPEN", "REJECTED")]


def test_close_all_only_reduces_and_pauses(db):
    enrolled(db)
    world = World(positions={"BTC": Decimal("-0.0005"),
                             "ETH": Decimal("0.0125")})
    result = run(world, service.close_all, db, OWNER)
    assert result["all_closed"] is True
    assert all(p["action"]["orders"][0]["r"] for p in world.sent)
    assert world.positions == {"BTC": 0, "ETH": 0}
    with db.connect() as c:
        assert service.settings(c)["paused_reason"] == "close_all"


def test_preflight_signs_but_never_sends(db):
    enrolled(db)
    world = World()
    report = service.preflight(db, OWNER, info=world.info, environ={},
                               signer_loader=lambda env: TrendSigner(KEY))
    assert report["sending_enabled"] is False
    assert report["agent_approved"] is True
    assert {p["coin"]: p["signal"] for p in report["plans"]} == {
        "BTC": "SHORT", "ETH": "SHORT"}
    assert all(p["signature_checks"] for p in report["plans"])
    assert all(Decimal(p["open_notional"]) <= 27 for p in report["plans"])
    assert world.sent == []


def test_database_caps_the_opening_notional(db):
    with db.begin() as c, pytest.raises(Exception, match="notional_cap"):
        c.execute(text("""
            INSERT INTO trend_trial_orders (purpose, coin, is_buy, size,
                limit_price, status) VALUES ('OPEN', 'BTC', true, 0.01, 50000,
                'SENDING')"""))


def test_exchange_answers_are_classified_conservatively():
    assert exchange.classify_order("x")["status"] == "UNKNOWN"
    assert exchange.classify_order({"status": "err", "response": "no"})[
        "status"] == "REJECTED"
    assert exchange.classify_simple({"status": "ok"})["status"] == "OK"


# --- routes ------------------------------------------------------------------


@pytest.fixture
def api(db):
    from app.api.routes.trend_trial import router

    application = FastAPI()
    application.state.engine = db
    application.state.settings = get_settings().model_copy(update={
        "backend_service_token": TOKEN, "watchlist_signing_secret": SECRET})
    world = World()
    application.state.trend_trial_info = world.info
    application.state.trend_trial_send = world.send
    application.state.trend_trial_environ = ON
    application.state.trend_trial_signer_loader = lambda env: TrendSigner(KEY)
    application.include_router(router)
    client = TestClient(application)
    client.world = world
    return client


def _post(api, path, body):
    raw = json.dumps(body).encode()
    stamp = str(int(time.time()))
    message = "\n".join(["v2", "POST", path, OWNER, stamp,
                         hashlib.sha256(raw).hexdigest()])
    return api.post(path, content=raw, headers={
        "Authorization": f"Bearer {TOKEN}", "X-Owner-Id": OWNER,
        "X-Owner-Timestamp": stamp, "X-Owner-Signature-Version": "v2",
        "X-Owner-Signature": hmac.new(SECRET.encode(), message.encode(),
                                      hashlib.sha256).hexdigest(),
        "Content-Type": "application/json"})


def _get(api, path, query):
    stamp = str(int(time.time()))
    message = "\n".join(["v1", "GET", f"{path}?{query}", OWNER, stamp])
    return api.get(f"{path}?{query}", headers={
        "Authorization": f"Bearer {TOKEN}", "X-Owner-Id": OWNER,
        "X-Owner-Timestamp": stamp,
        "X-Owner-Signature": hmac.new(SECRET.encode(), message.encode(),
                                      hashlib.sha256).hexdigest()})


def test_route_flow_enroll_status_execute(api, db):
    base = "/service/trend-trial"
    ok = {"owner_id": OWNER, "explicitly_authorized": True}
    assert _post(api, f"{base}/enroll", {**ok, "account_address": MASTER}
                 ).status_code == 200
    service.record_signals(db, date(2026, 12, 25), {"BTC": "SHORT",
                                                     "ETH": "LONG"})
    view = _get(api, base, f"owner_id={OWNER}&live=true").json()
    assert view["account"]["account_value"] == "50"
    assert view["agent_approved"] is True and view["can_withdraw"] is False
    alert_id = view["pending_alerts"][0]["id"]
    refused = _post(api, f"{base}/alerts/{alert_id}/execute",
                    {**ok, "confirm_text": "oui"})
    assert refused.status_code == 422 and api.world.sent == []
    done = _post(api, f"{base}/alerts/{alert_id}/execute",
                 {**ok, "confirm_text": "EXECUTER"})
    assert done.status_code == 200, done.text
    assert done.json()["alert"]["status"] == "EXECUTED"
    unsigned = api.post(f"{base}/close-all", json={**ok,
                                                   "confirm_text": "TOUT FERMER"},
                        headers={"Authorization": f"Bearer {TOKEN}"})
    assert unsigned.status_code in (401, 403)


def test_signal_day_is_the_closed_candle():
    assert service.signal_day(datetime(2026, 12, 26, 0, 5, tzinfo=UTC)) == \
        date(2026, 12, 25)


def test_worker_records_signals_and_never_raises(db):
    from app.workers import trader_discovery_worker as worker

    now = datetime(2026, 12, 26, 0, 20, tzinfo=UTC)
    raised = worker.record_trend_trial_signals(
        db, {"positions": {"BTC": "SHORT", "ETH": "LONG", "SOL": "LONG"}}, now)
    assert len(raised) == 2
    assert worker.record_trend_trial_signals(None, {"positions": {}}, now) is None
