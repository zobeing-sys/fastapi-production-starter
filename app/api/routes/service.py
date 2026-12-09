"""Protected service health and incident management endpoints."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request

from app.api.routes.health import feed_status, websocket_evidence
from app.core.dependencies import (
    verify_backend_bearer_token,
    verify_backend_service_token,
)
from app.services.nansen_health import get_nansen_evidence
from app.services.position_reconciliation import resolve_reconciliation_review
from app.services.service_incidents import (
    global_health_evidence,
    transition_incident,
)

router = APIRouter(prefix="/service", tags=["service"])


@router.get("/health", summary="FomoCopy control-plane health check")
def service_health(
    request: Request,
    _: Annotated[None, Depends(verify_backend_service_token)],
) -> dict[str, str]:
    """Protected false-green-safe Global Health response."""
    try:
        feed = feed_status(websocket_evidence(request))
        with request.app.state.engine.connect() as connection:
            evidence = global_health_evidence(connection, feed_status=feed)
        healthy = evidence["state"] == "HEALTHY"
        return {
            "status": "healthy" if healthy else "degraded",
            "service": "fomocopy-backend",
            "authentication": "service-token",
            "trading": "disabled",
            "global_health": evidence["state"],
        }
    except Exception:
        return {
            "status": "unavailable",
            "service": "fomocopy-backend",
            "authentication": "service-token",
            "trading": "disabled",
            "global_health": "UNAVAILABLE",
        }


@router.post("/incidents/{incident_id}/acknowledge")
def acknowledge_incident(
    incident_id: UUID,
    request: Request,
    _: Annotated[None, Depends(verify_backend_bearer_token)],
) -> dict:
    try:
        return transition_incident(
            request.app.state.engine, incident_id, "ACKNOWLEDGED",
            actor_id="authenticated-service",
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="Incident not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/incidents/{incident_id}/requires-review")
def incident_requires_review(
    incident_id: UUID,
    request: Request,
    _: Annotated[None, Depends(verify_backend_bearer_token)],
) -> dict:
    try:
        return transition_incident(
            request.app.state.engine, incident_id, "REQUIRES_REVIEW",
            actor_id="authenticated-service",
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="Incident not found") from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/reconciliation/{wallet}/resolve-review")
def reconciliation_resolve_review(
    wallet: str,
    request: Request,
    _: Annotated[None, Depends(verify_backend_bearer_token)],
) -> dict:
    """Operator review of a reconciliation mismatch (no trading effect).

    Refused unless fresh verified source state was observed after the
    mismatch, i.e. the baseline already converged to current state.
    """
    if (
        not isinstance(wallet, str)
        or len(wallet) != 42
        or not wallet.lower().startswith("0x")
        or any(c not in "0123456789abcdef" for c in wallet.lower()[2:])
    ):
        raise HTTPException(status_code=422, detail="Invalid wallet")
    try:
        return resolve_reconciliation_review(
            request.app.state.engine, wallet, actor_id="authenticated-service"
        )
    except LookupError as exc:
        raise HTTPException(
            status_code=404, detail="No reconciliation evidence"
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/worker-evidence")
def worker_evidence(
    request: Request,
    _: Annotated[None, Depends(verify_backend_bearer_token)],
) -> dict:
    evidence = websocket_evidence(request)
    return {
        "worker_id": evidence["worker_id"],
        "worker_state": "VERIFIED_ACTIVE" if evidence["connected"] else "UNVERIFIED",
        "heartbeat_at": evidence["heartbeat_at"],
        "last_message_at": evidence["last_message_at"],
        "message_count": evidence["message_count"],
        "evidence_valid": evidence["connected"],
    }


@router.get("/nansen-evidence")
def nansen_evidence(
    request: Request,
    _: Annotated[None, Depends(verify_backend_bearer_token)],
) -> dict:
    return get_nansen_evidence(request.app.state.engine)
