"""Day-1 final compliance: HIGH severity, incident producers, feed-specific
freshness, per-category asset risk coverage and asset risk audit evidence.

PostgreSQL integration. Scenario checks run in rolled-back transactions;
the few committed writes use unique keys and are removed afterwards.

Synthetic evidence only. NO TRADING. NO SIGNING. NO ORDERS.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from alembic import command
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.core.config import get_settings
from app.db.session import create_engine_from_settings, create_session_factory
from app.models.asset_registry import RISK_CATEGORIES
from app.services import clock_health
from app.services.asset_registry_service import register_asset
from app.services.asset_risk_coverage import (
    ensure_category_rows,
    record_category_coverage,
)
from app.services.asset_risk_market_evidence import persist_asset_evidence
from app.services.asset_risk_policy import CRITICAL_CHECK_NAMES, AssetRiskPolicy
from app.services.asset_risk_service import (
    CRITICAL_COVERAGE_CATEGORIES,
    certify_risk_normal,
    record_risk_warning,
)
from app.services.critical_evidence import (
    collect_critical_evidence,
    market_identifier_for,
    reconciliation_unavailable_incident_type,
    record_reconciliation,
)
from app.services.service_incidents import (
    global_health_evidence,
    open_or_observe_incident,
    resolve_incident_by_key,
)
from app.workers import public_market_worker
from tests.evidence_helpers import (
    LOCK_KEY,
    neutralize_shared_state,
    random_wallet,
    seed_all_verified,
    seed_verified_foundation,
)
from tests.helpers import alembic_config


@pytest.fixture
def engine(migrated_postgres):
    engine = create_engine_from_settings(migrated_postgres)
    yield engine
    engine.dispose()


@pytest.fixture
def tx(engine):
    """A connection inside a transaction that is always rolled back."""
    connection = engine.connect()
    transaction = connection.begin()
    try:
        yield connection
    finally:
        transaction.rollback()
        connection.close()


@pytest.fixture
def session(engine):
    db = create_session_factory(engine)()
    try:
        yield db
    finally:
        db.rollback()
        db.close()


@pytest.fixture
def lock_pid(engine):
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


def incident(connection, key):
    return connection.execute(text(
        "SELECT severity, lifecycle_status, occurrence_count "
        "FROM service_incidents WHERE incident_key = :key "
        "ORDER BY first_detected_at DESC LIMIT 1"
    ), {"key": key}).mappings().one_or_none()


def audits(connection, action, target=None):
    query = "SELECT count(*) FROM audit_events WHERE action = :action"
    if target is not None:
        query += " AND target = :target"
    return connection.execute(
        text(query), {"action": action, "target": target}).scalar_one()


# ---------------------------------------------------------------------------
# HIGH incident severity
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_high_severity_is_accepted_and_escalates_with_audit(tx):
    kind = f"TEST_{uuid4().hex[:8].upper()}"
    key = f"backend:{kind}"
    open_or_observe_incident(tx, service="backend", incident_type=kind,
                             severity="WARNING", evidence={"n": 1})
    open_or_observe_incident(tx, service="backend", incident_type=kind,
                             severity="HIGH", evidence={"n": 2})
    row = incident(tx, key)
    assert (row["severity"], row["occurrence_count"]) == ("HIGH", 2)
    assert audits(tx, "incident_escalated") >= 1
    # Severity is never lowered by a repeated, milder occurrence.
    open_or_observe_incident(tx, service="backend", incident_type=kind,
                             severity="INFO", evidence={"n": 3})
    assert incident(tx, key)["severity"] == "HIGH"

    assert resolve_incident_by_key(tx, incident_key=key, evidence={"ok": 1}) == 1
    assert incident(tx, key)["lifecycle_status"] == "RESOLVED"
    assert resolve_incident_by_key(tx, incident_key=key, evidence={}) == 0


@pytest.mark.integration
def test_unknown_severity_is_rejected_by_service_and_database(tx):
    with pytest.raises(ValueError):
        open_or_observe_incident(tx, service="backend", incident_type="X",
                                 severity="SEVERE", evidence={})
    with pytest.raises(IntegrityError), tx.begin_nested():
        tx.execute(text("""
            INSERT INTO service_incidents
                (incident_id, incident_key, service, incident_type, severity,
                 lifecycle_status, evidence, first_detected_at, last_observed_at)
            VALUES (gen_random_uuid(), 'backend:BAD', 'backend', 'BAD',
                    'SEVERE', 'OPEN', '{}'::jsonb, now(), now())
        """))


@pytest.mark.integration
def test_unresolved_high_incident_blocks_healthy(tx, lock_pid):
    now = datetime.now(UTC)
    neutralize_shared_state(tx)
    seed_verified_foundation(tx, lock_pid, now)
    seed_all_verified(tx, now)
    assert global_health_evidence(tx, feed_status="VERIFIED", now=now)[
        "state"] == "HEALTHY"
    open_or_observe_incident(tx, service="hyperliquid_info",
                             incident_type="TEST_HIGH", severity="HIGH",
                             evidence={})
    evidence = global_health_evidence(tx, feed_status="VERIFIED", now=now)
    assert evidence["state"] == "WATCH"
    assert evidence["unresolved_high_incidents"] == 1
    assert "unresolved_high_incidents" in evidence["reasons"]


# ---------------------------------------------------------------------------
# Incident producers
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_reconciliation_unavailable_opens_high_incident_and_verified_resolves(tx):
    wallet = random_wallet()
    key = f"hyperliquid_info:{reconciliation_unavailable_incident_type(wallet)}"
    record_reconciliation(tx, wallet=wallet, status="UNAVAILABLE",
                          method="test", detail={"error": "timeout"})
    row = incident(tx, key)
    assert (row["severity"], row["lifecycle_status"]) == ("HIGH", "OPEN")
    record_reconciliation(tx, wallet=wallet, status="VERIFIED", method="test",
                          detail={})
    assert incident(tx, key)["lifecycle_status"] == "RESOLVED"


@pytest.fixture
def clean_clock(engine):
    yield
    with engine.begin() as connection:
        connection.execute(text(
            "DELETE FROM critical_evidence_checks WHERE evidence_key = 'clock'"))
        connection.execute(text(
            "UPDATE service_incidents SET lifecycle_status = 'RESOLVED', "
            "resolved_at = now() WHERE service = 'backend' "
            "AND incident_type LIKE 'CLOCK_%' "
            "AND lifecycle_status <> 'RESOLVED'"))


@pytest.mark.integration
def test_clock_incidents_open_and_resolve(engine, clean_clock):
    def run(offset):
        return clock_health.run_clock_check(
            engine, measure=lambda **_: {"offset_ms": offset,
                                         "uncertainty_ms": 20.0,
                                         "source": "test"})

    def status(kind):
        with engine.connect() as connection:
            row = incident(connection, f"backend:{kind}")
        return None if row is None else (row["severity"], row["lifecycle_status"])

    assert run(1200.0)["status"] == "WARNING"
    assert status("CLOCK_SKEW_WARNING") == ("HIGH", "OPEN")
    assert run(-9000.0)["status"] == "CRITICAL"
    assert status("CLOCK_SKEW_CRITICAL") == ("CRITICAL", "OPEN")
    # CRITICAL does not disprove the WARNING-level skew; both stay open.
    assert status("CLOCK_SKEW_WARNING")[1] == "OPEN"
    assert run(5.0)["status"] == "VERIFIED"
    assert status("CLOCK_SKEW_WARNING")[1] == "RESOLVED"
    assert status("CLOCK_SKEW_CRITICAL")[1] == "RESOLVED"


# ---------------------------------------------------------------------------
# Feed-specific freshness producer
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_publish_state_records_feed_specific_freshness(engine):
    with engine.connect() as connection:
        saved_worker = connection.execute(text(
            "SELECT * FROM worker_registry WHERE id = :id"
        ), {"id": public_market_worker.WORKER_ID}).mappings().one_or_none()
        saved_conn = connection.execute(text(
            "SELECT state, last_checked_at, last_connected_at, last_error, "
            "updated_at FROM system_connections WHERE id = 'hyperliquid_websocket'"
        )).mappings().one_or_none()
        saved_feed = connection.execute(text(
            "SELECT * FROM market_feed_freshness WHERE feed_key = :k"
        ), {"k": public_market_worker.FEED_KEY}).mappings().one_or_none()
    lock = engine.connect()
    try:
        pid = lock.execute(text("SELECT pg_backend_pid()")).scalar_one()
        newer = datetime.now(UTC) - timedelta(seconds=1)
        older = newer - timedelta(minutes=5)
        public_market_worker.publish_state(engine, lock, pid, "CONNECTED", 7, newer)
        # A later publish with an older message never moves freshness back.
        public_market_worker.publish_state(engine, lock, pid, "DEGRADED", 8, older)
        with engine.connect() as connection:
            row = connection.execute(text(
                "SELECT * FROM market_feed_freshness WHERE feed_key = :k"
            ), {"k": public_market_worker.FEED_KEY}).mappings().one()
            feeds = collect_critical_evidence(connection)["market_feeds"]
        assert row["channel"] == public_market_worker.FEED_CHANNEL
        assert row["socket_state"] == "DEGRADED"
        assert row["message_count"] == 8
        assert row["last_message_at"] == newer
        assert feeds["status"] == "DEGRADED"
    finally:
        lock.close()
        with engine.begin() as connection:
            connection.execute(text(
                "DELETE FROM market_feed_freshness WHERE feed_key = :k"
            ), {"k": public_market_worker.FEED_KEY})
            if saved_feed is not None:
                connection.execute(text(
                    "INSERT INTO market_feed_freshness ("
                    + ", ".join(saved_feed.keys()) + ") VALUES ("
                    + ", ".join(f":{k}" for k in saved_feed.keys()) + ")"
                ), dict(saved_feed))
            if saved_worker is None:
                connection.execute(text(
                    "DELETE FROM worker_registry WHERE id = :id"
                ), {"id": public_market_worker.WORKER_ID})
            else:
                connection.execute(text(
                    "UPDATE worker_registry SET state = :state, "
                    "heartbeat_at = :heartbeat_at, instance_id = :instance_id, "
                    "metadata = CAST(:metadata AS jsonb) WHERE id = :id"
                ), {**dict(saved_worker),
                    "metadata": __import__("json").dumps(saved_worker["metadata"])})
            if saved_conn is not None:
                connection.execute(text(
                    "UPDATE system_connections SET state = :state, "
                    "last_checked_at = :last_checked_at, "
                    "last_connected_at = :last_connected_at, "
                    "last_error = :last_error, updated_at = :updated_at "
                    "WHERE id = 'hyperliquid_websocket'"
                ), dict(saved_conn))


# ---------------------------------------------------------------------------
# Per-category coverage and asset risk audit evidence
# ---------------------------------------------------------------------------


def new_asset(session):
    symbol = f"AUD{uuid4().hex[:6].upper()}"
    asset = register_asset(session, asset_symbol=symbol,
                           market_identifier=market_identifier_for(symbol))
    session.flush()
    return asset


def coverage_rows(session, asset):
    return dict(session.execute(text(
        "SELECT risk_category, status FROM asset_risk_category_coverage "
        "WHERE asset_registry_id = :a"
    ), {"a": asset.id}).all())


@pytest.mark.integration
def test_registration_is_audited_and_never_enables_trading(session):
    asset = new_asset(session)
    row = session.execute(text(
        "SELECT actor_type, after_state FROM audit_events "
        "WHERE action = 'asset_registered' AND target = :t"
    ), {"t": f"asset:{asset.id}"}).mappings().one()
    assert row["actor_type"] == "service"
    assert row["after_state"]["trading_enabled"] is False
    assert row["after_state"]["risk_state"] == "RISK_UNKNOWN"


@pytest.mark.integration
def test_category_rows_are_explicit_and_never_overwrite_verified(session):
    asset = new_asset(session)
    now = datetime.now(UTC)
    record_category_coverage(
        session, asset=asset, category=RISK_CATEGORIES[0], status="VERIFIED",
        source="test-source", verified_at=now - timedelta(minutes=1),
        max_age=timedelta(hours=1), now=now)
    assert ensure_category_rows(session, asset) == len(RISK_CATEGORIES) - 1
    assert ensure_category_rows(session, asset) == 0
    rows = coverage_rows(session, asset)
    assert len(rows) == len(RISK_CATEGORIES)
    assert rows[RISK_CATEGORIES[0]] == "VERIFIED"
    assert {v for k, v in rows.items() if k != RISK_CATEGORIES[0]} == {
        "NOT_CONFIGURED"}
    target = f"asset:{asset.id}"
    assert audits(session, "asset_risk_category_coverage_recorded", target) == 1
    assert audits(session, "asset_risk_category_coverage_initialized", target) == 1


@pytest.mark.integration
@pytest.mark.parametrize("kwargs", [
    {"category": "NOT_A_CATEGORY", "status": "NOT_CONFIGURED", "source": None},
    {"category": RISK_CATEGORIES[0], "status": "BOGUS", "source": None},
    {"category": RISK_CATEGORIES[0], "status": "VERIFIED", "source": None,
     "max_age": timedelta(hours=1), "offset": -60},
    {"category": RISK_CATEGORIES[0], "status": "VERIFIED", "source": "s",
     "max_age": None, "offset": -60},
    {"category": RISK_CATEGORIES[0], "status": "VERIFIED", "source": "s",
     "max_age": timedelta(hours=1), "offset": 600},  # future evidence
    {"category": RISK_CATEGORIES[0], "status": "VERIFIED", "source": "s",
     "max_age": timedelta(minutes=1), "offset": -3600},  # already expired
], ids=["category", "status", "no-source", "no-max-age", "future", "expired"])
def test_invalid_category_coverage_is_refused(session, kwargs):
    asset = new_asset(session)
    now = datetime.now(UTC)
    offset = kwargs.pop("offset", None)
    with pytest.raises(ValueError):
        record_category_coverage(
            session, asset=asset, now=now,
            verified_at=None if offset is None else now + timedelta(seconds=offset),
            **kwargs)
    assert coverage_rows(session, asset) == {}


@pytest.mark.integration
def test_warning_and_certification_are_audited_with_category_evidence(session):
    asset = new_asset(session)
    now = datetime.now(UTC)
    policy = AssetRiskPolicy()
    checks = {name: {"outcome": "PASS"} for name in CRITICAL_CHECK_NAMES}
    persist_asset_evidence(session, asset, checks=checks,
                           source_time=now - timedelta(seconds=30),
                           collected_at=now - timedelta(seconds=30), policy=policy)
    certify_risk_normal(
        session, asset=asset, reviewed_by="integration-reviewer",
        review_note="All critical checks reviewed", now=now, policy=policy)
    session.flush()
    rows = coverage_rows(session, asset)
    assert {k for k, v in rows.items() if v == "VERIFIED"} == set(
        CRITICAL_COVERAGE_CATEGORIES)
    target = f"asset:{asset.id}"
    assert audits(session, "asset_risk_certified_normal", target) == 1
    assert audits(session, "asset_risk_category_coverage_recorded", target) == len(
        CRITICAL_COVERAGE_CATEGORIES)

    record_risk_warning(
        session, asset=asset, category="SPREAD_RISK", severity="HIGH",
        source="integration_test", evidence_summary="Spread blowout",
        observed_at=now + timedelta(seconds=1), source_reference="audit-high")
    session.flush()
    row = session.execute(text(
        "SELECT before_state, after_state FROM audit_events "
        "WHERE action = 'asset_risk_warning_recorded' AND target = :t"
    ), {"t": target}).mappings().one()
    assert row["before_state"]["risk_state"] == "RISK_NORMAL"
    assert row["after_state"]["risk_state"] == "RISK_HIGH"
    assert row["after_state"]["risk_category"] == "SPREAD_RISK"
    assert row["after_state"]["severity"] == "HIGH"


# ---------------------------------------------------------------------------
# Migration 0018 round trip
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_0018_downgrade_maps_high_to_critical_and_upgrade_restores(
    migrated_postgres, engine
):
    config = alembic_config()
    os.environ["DATABASE_URL"] = migrated_postgres.database_url
    os.environ["DATABASE_SSL_MODE"] = migrated_postgres.database_ssl_mode
    get_settings.cache_clear()
    kind = f"TEST_{uuid4().hex[:8].upper()}"
    key = f"backend:{kind}"
    with engine.begin() as connection:
        open_or_observe_incident(connection, service="backend",
                                 incident_type=kind, severity="HIGH",
                                 evidence={})
    try:
        command.downgrade(config, "0017_critical_evidence")
        with engine.connect() as connection:
            assert incident(connection, key)["severity"] == "CRITICAL"
            tables = set(connection.execute(text(
                "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
            )).scalars())
        assert "market_feed_freshness" not in tables
        assert "asset_risk_category_coverage" not in tables
    finally:
        command.upgrade(config, "head")
        get_settings.cache_clear()
        with engine.begin() as connection:
            connection.execute(text(
                "DELETE FROM service_incidents WHERE incident_key = :key"
            ), {"key": key})
    with engine.connect() as connection:
        version = connection.execute(text(
            "SELECT version_num FROM alembic_version")).scalar_one()
    assert version == "0022_asset_risk_evidence"
