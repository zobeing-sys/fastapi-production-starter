"""The owner's withdrawal wallet, for the Base44 WITHDRAW screen.

Every call carries the owner's signature (v1 for GET, v2 over the exact body
for POST) on top of the service bearer token, the same bridge as the
automatic-selection consent. Nothing here moves money: a wallet is only
recorded, verified from a test deposit the owner sends themself, or disabled.

- ``GET  /service/withdrawal/wallet?owner_id=``: the owner's wallets, masked;
- ``POST /service/withdrawal/wallet``: register a public Arbitrum address;
- ``POST /service/withdrawal/wallet/{id}/verify``: test deposit receipt;
- ``POST /service/withdrawal/wallet/{id}/disable``.
"""

from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.core.dependencies import verify_backend_bearer_token
from app.core.watchlist_signature import verify_watchlist_owner_signature
from app.withdrawal import arbitrum_rpc
from app.withdrawal import beneficiaries as wallets

router = APIRouter(
    prefix="/service/withdrawal/wallet",
    tags=["withdrawal"],
    dependencies=[Depends(verify_backend_bearer_token)],
)

NOTICE = ("Recording a wallet moves no money. Withdrawals stay unavailable "
          "until the 6A test and your explicit confirmation of each one.")


async def _raw_body(request: Request) -> bytes:
    return await request.body()


RawBody = Annotated[bytes, Depends(_raw_body)]


class WalletIn(BaseModel):
    owner_id: str = Field(min_length=1, max_length=50)
    address: str = Field(min_length=42, max_length=42)
    network: Literal["arbitrum"] = "arbitrum"
    custody: Literal["EXCHANGE_ACCOUNT", "SELF_CUSTODY"]
    label: str | None = Field(default=None, max_length=60)
    confirm_last4: str = Field(min_length=4, max_length=4)
    replace_existing: bool = False
    explicitly_authorized: bool


class VerifyIn(BaseModel):
    owner_id: str = Field(min_length=1, max_length=50)
    tx_hash: str = Field(min_length=66, max_length=66)
    received_in_destination_account: bool
    explicitly_authorized: bool


class OwnerOnly(BaseModel):
    owner_id: str = Field(min_length=1, max_length=50)
    explicitly_authorized: bool


def _signed(request: Request, owner_id: str, body: bytes | None = None):
    secret = request.app.state.settings.watchlist_signing_secret
    if body is None:
        verify_watchlist_owner_signature(request, owner_id, secret)
    else:
        verify_watchlist_owner_signature(request, owner_id, secret, body=body)


def _authorized(flag: bool) -> None:
    if not flag:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                            detail="Explicit user authorization is required")


def _refused(exc: wallets.DestinationRefused):
    code = (status.HTTP_409_CONFLICT if exc.conflict
            else status.HTTP_503_SERVICE_UNAVAILABLE
            if exc.reason == "arbitrum_unreachable"
            else status.HTTP_404_NOT_FOUND if exc.reason == "wallet_not_found"
            else status.HTTP_422_UNPROCESSABLE_ENTITY)
    return HTTPException(status_code=code, detail=exc.reason)


def _rpc(request: Request):
    return getattr(request.app.state, "arbitrum_rpc", None) or \
        arbitrum_rpc.http_transport()


@router.get("")
def list_wallets(
    request: Request,
    owner_id: Annotated[str, Query(min_length=1, max_length=50)],
) -> dict:
    _signed(request, owner_id)
    with request.app.state.engine.connect() as connection:
        return {"owner_id": owner_id,
                "wallets": wallets.owner_wallets(connection, owner_id),
                "can_move_funds": False, "notice": NOTICE}


@router.post("")
def register_wallet(
    request: Request,
    payload: Annotated[WalletIn, Body()],
    raw_body: RawBody,
):
    _signed(request, payload.owner_id, raw_body)
    _authorized(payload.explicitly_authorized)
    try:
        with request.app.state.engine.begin() as connection:
            wallet, created = wallets.register(connection, wallets.Registration(
                owner_id=payload.owner_id, address=payload.address,
                custody=payload.custody, label=payload.label,
                confirm_last4=payload.confirm_last4,
                replace_existing=payload.replace_existing))
    except wallets.DestinationRefused as exc:
        raise _refused(exc) from exc
    return JSONResponse(
        status_code=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        content={"wallet": wallet, "created": created, "can_move_funds": False,
                 "next_step": "send a small USDC test deposit on Arbitrum One, "
                              "then verify it with its transaction hash",
                 "notice": NOTICE})


@router.post("/{beneficiary_id}/verify")
def verify_wallet(
    request: Request,
    beneficiary_id: UUID,
    payload: Annotated[VerifyIn, Body()],
    raw_body: RawBody,
) -> dict:
    _signed(request, payload.owner_id, raw_body)
    _authorized(payload.explicitly_authorized)
    try:
        with request.app.state.engine.begin() as connection:
            wallet = wallets.verify(
                connection, payload.owner_id, beneficiary_id,
                tx_hash=payload.tx_hash,
                received_confirmed=payload.received_in_destination_account,
                rpc=_rpc(request))
    except wallets.DestinationRefused as exc:
        raise _refused(exc) from exc
    return {"wallet": wallet, "can_move_funds": False, "notice": NOTICE}


@router.post("/{beneficiary_id}/disable")
def disable_wallet(
    request: Request,
    beneficiary_id: UUID,
    payload: Annotated[OwnerOnly, Body()],
    raw_body: RawBody,
) -> dict:
    _signed(request, payload.owner_id, raw_body)
    _authorized(payload.explicitly_authorized)
    try:
        with request.app.state.engine.begin() as connection:
            wallet = wallets.disable(connection, payload.owner_id,
                                     beneficiary_id)
    except wallets.DestinationRefused as exc:
        raise _refused(exc) from exc
    return {"wallet": wallet, "can_move_funds": False}
