from typing import Annotated

from fastapi import APIRouter, Depends, Request

from app.api.routes.health import websocket_evidence

from app.core.dependencies import (
    verify_backend_bearer_token,
    verify_backend_service_token,
)

from app.services.nansen_health import get_nansen_evidence


router = APIRouter(
    prefix="/service",
    tags=["service"],
)


# ============================================================
# EXISTING SERVICE HEALTH
# ============================================================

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
    """
    Protected health endpoint for the FomoCopy
    Base44 control plane.

    Requires the existing X-Service-Token authentication.
    """

    return {
        "status": "ok",
        "service": "fomocopy-backend",
        "authentication": "service-token",
        "trading": "disabled",
    }


# ============================================================
# HYPERLIQUID WORKER EVIDENCE
# ============================================================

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
    """
    Return persisted Hyperliquid worker evidence.

    No trading or signing operations are performed.
    """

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


# ============================================================
# NANSEN AUTHENTICATION EVIDENCE
# ============================================================

@router.get(
    "/nansen-evidence",
    summary="Read-only Nansen authentication evidence",
)
def nansen_evidence(
    request: Request,
    _: Annotated[
        None,
        Depends(verify_backend_bearer_token),
    ],
) -> dict:
    """
    Return persisted Nansen authentication evidence.

    No external Nansen API request is performed.
    No API key or secret is exposed.
    No trading operation is performed.
    """

    return get_nansen_evidence(
        request.app.state.engine
    )
