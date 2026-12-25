"""
FomoCopy V1 - FastAPI Application.

Trader discovery and follow management.
Asset Registry, Asset Risk API and monitoring Watchlist API.

NO TRADING. NO SIGNING. NO ORDERS. NO FUNDS MOVEMENT.
"""

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app import __version__
from app.api.routes.assets import router as assets_router
from app.api.routes.auto_selection import router as auto_selection_router
from app.api.routes.health import router as health_router
from app.api.routes.mainnet import router as mainnet_router
from app.api.routes.memecoin import router as memecoin_router
from app.api.routes.service import router as service_router
from app.api.routes.shadow import router as shadow_router
from app.api.routes.testnet import router as testnet_router
from app.api.routes.traders import router as traders_router
from app.api.routes.trend_trial import router as trend_trial_router
from app.api.routes.watchlist import router as watchlist_router
from app.api.routes.withdrawal import router as withdrawal_router
from app.api.routes.withdrawal_wallet import router as withdrawal_wallet_router
from app.core.config import Settings, get_settings
from app.db.session import create_engine_from_settings, create_session_factory


def create_app(settings: Settings | None = None) -> FastAPI:
    current_settings = settings or get_settings()
    engine = create_engine_from_settings(current_settings)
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
    application.state.session_factory = create_session_factory(engine)
    configure_cors(application, current_settings)

    application.include_router(health_router)
    application.include_router(service_router)
    application.include_router(testnet_router)
    application.include_router(traders_router)
    application.include_router(assets_router)
    application.include_router(watchlist_router)
    application.include_router(auto_selection_router)
    application.include_router(withdrawal_router)
    application.include_router(withdrawal_wallet_router)
    application.include_router(trend_trial_router)
    application.include_router(mainnet_router)
    application.include_router(memecoin_router)
    if current_settings.shadow_api_enabled:
        application.include_router(shadow_router)
    return application


def configure_cors(application: FastAPI, settings: Settings) -> None:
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
