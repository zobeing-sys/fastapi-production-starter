from typing import Annotated

from fastapi import APIRouter, Depends, Request

from app.api.routes.health import websocket_evidence

from app.core.dependencies import (
    verify_backend_bearer_token,
    verify_backend_service_token,
)


router = APIRouter(
    prefix="/service",
    tags=["service"],
)


@router.get(
    "/health",
    summary="FomoCopy control-plane health check",
)
def service_health(
    _: Annotated[
        None,
        Depends(verify_backend_service_token),
    ],
) -> dict[str, str]:

    return {
        "status": "ok",
        "service": "fomocopy-backend",
        "authentication": "service-token",
        "trading": "disabled",
    }


@router.get(
    "/worker-evidence",
    summary="Read-only public market worker evidence",
)
def worker_evidence(
    request: Request,
    _: Annotated[
        None,
        Depends(verify_backend_bearer_token),
    ],
) -> dict:

    evidence = websocket_evidence(request)

    return {
        "worker_id": evidence["worker_id"],
        "worker_state": (
            "VERIFIED_ACTIVE"
            if evidence["connected"]
            else "UNVERIFIED"
        ),
        "heartbeat_at": evidence["heartbeat_at"],
        "last_message_at": evidence["last_message_at"],
        "message_count": evidence["message_count"],
        "evidence_valid": evidence["connected"],
    }
