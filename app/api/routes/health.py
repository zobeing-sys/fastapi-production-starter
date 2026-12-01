from datetime import datetime, timezone
from time import monotonic

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy import inspect, text

from app import __version__
from app.core.dependencies import verify_backend_bearer_token


router = APIRouter(tags=["health"])

PROCESS_STARTED_AT = monotonic()
SERVICE_NAME = "fomocopy-backend"


def utc_now_string() -> str:
    return datetime.now(timezone.utc).isoformat().replace(
        "+00:00", "Z"
    )


def database_ok(request: Request) -> bool:
    try:
        with request.app.state.engine.connect() as db:
            db.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


def nansen_status(request: Request) -> str:
    try:
        with request.app.state.engine.connect() as db:
            row = db.execute(
                text("""
                    SELECT state, last_checked_at
                    FROM system_connections
                    WHERE id = 'nansen'
                """)
            ).mappings().first()

        if not row or not row["last_checked_at"]:
            return "unverified"

        age = (
            datetime.now(timezone.utc)
            - row["last_checked_at"]
        ).total_seconds()

        if not 0 <= age <= 60:
            return "unverified"

        if row["state"] == "CONNECTED":
            return "ok"

        if row["state"] == "NOT_CONFIGURED":
            return "not_configured"

        return "error"

    except Exception:
        return "unverified"


def websocket_evidence(request: Request) -> dict:
    result = {
        "connected": False,
        "worker_id": None,
        "heartbeat_at": None,
        "last_message_at": None,
        "message_count": 0,
    }

    try:
        with request.app.state.engine.connect() as db:
            row = db.execute(
                text("""
                    SELECT
                        w.id,
                        w.state AS worker_state,
                        w.heartbeat_at,
                        w.metadata,
                        s.state AS connection_state
                    FROM worker_registry w
                    JOIN system_connections s
                        ON s.id = 'hyperliquid_websocket'
                    WHERE w.role = 'market_data'
                      AND w.state = 'ACTIVE'
                    ORDER BY w.heartbeat_at DESC
                    LIMIT 1
                """)
            ).mappings().first()

        if not row:
            return result

        metadata = (
            row["metadata"]
            if isinstance(row["metadata"], dict)
            else {}
        )

        count = metadata.get("message_count", 0)

        last_raw = metadata.get("last_message_at")

        last_message = (
            datetime.fromisoformat(
                last_raw.replace("Z", "+00:00")
            )
            if isinstance(last_raw, str)
            else None
        )

        heartbeat = row["heartbeat_at"]

        if heartbeat and heartbeat.tzinfo is None:
            heartbeat = heartbeat.replace(
                tzinfo=timezone.utc
            )

        if last_message and last_message.tzinfo is None:
            last_message = last_message.replace(
                tzinfo=timezone.utc
            )

        valid_count = (
            count
            if isinstance(count, int)
            and not isinstance(count, bool)
            else 0
        )

        result.update({
            "worker_id": row["id"],
            "heartbeat_at": (
                heartbeat.isoformat()
                if heartbeat
                else None
            ),
            "last_message_at": (
                last_message.isoformat()
                if last_message
                else None
            ),
            "message_count": valid_count,
        })

        if not heartbeat or not last_message:
            return result

        current_time = datetime.now(timezone.utc)

        heartbeat_age = (
            current_time - heartbeat
        ).total_seconds()

        message_age = (
            current_time - last_message
        ).total_seconds()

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


@router.get("/health")
def legacy_health() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/health/live")
def health_live() -> dict[str, str | int]:
    return {
        "status": "live",
        "service": SERVICE_NAME,
        "version": normalize_version(__version__),
        "uptime_seconds": max(
            0,
            int(monotonic() - PROCESS_STARTED_AT),
        ),
        "checked_at": utc_now_string(),
    }


@router.get("/health/ready")
def health_ready(
    request: Request,
    response: Response,
) -> dict[str, str | int | bool | None]:

    db_status = "unreachable"
    latency = None
    migrations = "pending"

    started = monotonic()

    try:
        with request.app.state.engine.connect() as db:
            db.execute(text("SELECT 1"))

            latency = max(
                0,
                int((monotonic() - started) * 1000),
            )

            db_status = "ok"

            if inspect(db).has_table("alembic_version"):
                version = db.execute(
                    text(
                        "SELECT version_num "
                        "FROM alembic_version LIMIT 1"
                    )
                ).scalar_one_or_none()

                migrations = (
                    "applied" if version else "pending"
                )

            else:
                migrations = "not_configured"

    except Exception:
        db_status = "unreachable"
        latency = None

    ready = (
        db_status == "ok"
        and migrations == "applied"
    )

    if not ready:
        response.status_code = (
            status.HTTP_503_SERVICE_UNAVAILABLE
        )

    return {
        "ready": ready,
        "status": "ready" if ready else "not_ready",
        "service": SERVICE_NAME,
        "database_status": db_status,
        "database_latency_ms": latency,
        "migrations_status": migrations,
        "checked_at": utc_now_string(),
    }


@router.get(
    "/health/trading",
    dependencies=[Depends(verify_backend_bearer_token)],
)
def health_trading(request: Request) -> dict[str, str]:

    evidence = websocket_evidence(request)

    return {
        "status": "ok",
        "service": SERVICE_NAME,
        "authentication": "service-token",
        "trading": "disabled",
        "database_status": (
            "ok" if database_ok(request) else "unreachable"
        ),
        "nansen_status": nansen_status(request),
        "websocket_status": (
            "connected"
            if evidence["connected"]
            else "disconnected"
        ),
        "new_risk_status": "NOT_IMPLEMENTED_YET",
        "checked_at": utc_now_string(),
    }


def normalize_version(version: str) -> str:
    parts = version.strip().lstrip("v").split(".")

    values = []

    for part in parts[:3]:
        digits = "".join(
            c for c in part if c.isdigit()
        )
        values.append(digits or "0")

    while len(values) < 3:
        values.append("0")

    return ".".join(values)
