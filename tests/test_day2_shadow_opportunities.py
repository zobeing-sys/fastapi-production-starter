"""Shadow API 3.7: the Opportunities ledger. Synthetic data only. SHADOW ONLY."""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from decimal import Decimal
from urllib.parse import quote
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.services.shadow_opportunities import (
    InvalidOpportunityQuery,
    encode_cursor,
    parse_query,
)
from tests.day2_pipeline_helpers import World, utcnow
from tests.test_day2_asset_risk_shadow_gate import (  # noqa: F401 (fixtures)
    engine,
    factory,
    make_asset,
)
from tests.test_day2_shadow_api import SECRET, TOKEN, Api

OPPORTUNITIES = "/shadow/opportunities"
MONEY = re.compile(r"[0-9]+\.[0-9]{2}")


@pytest.fixture
def ledger(migrated_postgres, engine, make_asset):  # noqa: F811
    """Four decided OPENs: three accepted and one over the position limit."""
    world = World(engine, make_asset)
    world.capital()
    wallet = world.trader()
    application = create_app(migrated_postgres.model_copy(update={
        "backend_service_token": TOKEN, "watchlist_signing_secret": SECRET,
        "shadow_api_enabled": True, "shadow_primary_owner_id": world.owner}))
    with TestClient(application) as client:
        api = Api(client, engine, world.owner)
        api.world, api.wallet = world, wallet
        api.coins = [world.asset() for _ in range(4)]
        api.events = [world.event(wallet, c, "OPEN") for c in api.coins]
        world.run()
        # Exits belong to the decision history, not to the opportunity ledger.
        world.event(wallet, api.coins[0], "FULL_CLOSE", age=0)
        world.run()
        # Synthetic history from the helper is older than one day.
        api.recent = "from=" + quote((utcnow() - timedelta(days=1)).isoformat())
        yield api
    application.state.engine.dispose()
    world.purge()


def data(response):
    assert response.status_code == 200, response.text
    return response.json()["data"]


@pytest.mark.integration
def test_item_matches_the_base44_contract(ledger):
    response = ledger.get(f"{OPPORTUNITIES}?{ledger.recent}")
    body = response.json()
    assert (body["mode"], body["simulated"], body["trading"], body["contract"]) == (
        "SHADOW", True, "disabled", 1)
    assert len(body["data"]["items"]) == 4
    assert body["data"]["next_cursor"] is None
    for item in body["data"]["items"]:
        assert set(item) == {
            "execution_intent_id", "decision_timestamp", "trader", "asset",
            "direction", "outcome", "reject_reason_code", "sizing",
            "decision_engine_version", "risk_policy_version",
            "asset_risk_policy_version", "capital_policy_version",
            "source_normalization_version", "live_eligible",
            "live_ineligible_reasons"}
        assert item["trader"] == {
            "wallet": ledger.wallet, "display_name": "Synthetic"}
        assert item["asset"] in ledger.coins
        assert item["direction"] == "LONG"
        assert datetime.fromisoformat(item["decision_timestamp"]).tzinfo
        assert item["live_eligible"] is False
        assert item["decision_engine_version"].endswith("-provisional")
        sizing = item["sizing"]
        assert MONEY.fullmatch(sizing["target_notional"])
        assert MONEY.fullmatch(sizing["final_notional"])
        if item["outcome"] == "ACCEPTED":
            assert item["reject_reason_code"] is None
            assert sizing["rounding"]["szDecimals"] == 5
            assert Decimal(sizing["final_notional"]) <= Decimal(
                sizing["target_notional"])
        else:
            assert item["reject_reason_code"] == "RISK_BLOCKED"
            assert sizing["final_notional"] == "0.00"


@pytest.mark.integration
def test_no_scores_or_predictions_are_exposed(ledger):
    text = ledger.get(f"{OPPORTUNITIES}?{ledger.recent}").text.lower()
    for word in ("score", "copyability", "copy_quality", "probab", "predict",
                 "confidence", "rank", "expected"):
        assert word not in text


@pytest.mark.integration
def test_filters_and_pages(ledger):
    recent = ledger.recent
    accepted = data(ledger.get(f"{OPPORTUNITIES}?{recent}&outcome=ACCEPTED"))["items"]
    assert len(accepted) == 3
    blocked = data(ledger.get(
        f"{OPPORTUNITIES}?{recent}&outcome=REJECTED&reason=RISK_BLOCKED"))["items"]
    assert len(blocked) == 1
    none = f"{OPPORTUNITIES}?{recent}&reason=TOO_LATE&outcome=&cursor="
    assert data(ledger.get(none)) == {"items": [], "next_cursor": None}
    later = quote((utcnow() + timedelta(hours=1)).isoformat())
    assert data(ledger.get(f"{OPPORTUNITIES}?from={later}"))["items"] == []
    assert len(data(ledger.get(f"{OPPORTUNITIES}?{recent}&to={later}"))["items"]) == 4

    everything = [i["execution_intent_id"] for i in data(
        ledger.get(f"{OPPORTUNITIES}?{recent}"))["items"]]
    seen, cursor = [], ""
    while cursor is not None:
        page = data(ledger.get(f"{OPPORTUNITIES}?{recent}&limit=3&cursor={cursor}"))
        seen += [i["execution_intent_id"] for i in page["items"]]
        cursor = page["next_cursor"]
    assert seen == everything
    assert len(data(ledger.get(OPPORTUNITIES))["items"]) == 20  # default page


@pytest.mark.integration
def test_time_range_is_half_open(ledger):
    row = ledger.world.decisions()[0]
    at = row.t2_decided_at
    start, end = quote(at.isoformat()), quote(
        (at + timedelta(microseconds=1)).isoformat())
    assert data(ledger.get(f"{OPPORTUNITIES}?from={start}&to={end}"))["items"]
    before = quote((at - timedelta(seconds=1)).isoformat())
    items = data(ledger.get(f"{OPPORTUNITIES}?from={before}&to={start}"))["items"]
    assert items == []


@pytest.mark.integration
def test_owner_isolation_and_authentication(ledger):
    assert data(ledger.get(OPPORTUNITIES, owner=f"b44-{uuid4().hex}")) == {
        "items": [], "next_cursor": None}
    assert ledger.client.get(OPPORTUNITIES).status_code == 401
    response = ledger.client.get(
        OPPORTUNITIES, headers={"Authorization": f"Bearer {TOKEN}"})
    assert response.status_code == 403
    # The query string is part of the signature.
    signed = ledger.get(OPPORTUNITIES).request.headers
    tampered = ledger.client.get(f"{OPPORTUNITIES}?limit=1", headers=signed)
    assert tampered.json()["error"]["code"] == "INVALID_OWNER_SIGNATURE"


@pytest.mark.integration
@pytest.mark.parametrize("query", [
    "outcome=accepted", "outcome=PENDING", "reason=NOT_A_CODE", "limit=0",
    "limit=101", "limit=-1", "limit=1.5", "from=yesterday",
    "from=2026-12-15T00:00:00", "from=2026-12-15T00:00:00Z&to=2026-12-15T00:00:00Z",
    "cursor=abc", "cursor=djI6MQ", "cursor=%C3%A9", "limit=1&limit=2",
])
def test_invalid_queries_are_refused(ledger, query):
    response = ledger.get(f"{OPPORTUNITIES}?{query}")
    assert response.status_code == 422
    body = response.json()
    assert (body["mode"], body["error"]["code"]) == ("SHADOW", "VALIDATION_ERROR")


def test_cursor_round_trip_and_defaults():
    assert parse_query([("cursor", encode_cursor(42))]).before_sequence == 42
    query = parse_query([("outcome", ""), ("unknown", "x")])
    assert (query.outcome, query.limit, query.before_sequence) == (None, 20, None)
    with pytest.raises(InvalidOpportunityQuery):
        parse_query([("cursor", encode_cursor(10**19))])


@pytest.mark.integration
def test_route_is_absent_unless_enabled(migrated_postgres):
    with TestClient(create_app(migrated_postgres)) as client:
        assert client.get(OPPORTUNITIES).status_code == 404
