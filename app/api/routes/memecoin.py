"""Memecoin Shadow routes (Solana spot). Service token.

Followed wallets are public addresses only. There is no route that signs,
buys, sells or moves anything: the report is what a copy would have done.
"""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import text

from app.core.dependencies import verify_backend_service_token
from app.memecoin.journal import MAX_LIMIT, journal
from app.memecoin.ranking import ranking
from app.services.audit_journal import record_audit

router = APIRouter(prefix="/service/memecoin", tags=["memecoin"])

BASE58 = r"^[1-9A-HJ-NP-Za-km-z]{32,44}$"
Owner = Annotated[str, Query(min_length=1, max_length=50)]


class WalletIn(BaseModel):
    owner_id: str = Field(min_length=1, max_length=50)
    wallet_address: str = Field(pattern=BASE58)
    label: str | None = Field(default=None, max_length=80)
    source: Literal["FOMO", "PUMPFUN", "MANUAL"] = "MANUAL"
    actor: str = Field(min_length=1, max_length=80)


class WalletState(BaseModel):
    owner_id: str = Field(min_length=1, max_length=50)
    active: bool
    actor: str = Field(min_length=1, max_length=80)


@router.get("/wallets")
def list_wallets(
    request: Request,
    _: Annotated[None, Depends(verify_backend_service_token)],
    owner_id: Owner,
) -> dict:
    with request.app.state.engine.connect() as connection:
        rows = connection.execute(text("""
            SELECT wallet_address, label, source, active, last_read_at,
                   last_error, added_at
            FROM memecoin_wallets WHERE owner_id = :o ORDER BY added_at
        """), {"o": owner_id}).mappings().all()
    return {"wallets": [dict(r) for r in rows]}


@router.post("/wallets", status_code=201)
def add_wallet(
    body: WalletIn,
    request: Request,
    _: Annotated[None, Depends(verify_backend_service_token)],
) -> dict:
    with request.app.state.engine.begin() as connection:
        added = connection.execute(text("""
            INSERT INTO memecoin_wallets (owner_id, wallet_address, label,
                                          source, actor)
            VALUES (:o, :w, :l, :s, :a)
            ON CONFLICT (owner_id, wallet_address) DO NOTHING
        """), {"o": body.owner_id, "w": body.wallet_address, "l": body.label,
               "s": body.source, "a": body.actor}).rowcount
        if not added:
            raise HTTPException(status_code=409, detail="wallet_already_followed")
        record_audit(connection, action="MEMECOIN_WALLET_FOLLOWED",
                     target=f"solana_wallet:{body.wallet_address}",
                     actor_id=body.actor,
                     after={"source": body.source, "label": body.label})
    return {"wallet_address": body.wallet_address, "active": True}


@router.post("/wallets/{wallet_address}/state")
def set_wallet_state(
    wallet_address: str,
    body: WalletState,
    request: Request,
    _: Annotated[None, Depends(verify_backend_service_token)],
) -> dict:
    with request.app.state.engine.begin() as connection:
        changed = connection.execute(text("""
            UPDATE memecoin_wallets SET active = :a
            WHERE owner_id = :o AND wallet_address = :w
        """), {"a": body.active, "o": body.owner_id,
               "w": wallet_address}).rowcount
        if not changed:
            raise HTTPException(status_code=404, detail="wallet_not_followed")
        record_audit(connection, action="MEMECOIN_WALLET_STATE",
                     target=f"solana_wallet:{wallet_address}",
                     actor_id=body.actor, after={"active": body.active})
    return {"wallet_address": wallet_address, "active": body.active}


@router.get("/ranking")
def wallet_ranking(
    request: Request,
    _: Annotated[None, Depends(verify_backend_service_token)],
    owner_id: Owner,
) -> dict:
    with request.app.state.engine.connect() as connection:
        return ranking(connection, owner_id)


@router.get("/journal")
def decision_journal(
    request: Request,
    _: Annotated[None, Depends(verify_backend_service_token)],
    owner_id: Owner,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = 100,
) -> dict:
    with request.app.state.engine.connect() as connection:
        return journal(connection, owner_id, limit)
