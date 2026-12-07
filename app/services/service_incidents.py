"""Durable, deduplicated service incident lifecycle operations."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import text


UNRESOLVED_STATUSES = ("OPEN", "ACKNOWLEDGED", "REQUIRES_REVIEW")
WATCHDOG_STALE_SECONDS = 30


def _audit(
    connection,
    *,
    action: str,
    target: str,
    before: dict | None,
    after: dict,
) -> None:
    connection.execute(
        text("""
            INSERT INTO audit_events
                (actor_type, actor_id, action, target, before_state, after_state)
            VALUES
                ('service', 'position-worker-watchdog', :action, :target,
                 CAST(:before AS jsonb), CAST(:after AS jsonb))
        """),
        {
            "action": action,
            "target": target,
            "before": json.dumps(before) if before is not None else None,
            "after": json.dumps(after),
        },
    )


def open_or_observe_incident(
    connection,
    *,
    service: str,
    incident_type: str,
    severity: str,
    evidence: dict,
    observed_at: datetime | None = None,
) -> UUID:
    """Atomically create an incident or update its unresolved occurrence."""
    stamp = observed_at or datetime.now(UTC)
    incident_key = f"{service}:{incident_type}"
    connection.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": incident_key},
    )
    row = connection.execute(
        text("""
            SELECT incident_id, lifecycle_status, occurrence_count, evidence
            FROM service_incidents
            WHERE incident_key = :key
              AND lifecycle_status IN ('OPEN','ACKNOWLEDGED','REQUIRES_REVIEW')
            FOR UPDATE
        """),
        {"key": incident_key},
    ).mappings().first()
    if row is not None:
        merged = row["evidence"] if isinstance(row["evidence"], dict) else {}
        merged.update(evidence)
        connection.execute(
            text("""
                UPDATE service_incidents
                SET last_observed_at = :stamp,
                    occurrence_count = :count,
                    evidence = CAST(:evidence AS jsonb),
                    updated_at = :stamp
                WHERE incident_id = :id
            """),
            {
                "stamp": stamp,
                "count": row["occurrence_count"] + 1,
                "evidence": json.dumps(merged),
                "id": row["incident_id"],
            },
        )
        return row["incident_id"]

    incident_id = uuid4()
    connection.execute(
        text("""
            INSERT INTO service_incidents
                (incident_id, incident_key, service, incident_type, severity,
                 lifecycle_status, first_detected_at, last_observed_at,
                 occurrence_count, evidence, created_at, updated_at)
            VALUES
                (:id, :key, :service, :type, :severity, 'OPEN', :stamp,
                 :stamp, 1, CAST(:evidence AS jsonb), :stamp, :stamp)
        """),
        {
            "id": incident_id,
            "key": incident_key,
            "service": service,
            "type": incident_type,
            "severity": severity,
            "stamp": stamp,
            "evidence": json.dumps(evidence),
        },
    )
    _audit(
        connection,
        action="incident_opened",
        target=str(incident_id),
        before=None,
        after={
            "incident_key": incident_key,
            "service": service,
            "incident_type": incident_type,
            "severity": severity,
            "lifecycle_status": "OPEN",
            "evidence": evidence,
        },
    )
    return incident_id


def resolve_verified_incidents(
    connection,
    *,
    service: str,
    evidence: dict,
    resolved_at: datetime | None = None,
) -> int:
    """Resolve open/acknowledged incidents only on positive recovery evidence."""
    stamp = resolved_at or datetime.now(UTC)
    rows = connection.execute(
        text("""
            SELECT incident_id, incident_key, lifecycle_status, evidence
            FROM service_incidents
            WHERE service = :service
              AND lifecycle_status IN ('OPEN','ACKNOWLEDGED')
            FOR UPDATE
        """),
        {"service": service},
    ).mappings().all()
    for row in rows:
        prior = row["evidence"] if isinstance(row["evidence"], dict) else {}
        resolved_evidence = {**prior, "recovery": evidence}
        connection.execute(
            text("""
                UPDATE service_incidents
                SET lifecycle_status = 'RESOLVED', resolved_at = :stamp,
                    last_observed_at = :stamp,
                    evidence = CAST(:evidence AS jsonb), updated_at = :stamp
                WHERE incident_id = :id
            """),
            {
                "stamp": stamp,
                "evidence": json.dumps(resolved_evidence),
                "id": row["incident_id"],
            },
        )
        _audit(
            connection,
            action="incident_resolved",
            target=str(row["incident_id"]),
            before={"lifecycle_status": row["lifecycle_status"], "evidence": prior},
            after={"lifecycle_status": "RESOLVED", "recovery": evidence},
        )
    return len(rows)


def transition_incident(
    engine,
    incident_id: UUID,
    lifecycle_status: str,
    *,
    actor_id: str,
) -> dict:
    """Acknowledge an incident or explicitly flag it for review."""
    if lifecycle_status not in {"ACKNOWLEDGED", "REQUIRES_REVIEW"}:
        raise ValueError("Unsupported manual incident lifecycle transition")
    with engine.begin() as connection:
        row = connection.execute(
            text("""
                SELECT incident_id, lifecycle_status, evidence
                FROM service_incidents WHERE incident_id = :id FOR UPDATE
            """),
            {"id": incident_id},
        ).mappings().first()
        if row is None:
            raise LookupError("Incident not found")
        if row["lifecycle_status"] not in {
            "OPEN", "ACKNOWLEDGED", "REQUIRES_REVIEW"
        }:
            raise ValueError("Resolved incidents cannot be transitioned")
        old = row["lifecycle_status"]
        if old != lifecycle_status:
            connection.execute(
                text("""
                    UPDATE service_incidents SET lifecycle_status = :state,
                        updated_at = now() WHERE incident_id = :id
                """),
                {"state": lifecycle_status, "id": incident_id},
            )
            _audit(
                connection,
                action=(
                    "incident_acknowledged"
                    if lifecycle_status == "ACKNOWLEDGED"
                    else "incident_requires_review"
                ),
                target=str(incident_id),
                before={"lifecycle_status": old},
                after={"lifecycle_status": lifecycle_status, "actor_id": actor_id},
            )
        return {"incident_id": str(incident_id), "lifecycle_status": lifecycle_status}


def record_global_health_change(connection, state: str, evidence: dict) -> None:
    """Audit only actual Global Health state transitions."""
    previous = connection.execute(
        text("""
            SELECT after_state FROM audit_events
            WHERE action = 'global_health_changed'
            ORDER BY occurred_at DESC, id DESC LIMIT 1
        """)
    ).scalar_one_or_none()
    previous_state = previous.get("state") if isinstance(previous, dict) else None
    if previous_state == state:
        return
    _audit(
        connection,
        action="global_health_changed",
        target="global",
        before={"state": previous_state},
        after={"state": state, "evidence": evidence},
    )


def global_health_evidence(connection) -> dict:
    """Compute false-green-safe health from DB, worker, watchdog, and incidents."""
    worker = connection.execute(
        text("""
            SELECT state, heartbeat_at, metadata FROM worker_registry
            WHERE id = 'position-monitor-primary' AND role = 'position_monitor'
        """)
    ).mappings().first()
    heartbeat_age = None
    lock_held = False
    if worker is None:
        worker_state = "FAILED"
    else:
        heartbeat = worker["heartbeat_at"]
        if heartbeat is not None and heartbeat.tzinfo is None:
            heartbeat = heartbeat.replace(tzinfo=UTC)
        heartbeat_age = (
            (datetime.now(UTC) - heartbeat).total_seconds() if heartbeat else None
        )
        metadata = worker["metadata"] if isinstance(worker["metadata"], dict) else {}
        pid = metadata.get("lock_backend_pid")
        if isinstance(pid, int) and not isinstance(pid, bool):
            lock_held = bool(connection.execute(
                text("""
                    SELECT EXISTS (
                        SELECT 1 FROM pg_locks
                        WHERE locktype = 'advisory' AND granted AND pid = :pid
                          AND CAST(classid AS bigint) = (
                              (CAST(:key AS bigint) >> 32) & 4294967295
                          )
                          AND CAST(objid AS bigint) = (
                              CAST(:key AS bigint) & 4294967295
                          )
                          AND objsubid = 1
                    )
                """), {"pid": pid, "key": 74021002}
            ).scalar_one())
        worker_state = worker["state"]
        if heartbeat_age is None or heartbeat_age < 0 or heartbeat_age > 20:
            worker_state = "DEGRADED"
        elif worker_state == "ACTIVE" and not lock_held:
            worker_state = "DEGRADED"

    watchdog = connection.execute(
        text("""
            SELECT state, checked_at FROM service_health
            WHERE service = 'position_worker'
            ORDER BY checked_at DESC, id DESC LIMIT 1
        """)
    ).mappings().first()
    watchdog_age = None
    watchdog_status = "UNVERIFIED"
    if watchdog is not None:
        checked_at = watchdog["checked_at"]
        if checked_at.tzinfo is None:
            checked_at = checked_at.replace(tzinfo=UTC)
        watchdog_age = (datetime.now(UTC) - checked_at).total_seconds()
        if 0 <= watchdog_age <= WATCHDOG_STALE_SECONDS:
            watchdog_status = "CONNECTED" if watchdog["state"] == "CONNECTED" else "DEGRADED"
        else:
            watchdog_status = "STALE"

    critical_count = connection.execute(
        text("""
            SELECT count(*) FROM service_incidents
            WHERE severity = 'CRITICAL'
              AND lifecycle_status IN ('OPEN','ACKNOWLEDGED','REQUIRES_REVIEW')
        """)
    ).scalar_one()
    healthy = (
        worker_state == "ACTIVE"
        and lock_held
        and watchdog_status == "CONNECTED"
        and critical_count == 0
    )
    state = "HEALTHY" if healthy else "DEGRADED"
    evidence = {
        "state": state,
        "position_worker_state": worker_state,
        "heartbeat_age_seconds": heartbeat_age,
        "authoritative_lock_held": lock_held,
        "watchdog_status": watchdog_status,
        "watchdog_age_seconds": watchdog_age,
        "unresolved_critical_incidents": critical_count,
        "database_status": "CONNECTED",
    }
    record_global_health_change(connection, state, evidence)
    return evidence
