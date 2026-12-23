"""Mainnet status (Prompt 5 foundation). Read-only, service token.

There is no route here that funds, authorizes or trades: Mainnet stays
MAINNET_DISABLED until the Prompt 4 re-audit is GO and the owner approves
the next lot. The status shows every gate and why it is closed.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import text

from app.core.dependencies import verify_backend_service_token
from app.decision.pipeline import default_health
from app.mainnet import authorization, capital, readiness

router = APIRouter(prefix="/service/mainnet", tags=["mainnet"])

BANNER = {"environment": "MAINNET", "notice": "MAINNET - REAL MONEY - DISABLED"}


def mainnet_status(connection, owner_id: str, now, *, health: dict) -> dict:
    checks = readiness.funding_checks(connection, owner_id, now, health=health)
    return {
        **BANNER,
        "owner_id": owner_id,
        "state": readiness.current_state(connection, owner_id),
        "can_trade": False,
        "prompt4_verdict": readiness.prompt4_verdict(connection),
        "jurisdiction": readiness.jurisdiction(connection, owner_id),
        "funding_readiness": {
            "status": "READY" if all(c["status"] == readiness.PASS
                                     for c in checks) else "NOT_READY",
            "checks": checks,
        },
        "live_authorization_blockers": readiness.live_blockers(
            connection, owner_id, now, health=health),
        "capital_profile": capital.profile(),
        "traders": authorization.traders(connection, owner_id),
        "assets": authorization.assets(connection),
        "mainnet_orders": connection.execute(text(
            "SELECT count(*) FROM execution_orders WHERE environment = 'MAINNET'"
        )).scalar_one(),
    }


@router.get("/status")
def status(
    request: Request,
    _: Annotated[None, Depends(verify_backend_service_token)],
    owner_id: Annotated[str, Query(min_length=1, max_length=50)],
) -> dict:
    with request.app.state.engine.connect() as connection:
        now = connection.execute(text("SELECT now()")).scalar_one()
        return mainnet_status(connection, owner_id, now,
                              health=default_health(connection, now))
