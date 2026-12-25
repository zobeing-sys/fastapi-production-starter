"""Trend trial routes for the Base44 TRADE screen.

Same bridge as the withdrawal wallet: the service bearer token, plus the
owner's signature (v1 for GET, v2 over the exact body for POST). Every POST
carries ``explicitly_authorized``; an order-sending POST also carries the
typed confirmation word. Real money moves only through ``execute`` and
``close-all``, one click at a time, within the caps of
``app.trend_trial.service``.

- ``GET  /service/trend-trial?owner_id=&live=``: signals, alerts, orders;
- ``POST /service/trend-trial/enroll``: the owner's public Hyperliquid address;
- ``POST /service/trend-trial/preflight``: what a click would send, unsent;
- ``POST /service/trend-trial/alerts/{id}/execute`` (confirm ``EXECUTER``);
- ``POST /service/trend-trial/alerts/{id}/dismiss``;
- ``POST /service/trend-trial/close-all`` (confirm ``TOUT FERMER``);
- ``POST /service/trend-trial/pause`` and ``/resume``.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, status
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from app.core.dependencies import verify_backend_bearer_token
from app.core.watchlist_signature import verify_watchlist_owner_signature
from app.trend_trial import service

router = APIRouter(
    prefix="/service/trend-trial",
    tags=["trend-trial"],
    dependencies=[Depends(verify_backend_bearer_token)],
)

NOTICE = ("Real money. Each order is sent only on your click: BTC and ETH, "
          "25 USD each, 1x isolated. The Agent Wallet cannot withdraw.")


async def _raw_body(request: Request) -> bytes:
    return await request.body()


RawBody = Annotated[bytes, Depends(_raw_body)]


class OwnerIn(BaseModel):
    owner_id: str = Field(min_length=1, max_length=50)
    explicitly_authorized: bool


class EnrollIn(OwnerIn):
    account_address: str = Field(min_length=42, max_length=42)


class ConfirmIn(OwnerIn):
    confirm_text: str = Field(max_length=20)


class PauseIn(OwnerIn):
    reason: str = Field(default="owner", max_length=100)


def _signed(request: Request, owner_id: str, body: bytes | None = None):
    secret = request.app.state.settings.watchlist_signing_secret
    if body is None:
        verify_watchlist_owner_signature(request, owner_id, secret)
    else:
        verify_watchlist_owner_signature(request, owner_id, secret, body=body)


def _check(payload: OwnerIn, confirm: str | None = None) -> None:
    if not payload.explicitly_authorized:
        raise HTTPException(status.HTTP_403_FORBIDDEN,
                            "Explicit user authorization is required")
    if confirm is not None and getattr(payload, "confirm_text", None) != confirm:
        raise HTTPException(422,
                            f"Type {confirm} to confirm")


def _refused(exc: service.Refused) -> HTTPException:
    code = {"not_enrolled": 404, "alert_not_found": 404,
            "not_the_trial_owner": 403, "invalid_account_address": 422,
            "sending_disabled": 409, "agent_key_not_configured": 409,
            "trial_paused": 409, "alert_not_pending": 409,
            "another_action_in_progress": 409}.get(exc.reason, 502)
    return HTTPException(code, {"reason": exc.reason, **exc.detail})


def _engine(request: Request):
    return request.app.state.engine


def _hooks(request: Request) -> dict:
    hooks = {}
    for name in ("info", "send", "signer_loader", "environ"):
        value = getattr(request.app.state, f"trend_trial_{name}", None)
        if value is not None:
            hooks[name] = value
    return hooks


async def _run(fn, *args, **kwargs):
    try:
        return await run_in_threadpool(fn, *args, **kwargs)
    except service.Refused as exc:
        raise _refused(exc) from exc


@router.get("")
async def get_status(request: Request,
                     owner_id: Annotated[str, Query(min_length=1, max_length=50)],
                     live: bool = False) -> dict:
    _signed(request, owner_id)
    hooks = {k: v for k, v in _hooks(request).items() if k != "send"}
    view = await _run(service.status, _engine(request), owner_id, live=live,
                      **hooks)
    return {**view, "notice": NOTICE}


@router.post("/enroll")
async def enroll(request: Request, payload: Annotated[EnrollIn, Body()],
                 raw_body: RawBody) -> dict:
    _signed(request, payload.owner_id, raw_body)
    _check(payload)
    trial = await _run(service.enroll, _engine(request), payload.owner_id,
                       payload.account_address)
    return {"account_address": trial["account_address"],
            "paused": trial["paused"], "notice": NOTICE}


@router.post("/preflight")
async def preflight(request: Request, payload: Annotated[OwnerIn, Body()],
                    raw_body: RawBody) -> dict:
    _signed(request, payload.owner_id, raw_body)
    _check(payload)
    hooks = {k: v for k, v in _hooks(request).items() if k != "send"}
    report = await _run(service.preflight, _engine(request), payload.owner_id,
                        **hooks)
    return {**report, "sent": False, "notice": NOTICE}


@router.post("/alerts/{alert_id}/execute")
async def execute(request: Request, alert_id: int,
                  payload: Annotated[ConfirmIn, Body()],
                  raw_body: RawBody) -> dict:
    _signed(request, payload.owner_id, raw_body)
    _check(payload, "EXECUTER")
    alert = await _run(service.execute_alert, _engine(request),
                       payload.owner_id, alert_id, **_hooks(request))
    return {"alert": alert, "notice": NOTICE}


@router.post("/alerts/{alert_id}/dismiss")
async def dismiss(request: Request, alert_id: int,
                  payload: Annotated[OwnerIn, Body()], raw_body: RawBody) -> dict:
    _signed(request, payload.owner_id, raw_body)
    _check(payload)
    return {"alert": await _run(service.dismiss, _engine(request),
                                payload.owner_id, alert_id)}


@router.post("/close-all")
async def close_all(request: Request, payload: Annotated[ConfirmIn, Body()],
                    raw_body: RawBody) -> dict:
    _signed(request, payload.owner_id, raw_body)
    _check(payload, "TOUT FERMER")
    result = await _run(service.close_all, _engine(request), payload.owner_id,
                        **_hooks(request))
    return {**result, "paused": True, "notice": NOTICE}


@router.post("/pause")
async def pause(request: Request, payload: Annotated[PauseIn, Body()],
                raw_body: RawBody) -> dict:
    _signed(request, payload.owner_id, raw_body)
    _check(payload)
    trial = await _run(service.set_paused, _engine(request), payload.owner_id,
                       True, payload.reason)
    return {"paused": trial["paused"], "reason": trial["paused_reason"]}


@router.post("/resume")
async def resume(request: Request, payload: Annotated[OwnerIn, Body()],
                 raw_body: RawBody) -> dict:
    _signed(request, payload.owner_id, raw_body)
    _check(payload)
    trial = await _run(service.set_paused, _engine(request), payload.owner_id,
                       False, "")
    return {"paused": trial["paused"]}
