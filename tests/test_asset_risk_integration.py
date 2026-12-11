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
# RISK_NORMAL ONLY VIA A SIGNED REVIEW OF COLLECTOR EVIDENCE
# ==================================================

import threading  # noqa: E402
from datetime import timedelta  # noqa: E402

from app.services import asset_risk_market_evidence as market  # noqa: E402
from app.services.asset_registry_service import register_asset  # noqa: E402
from app.services.asset_risk_coverage import ensure_category_rows  # noqa: E402
from app.services.asset_risk_policy import (  # noqa: E402
    CRITICAL_CHECK_NAMES,
    CRITICAL_COVERAGE_VERIFIED,
)
from app.services.asset_risk_reviewers import ReviewRejected  # noqa: E402
from app.services.asset_risk_service import (  # noqa: E402
    CERTIFICATION_CATEGORY,
    CRITICAL_COVERAGE_CATEGORIES,
    RiskCertificationRefused,
)
from app.services.critical_evidence import MARKET_IDENTIFIER_PREFIX  # noqa: E402
from tests.asset_risk_review_helpers import (  # noqa: E402
    make_reviewer,
    purge_asset_risk_rows,
    seed_collector_evidence,
    submit,
)


@pytest.fixture
def signed_env(migrated_postgres):
    """Committed assets plus one allowlisted test reviewer (in-memory key)."""
    engine = create_engine_from_settings(migrated_postgres)
    factory = create_session_factory(engine)
    reviewer = make_reviewer(factory)
    created: list = []

    def add_asset():
        coin = f"I{uuid4().hex[:8].upper()}"
        with factory.begin() as session:
            asset = register_asset(session, asset_symbol=coin,
                                   market_identifier=MARKET_IDENTIFIER_PREFIX + coin)
            session.flush()
            ensure_category_rows(session, asset)
            created.append(asset.id)
            return asset.id

    try:
        yield engine, factory, reviewer, add_asset
    finally:
        purge_asset_risk_rows(engine, asset_ids=created,
                              reviewer_ids=[reviewer.reviewer_id])
        engine.dispose()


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
def test_certification_requires_complete_coverage(signed_env):
    engine, factory, reviewer, add_asset = signed_env
    asset_id = add_asset()
    old = datetime.now(UTC) - timedelta(hours=2)

    seed_collector_evidence(factory, asset_id, at=old)
    with pytest.raises(RiskCertificationRefused, match="expired"):
        submit(factory, reviewer, asset_id)

    seed_collector_evidence(factory, asset_id, book_payload=None)
    with pytest.raises(RiskCertificationRefused, match="SPREAD"):
        submit(factory, reviewer, asset_id)

    # Bare caller-built checks (no raw provider inputs) are never trusted.
    with factory.begin() as session:
        now = datetime.now(UTC)
        market.persist_asset_evidence(
            session, session.get(AssetRegistry, asset_id),
            checks={n: {"outcome": "PASS"} for n in CRITICAL_CHECK_NAMES},
            source_time=now, collected_at=now, policy=market.load_policy())
    with pytest.raises(ReviewRejected, match="evidence_not_trusted"):
        submit(factory, reviewer, asset_id)

    with factory() as session:
        assert session.get(AssetRegistry, asset_id).risk_state == "RISK_UNKNOWN"


@pytest.mark.integration
def test_certification_refused_with_unresolved_warning(signed_env):
    engine, factory, reviewer, add_asset = signed_env
    asset_id = add_asset()
    with factory.begin() as session:
        record_risk_warning(
            session, asset=session.get(AssetRegistry, asset_id),
            category="LIQUIDITY_RISK", severity="WARNING",
            source="integration_test", evidence_summary="Thin liquidity",
            observed_at=datetime.now(UTC), source_reference="warn-1")
    seed_collector_evidence(factory, asset_id)
    with pytest.raises(RiskCertificationRefused, match="RISK_CAUTION"):
        submit(factory, reviewer, asset_id)
    with factory() as session:
        assert session.get(AssetRegistry, asset_id).risk_state == "RISK_CAUTION"


@pytest.mark.integration
def test_verified_certification_reaches_normal_with_audit(signed_env):
    engine, factory, reviewer, add_asset = signed_env
    asset_id = add_asset()
    seed_collector_evidence(factory, asset_id)
    result = submit(factory, reviewer, asset_id)

    with factory() as session:
        asset = session.get(AssetRegistry, asset_id)
        authorization_before = asset.authorization_state
        assert asset.risk_state == "RISK_NORMAL"
        assert asset.risk_coverage["status"] == CRITICAL_COVERAGE_VERIFIED
        assert asset.risk_coverage["certification_record_id"] == (
            result["certification_record_id"])
        assert set(asset.risk_coverage["critical_categories"]) == set(
            CRITICAL_COVERAGE_CATEGORIES)
        assert asset.risk_coverage["coverage_level"] == "PARTIALLY_SUPPORTED"
        assert asset.risk_recheck_at is not None
        # Authorization is independent and untouched.
        assert asset.authorization_state != "LIVE_AUTHORIZED"
        stored = session.get(AssetRiskEvent, result["event_id"])
        assert stored.risk_category == CERTIFICATION_CATEGORY
        assert stored.previous_risk_state == "RISK_UNKNOWN"
        assert stored.new_risk_state == "RISK_NORMAL"

    # A later warning still escalates a certified asset.
    with factory.begin() as session:
        asset = session.get(AssetRegistry, asset_id)
        record_risk_warning(
            session, asset=asset, category="SPREAD_RISK", severity="HIGH",
            source="integration_test", evidence_summary="Spread blowout",
            observed_at=datetime.now(UTC) + timedelta(seconds=1),
            source_reference="post-cert-high")
    with factory() as session:
        asset = session.get(AssetRegistry, asset_id)
        assert asset.risk_state == "RISK_HIGH"
        assert asset.authorization_state == authorization_before


@pytest.mark.integration
def test_concurrent_escalation_wins_over_certification(signed_env):
    """A HIGH warning holding the asset row lock must not be overwritten."""
    engine, factory, reviewer, add_asset = signed_env
    asset_id = add_asset()
    seed_collector_evidence(factory, asset_id)
    warner = factory()
    certifier_result: dict = {}
    try:
        record_risk_warning(
            warner, asset=warner.get(AssetRegistry, asset_id),
            category="LIQUIDITY_RISK", severity="HIGH", source="integration_test",
            evidence_summary="Concurrent high warning",
            observed_at=datetime.now(UTC), source_reference=f"race-{uuid4().hex}")
        warner.flush()

        def run_certifier():
            try:
                submit(factory, reviewer, asset_id)
                certifier_result["outcome"] = "certified"
            except ReviewRejected as exc:
                certifier_result["outcome"] = str(exc)

        thread = threading.Thread(target=run_certifier)
        thread.start()
        thread.join(timeout=1.0)
        assert thread.is_alive()          # blocked on the asset row lock
        warner.commit()
        thread.join(timeout=10)
        assert not thread.is_alive()
    finally:
        warner.close()

    assert "RISK_HIGH" in certifier_result["outcome"]
    with factory() as session:
        assert session.get(AssetRegistry, asset_id).risk_state == "RISK_HIGH"
