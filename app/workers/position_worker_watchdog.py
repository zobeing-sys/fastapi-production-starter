"""Durable position worker incidents, false-green protection, and audit history."""

from __future__ import annotations

import json
import logging
import signal
import time
from datetime import UTC, datetime

from sqlalchemy import text

from app.core.config import get_settings
from app.core.reference_clock import db_now, local_clock_evidence, reference_now
from app.db.session import create_engine_from_settings
from app.services.clock_health import sync_local_clock_drift
from app.services.service_health_retention import purge_service_health
from app.services.service_incidents import (
    global_health_evidence,
    open_or_observe_incident,
    resolve_verified_incidents,
)
from app.workers.position_monitor_worker import (
    LOCK_KEY,
    ROLE,
    WORKER_ID,
    advisory_lock_is_held,
)

LOG = logging.getLogger("fomocopy.position_watchdog")
WATCHDOG_ID = "position-worker-watchdog"
WATCHDOG_INTERVAL_SECONDS = 10
RETENTION_INTERVAL_SECONDS = 3600
HEARTBEAT_STALE_SECONDS = 20
STOP = False


def utc_now() -> datetime:
    """Internal "now": PostgreSQL reference time (see app.core.reference_clock)."""
    return reference_now()


def request_stop(_signum: int, _frame: object) -> None:
    global STOP
    STOP = True


def classify_worker(row, lock_held: bool, now: datetime | None = None) -> tuple[str, str]:
    """Classify worker process evidence only, never trader activity."""
    now = now or utc_now()
    if row is None:
        return "FAILED", "missing heartbeat / worker registry record"
    state = row["state"]
    heartbeat = row["heartbeat_at"]
    if state == "STOPPED":
        return "FAILED", "worker stopped"
    if state == "FAILED":
        return "FAILED", "worker reported failure"
    if heartbeat is None:
        return "FAILED", "missing heartbeat"
    if heartbeat.tzinfo is None:
        heartbeat = heartbeat.replace(tzinfo=UTC)
    age = (now - heartbeat).total_seconds()
    if age < 0 or age > HEARTBEAT_STALE_SECONDS:
        return "DEGRADED", "stale worker heartbeat"
    if state != "ACTIVE":
        return "DEGRADED", f"worker state is {state}"
    if not lock_held:
        return "DEGRADED", "authoritative advisory lock evidence missing"
    return "CONNECTED", "worker heartbeat and advisory lock verified"


def _failure_type(result: dict) -> str:
    reason = result["reason"].lower()
    if "database connectivity" in reason:
        return "DATABASE_CONNECTIVITY_FAILURE"
    if "stale" in reason or "missing heartbeat" in reason:
        return "HEARTBEAT_STALE"
    if "lock" in reason:
        return "AUTHORITATIVE_LOCK_MISSING"
    return "POSITION_WORKER_STOPPED"


def inspect_worker(engine) -> dict:
    """Inspect heartbeat and real PostgreSQL advisory-lock ownership."""
    with engine.connect() as connection:
        row = connection.execute(
            text("""
                SELECT id, role, instance_id, state, heartbeat_at, started_at, metadata
                FROM worker_registry
                WHERE id = :id AND role = :role
            """),
            {"id": WORKER_ID, "role": ROLE},
        ).mappings().first()
        lock_held = False
        lock_pid = None
        if row is not None and isinstance(row["metadata"], dict):
            lock_pid = row["metadata"].get("lock_backend_pid")
        if isinstance(lock_pid, int) and not isinstance(lock_pid, bool):
            lock_held = advisory_lock_is_held(connection, lock_pid, LOCK_KEY)
        # Age the heartbeat (stamped by the worker with the PostgreSQL clock)
        # against the same PostgreSQL clock.
        reference = db_now(connection)
    state, reason = classify_worker(row, lock_held, now=reference)
    return {
        "state": state,
        "reason": reason,
        "worker_id": WORKER_ID,
        "role": ROLE,
        "instance_id": row["instance_id"] if row is not None else None,
        "heartbeat_at": row["heartbeat_at"].isoformat() if row is not None and row["heartbeat_at"] else None,
        "lock_backend_pid": lock_pid,
        "lock_held": lock_held,
    }


def record_watchdog_result(engine, result: dict, latency_ms: int | None = None) -> None:
    """Store every inspection, and deduplicate incident state separately."""
    with engine.begin() as connection:
        # checked_at is aged by the API: stamp it with the PostgreSQL clock.
        checked_at = db_now(connection)
        local_clock = local_clock_evidence()
        detail = json.dumps({**result, "local_clock": local_clock})
        connection.execute(
            text("""
                UPDATE system_connections
                SET state = :state,
                    last_checked_at = :checked_at,
                    last_connected_at = CASE WHEN :connected THEN :checked_at ELSE last_connected_at END,
                    last_error = :error,
                    updated_at = :checked_at
                WHERE id = 'position_worker'
            """),
            {
                "state": result["state"],
                "checked_at": checked_at,
                "connected": result["state"] == "CONNECTED",
                "error": None if result["state"] == "CONNECTED" else result["reason"][:500],
            },
        )
        connection.execute(
            text("""
                INSERT INTO service_health (service, state, latency_ms, detail, checked_at)
                VALUES ('position_worker', :state, :latency, CAST(:detail AS jsonb), :checked_at)
            """),
            {"state": result["state"], "latency": latency_ms,
             "detail": detail, "checked_at": checked_at},
        )
        if result["state"] == "CONNECTED":
            resolve_verified_incidents(
                connection,
                service="position_worker",
                evidence={**result, "verified_at": checked_at.isoformat()},
                resolved_at=checked_at,
            )
        else:
            incident_type = result.get("incident_type") or _failure_type(result)
            open_or_observe_incident(
                connection,
                service="position_worker",
                incident_type=incident_type,
                severity="CRITICAL",
                evidence={**result, "observed_at": checked_at.isoformat()},
                observed_at=checked_at,
            )
        sync_local_clock_drift(
            connection, producer=WATCHDOG_ID, evidence=local_clock,
            stamp=checked_at,
        )
        health = global_health_evidence(connection, now=checked_at)
        connection.execute(
            text("""
                INSERT INTO service_health (service, state, latency_ms, detail, checked_at)
                VALUES ('backend', :state, :latency, CAST(:detail AS jsonb), :checked_at)
            """),
            {"state": "CONNECTED" if health["state"] == "HEALTHY" else "DEGRADED",
             "latency": latency_ms, "detail": json.dumps(health),
             "checked_at": checked_at},
        )
    return None


def inspect_and_record(engine) -> dict:
    """Run one bounded inspection, persisting an incident on failures."""
    started = time.monotonic()
    try:
        result = inspect_worker(engine)
        latency_ms = max(0, int((time.monotonic() - started) * 1000))
    except Exception as exc:
        result = {
            "state": "UNAVAILABLE",
            "reason": f"database connectivity failure: {type(exc).__name__}",
            "incident_type": "DATABASE_CONNECTIVITY_FAILURE",
            "worker_id": WORKER_ID,
            "role": ROLE,
            "instance_id": None,
            "heartbeat_at": None,
            "lock_backend_pid": None,
            "lock_held": False,
        }
        latency_ms = None
        LOG.exception("Watchdog database inspection failed")
        # A failed DB cannot accept a durable incident row; retry and record on recovery.
        try:
            record_watchdog_result(engine, result, latency_ms)
        except Exception:
            LOG.exception("Watchdog result/incident could not be persisted")
        return result
    if result["state"] != "CONNECTED":
        result["incident_type"] = _failure_type(result)
    record_watchdog_result(engine, result, latency_ms)
    return result


def purge_old_health_rows(engine, retention_hours: int) -> None:
    """Purge old service_health rows; a failure never stops the watchdog."""
    try:
        deleted = purge_service_health(engine, retention_hours=retention_hours)
        LOG.info(
            "service_health retention: deleted=%s retention_hours=%s",
            deleted, retention_hours,
        )
    except Exception:
        LOG.exception("service_health retention purge failed")


def run() -> None:
    """Run passive inspection independently of both monitored worker and API."""
    global STOP
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)
    settings = get_settings()
    engine = create_engine_from_settings(settings)
    next_purge = time.monotonic()
    try:
        while not STOP:
            if time.monotonic() >= next_purge:
                purge_old_health_rows(engine, settings.service_health_retention_hours)
                next_purge = time.monotonic() + RETENTION_INTERVAL_SECONDS
            result = inspect_and_record(engine)
            LOG.info("Position worker watchdog state=%s reason=%s", result["state"], result["reason"])
            deadline = time.monotonic() + WATCHDOG_INTERVAL_SECONDS
            while not STOP and time.monotonic() < deadline:
                time.sleep(min(0.5, max(0, deadline - time.monotonic())))
    finally:
        engine.dispose()
        STOP = False


if __name__ == "__main__":
    run()
