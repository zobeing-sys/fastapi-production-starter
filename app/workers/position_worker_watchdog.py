"""Independent passive watchdog for the position-monitor worker.

Run separately from the position worker:
    python -m app.workers.position_worker_watchdog

This module performs PostgreSQL reads/writes only. It never observes trader
positions or calls an exchange API.
"""

from __future__ import annotations

import json
import logging
import signal
import time
from datetime import datetime, timezone

from sqlalchemy import create_engine, text

from app.core.config import get_settings
from app.db.session import create_engine_from_settings
from app.workers.position_monitor_worker import LOCK_KEY, ROLE, WORKER_ID

LOG = logging.getLogger("fomocopy.position_watchdog")
WATCHDOG_INTERVAL_SECONDS = 10
HEARTBEAT_STALE_SECONDS = 20
STOP = False


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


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
        heartbeat = heartbeat.replace(tzinfo=timezone.utc)
    age = (now - heartbeat).total_seconds()
    if age < 0 or age > HEARTBEAT_STALE_SECONDS:
        return "DEGRADED", "stale worker heartbeat"
    if state != "ACTIVE":
        return "DEGRADED", f"worker state is {state}"
    if not lock_held:
        return "DEGRADED", "authoritative advisory lock evidence missing"
    return "CONNECTED", "worker heartbeat and advisory lock verified"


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
            lock_held = bool(
                connection.execute(
                    text("""
                        SELECT EXISTS (
                            SELECT 1 FROM pg_locks
                            WHERE locktype = 'advisory' AND granted
                              AND pid = :pid
                              AND classid::bigint = ((:key::bigint >> 32) & 4294967295)
                              AND objid::bigint = (:key::bigint & 4294967295)
                              AND objsubid = 1
                        )
                    """),
                    {"pid": lock_pid, "key": LOCK_KEY},
                ).scalar_one()
            )
    state, reason = classify_worker(row, lock_held)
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
    """Persist passive watchdog evidence using existing health tables."""
    checked_at = utc_now()
    detail = json.dumps(result)
    with engine.begin() as connection:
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
            {
                "state": result["state"],
                "latency": latency_ms,
                "detail": detail,
                "checked_at": checked_at,
            },
        )


def inspect_and_record(engine) -> dict:
    """Run one bounded inspection and persist its result."""
    started = time.monotonic()
    try:
        result = inspect_worker(engine)
        latency_ms = max(0, int((time.monotonic() - started) * 1000))
    except Exception as exc:
        result = {
            "state": "UNAVAILABLE",
            "reason": f"database connectivity lost: {type(exc).__name__}",
            "worker_id": WORKER_ID,
            "role": ROLE,
            "instance_id": None,
            "heartbeat_at": None,
            "lock_backend_pid": None,
            "lock_held": False,
        }
        latency_ms = None
        LOG.exception("Watchdog database inspection failed")
        # Can't persist this state while PostgreSQL is unreachable; retry next cycle.
        try:
            record_watchdog_result(engine, result, latency_ms)
        except Exception:
            LOG.exception("Watchdog result could not be persisted")
        return result
    record_watchdog_result(engine, result, latency_ms)
    return result


def run() -> None:
    """Run passive inspection independently of both monitored worker and API."""
    global STOP
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)
    engine = create_engine_from_settings(get_settings())
    try:
        while not STOP:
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
