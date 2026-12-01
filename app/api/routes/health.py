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
        with request.app.state.engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


def observed_connection(
    request: Request,
    service: str,
) -> str:
    try:
        with request.app.state.engine.connect() as connection:
            row = connection.execute(
                text(
                    "SELECT state, last_checked_at "
                    "FROM system_connections "
                    "WHERE id = :service"
                ),
                {"service": service},
            ).first()

        if row is None or row.last_checked_at is None:
            return "unknown"

        checked_at = row.last_checked_at

        if checked_at.tzinfo is None:
            checked_at = checked_at.replace(
                tzinfo=timezone.utc
            )

        age = (
            datetime.now(timezone.utc) - checked_at
        ).total_seconds()

        if age < 0 or age > 60:
            return "stale"

        return row.state

    except Exception:
        return "unknown"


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
        with request.app.state.engine.connect() as connection:
            connection.execute(text("SELECT 1"))

            latency = max(
                0,
                int((monotonic() - started) * 1000),
            )

            db_status = "ok"

            if inspect(connection).has_table("alembic_version"):
                version = connection.execute(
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
    dependencies=[
        Depends(verify_backend_bearer_token)
    ],
)
def health_trading(
    request: Request,
) -> dict[str, str]:

    nansen = observed_connection(
        request, "nansen"
    )

    websocket = observed_connection(
        request, "hyperliquid_websocket"
    )

    return {
        "status": "ok",
        "service": SERVICE_NAME,
        "authentication": "service-token",
        "trading": "disabled",

        "database_status": (
            "ok"
            if database_ok(request)
            else "unreachable"
        ),

        "nansen_status": (
            "ok"
            if nansen == "CONNECTED"
            else (
                "not_configured"
                if nansen == "NOT_CONFIGURED"
                else "unverified"
            )
        ),

        "websocket_status": (
            "connected"
            if websocket == "CONNECTED"
            else (
                "not_configured"
                if websocket == "NOT_CONFIGURED"
                else "disconnected"
            )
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
