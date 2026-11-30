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
        "+00:00",
        "Z",
    )


@router.get("/health")
def legacy_health() -> dict[str, str]:
    return {
        "status": "ok",
    }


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
    database_status = "unreachable"
    database_latency_ms = None
    migrations_status = "pending"

    started_at = monotonic()

    try:
        engine = request.app.state.engine

        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))

            database_latency_ms = max(
                0,
                int(
                    (monotonic() - started_at)
                    * 1000
                ),
            )

            database_status = "ok"

            inspector = inspect(connection)

            if inspector.has_table("alembic_version"):
                migration_row = connection.execute(
                    text(
                        "SELECT version_num "
                        "FROM alembic_version "
                        "LIMIT 1"
                    )
                ).first()

                migrations_status = (
                    "applied"
                    if migration_row
                    else "pending"
                )

            else:
                migrations_status = "not_configured"

    except Exception:
        database_status = "unreachable"
        database_latency_ms = None

    ready = (
        database_status == "ok"
        and migrations_status == "applied"
    )

    if not ready:
        response.status_code = (
            status.HTTP_503_SERVICE_UNAVAILABLE
        )

    return {
        "ready": ready,
        "status": (
            "ready"
            if ready
            else "not_ready"
        ),
        "service": SERVICE_NAME,
        "database_status": database_status,
        "database_latency_ms": database_latency_ms,
        "migrations_status": migrations_status,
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
    database_status = "unreachable"

    try:
        engine = request.app.state.engine

        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))

        database_status = "ok"

    except Exception:
        database_status = "unreachable"

    return {
        "status": "ok",
        "service": SERVICE_NAME,
        "authentication": "service-token",
        "trading": "disabled",
        "database_status": database_status,
        "nansen_status": "not_configured",
        "websocket_status": "not_implemented_yet",
        "new_risk_status": "NOT_IMPLEMENTED_YET",
        "checked_at": utc_now_string(),
    }


def normalize_version(
    version: str,
) -> str:
    parts = (
        version
        .strip()
        .lstrip("v")
        .split(".")
    )

    numeric_parts = []

    for part in parts[:3]:
        digits = "".join(
            character
            for character in part
            if character.isdigit()
        )

        numeric_parts.append(
            digits or "0"
        )

    while len(numeric_parts) < 3:
        numeric_parts.append("0")

    return ".".join(numeric_parts)
