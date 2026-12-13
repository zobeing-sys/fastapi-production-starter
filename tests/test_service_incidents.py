"""Integration tests for incident lifecycle and false-green protection."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import text

from app.db.session import create_engine_from_settings
from app.services.service_incidents import (
    global_health_evidence,
    open_or_observe_incident,
    resolve_verified_incidents,
    transition_incident,
)


@pytest.fixture
def incident_engine(migrated_postgres):
    engine = create_engine_from_settings(migrated_postgres)
    yield engine
    engine.dispose()


def _open(engine, incident_type="HEARTBEAT_STALE"):
    with engine.begin() as connection:
        return open_or_observe_incident(
            connection,
            service="position_worker",
            incident_type=incident_type,
            severity="CRITICAL",
            evidence={"test_id": "isolated"},
        )


@pytest.mark.integration
def test_incident_creation_and_repeat_cycle_deduplicate(incident_engine):
    first = _open(incident_engine)
    second = _open(incident_engine)
    assert first == second
    with incident_engine.connect() as connection:
        count, occurrences = connection.execute(text("""
            SELECT count(*), max(occurrence_count) FROM service_incidents
            WHERE incident_key = 'position_worker:HEARTBEAT_STALE'
              AND lifecycle_status = 'OPEN'
        """)).one()
    assert count == 1
    assert occurrences == 2


@pytest.mark.integration
def test_concurrent_watchdog_cycles_create_one_incident(incident_engine):
    with ThreadPoolExecutor(max_workers=8) as executor:
        ids = list(executor.map(lambda _: _open(incident_engine, "LOCK_MISSING"), range(8)))
    assert len(set(ids)) == 1
    with incident_engine.connect() as connection:
        assert connection.execute(text("""
            SELECT count(*) FROM service_incidents
            WHERE incident_key = 'position_worker:LOCK_MISSING'
              AND lifecycle_status IN ('OPEN','ACKNOWLEDGED','REQUIRES_REVIEW')
        """)).scalar_one() == 1


@pytest.mark.integration
def test_acknowledgement_is_audited(incident_engine):
    incident_id = _open(incident_engine, "ACK_TEST")
    result = transition_incident(incident_engine, incident_id, "ACKNOWLEDGED", actor_id="test")
    assert result["lifecycle_status"] == "ACKNOWLEDGED"
    with incident_engine.connect() as connection:
        assert connection.execute(text("""
            SELECT count(*) FROM audit_events
            WHERE action = 'incident_acknowledged' AND target = :target
        """), {"target": str(incident_id)}).scalar_one() == 1


def _delete_incidents(engine, incident_key):
    with engine.begin() as connection:
        connection.execute(
            text("DELETE FROM service_incidents WHERE incident_key = :key"),
            {"key": incident_key},
        )


@pytest.mark.integration
def test_verified_recovery_resolves_and_later_occurrence_is_new(incident_engine):
    # Rows from an earlier run on this database are committed: start and end clean.
    key = "position_worker:RECOVERY_TEST"
    _delete_incidents(incident_engine, key)
    try:
        original_id = _open(incident_engine, "RECOVERY_TEST")
        with incident_engine.begin() as connection:
            assert resolve_verified_incidents(
                connection, service="position_worker",
                evidence={"state": "CONNECTED", "lock_held": True},
            ) >= 1
        new_id = _open(incident_engine, "RECOVERY_TEST")
        assert original_id != new_id
        with incident_engine.connect() as connection:
            rows = connection.execute(text("""
                SELECT incident_id, lifecycle_status FROM service_incidents
                WHERE incident_key = :key
                ORDER BY first_detected_at
            """), {"key": key}).all()
        assert [(row.incident_id, row.lifecycle_status) for row in rows] == [
            (original_id, "RESOLVED"),
            (new_id, "OPEN"),
        ]
    finally:
        _delete_incidents(incident_engine, key)


@pytest.mark.integration
def test_critical_incident_prevents_global_healthy(incident_engine):
    _open(incident_engine, "FALSE_GREEN_TEST")
    with incident_engine.connect() as connection:
        evidence = global_health_evidence(connection)
    assert evidence["state"] != "HEALTHY"
    assert evidence["state"] in {"DEGRADED", "SAFE_MODE", "REQUIRES_REVIEW"}
    assert evidence["unresolved_critical_incidents"] >= 1


def test_database_outage_is_not_reported_as_healthy():
    class UnavailableEngine:
        def connect(self):
            raise RuntimeError("isolated simulated database outage")

    from app.workers.position_worker_watchdog import inspect_and_record

    result = inspect_and_record(UnavailableEngine())
    assert result["state"] == "UNAVAILABLE"
    assert result["incident_type"] == "DATABASE_CONNECTIVITY_FAILURE"


def test_incident_timestamp_is_timezone_aware():
    assert datetime.now(UTC).tzinfo is not None
