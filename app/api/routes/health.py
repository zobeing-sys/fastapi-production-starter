"""Health endpoints with false-green prevention for critical worker readiness."""

from datetime import UTC, datetime, timezone
from time import monotonic

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy import inspect, text

from app import __version__
from app.core.dependencies import verify_backend_bearer_token
from app.core.reference_clock import db_now
from app.services.day1_readiness import unavailable_readiness
from app.services.nansen_health import get_nansen_evidence
from app.services.service_incidents import global_health_evidence

router = APIRouter(tags=["health"])
PROCESS_STARTED_AT = monotonic()
SERVICE_NAME = "fomocopy-backend"


def utc_now_string() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def database_ok(request: Request) -> bool:
    try:
        with request.app.state.engine.connect() as db:
            db.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


def nansen_status(request: Request) -> str:
    return get_nansen_evidence(request.app.state.engine)["nansen_status"]


def websocket_evidence(request: Request) -> dict:
    result = {
        "connected": False,
        "worker_id": None,
        "heartbeat_at": None,
        "last_message_at": None,
        "message_count": 0,
        "feed_age_seconds": None,
    }
    try:
        with request.app.state.engine.connect() as db:
            row = db.execute(text("""
                SELECT w.id, w.state AS worker_state, w.heartbeat_at, w.metadata,
                       s.state AS connection_state
                FROM worker_registry w
                JOIN system_connections s ON s.id = 'hyperliquid_websocket'
                WHERE w.role = 'market_data' AND w.state = 'ACTIVE'
                ORDER BY w.heartbeat_at DESC LIMIT 1
            """)).mappings().first()
            # Age the market worker's rows against the same PostgreSQL
            # clock that stamped them, never this container's clock.
            now = db_now(db)
        if not row:
            return result
        metadata = row["metadata"] if isinstance(row["metadata"], dict) else {}
        count = metadata.get("message_count", 0)
        last_raw = metadata.get("last_message_at")
        last_message = (
            datetime.fromisoformat(last_raw.replace("Z", "+00:00"))
            if isinstance(last_raw, str)
            else None
        )
        heartbeat = row["heartbeat_at"]
        if heartbeat and heartbeat.tzinfo is None:
            heartbeat = heartbeat.replace(tzinfo=UTC)
        if last_message and last_message.tzinfo is None:
            last_message = last_message.replace(tzinfo=UTC)
        valid_count = count if isinstance(count, int) and not isinstance(count, bool) else 0
        result.update({
            "worker_id": row["id"],
            "heartbeat_at": heartbeat.isoformat() if heartbeat else None,
            "last_message_at": last_message.isoformat() if last_message else None,
            "message_count": valid_count,
        })
        if not heartbeat or not last_message:
            return result
        heartbeat_age = (now - heartbeat).total_seconds()
        message_age = (now - last_message).total_seconds()
        result["feed_age_seconds"] = max(0, int(message_age))
        result["connected"] = (
            row["worker_state"] == "ACTIVE"
            and row["connection_state"] == "CONNECTED"
            and metadata.get("socket_state") == "CONNECTED"
            and valid_count > 0
            and 0 <= heartbeat_age <= 30
            and 0 <= message_age <= 45
        )
    except Exception:
        return result
    return result


def feed_status(websocket: dict) -> str:
    """Market-feed evidence for Global Health; VERIFIED only when proven."""
    if websocket.get("connected") is True:
        return "VERIFIED"
    if websocket.get("last_message_at"):
        return "STALE"
    return "UNVERIFIED"


def trading_health_payload(global_evidence: dict, websocket: dict) -> dict:
    """Build truthful, fail-closed foundation health without unsupported claims.

    "healthy" requires Global Health HEALTHY, which in turn requires every
    critical evidence item to be VERIFIED. Evidence without a producer is
    reported as UNVERIFIED / NOT_AVAILABLE and is never fabricated.
    """
    global_state = global_evidence.get("state", "UNAVAILABLE")
    critical = global_evidence.get("critical_evidence")
    critical = critical if isinstance(critical, dict) else {}
    critical_verified = bool(critical) and all(
        value == "VERIFIED" for value in critical.values()
    )
    database_status = global_evidence.get("database_status", "UNAVAILABLE")
    worker_state = global_evidence.get("position_worker_state", "UNVERIFIED")
    watchdog_status = global_evidence.get("watchdog_status", "UNVERIFIED")
    lock_held = global_evidence.get("authoritative_lock_held") is True
    websocket_connected = websocket.get("connected") is True
    critical_count = global_evidence.get("unresolved_critical_incidents")
    healthy = (
        global_state == "HEALTHY"
        and database_status == "CONNECTED"
        and worker_state == "ACTIVE"
        and watchdog_status == "CONNECTED"
        and lock_held
        and websocket_connected
        and isinstance(critical_count, int)
        and not isinstance(critical_count, bool)
        and critical_count == 0
        and critical_verified
    )
    feed_age = websocket.get("feed_age_seconds")
    readiness = global_evidence.get("execution_readiness_detail")
    if not isinstance(readiness, dict):
        readiness = unavailable_readiness(
            "database_unavailable" if database_status != "CONNECTED"
            else "readiness_unavailable"
        )
    signals = global_evidence.get("signal_states")
    signals = signals if isinstance(signals, dict) else {}
    rate_limit = global_evidence.get("rate_limit")
    rate_limit = rate_limit if isinstance(rate_limit, dict) else {}
    detail = global_evidence.get("critical_evidence_detail")
    detail = detail if isinstance(detail, dict) else {}
    source_detail = detail.get("source_state")
    source_detail = source_detail if isinstance(source_detail, dict) else {}
    last_good_sync = (
        source_detail.get("oldest_success_at")
        if critical.get("source_state") == "VERIFIED"
        else None
    )
    return {
        "status": "healthy" if healthy else "degraded",
        "service": SERVICE_NAME,
        "authentication": "service-token",
        "trading": "disabled",
        "backend_status": global_state,
        "database_status": database_status,
        "websocket_status": "CONNECTED" if websocket_connected else "UNVERIFIED",
        "feed_freshness": (
            f"FRESH ({feed_age}s)" if websocket_connected and feed_age is not None
            else "STALE" if websocket.get("last_message_at") else "UNVERIFIED"
        ),
        "source_state_status": critical.get("source_state", "UNVERIFIED"),
        "reconciliation_status": critical.get("reconciliation", "UNVERIFIED"),
        "watchdog_status": watchdog_status,
        "asset_risk_service_status": critical.get("asset_risk", "NOT_AVAILABLE"),
        # Per-asset coverage and gate, reported separately from service
        # availability: a healthy service never implies a safe asset.
        "asset_risk_coverage": {
            key: (detail.get("asset_risk") or {}).get(key)
            for key in ("observed_assets", "registered_assets", "risk_states",
                        "critical_coverage_verified_assets", "critical_categories",
                        "per_category", "risk_approval", "asset_safety_implied",
                        "policy_version")
        } if isinstance(detail.get("asset_risk"), dict) else {},
        "asset_risk_gate": global_evidence.get(
            "asset_risk_gate", {"status": "UNAVAILABLE", "execution": "DISABLED"}),
        "clock_health": critical.get("clock", "UNVERIFIED"),
        "execution_readiness": "DISABLED",
        # Informational Day-1 foundation readiness; never enables trading.
        "execution_readiness_state": readiness.get("state", "BLOCKED_SAFE_MODE"),
        "execution_readiness_blocked_by": readiness.get("blocked_by", []),
        "execution_readiness_components": readiness.get("components", {}),
        "execution_readiness_blockers": readiness.get("blockers", {}),
        "feed_class_status": global_evidence.get("feed_class_status", {}),
        "feed_class_freshness": global_evidence.get("feed_freshness", {}),
        "signal_states": {
            name: value.get("state")
            for name, value in signals.items()
            if isinstance(value, dict)
        },
        "signal_state_detail": signals,
        "reconciliation_state": global_evidence.get("reconciliation_state"),
        "reconciliation_vocabulary": global_evidence.get(
            "reconciliation_vocabulary", {}
        ),
        "rate_limit_status": rate_limit.get("status", "UNVERIFIED"),
        "rate_limit": rate_limit,
        "last_good_sync_at": last_good_sync or "NOT_AVAILABLE",
        "new_risk_gate": global_evidence.get("new_risk_gate", "BLOCKED"),
        "critical_incident_count": (
            critical_count if isinstance(critical_count, int) else "UNAVAILABLE"
        ),
        "authoritative_lock_held": lock_held,
        "position_worker_state": worker_state,
        "global_health_state": global_state,
        "critical_evidence": critical,
        "critical_evidence_detail": detail,
        "unverified_critical_evidence": (
            sorted(name for name, value in critical.items() if value != "VERIFIED")
            if critical
            else ["all"]
        ),
        "health_reasons": global_evidence.get("reasons", []),
        "checked_at": utc_now_string(),
    }


@router.get("/health")
def legacy_health() -> dict[str, str]:
    # Compatibility liveness endpoint intentionally remains DB-independent.
    return {"status": "ok"}


@router.get("/health/live")
def health_live() -> dict[str, str | int]:
    return {
        "status": "live",
        "service": SERVICE_NAME,
        "version": normalize_version(__version__),
        "uptime_seconds": max(0, int(monotonic() - PROCESS_STARTED_AT)),
        "checked_at": utc_now_string(),
    }


@router.get("/health/ready")
def health_ready(request: Request, response: Response) -> dict:
    db_status = "unreachable"
    latency = None
    migrations = "pending"
    started = monotonic()
    worker_evidence = None
    global_state = "UNAVAILABLE"
    feed = feed_status(websocket_evidence(request))
    try:
        with request.app.state.engine.connect() as db:
            db.execute(text("SELECT 1"))
            latency = max(0, int((monotonic() - started) * 1000))
            db_status = "ok"
            if inspect(db).has_table("alembic_version"):
                version = db.execute(
                    text("SELECT version_num FROM alembic_version LIMIT 1")
                ).scalar_one_or_none()
                migrations = "applied" if version else "pending"
            else:
                migrations = "not_configured"
            global_evidence = global_health_evidence(db, feed_status=feed)
            worker_evidence = global_evidence
            global_state = global_evidence["state"]
    except Exception:
        db_status = "unreachable"
        latency = None

    ready = db_status == "ok" and migrations == "applied" and global_state == "HEALTHY"
    if not ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return {
        "ready": ready,
        "status": "ready" if ready else "not_ready",
        "service": SERVICE_NAME,
        "database_status": db_status,
        "database_latency_ms": latency,
        "migrations_status": migrations,
        "global_health": global_state,
        "position_worker_evidence": worker_evidence,
        "checked_at": utc_now_string(),
    }


@router.get("/health/trading", dependencies=[Depends(verify_backend_bearer_token)])
def health_trading(request: Request) -> dict:
    """Authenticated foundation evidence; execution remains disabled."""
    websocket = websocket_evidence(request)
    try:
        with request.app.state.engine.connect() as connection:
            connection.execute(text("SELECT 1"))
            evidence = global_health_evidence(
                connection, feed_status=feed_status(websocket)
            )
    except Exception:
        evidence = {
            "state": "UNAVAILABLE",
            "database_status": "UNAVAILABLE",
            "position_worker_state": "UNVERIFIED",
            "watchdog_status": "UNVERIFIED",
            "authoritative_lock_held": False,
            "unresolved_critical_incidents": "UNAVAILABLE",
        }
    return trading_health_payload(evidence, websocket)


def normalize_version(version: str) -> str:
    parts = version.strip().lstrip("v").split(".")
    values = []
    for part in parts[:3]:
        digits = "".join(c for c in part if c.isdigit())
        values.append(digits or "0")
    while len(values) < 3:
        values.append("0")
    return ".".join(values)
