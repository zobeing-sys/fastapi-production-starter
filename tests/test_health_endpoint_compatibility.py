"""Railway / deployment compatibility of the health endpoints.

- /health (Railway healthcheck path and Docker HEALTHCHECK) and /health/live
  stay DB-independent liveness: they never fail because evidence is missing.
- /health/ready, /health/trading and /service/health never report HEALTHY
  while critical evidence is UNVERIFIED or NOT_AVAILABLE.

Synthetic evidence only. Isolated test database only. NO TRADING.
"""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.routes.health import router as health_router
from app.api.routes.service import router as service_router
from app.core.config import get_settings
from app.db.session import create_engine_from_settings, create_session_factory
from tests.helpers import make_settings

TOKEN = "health-compat-test-token-1234567890"


def build_app(settings) -> tuple[TestClient, object]:
    engine = create_engine_from_settings(settings)
    application = FastAPI()
    application.state.engine = engine
    application.state.session_factory = create_session_factory(engine)
    application.state.settings = settings.model_copy(
        update={"backend_service_token": TOKEN}
    )
    application.include_router(health_router)
    application.include_router(service_router)
    return TestClient(application), engine


@pytest.fixture
def unreachable_client():
    settings = make_settings(
        database_url="postgresql://invalid:invalid@127.0.0.1:1/unreachable",
        backend_service_token=TOKEN,
    )
    client, engine = build_app(settings)
    yield client
    client.close()
    engine.dispose()


@pytest.fixture
def db_health_client(migrated_postgres):
    get_settings.cache_clear()
    settings = migrated_postgres.model_copy(
        update={"backend_service_token": TOKEN}
    )
    client, engine = build_app(settings)
    yield client
    client.close()
    engine.dispose()
    get_settings.cache_clear()


def test_railway_liveness_path_never_depends_on_database(unreachable_client):
    response = unreachable_client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_health_live_never_depends_on_database(unreachable_client):
    response = unreachable_client.get("/health/live")
    assert response.status_code == 200
    assert response.json()["status"] == "live"


def test_ready_is_503_when_database_unreachable(unreachable_client):
    response = unreachable_client.get("/health/ready")
    assert response.status_code == 503
    body = response.json()
    assert body["ready"] is False
    assert body["global_health"] == "UNAVAILABLE"


@pytest.mark.integration
def test_ready_never_reports_ready_with_unverified_evidence(db_health_client):
    response = db_health_client.get("/health/ready")
    body = response.json()
    assert response.status_code == 503
    assert body["ready"] is False
    assert body["global_health"] != "HEALTHY"
    assert body["global_health"] in {
        "WATCH", "DEGRADED", "SAFE_MODE", "REQUIRES_REVIEW",
    }
    critical = body["position_worker_evidence"]["critical_evidence"]
    assert critical["reconciliation"] == "UNVERIFIED"
    assert critical["clock"] == "UNVERIFIED"
    assert critical["source_state"] == "UNVERIFIED"
    assert critical["asset_risk"] == "NOT_AVAILABLE"


@pytest.mark.integration
def test_trading_health_never_fabricates_evidence(db_health_client):
    response = db_health_client.get(
        "/health/trading", headers={"Authorization": f"Bearer {TOKEN}"}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "degraded"
    assert body["trading"] == "disabled"
    assert body["execution_readiness"] == "DISABLED"
    assert body["reconciliation_status"] == "UNVERIFIED"
    assert body["clock_health"] == "UNVERIFIED"
    assert body["source_state_status"] == "UNVERIFIED"
    assert body["asset_risk_service_status"] == "NOT_AVAILABLE"
    assert body["global_health_state"] != "HEALTHY"
    assert "reconciliation" in body["unverified_critical_evidence"]


@pytest.mark.integration
def test_service_health_is_degraded_not_healthy(db_health_client):
    response = db_health_client.get(
        "/service/health", headers={"X-Service-Token": TOKEN}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "degraded"
    assert body["global_health"] != "HEALTHY"
    assert body["trading"] == "disabled"
