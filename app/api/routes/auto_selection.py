"""Base44 bridge for the owner's single automatic-selection authorization.

``POST /service/auto-selection`` records, with a v2 owner signature over the
exact body, that the owner turns automatic trader selection on or off. On, it
replaces the per-trader monitoring request: FomoCopy picks and monitors the
traders that pass the validated rule, in Shadow only. Off, every automatically
selected trader is wound down (no new Shadow entries; monitoring released once
its open Shadow positions are closed).

``GET /service/auto-selection`` shows the state, the selected traders and the
latest evaluations, so Base44 can explain every choice.

SHADOW ONLY. Turning this on never authorizes Testnet or live trading.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import text

from app.core.dependencies import verify_backend_bearer_token
from app.core.watchlist_signature import verify_watchlist_owner_signature
from app.selection import rule
from app.services.trader_selection import consent_view, record_consent

router = APIRouter(
    prefix="/service/auto-selection",
    tags=["auto-selection"],
    dependencies=[Depends(verify_backend_bearer_token)],
)


class AutoSelectionChange(BaseModel):
    owner_id: str = Field(min_length=1, max_length=128)
    enabled: bool
    explicitly_authorized: bool


async def _raw_body(request: Request) -> bytes:
    return await request.body()


RawBody = Annotated[bytes, Depends(_raw_body)]


def _iso(value):
    return value.isoformat() if value is not None else None


def _num(value):
    return None if value is None else str(value)


def _view(connection, owner_id: str) -> dict:
    members = connection.execute(text("""
        SELECT m.wallet_address, m.origin, m.status, m.selected_at,
               m.winding_down_at, m.retire_reason, e.score
        FROM auto_selection_members m
        JOIN trader_selection_evaluations e ON e.evaluation_id = m.evaluation_id
        WHERE m.owner_id = :owner AND m.status <> 'RETIRED'
        ORDER BY m.selected_at
    """), {"owner": owner_id}).all()
    evaluations = connection.execute(text("""
        SELECT DISTINCT ON (trader_candidate_id)
               wallet_address, evaluated_at, verdict, fail_reasons, score,
               history_days, pnl_30d_usd, pnl_90d_usd, return_90d_pct,
               max_drawdown_pct, top_trade_share_pct, fills_per_day
        FROM trader_selection_evaluations
        ORDER BY trader_candidate_id, evaluated_at DESC
    """)).all()
    evaluations = sorted(
        evaluations,
        key=lambda r: (r.verdict != "PASS", -(r.score or 0), r.wallet_address))
    return {
        **consent_view(connection, owner_id),
        "owner_id": owner_id,
        "policy_version": rule.POLICY_VERSION,
        "thresholds": {
            "min_history_days": rule.MIN_HISTORY_DAYS,
            "pnl_30d_and_90d": "positive",
            "max_drawdown_pct": str(rule.MAX_DRAWDOWN_PCT),
            "max_top_trade_share_pct": str(rule.MAX_TOP_TRADE_SHARE_PCT),
            "max_fills_per_day": str(rule.MAX_FILLS_PER_DAY),
            "owner_follow_bonus": str(rule.OWNER_FOLLOW_BONUS),
        },
        "selected": [{
            "wallet": m.wallet_address, "origin": m.origin, "status": m.status,
            "selected_at": _iso(m.selected_at),
            "winding_down_at": _iso(m.winding_down_at),
            "reason": m.retire_reason, "score": _num(m.score),
        } for m in members],
        "evaluations": [{
            "wallet": r.wallet_address, "evaluated_at": _iso(r.evaluated_at),
            "verdict": r.verdict, "fail_reasons": list(r.fail_reasons),
            "score": _num(r.score), "history_days": r.history_days,
            "pnl_30d_usd": _num(r.pnl_30d_usd), "pnl_90d_usd": _num(r.pnl_90d_usd),
            "return_90d_pct": _num(r.return_90d_pct),
            "max_drawdown_pct": _num(r.max_drawdown_pct),
            "top_trade_share_pct": _num(r.top_trade_share_pct),
            "fills_per_day": _num(r.fills_per_day),
        } for r in evaluations[:100]],
        "execution_mode": "SHADOW",
        "trading": "disabled",
    }


@router.get("")
def get_auto_selection(
    request: Request,
    owner_id: Annotated[str, Query(min_length=1, max_length=128)],
) -> dict:
    verify_watchlist_owner_signature(
        request, owner_id, request.app.state.settings.watchlist_signing_secret)
    with request.app.state.engine.connect() as connection:
        return _view(connection, owner_id)


@router.post("")
def change_auto_selection(
    request: Request,
    payload: Annotated[AutoSelectionChange, Body()],
    raw_body: RawBody,
) -> dict:
    verify_watchlist_owner_signature(
        request, payload.owner_id,
        request.app.state.settings.watchlist_signing_secret, body=raw_body)
    if not payload.explicitly_authorized:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                            detail="Explicit user authorization is required")
    with request.app.state.engine.begin() as connection:
        changed = record_consent(connection, payload.owner_id,
                                 granted=payload.enabled,
                                 actor=f"owner:{payload.owner_id}")
    with request.app.state.engine.connect() as connection:
        return {**_view(connection, payload.owner_id), "changed": changed}
