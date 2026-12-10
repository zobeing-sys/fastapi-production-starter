"""Global Health false-green remediation against PostgreSQL.

Every scenario runs inside ONE transaction that is rolled back, so shared
test-database state (worker registry, incidents, assets, watchlist) is
never modified. The authoritative advisory lock is held on a separate
connection to produce real pg_locks evidence.

Synthetic, non-production evidence only. NO TRADING.
"""

import json
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import text

from app.db.session import create_engine_from_settings
from app.services.service_incidents import global_health_evidence
from tests.evidence_helpers import seed_all_verified, set_feed

LOCK_KEY = 74021002


@pytest.fixture
def engine(migrated_postgres):
    engine = create_engine_from_settings(migrated_postgres)
    yield engine
    engine.dispose()


@pytest.fixture
def lock_pid(engine):
    """Hold the authoritative worker lock on a dedicated connection."""
    holder = engine.connect()
    try:
        pid = holder.execute(text("SELECT pg_backend_pid()")).scalar_one()
        acquired = holder.execute(
            text("SELECT pg_try_advisory_lock(:key)"), {"key": LOCK_KEY}
        ).scalar_one()
        holder.commit()
        if not acquired:
            pytest.skip("authoritative lock held by another process")
        yield pid
    finally:
        holder.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": LOCK_KEY})
        holder.commit()
        holder.close()


@pytest.fixture
def scenario(engine, lock_pid):
    """A rolled-back transaction with a verified healthy foundation."""
    connection = engine.connect()
    transaction = connection.begin()
    try:
        now = datetime.now(UTC)
        # Neutralize pre-existing shared data inside this transaction only.
        connection.execute(text(
            "UPDATE service_incidents SET lifecycle_status = 'RESOLVED', "
            "resolved_at = now() "
            "WHERE lifecycle_status IN ('OPEN','ACKNOWLEDGED','REQUIRES_REVIEW')"
        ))
        connection.execute(text(
            "UPDATE asset_registry SET risk_state = 'RISK_UNKNOWN' "
            "WHERE risk_state = 'RISK_NORMAL'"
        ))
        connection.execute(text("DELETE FROM trader_watchlist"))
        connection.execute(text("DELETE FROM wallet_source_evidence"))
        connection.execute(text("DELETE FROM critical_evidence_checks"))
        connection.execute(text("DELETE FROM market_feed_freshness"))
        connection.execute(text("DELETE FROM signal_states"))
        connection.execute(text("DELETE FROM provider_rate_limit_status"))
        connection.execute(text("""
            INSERT INTO worker_registry
                (id, role, instance_id, state, heartbeat_at, started_at, metadata)
            VALUES ('position-monitor-primary', 'position_monitor', 'test',
                    'ACTIVE', :now, :now, CAST(:meta AS jsonb))
            ON CONFLICT (id) DO UPDATE SET
                role = EXCLUDED.role, state = EXCLUDED.state,
                heartbeat_at = EXCLUDED.heartbeat_at,
                metadata = EXCLUDED.metadata
        """), {"now": now, "meta": json.dumps({"lock_backend_pid": lock_pid})})
        connection.execute(text("""
            INSERT INTO service_health (service, state, latency_ms, detail, checked_at)
            VALUES ('position_worker', 'CONNECTED', 1, CAST('{}' AS jsonb), :now)
        """), {"now": now})
        yield connection
    finally:
        transaction.rollback()
        connection.close()


@pytest.mark.integration
def test_verified_foundation_with_unverified_evidence_is_watch_not_healthy(
    scenario,
):
    evidence = global_health_evidence(scenario)

    assert evidence["foundation_state"] == "HEALTHY"
    assert evidence["state"] == "WATCH"
    assert evidence["critical_evidence"]["position_worker"] == "VERIFIED"
    assert evidence["critical_evidence"]["watchdog"] == "VERIFIED"
    assert evidence["critical_evidence"]["market_feed"] == "UNVERIFIED"
    assert evidence["critical_evidence"]["reconciliation"] == "UNVERIFIED"
    assert evidence["critical_evidence"]["clock"] == "UNVERIFIED"
    assert evidence["critical_evidence"]["source_state"] == "UNVERIFIED"
    assert evidence["critical_evidence"]["asset_risk"] == "NOT_AVAILABLE"


@pytest.mark.integration
def test_verified_feed_alone_never_yields_healthy(scenario):
    set_feed(scenario, datetime.now(UTC))
    evidence = global_health_evidence(scenario, feed_status="VERIFIED")

    assert evidence["state"] == "WATCH"
    assert "market_feed" not in evidence["unverified_critical_evidence"]
    assert "reconciliation" in evidence["unverified_critical_evidence"]


@pytest.mark.integration
def test_healthy_only_when_every_critical_item_verified(scenario):
    """HEALTHY is reachable, but only with full, real, verified evidence."""
    seed_all_verified(scenario, datetime.now(UTC))

    assert global_health_evidence(scenario, feed_status="VERIFIED")["state"] == (
        "HEALTHY"
    )
    assert global_health_evidence(scenario, feed_status="STALE")["state"] == "WATCH"


@pytest.mark.integration
def test_stale_heartbeat_is_degraded(scenario):
    scenario.execute(text(
        "UPDATE worker_registry SET heartbeat_at = now() - interval '5 minutes' "
        "WHERE id = 'position-monitor-primary'"
    ))
    evidence = global_health_evidence(scenario, feed_status="VERIFIED")
    assert evidence["state"] == "DEGRADED"


@pytest.mark.integration
def test_failed_worker_is_safe_mode(scenario):
    scenario.execute(text(
        "UPDATE worker_registry SET state = 'FAILED' "
        "WHERE id = 'position-monitor-primary'"
    ))
    evidence = global_health_evidence(scenario, feed_status="VERIFIED")
    assert evidence["state"] == "SAFE_MODE"
    assert "position_worker_stopped" in evidence["reasons"]


@pytest.mark.integration
def test_incident_flagged_for_review_requires_review(scenario):
    scenario.execute(text("""
        INSERT INTO service_incidents
            (incident_id, incident_key, service, incident_type, severity,
             lifecycle_status, first_detected_at, last_observed_at,
             occurrence_count, evidence, created_at, updated_at)
        VALUES (:id, :key, 'position_worker', 'REVIEW_TEST', 'WARNING',
                'REQUIRES_REVIEW', now(), now(), 1, CAST('{}' AS jsonb),
                now(), now())
    """), {"id": uuid4(), "key": f"position_worker:REVIEW_{uuid4().hex}"})
    evidence = global_health_evidence(scenario)
    assert evidence["state"] == "REQUIRES_REVIEW"


@pytest.mark.integration
def test_asset_normal_without_coverage_requires_review(scenario):
    scenario.execute(text("""
        INSERT INTO asset_registry
            (id, asset_symbol, market_identifier, authorization_state,
             risk_state, risk_coverage, risk_categories)
        VALUES (:id, 'BTC', :market, 'LIVE_ELIGIBLE', 'RISK_NORMAL',
                CAST('{"status":"RISK_COVERAGE_INCOMPLETE"}' AS JSON),
                CAST('[]' AS JSON))
    """), {"id": uuid4(), "market": f"health-test-{uuid4().hex}"})
    evidence = global_health_evidence(scenario)
    assert evidence["state"] == "REQUIRES_REVIEW"
    assert evidence["assets_normal_without_coverage"] == 1


@pytest.mark.integration
def test_watchlist_wallet_with_two_owners_requires_review(scenario):
    wallet = "0x" + uuid4().hex + uuid4().hex[:8]
    candidate = uuid4()
    scenario.execute(text("""
        INSERT INTO trader_candidates (id, wallet_address, source, display_label)
        VALUES (:id, :wallet, 'health_test', 'Health test')
    """), {"id": candidate, "wallet": wallet})
    for owner in ("health-owner-a", "health-owner-b"):
        scenario.execute(text("""
            INSERT INTO trader_watchlist
                (id, owner_id, trader_candidate_id, wallet_address, status,
                 slot_number, monitoring_authorized, consent_granted_at)
            VALUES (:id, :owner, :candidate, :wallet, 'ACTIVE', 1, true, now())
        """), {"id": uuid4(), "owner": owner, "candidate": candidate,
               "wallet": wallet})
    evidence = global_health_evidence(scenario)
    assert evidence["state"] == "REQUIRES_REVIEW"
    assert evidence["watchlist_capacity"]["wallets_with_multiple_owners"] == 1
