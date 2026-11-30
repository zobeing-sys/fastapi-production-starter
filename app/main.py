from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app import __version__
from app.api.routes.auth import router as auth_router
from app.api.routes.health import router as health_router
from app.api.routes.service import router as service_router
from app.api.routes.tasks import router as tasks_router
from app.core.config import Settings, get_settings
from app.db.session import create_engine_from_settings, create_session_factory


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    yield
    engine = getattr(application.state, "engine", None)
    if engine is not None:
        engine.dispose()


def create_app(settings: Settings | None = None) -> FastAPI:
    current_settings = settings or get_settings()

    engine = create_engine_from_settings(current_settings)

    application = FastAPI(
        title=current_settings.app_name,
        version=__version__,
        debug=current_settings.debug,
        lifespan=lifespan,
    )

    application.state.settings = current_settings
    application.state.engine = engine
    application.state.session_factory = create_session_factory(engine)

    _configure_cors(application, current_settings)

    application.include_router(health_router)
    application.include_router(auth_router)
    application.include_router(tasks_router)

    # FomoCopy Base44 control-plane endpoints.
    # These endpoints enforce BACKEND_SERVICE_TOKEN authentication.
    application.include_router(service_router)

    return application


def _configure_cors(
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
        allow_headers)


app = create_app()
