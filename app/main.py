"""
FomoCopy V1 - FastAPI Application.

Trader discovery and follow management.
Asset Registry and Asset Risk API.

NO TRADING.
NO SIGNING.
NO ORDER EXECUTION.
NO FUNDS MOVEMENT.
"""

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app import __version__

from app.api.routes.health import router as health_router
from app.api.routes.service import router as service_router
from app.api.routes.traders import router as traders_router
from app.api.routes.assets import router as assets_router

from app.core.config import Settings, get_settings

from app.db.session import (
    create_engine_from_settings,
    create_session_factory,
)


def create_app(
    settings: Settings | None = None,
) -> FastAPI:

    current_settings = settings or get_settings()

    engine = create_engine_from_settings(
        current_settings
    )

    application = FastAPI(
        title="FomoCopy Backend",
        version=__version__,
        debug=current_settings.debug,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    application.state.settings = current_settings

    application.state.engine = engine

    application.state.session_factory = (
        create_session_factory(engine)
    )

    configure_cors(
        application,
        current_settings,
    )

    # Infrastructure endpoints.
    application.include_router(health_router)
    application.include_router(service_router)

    # Cached trader discovery and follow.
    application.include_router(traders_router)

    # Asset Registry and Asset Risk.
    # Authenticated, read-only endpoints.
    application.include_router(assets_router)

    return application


def configure_cors(
    application: FastAPI,
    settings: Settings,
) -> None:

    origins = settings.cors_origin_list

    if not origins:
        return

    application.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )


app = create_app()
