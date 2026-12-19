"""Shadow API 3.8: Shadow positions. Synthetic data only. SHADOW ONLY."""

from __future__ import annotations

import re
from decimal import Decimal
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from tests.day2_pipeline_helpers import World
from tests.test_day2_asset_risk_shadow_gate import (  # noqa: F401 (fixtures)
    engine,
    factory,
    make_asset,
)
from tests.test_day2_shadow_api import SECRET, TOKEN, Api

pytestmark = pytest.mark.integration
D = Decimal
POSITIONS = "/shadow/positions"
ISO = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z")
ITEM_KEYS = {
    "position_id", "asset", "direction", "status", "opened_at", "closed_at",
    "gross_notional", "simulated_entry_price", "sizing_source", "mappings", "fills",
    "exit_below_minimum_unverified", "reconciliation", "live_eligible",
    "live_ineligible_reasons",
}
FILL_KEYS = {
    "fill_id", "label", "trader_wallet", "action", "side", "size", "notional",
    "price_status", "reference_price", "simulated_price", "fee", "slippage",
    "slippage_bps", "realized_pnl_gross", "simulated_execution_at",
    "fill_model_version",
}


@pytest.fixture
def lab(migrated_postgres, engine, make_asset):  # noqa: F811
    """One closed position (coin A), then one open position (coin B)."""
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
        api = Api(client, engine, world.owner)
        api.world = world
        api.other = f"b44-{uuid4().hex}"
        yield api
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


def test_open_position_matches_the_contract(lab):
    [item] = data(lab.get(POSITIONS))["items"]
    assert set(item) == ITEM_KEYS
    assert (item["asset"], item["direction"], item["status"]) == (
        lab.world.coin, "LONG", "OPEN")
    assert ISO.fullmatch(item["opened_at"]) and item["closed_at"] is None
    assert item["gross_notional"] == "250.00"
    assert item["sizing_source"] == "AUTO_FALLBACK"
    assert D(item["simulated_entry_price"]) == D("100000")
    [mapping] = item["mappings"]
    assert mapping["trader"] == {
        "wallet": lab.world.wallet, "display_name": "Synthetic"}
    assert (mapping["mapping_status"], mapping["attribution_notional"],
            mapping["deferred_reduction_notional"]) == ("ACTIVE", "250.00", "0.00")
    assert ISO.fullmatch(mapping["last_mirrored_event_at"])
    [fill] = item["fills"]
    assert set(fill) == FILL_KEYS
    assert (fill["label"], fill["action"], fill["side"], fill["price_status"]) == (
        "SIMULATED", "OPEN", "BUY", "KNOWN")
    assert (D(fill["fee"]), D(fill["slippage"]), D(fill["slippage_bps"])) == (
        D("0.1125"), D("0.125"), D("5"))
    assert D(fill["simulated_price"]) > D(fill["reference_price"])
    assert item["reconciliation"]["result"] == "MATCHED"
    assert item["exit_below_minimum_unverified"] is False
    assert item["live_eligible"] is False
    assert item["live_ineligible_reasons"] == ["LIVE_NOT_AUTHORIZED_DAY2"]


def test_closed_position_and_filters(lab):
    [closed] = data(lab.get(f"{POSITIONS}?status=closed"))["items"]
    assert (closed["asset"], closed["status"]) == (lab.world.closed_coin,
                                                   "CLOSED_CONFIRMED")
    assert ISO.fullmatch(closed["closed_at"])
    assert closed["gross_notional"] == "0.00"
    assert closed["simulated_entry_price"] is None
    assert [f["action"] for f in closed["fills"]] == ["OPEN", "FULL_CLOSE"]
    assert closed["mappings"][0]["mapping_status"] == "CLOSED"
    every = data(lab.get(f"{POSITIONS}?status=all&limit=1"))
    assert [i["asset"] for i in every["items"]] == [lab.world.coin]
    rest = data(lab.get(f"{POSITIONS}?status=all&limit=1&cursor="
                        f"{every['next_cursor']}"))
    assert [i["asset"] for i in rest["items"]] == [lab.world.closed_coin]
    assert rest["next_cursor"] is None


def test_detail_and_owner_isolation(lab):
    [item] = data(lab.get(POSITIONS))["items"]
    assert data(lab.get(f"{POSITIONS}/{item['position_id']}")) == item
    error(lab.get(f"{POSITIONS}/{item['position_id']}", owner=lab.other),
          404, "NOT_FOUND")
    error(lab.get(f"{POSITIONS}/{uuid4()}"), 404, "NOT_FOUND")
    error(lab.get(f"{POSITIONS}/not-a-uuid"), 404, "NOT_FOUND")
    assert data(lab.get(POSITIONS, owner=lab.other))["items"] == []


@pytest.mark.parametrize("query", [
    "status=active", "limit=0", "limit=101", "cursor=%%%", "status=open&status=all"])
def test_invalid_query_is_422(lab, query):
    error(lab.get(f"{POSITIONS}?{query}"), 422, "VALIDATION_ERROR")
