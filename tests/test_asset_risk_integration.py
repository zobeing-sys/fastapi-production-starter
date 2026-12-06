"""
FomoCopy 2D - Asset Risk PostgreSQL Integration Tests.

Isolated test database only.

NO TRADING.
NO SIGNING.
NO ORDER EXECUTION.
NO FUNDS MOVEMENT.
"""

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import func, select, text

from app.db.session import (
    create_engine_from_settings,
    create_session_factory,
)
from app.models.asset_registry import AssetRegistry
from app.models.asset_risk_event import AssetRiskEvent
from app.services.asset_risk_service import record_risk_warning


@pytest.fixture
def risk_session(migrated_postgres):
    engine = create_engine_from_settings(
        migrated_postgres
    )

    factory = create_session_factory(engine)
    session = factory()

    try:
        yield session
    finally:
        session.rollback()
        session.close()
        engine.dispose()


def create_test_asset(session):
    asset_id = uuid4()
    identifier = f"risk-test-{uuid4().hex}"

    session.execute(
        text(
            """
            INSERT INTO asset_registry (
                id,
                asset_symbol,
                market_identifier,
                market_status,
                authorization_state,
                risk_state,
                risk_coverage,
                risk_categories,
                risk_policy_version
            )
            VALUES (
                :id,
                'BTC',
                :identifier,
                'UNKNOWN',
                'LIVE_ELIGIBLE',
                'RISK_UNKNOWN',
                CAST(:coverage AS JSON),
                CAST(:categories AS JSON),
                '2D-v1'
            )
            """
        ),
        {
            "id": asset_id,
            "identifier": identifier,
            "coverage": (
                '{"status":"RISK_COVERAGE_INCOMPLETE"}'
            ),
            "categories": "[]",
        },
    )

    session.flush()

    asset = session.get(
        AssetRegistry,
        asset_id,
    )

    assert asset is not None

    return asset


@pytest.mark.integration
def test_risk_warning_persists_in_postgresql(
    risk_session,
):
    session = risk_session
    asset = create_test_asset(session)

    observed_at = datetime(
        2026, 12, 6, 8, 0, tzinfo=UTC
    )

    event = record_risk_warning(
        session,
        asset=asset,
        category="LIQUIDITY_RISK",
        severity="HIGH",
        source="integration_test",
        evidence_summary="Test liquidity warning",
        observed_at=observed_at,
        source_reference="test-reference-1",
    )

    session.flush()

    stored = session.execute(
        select(AssetRiskEvent).where(
            AssetRiskEvent.event_fingerprint
            == event.event_fingerprint
        )
    ).scalar_one()

    assert stored.risk_category == "LIQUIDITY_RISK"
    assert stored.severity == "HIGH"
    assert stored.new_risk_state == "RISK_HIGH"

    session.refresh(asset)

    assert asset.risk_state == "RISK_HIGH"


@pytest.mark.integration
def test_duplicate_warning_is_not_inserted(
    risk_session,
):
    session = risk_session
    asset = create_test_asset(session)

    observed_at = datetime(
        2026, 12, 6, 9, 0, tzinfo=UTC
    )

    parameters = {
        "asset": asset,
        "category": "SPREAD_RISK",
        "severity": "WARNING",
        "source": "integration_test",
        "evidence_summary": "Test spread warning",
        "observed_at": observed_at,
        "source_reference": "duplicate-test",
    }

    first = record_risk_warning(
        session,
        **parameters,
    )

    second = record_risk_warning(
        session,
        **parameters,
    )

    session.flush()

    count = session.execute(
        select(func.count())
        .select_from(AssetRiskEvent)
        .where(
            AssetRiskEvent.event_fingerprint
            == first.event_fingerprint
        )
    ).scalar_one()

    assert first.id == second.id
    assert count == 1


@pytest.mark.integration
def test_high_risk_is_not_downgraded(
    risk_session,
):
    session = risk_session
    asset = create_test_asset(session)

    first_time = datetime(
        2026, 12, 6, 10, 0, tzinfo=UTC
    )

    second_time = datetime(
        2026, 12, 6, 10, 1, tzinfo=UTC
    )

    record_risk_warning(
        session,
        asset=asset,
        category="LIQUIDITY_RISK",
        severity="HIGH",
        source="integration_test",
        evidence_summary="High liquidity risk",
        observed_at=first_time,
        source_reference="high-risk-test",
    )

    session.flush()

    assert asset.risk_state == "RISK_HIGH"

    record_risk_warning(
        session,
        asset=asset,
        category="SPREAD_RISK",
        severity="INFO",
        source="integration_test",
        evidence_summary="Informational spread event",
        observed_at=second_time,
        source_reference="info-risk-test",
    )

    session.flush()
    session.refresh(asset)

    assert asset.risk_state == "RISK_HIGH"
    assert "LIQUIDITY_RISK" in asset.risk_categories
    assert "SPREAD_RISK" in asset.risk_categories


@pytest.mark.integration
def test_registration_does_not_authorize_trading(
    risk_session,
):
    session = risk_session
    asset = create_test_asset(session)

    record_risk_warning(
        session,
        asset=asset,
        category="SECURITY_RISK",
        severity="CRITICAL",
        source="integration_test",
        evidence_summary="Critical security warning",
        observed_at=datetime(
            2026, 12, 6, 11, 0, tzinfo=UTC
        ),
        source_reference="critical-test",
    )

    session.flush()
    session.refresh(asset)

    assert asset.risk_state == "RISK_BLOCKED"
    assert asset.authorization_state == "LIVE_ELIGIBLE"
    assert asset.authorization_state != "LIVE_AUTHORIZED"
