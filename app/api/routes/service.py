from typing import Annotated

from fastapi import APIRouter, Depends

from app.core.dependencies import verify_backend_service_token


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
    """
    Protected health endpoint for the FomoCopy Base44 control plane.

    Requires a valid X-Service-Token header matching the
    BACKEND_SERVICE_TOKEN stored securely in the backend environment.
    """

    return {
        "status": "ok",
        "service": "fomocopy-backend",
        "authentication": "service-token",
        "trading": "disabled",
    }
