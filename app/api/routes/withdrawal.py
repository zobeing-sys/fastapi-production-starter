"""Withdrawal routes (Prompt 6 foundation). Read-only, service token.

Nothing here moves money: there is no transfer, withdrawal or payout route
until a route is PRODUCTION_VALIDATED and Prompt 5's audit is GO.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from sqlalchemy import text

from app.core.dependencies import verify_backend_service_token
from app.withdrawal.health import withdrawal_health

router = APIRouter(prefix="/service/withdrawal", tags=["withdrawal"])


@router.get("/health")
def health(
    request: Request,
    _: Annotated[None, Depends(verify_backend_service_token)],
) -> dict:
    with request.app.state.engine.connect() as connection:
        return withdrawal_health(connection)


@router.get("/history")
def history(
    request: Request,
    _: Annotated[None, Depends(verify_backend_service_token)],
    limit: int = 50,
) -> dict:
    """Withdrawal intents, newest first, with masked destinations only."""
    with request.app.state.engine.connect() as connection:
        rows = connection.execute(text("""
            SELECT w.fomocopy_withdrawal_id, w.status, w.crypto_amount,
                   w.source_asset, w.destination_type, b.masked_destination,
                   w.fiat_currency, w.expected_fiat_amount,
                   w.actual_fiat_amount, w.failure_reason, w.created_at,
                   w.completed_at
            FROM withdrawals w
            JOIN beneficiaries b ON b.beneficiary_id = w.beneficiary_id
            ORDER BY w.created_at DESC LIMIT :n
        """), {"n": max(1, min(limit, 200))}).mappings().all()
    return {"withdrawals": [
        {k: (str(v) if v is not None and k not in ("status",) else v)
         for k, v in row.items()} for row in rows]}
