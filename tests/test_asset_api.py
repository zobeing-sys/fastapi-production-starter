"""
FomoCopy 2E - Asset Risk API Tests.

Tests:
- Authentication protection
- Asset listing
- Single asset lookup
- Risk event listing
- Asset-specific risk events
- Read-only API behavior
- No trading execution

NO LIVE TRADING.
NO SIGNING.
NO ORDER EXECUTION.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routes.assets import router
from app.core.dependencies import verify_backend_bearer_token


ASSET_ID = uuid4()
EVENT_ID = uuid4()

NOW = datetime.now(timezone.utc)


class FakeResult:
    def __init__(self, items):
        self.items = items

    def scalars(self):
        return self

    def all(self):
        return self.items

    def scalar_one_or_none(self):
        if not self.items:
            return None
        return self.items[0]


class FakeSession:
    def __init__(self, assets=None, events=None):
        self.assets = assets or []
        self.events = events or []
        self.execute_count = 0
        self.commit_count = 0
        self.flush_count = 0

    def execute(self, statement):
        self.execute_count += 1

        entities = [
            description.get("entity")
            for description in statement.column_descriptions
        ]

        from app.models.asset_registry import AssetRegistry
        from app.models.asset_risk_event import AssetRiskEvent

        if AssetRegistry in entities:
            return FakeResult(self.assets)

        if AssetRiskEvent in entities:
            return FakeResult(self.events)

        raise AssertionError("Unexpected database query")

    def commit(self):
        self.commit_count += 1
        raise AssertionError("API must not commit")

    def flush(self):
        self.flush_count += 1
        raise AssertionError("API must not flush")


class FakeSessionFactory:
    def __init__(self, session):
        self.session = session

    @contextmanager
    def __call__(self):
        yield self.session


def make_asset():
    return SimpleNamespace(
        id=ASSET_ID,
        asset_symbol="BTC",
        market_identifier="BTC",
        market_status="ACTIVE",
        authorization_state="NOT_AUTHORIZED",
        risk_state="RISK_UNKNOWN",
        risk_coverage={
            "status": "RISK_COVERAGE_INCOMPLETE"
        },
        risk_categories=[],
        first_seen_at=NOW,
        last_market_update_at=NOW,
        last_risk_evaluated_at=None,
        risk_recheck_at=None,
        risk_policy_version="v1",
        created_at=NOW,
        updated_at=NOW,
    )


def make_event():
    return SimpleNamespace(
        id=EVENT_ID,
        asset_registry_id=ASSET_ID,
        asset="BTC",
        risk_category="SECURITY_RISK",
        severity="HIGH",
        source="test",
        source_reference="test-reference",
        observed_at=NOW,
        expires_at=None,
        evidence_summary="Test risk evidence",
        previous_risk_state="RISK_UNKNOWN",
        new_risk_state="RISK_BLOCKED",
        review_status="OPEN",
        created_at=NOW,
        updated_at=NOW,
    )


@pytest.fixture
def api_factory():
    clients = []

    def create(
        *,
        authenticated=True,
        assets=None,
        events=None,
    ):
        application = FastAPI()

        application.include_router(router)

        session = FakeSession(
            assets=assets,
            events=events,
        )

        application.state.session_factory = (
            FakeSessionFactory(session)
        )

        if authenticated:
            application.dependency_overrides[
                verify_backend_bearer_token
            ] = lambda: None

        client = TestClient(application)
        clients.append(client)

        return client, session

    yield create

    for client in clients:
        client.close()


def test_asset_api_requires_authentication(api_factory):
    client, session = api_factory(
        authenticated=False,
    )

    response = client.get("/service/assets")

    assert response.status_code in (401, 403)
    assert session.execute_count == 0


def test_list_assets(api_factory):
    client, session = api_factory(
        assets=[make_asset()],
    )

    response = client.get("/service/assets")

    assert response.status_code == 200

    payload = response.json()

    assert payload["count"] == 1
    assert payload["data"][0]["asset_symbol"] == "BTC"
    assert payload["data"][0]["risk_state"] == "RISK_UNKNOWN"

    assert (
        payload["data"][0]["trading_enabled"]
        is False
    )

    assert payload["trading"] == "disabled"
    assert session.commit_count == 0
    assert session.flush_count == 0


def test_get_single_asset(api_factory):
    client, session = api_factory(
        assets=[make_asset()],
    )

    response = client.get(
        f"/service/assets/{ASSET_ID}"
    )

    assert response.status_code == 200

    payload = response.json()

    assert payload["asset"]["id"] == str(ASSET_ID)
    assert payload["asset"]["asset_symbol"] == "BTC"
    assert payload["trading"] == "disabled"

    assert session.commit_count == 0


def test_get_missing_asset(api_factory):
    client, session = api_factory(
        assets=[],
    )

    response = client.get(
        f"/service/assets/{uuid4()}"
    )

    assert response.status_code == 404
    assert session.commit_count == 0


def test_list_risk_events(api_factory):
    client, session = api_factory(
        events=[make_event()],
    )

    response = client.get(
        "/service/assets/risk-events"
    )

    assert response.status_code == 200

    payload = response.json()

    assert payload["count"] == 1

    assert (
        payload["data"][0]["risk_category"]
        == "SECURITY_RISK"
    )

    assert (
        payload["data"][0]["new_risk_state"]
        == "RISK_BLOCKED"
    )

    assert payload["trading"] == "disabled"
    assert session.commit_count == 0


def test_get_asset_risk_events(api_factory):
    client, session = api_factory(
        assets=[make_asset()],
        events=[make_event()],
    )

    response = client.get(
        f"/service/assets/{ASSET_ID}/risk-events"
    )

    assert response.status_code == 200

    payload = response.json()

    assert payload["asset_id"] == str(ASSET_ID)
    assert payload["count"] == 1
    assert payload["trading"] == "disabled"

    assert session.commit_count == 0


def test_asset_api_is_read_only(api_factory):
    client, session = api_factory(
        assets=[make_asset()],
    )

    response = client.post(
        "/service/assets",
        json={
            "asset_symbol": "BTC",
            "trading_enabled": True,
        },
    )

    assert response.status_code == 405

    response = client.delete(
        f"/service/assets/{ASSET_ID}"
    )

    assert response.status_code == 405

    response = client.put(
        f"/service/assets/{ASSET_ID}",
        json={
            "authorization_state": "AUTHORIZED"
        },
    )

    assert response.status_code == 405

    assert session.commit_count == 0
    assert session.flush_count == 0


def test_asset_api_route_registration():
    application = FastAPI()
    application.include_router(router)

    expected = {
        "/service/assets",
        "/service/assets/risk-events",
        "/service/assets/{asset_id}",
        "/service/assets/{asset_id}/risk-events",
    }

    actual = {
        route.path
        for route in application.routes
        if hasattr(route, "path")
    }

    assert expected.issubset(actual)
        route.path
        for route in application.routes
    }

    assert expected.issubset(actual)
