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


# ==================================================
# DAY-1 REMEDIATION: INFO NEVER PROMOTES RISK,
# RISK_NORMAL ONLY VIA VERIFIED COMPLETE COVERAGE
# ==================================================

import threading  # noqa: E402
from datetime import timedelta  # noqa: E402

from app.services import asset_risk_market_evidence as market  # noqa: E402
from app.services.asset_registry_service import (  # noqa: E402
    get_mainnet_eligibility,
)
from app.services.asset_risk_policy import (  # noqa: E402
    CRITICAL_CHECK_NAMES,
    CRITICAL_COVERAGE_VERIFIED,
    AssetRiskPolicy,
)
from app.services.asset_risk_service import (  # noqa: E402
    CERTIFICATION_CATEGORY,
    CRITICAL_COVERAGE_CATEGORIES,
    RiskCertificationRefused,
    certify_risk_normal,
)

POLICY = AssetRiskPolicy()


def seed_evidence(session, asset, at, overrides=None):
    """Persist one evidence snapshot (all critical checks PASS unless
    overridden) through the real producer persistence path."""
    checks = {name: {"outcome": "PASS"} for name in CRITICAL_CHECK_NAMES}
    checks.update(overrides or {})
    market.persist_asset_evidence(session, asset, checks=checks, source_time=at,
                                  collected_at=at, policy=POLICY)


def certify(session, asset, at, overrides=None, evidence_at=None):
    seed_evidence(session, asset, evidence_at or at, overrides)
    return certify_risk_normal(
        session,
        asset=asset,
        reviewed_by="integration-reviewer",
        review_note="All critical checks reviewed",
        now=at,
        policy=POLICY,
    )


@pytest.mark.integration
def test_info_warning_does_not_promote_unknown_to_normal(
    risk_session,
):
    session = risk_session
    asset = create_test_asset(session)

    for minute in range(5):
        event = record_risk_warning(
            session,
            asset=asset,
            category="SPREAD_RISK",
            severity="INFO",
            source="integration_test",
            evidence_summary="Informational observation",
            observed_at=datetime(
                2026, 12, 7, 8, minute, tzinfo=UTC
            ),
            source_reference=f"info-{minute}",
        )
        session.flush()

        assert event.previous_risk_state == "RISK_UNKNOWN"
        assert event.new_risk_state == "RISK_UNKNOWN"

    session.refresh(asset)

    assert asset.risk_state == "RISK_UNKNOWN"
    assert asset.risk_coverage["status"] == "RISK_COVERAGE_INCOMPLETE"
    assert asset.authorization_state == "LIVE_ELIGIBLE"

    stored = session.execute(
        select(func.count())
        .select_from(AssetRiskEvent)
        .where(AssetRiskEvent.asset_registry_id == asset.id)
        .where(AssetRiskEvent.new_risk_state == "RISK_NORMAL")
    ).scalar_one()

    assert stored == 0


@pytest.mark.integration
def test_certification_requires_complete_coverage(
    risk_session,
):
    session = risk_session
    asset = create_test_asset(session)
    now = datetime.now(UTC)

    unavailable = {"outcome": "UNAVAILABLE", "reason": "test"}

    with pytest.raises(RiskCertificationRefused, match="expired"):
        certify(session, asset, now, evidence_at=now - timedelta(hours=2))

    with pytest.raises(RiskCertificationRefused, match="PRICE_INTEGRITY"):
        certify(session, asset, now, {"PRICE_INTEGRITY": unavailable})

    with pytest.raises(RiskCertificationRefused, match="SPREAD"):
        certify(session, asset, now, {"SPREAD": unavailable})

    session.refresh(asset)
    assert asset.risk_state == "RISK_UNKNOWN"


@pytest.mark.integration
def test_certification_refused_with_unresolved_warning(
    risk_session,
):
    session = risk_session
    asset = create_test_asset(session)

    # A blocking-category INFO escalates; a plain WARNING escalates too.
    record_risk_warning(
        session,
        asset=asset,
        category="LIQUIDITY_RISK",
        severity="WARNING",
        source="integration_test",
        evidence_summary="Thin liquidity",
        observed_at=datetime(2026, 12, 7, 9, 0, tzinfo=UTC),
        source_reference="warn-1",
    )
    session.flush()

    assert asset.risk_state == "RISK_CAUTION"

    with pytest.raises(RiskCertificationRefused, match="RISK_CAUTION"):
        certify(session, asset, datetime.now(UTC))

    session.refresh(asset)
    assert asset.risk_state == "RISK_CAUTION"


@pytest.mark.integration
def test_verified_certification_reaches_normal_with_audit(
    risk_session,
):
    session = risk_session
    asset = create_test_asset(session)
    now = datetime.now(UTC)

    event = certify(session, asset, now)
    session.flush()
    session.refresh(asset)

    assert asset.risk_state == "RISK_NORMAL"
    assert asset.risk_coverage["status"] == CRITICAL_COVERAGE_VERIFIED
    assert set(asset.risk_coverage["critical_categories"]) == set(
        CRITICAL_COVERAGE_CATEGORIES
    )
    assert asset.risk_coverage["coverage_level"] == "PARTIALLY_SUPPORTED"
    assert asset.risk_recheck_at is not None

    # Authorization is independent and untouched.
    assert asset.authorization_state == "LIVE_ELIGIBLE"
    assert get_mainnet_eligibility(asset) == "NOT_YET_AUTHORIZED"

    stored = session.get(AssetRiskEvent, event.id)
    assert stored.risk_category == CERTIFICATION_CATEGORY
    assert stored.previous_risk_state == "RISK_UNKNOWN"
    assert stored.new_risk_state == "RISK_NORMAL"

    # A later warning still escalates a certified asset.
    record_risk_warning(
        session,
        asset=asset,
        category="SPREAD_RISK",
        severity="HIGH",
        source="integration_test",
        evidence_summary="Spread blowout",
        observed_at=now + timedelta(minutes=1),
        source_reference="post-cert-high",
    )
    session.flush()
    session.refresh(asset)
    assert asset.risk_state == "RISK_HIGH"


@pytest.mark.integration
def test_concurrent_escalation_wins_over_certification(
    migrated_postgres,
):
    """A HIGH warning holding the asset row lock must not be overwritten."""

    engine = create_engine_from_settings(migrated_postgres)
    factory = create_session_factory(engine)

    setup = factory()
    asset = create_test_asset(setup)
    asset_id = asset.id
    setup.commit()
    setup.close()

    warner = factory()
    certifier_result: dict = {}

    try:
        warned = warner.get(AssetRegistry, asset_id)
        record_risk_warning(
            warner,
            asset=warned,
            category="LIQUIDITY_RISK",
            severity="HIGH",
            source="integration_test",
            evidence_summary="Concurrent high warning",
            observed_at=datetime(2026, 12, 7, 10, 0, tzinfo=UTC),
            source_reference=f"race-{uuid4().hex}",
        )
        warner.flush()

        def run_certifier():
            session = factory()
            try:
                target = session.get(AssetRegistry, asset_id)
                certify(session, target, datetime.now(UTC))
                session.commit()
                certifier_result["outcome"] = "certified"
            except RiskCertificationRefused as exc:
                session.rollback()
                certifier_result["outcome"] = str(exc)
            finally:
                session.close()

        thread = threading.Thread(target=run_certifier)
        thread.start()
        thread.join(timeout=1.0)

        # Certifier must be blocked on the asset row lock.
        assert thread.is_alive()

        warner.commit()
        thread.join(timeout=10)
        assert not thread.is_alive()
    finally:
        warner.close()

    assert "RISK_HIGH" in certifier_result["outcome"]

    check = factory()
    try:
        assert (
            check.get(AssetRegistry, asset_id).risk_state
            == "RISK_HIGH"
        )
    finally:
        check.close()
        engine.dispose()
