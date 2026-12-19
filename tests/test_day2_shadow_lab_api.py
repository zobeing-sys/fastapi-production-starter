"""Shadow API 3.3 (Shadow Lab summary) and 3.9 (performance). Synthetic data only.

Prompt 3 Sections 52, 56, 58 and 61. SHADOW ONLY.
"""

from __future__ import annotations

from decimal import Decimal
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.services.shadow_lab import CachedMarket, health_block, money
from tests.day2_pipeline_helpers import World
from tests.test_day2_asset_risk_shadow_gate import (  # noqa: F401 (fixtures)
    engine,
    factory,
    make_asset,
)
from tests.test_day2_shadow_api import SECRET, TOKEN, Api

pytestmark = pytest.mark.integration
D = Decimal
SUMMARY = "/shadow/lab/summary"
PERFORMANCE = "/shadow/performance"
HEALTHY = {
    "state": "HEALTHY", "new_risk_gate": "OPEN_EVIDENCE_ONLY",
    "database_status": "CONNECTED", "watchdog_status": "CONNECTED",
    "reconciliation_state": "CONSISTENT",
    "critical_evidence": {"market_feed": "VERIFIED", "source_state": "VERIFIED",
                          "asset_risk": "VERIFIED", "clock": "VERIFIED"},
    "critical_evidence_detail": {
        "source_state": {"oldest_success_at": "2026-12-19T06:29:58Z"}},
    "feed_class_status": {},
    "reasons": [],
}
SUMMARY_KEYS = {"capital", "reserve", "health", "opportunities", "positions",
                "performance", "alerts", "live_eligible"}
HEALTH_KEYS = {
    "global_health", "backend", "database", "hyperliquid_websocket", "source_signal",
    "feed_freshness", "watchdog", "asset_risk_service", "clock_health",
    "reconciliation", "new_shadow_risk", "last_good_sync", "reasons",
}
# Three fills of $250 at the mark: fee 0.1125 and slippage 0.125 each.
COSTS = 3 * D("0.2375")


@pytest.fixture
def lab(migrated_postgres, engine, make_asset):  # noqa: F811
    """One closed position at the entry price (coin A), one open (coin B)."""
    world = World(engine, make_asset)
    world.capital()
    world.wallet = world.trader()
    world.closed_coin, world.coin = world.asset(), world.asset()
    for coin in (world.closed_coin, world.coin):
        event_id = world.event(world.wallet, coin, "OPEN")
        world.run()
        world.expire_timer(event_id)
        world.pending()
    world.event(world.wallet, world.closed_coin, "FULL_CLOSE")
    world.run()
    application = create_app(migrated_postgres.model_copy(update={
        "backend_service_token": TOKEN, "watchlist_signing_secret": SECRET,
        "shadow_api_enabled": True, "shadow_primary_owner_id": world.owner}))
    with TestClient(application) as client:
        application.state.shadow_health_provider = lambda connection, now: (
            lab.health)
        application.state.shadow_market_provider = lambda: (
            world.market() if lab.priced else None)
        lab = Api(client, engine, world.owner)
        lab.world, lab.health, lab.priced = world, dict(HEALTHY), True
        lab.app = application
        lab.other = f"b44-{uuid4().hex}"
        yield lab
    application.state.engine.dispose()
    world.purge()


def data(response, status=200):
    assert response.status_code == status, response.text
    body = response.json()
    assert (body["mode"], body["simulated"], body["trading"]) == (
        "SHADOW", True, "disabled")
    return body["data"]


def error(response, status, code):
    assert response.status_code == status, response.text
    assert response.json()["error"]["code"] == code


# --- 3.3 --------------------------------------------------------------------


def test_summary_matches_the_contract(lab):
    summary = data(lab.get(SUMMARY))
    assert set(summary) == SUMMARY_KEYS
    assert summary["live_eligible"] is False
    assert summary["capital"] == data(lab.get("/shadow/capital-configuration"))
    assert set(summary["health"]) == HEALTH_KEYS


def test_reserve_usage_is_the_simulated_costs(lab):
    reserve = data(lab.get(SUMMARY))["reserve"]
    assert reserve["used"] == money(COSTS) == "0.71"
    assert reserve["available"] == money(D("100") - COSTS) == "99.28"
    assert reserve["status"] == "PARTIALLY_USED"


def test_health_comes_from_global_health(lab):
    health = data(lab.get(SUMMARY))["health"]
    assert health == {
        "global_health": "HEALTHY", "backend": "OK", "database": "OK",
        "hyperliquid_websocket": "LIVE", "source_signal": "LIVE",
        "feed_freshness": "UNVERIFIED", "watchdog": "OK",
        "asset_risk_service": "AVAILABLE", "clock_health": "VERIFIED",
        "reconciliation": "CONSISTENT", "new_shadow_risk": "ENABLED",
        "last_good_sync": "2026-12-19T06:29:58Z", "reasons": [],
    }


@pytest.mark.parametrize(("state", "gate", "blocked"), [
    ("SAFE_MODE", "BLOCKED", "BLOCKED_SAFE_MODE"),
    ("UNAVAILABLE", "BLOCKED", "BLOCKED_SAFE_MODE"),
    ("REQUIRES_REVIEW", "BLOCKED", "BLOCKED_RECONCILIATION"),
    ("DEGRADED", "BLOCKED", "BLOCKED_STALE_SIGNAL"),
    ("WATCH", "BLOCKED", "BLOCKED_STALE_SIGNAL"),
])
def test_new_shadow_risk_is_blocked_by_health(lab, state, gate, blocked):
    lab.health = {**HEALTHY, "state": state, "new_risk_gate": gate,
                  "critical_evidence": {"source_state": "STALE"}}
    health = data(lab.get(SUMMARY))["health"]
    assert (health["global_health"], health["new_shadow_risk"]) == (state, blocked)
    assert health["source_signal"] == "STALE"
    assert health["last_good_sync"] is None  # never claimed without evidence


def test_no_capital_is_blocked_by_the_user(lab):
    summary = data(lab.get(SUMMARY, owner=lab.other))
    assert (summary["capital"], summary["reserve"]) == (None, None)
    assert summary["health"]["new_shadow_risk"] == "BLOCKED_USER"
    assert summary["positions"]["open_shadow_positions"] == 0
    assert summary["performance"]["copy_fidelity"] == {
        "state": "INSUFFICIENT_DATA", "value": None}


def test_daily_loss_at_the_limit_blocks_new_risk(lab):
    lab.world.prices[lab.world.coin] = lab.world.prices[lab.world.coin] * D("0.5")
    health = data(lab.get(SUMMARY))["health"]
    # $125 open loss on $250 >= 10 % of $1,000
    assert health["new_shadow_risk"] == "BLOCKED_RISK_LIMIT"


def test_opportunities_of_the_utc_day(lab):
    world = lab.world
    world.pause(world.wallet)
    world.event(world.wallet, world.asset(), "OPEN")
    world.run()
    counts = data(lab.get(SUMMARY))["opportunities"]
    assert counts == {
        "window": "today_utc", "detected": 3, "eligible": 2, "would_copy": 2,
        "rejected": 1, "too_late": 0, "signal_unreliable": 0,
        "asset_risk_blocked": 0, "risk_blocked": 0, "concentration_blocked": 0,
        "unit_too_small": 0,
    }  # the seeded 20-day-old history is outside the day


def test_positions_block(lab):
    positions = data(lab.get(SUMMARY))["positions"]
    assert positions == {
        "open_shadow_positions": 1, "mapped_traders": 1,
        "asset_exposure": [{"asset": lab.world.coin, "direction": "LONG",
                            "gross_notional": "250.00"}],
        "trader_attribution": [{"trader_wallet": lab.world.wallet,
                                "asset": lab.world.coin, "notional": "250.00"}],
    }


def test_performance_block(lab):
    block = data(lab.get(SUMMARY))["performance"]
    assert block == {
        "label": "SIMULATED", "window": "all", "gross_pnl": "0.00",
        "estimated_fees": "0.33", "estimated_slippage": "0.37",
        "net_pnl": "-0.72",  # a loss is never rounded towards zero
        "max_drawdown": "0.71", "unrealized_pnl_status": "KNOWN",
        "copy_fidelity": {"state": "MEASURED", "value": "1"},
    }


def test_missing_prices_are_not_guessed(lab):
    lab.priced = False
    block = data(lab.get(SUMMARY))["performance"]
    assert (block["gross_pnl"], block["net_pnl"]) == (None, None)
    assert block["unrealized_pnl_status"] == "PRICE_UNAVAILABLE"
    assert block["estimated_fees"] == "0.33"


def test_default_providers_fail_closed(lab):
    del lab.app.state.shadow_health_provider
    lab.app.state.shadow_market_provider = CachedMarket(_refused)
    health = data(lab.get(SUMMARY))["health"]
    assert health["global_health"] != "HEALTHY"  # no workers in the test database
    assert health["new_shadow_risk"].startswith("BLOCKED_")


# --- 3.9 --------------------------------------------------------------------


def test_alerts_block(lab):
    alerts = data(lab.get(SUMMARY))["alerts"]
    assert alerts["window"] == "today_utc"
    assert set(alerts["counts"]) == {"critical", "high", "warning", "info"}
    assert alerts["counts"]["info"] == 5  # 2 opens, 2 fallbacks, 1 close
    grouped = {item["alert_code"]: item for item in alerts["items"]}
    assert grouped["SHADOW_OPEN"]["occurrences"] == 2
    assert grouped["SHADOW_FULL_CLOSE"]["severity"] == "INFO"
    assert set(grouped["SHADOW_OPEN"]) == {
        "alert_code", "severity", "occurrences", "first_at", "last_at",
        "latest_subject"}


def test_performance_route(lab):
    report = data(lab.get(PERFORMANCE))
    assert (report["label"], report["window"], report["from"]) == (
        "SIMULATED", "all", None)
    assert report["pnl"]["net_simulated_pnl"] == "-0.72"
    assert report["pnl"]["estimated_fees"] == "0.33"
    assert report["outcomes"]["closed_positions"] == 1
    assert report["outcomes"]["flat"] == 0 and report["outcomes"]["losses"] == 1
    assert report["copy_fidelity"]["label"] == "COPY_FIDELITY_NOT_PROFITABILITY"
    assert "copy_fidelity" not in report["pnl"]  # reported apart from P&L
    assert report["counterfactuals"]["label"] == "HYPOTHETICAL"
    assert report["counterfactuals"]["costs_included"] is False
    assert report["live_eligible"] is False


@pytest.mark.parametrize(("window", "opportunities"), [
    ("today_utc", 2), ("7d", 2), ("30d", 32), ("all", 32)])
def test_performance_windows(lab, window, opportunities):
    report = data(lab.get(f"{PERFORMANCE}?window={window}"))
    assert report["window"] == window
    assert (report["from"] is None) == (window == "all")
    # the World seeds 30 decided OPENs 20 days back
    assert report["opportunities"]["opportunity_count"] == opportunities


@pytest.mark.parametrize("query", ["window=1y", "window=all&window=7d"])
def test_invalid_window(lab, query):
    error(lab.get(f"{PERFORMANCE}?{query}"), 422, "VALIDATION_ERROR")


def test_another_owner_sees_nothing(lab):
    report = data(lab.get(PERFORMANCE, owner=lab.other))
    assert report["pnl"]["estimated_fees"] == "0.00"
    assert report["outcomes"]["closed_positions"] == 0


# --- pure -------------------------------------------------------------------


def _refused():
    raise RuntimeError("refused")


def test_cached_market_never_raises_and_rate_limits():
    calls = []

    def fetch():
        calls.append(1)
        raise RuntimeError("down")

    market = CachedMarket(fetch, ttl=60)
    assert market() is None and market() is None
    assert len(calls) == 1


def test_money_never_flatters():
    assert (money(D("1.239")), money(D("-1.231")), money(None)) == (
        "1.23", "-1.24", None)


def test_health_block_without_evidence_is_blocked():
    health = health_block({}, daily_loss_blocked=False, no_capital=False)
    assert health["global_health"] == "UNAVAILABLE"
    assert health["new_shadow_risk"] == "BLOCKED_SAFE_MODE"
    assert health["database"] == "UNAVAILABLE"
