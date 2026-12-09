"""Authenticated Base44 bridge for explicit read-only monitoring authorization.

FOLLOW is intentionally independent from this watchlist. API requests can move
entries to SUBSCRIBING, but only the authoritative observer can set ACTIVE.

Durable monitoring consent is recorded only after BOTH the Base44 owner
signature has been verified AND the owner explicitly authorized monitoring.
Consent is never inferred from FOLLOW or from a watchlist status, and
monitoring never authorizes trading.

Consent-bearing POST routes require a v2 owner signature, which binds the
SHA-256 of the exact request body (and therefore ``explicitly_authorized``)
to the owner, method, path, query and timestamp. v1 signatures are accepted
only on bodyless GET and DELETE routes. See app/core/watchlist_signature.py.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field

from app.core.dependencies import verify_backend_bearer_token
from app.core.watchlist_signature import (
    verify_watchlist_owner_signature,
)
from app.services.trader_watchlist_service import (
    WatchlistConsentRequired,
    WatchlistEntryNotFound,
    WatchlistError,
    WatchlistGlobalCapacityReached,
    WatchlistInvalidInput,
    WatchlistInvalidTransition,
    WatchlistLimitReached,
    WatchlistStateConflict,
    WatchlistTraderNotFound,
    WatchlistWalletUnavailable,
    grant_monitoring_consent,
    list_watchlist,
    record_watchlist_full_attempt,
    release_monitoring,
    request_monitoring,
    transition_monitoring,
)

LOG = logging.getLogger(__name__)

router = APIRouter(
    prefix="/service/watchlist",
    tags=["watchlist"],
    dependencies=[Depends(verify_backend_bearer_token)],
)


class WatchlistAuthorization(BaseModel):
    """Explicit Base44 user authorization for a wallet monitoring change."""

    owner_id: str = Field(min_length=1, max_length=128)
    explicitly_authorized: bool


async def _raw_body(request: Request) -> bytes:
    """Exact request body bytes; cached, so JSON parsing sees the same bytes."""
    return await request.body()


RawBody = Annotated[bytes, Depends(_raw_body)]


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
    if isinstance(exc, WatchlistConsentRequired):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "MONITORING_CONSENT_REQUIRED", "message": str(exc)},
        ) from exc
    if isinstance(exc, WatchlistLimitReached):
        raise HTTPException(
            status_code=409,
            detail={
                "code": "WATCHLIST_LIMIT_REACHED",
                "message": str(exc),
                "scope": (
                    "global"
                    if isinstance(exc, WatchlistGlobalCapacityReached)
                    else "owner"
                ),
            },
        ) from exc
    if isinstance(exc, WatchlistWalletUnavailable):
        raise HTTPException(
            status_code=409,
            detail={"code": "WALLET_ALREADY_MONITORED", "message": str(exc)},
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
    raw_body: RawBody,
) -> dict:
    """Record explicit consent and reserve a slot; does not start monitoring.

    Consent is persisted only after a v2 owner signature over the exact body
    is verified and the owner explicitly authorized monitoring. Consent and
    slot reservation commit atomically: if the slot cannot be reserved, no
    consent is stored.
    """
    verify_watchlist_owner_signature(
        request,
        payload.owner_id,
        request.app.state.settings.watchlist_signing_secret,
        body=raw_body,
    )

    _require_authorized(payload)

    try:
        with request.app.state.session_factory.begin() as session:
            consent = grant_monitoring_consent(
                session,
                owner_id=payload.owner_id,
                wallet=wallet,
            )
            result = request_monitoring(
                session,
                owner_id=payload.owner_id,
                wallet=wallet,
            )
        return {
            **result,
            "entry": _enrich_entry(result["entry"]),
            "authorization_recorded": True,
            "consent_granted": consent["changed"],
            "real_time_monitored": False,
            "trading": "disabled",
        }
    except WatchlistLimitReached as exc:
        _journal_full_attempt(request, payload.owner_id, wallet, exc)
        _raise_watchlist_error(exc)
    except WatchlistError as exc:
        _raise_watchlist_error(exc)


def _journal_full_attempt(
    request: Request, owner_id: str, wallet: str, exc: WatchlistLimitReached
) -> None:
    """Record WATCHLIST_FULL_ATTEMPT after the rejected transaction rolled back.

    Best effort: a journal failure never turns the rejection into success.
    """
    reason = (
        "GLOBAL_CAPACITY_REACHED"
        if isinstance(exc, WatchlistGlobalCapacityReached)
        else "OWNER_SLOTS_REACHED"
    )
    try:
        with request.app.state.session_factory.begin() as session:
            record_watchlist_full_attempt(
                session, owner_id=owner_id, wallet=wallet, reason=reason
            )
    except Exception:  # noqa: BLE001 - journal failure must not mask the 409
        LOG.warning("WATCHLIST_FULL_ATTEMPT could not be journaled")


@router.post("/{wallet}/activate", status_code=status.HTTP_202_ACCEPTED)
def request_watchlist_activation(
    wallet: str,
    request: Request,
    payload: Annotated[WatchlistAuthorization, Body()],
    raw_body: RawBody,
) -> dict:
    """Queue activation as SUBSCRIBING; only the observer may confirm ACTIVE.

    Requires a v2 owner signature over the exact body. Activation never
    grants consent: it requires durable consent recorded by an earlier
    explicit request, and fails closed after revocation.
    """
    verify_watchlist_owner_signature(
        request,
        payload.owner_id,
        request.app.state.settings.watchlist_signing_secret,
        body=raw_body,
    )

    _require_authorized(payload)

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
    """Revoke consent and request release; the slot is kept until worker confirmation.

    Consent revocation is durable and immediate: the worker will not fetch or
    persist observations for this wallet once this transaction commits.
    """
    # Bodyless route: v1 (legacy) or v2. The flag is in the signed query.
    verify_watchlist_owner_signature(
        request,
        owner_id,
        request.app.state.settings.watchlist_signing_secret,
    )

    if not explicitly_authorized:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Explicit user authorization is required",
        )

    try:
        with request.app.state.session_factory.begin() as session:
            result = release_monitoring(session, owner_id=owner_id, wallet=wallet)
        return {
            **result,
            "entry": _enrich_entry(result["entry"]),
            "release_requested": result["entry"]["status"] == "RELEASING",
            "consent_revoked": result["entry"]["monitoring_authorized"] is False,
            "trading": "disabled",
        }
    except WatchlistError as exc:
        _raise_watchlist_error(exc)
