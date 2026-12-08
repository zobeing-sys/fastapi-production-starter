"""Authenticated Base44 bridge for explicit read-only monitoring authorization.

FOLLOW is intentionally independent from this watchlist. API requests can move
entries to SUBSCRIBING, but only the authoritative observer can set ACTIVE.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field

from app.core.dependencies import verify_backend_bearer_token
from app.core.watchlist_signature import (
    verify_watchlist_owner_signature,
)
from app.services.trader_watchlist_service import (
    WatchlistEntryNotFound,
    WatchlistError,
    WatchlistInvalidInput,
    WatchlistInvalidTransition,
    WatchlistLimitReached,
    WatchlistStateConflict,
    WatchlistTraderNotFound,
    list_watchlist,
    release_monitoring,
    request_monitoring,
    transition_monitoring,
)

router = APIRouter(
    prefix="/service/watchlist",
    tags=["watchlist"],
    dependencies=[Depends(verify_backend_bearer_token)],
)


class WatchlistAuthorization(BaseModel):
    """Explicit Base44 user authorization for a wallet monitoring change."""

    owner_id: str = Field(min_length=1, max_length=128)
    explicitly_authorized: bool


def _require_authorized(payload: WatchlistAuthorization) -> None:
    if not payload.explicitly_authorized:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Explicit user authorization is required",
        )


def _raise_watchlist_error(exc: WatchlistError) -> None:
    if isinstance(exc, WatchlistTraderNotFound):
        raise HTTPException(status_code=404, detail="Trader not found in cache") from exc
    if isinstance(exc, WatchlistEntryNotFound):
        raise HTTPException(status_code=404, detail="Watchlist entry not found") from exc
    if isinstance(exc, WatchlistLimitReached):
        raise HTTPException(
            status_code=409,
            detail={"code": "WATCHLIST_LIMIT_REACHED", "message": str(exc)},
        ) from exc
    if isinstance(exc, WatchlistStateConflict):
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if isinstance(exc, WatchlistInvalidTransition):
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if isinstance(exc, WatchlistInvalidInput):
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    raise exc


def _enrich_entry(entry: dict) -> dict:
    """Never claim realtime monitoring without a recent worker heartbeat."""
    heartbeat = entry.get("last_heartbeat_at")
    fresh = False
    if isinstance(heartbeat, str):
        try:
            parsed = datetime.fromisoformat(heartbeat.replace("Z", "+00:00"))
            age = (datetime.now(UTC) - parsed.astimezone(UTC)).total_seconds()
            fresh = 0 <= age <= 30
        except ValueError:
            fresh = False
    is_monitored = entry.get("status") == "ACTIVE" and fresh
    return {
        **entry,
        "monitoring_state": entry.get("status", "UNVERIFIED"),
        "real_time_monitored": is_monitored,
        "trading_enabled": False,
        "copy_trading_enabled": False,
    }


def _list_for_owner(request: Request, owner_id: str) -> dict:
    verify_watchlist_owner_signature(
        request,
        owner_id,
        request.app.state.settings.watchlist_signing_secret,
    )

    with request.app.state.session_factory() as session:
        result = list_watchlist(session, owner_id)
    return {
        **result,
        "data": [_enrich_entry(entry) for entry in result["data"]],
        "owner_id": owner_id,
        "monitoring_only": True,
        "trading": "disabled",
    }


@router.get("")
def get_watchlist(
    request: Request,
    owner_id: Annotated[str, Query(min_length=1, max_length=128)],
) -> dict:
    """List durable monitoring authorization for one Base44 owner."""
    try:
        return _list_for_owner(request, owner_id)
    except WatchlistError as exc:
        _raise_watchlist_error(exc)


@router.get("/status")
def get_watchlist_status(
    request: Request,
    owner_id: Annotated[str, Query(min_length=1, max_length=128)],
) -> dict:
    """Return current slot usage and whether worker evidence is fresh."""
    result = _list_for_owner(request, owner_id)
    active = sum(entry["real_time_monitored"] for entry in result["data"])
    return {
        **result,
        "active_wallets": active,
        "real_time_monitored": active,
        "trading": "disabled",
    }


@router.post("/{wallet}/request", status_code=status.HTTP_200_OK)
def request_watchlist_monitoring(
    wallet: str,
    request: Request,
    payload: Annotated[WatchlistAuthorization, Body()],
) -> dict:
    """Reserve a slot after explicit user authorization; does not start monitoring."""
    _require_authorized(payload)
        
    verify_watchlist_owner_signature(
        request,
        payload.owner_id,
        request.app.state.settings.watchlist_signing_secret,
    )
   
    try:
        with request.app.state.session_factory.begin() as session:
            result = request_monitoring(
                session,
                owner_id=payload.owner_id,
                wallet=wallet,
            )
        return {
            **result,
            "entry": _enrich_entry(result["entry"]),
            "authorization_recorded": True,
            "real_time_monitored": False,
            "trading": "disabled",
        }
    except WatchlistError as exc:
        _raise_watchlist_error(exc)


@router.post("/{wallet}/activate", status_code=status.HTTP_202_ACCEPTED)
def request_watchlist_activation(
    wallet: str,
    request: Request,
    payload: Annotated[WatchlistAuthorization, Body()],
) -> dict:
    """Queue activation as SUBSCRIBING; only the observer may confirm ACTIVE."""
    _require_authorized(payload)
    
    verify_watchlist_owner_signature(
        request,
        payload.owner_id,
        request.app.state.settings.watchlist_signing_secret,
    )
   
    try:
        with request.app.state.session_factory.begin() as session:
            result = transition_monitoring(
                session,
                owner_id=payload.owner_id,
                wallet=wallet,
                new_status="SUBSCRIBING",
            )
        entry = _enrich_entry(result["entry"])
        return {
            **result,
            "entry": entry,
            "activation_requested": entry["status"] == "SUBSCRIBING",
            "real_time_monitored": entry["real_time_monitored"],
            "trading": "disabled",
        }
    except WatchlistError as exc:
        _raise_watchlist_error(exc)


@router.delete("/{wallet}")
def request_watchlist_release(
    wallet: str,
    request: Request,
    owner_id: Annotated[str, Query(min_length=1, max_length=128)],
    explicitly_authorized: Annotated[bool, Query()],
) -> dict:
    """Request release while retaining the slot until worker confirmation."""
    if not explicitly_authorized:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Explicit user authorization is required",
        )

        verify_watchlist_owner_signature(
        request,
        owner_id,
        request.app.state.settings.watchlist_signing_secret,
    )
    
    try:
        with request.app.state.session_factory.begin() as session:
            result = release_monitoring(session, owner_id=owner_id, wallet=wallet)
        return {
            **result,
            "entry": _enrich_entry(result["entry"]),
            "release_requested": result["entry"]["status"] == "RELEASING",
            "trading": "disabled",
        }
    except WatchlistError as exc:
        _raise_watchlist_error(exc)
