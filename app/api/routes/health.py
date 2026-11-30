from fastapi import APIRouter, Request

from app import __version__
from app.core.config import Settings
from app.schemas.meta import HealthResponse, RootResponse

router = APIRouter()


@router.get("/", response_model=RootResponse)
def read_root(request: Request) -> RootResponse:
    settings: Settings = request.app.state.settings
    return RootResponse(
        name=settings.app_name,
        version=__version__,
        docs_url="/docs",
    )


@router.get("/health", response_model=HealthResponse)
def read_health() -> HealthResponse:
    """Liveness check. Does not query the database."""
    return HealthResponse(status="ok")
