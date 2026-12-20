"""Testnet account and Agent Wallet routes (Prompt 4 batch 2).

Service-token protected. Public addresses only: no private key, seed or
signing material is ever accepted or returned. Verification is read-only
against Hyperliquid Testnet ``/info``. Testnet execution stays disabled.
"""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.core.dependencies import verify_backend_service_token
from app.core.reference_clock import reference_now
from app.execution import accounts
from app.execution.environment import execution_enabled
from app.execution.testnet_info import check_agent_approval

router = APIRouter(prefix="/service/testnet", tags=["testnet"])
BANNER = {"environment": "TESTNET", "notice": "TESTNET - NO REAL MAINNET FUNDS"}


class AccountRegistration(BaseModel):
    owner_id: str = Field(min_length=1, max_length=50)
    master_address: str = Field(pattern=r"^0[xX][0-9a-fA-F]{40}$")
    agent_address: str = Field(pattern=r"^0[xX][0-9a-fA-F]{40}$")


def _rows(connection) -> list[dict]:
    rows = accounts.list_testnet_accounts(connection)
    for row in rows:
        for key in ("account_id", "agent_wallet_id"):
            row[key] = str(row[key]) if row[key] else None
        for key in ("last_verified_at", "exchange_valid_until"):
            row[key] = row[key].isoformat() if row[key] else None
    return rows


@router.get("/accounts")
def list_accounts(
    request: Request,
    _: Annotated[None, Depends(verify_backend_service_token)],
) -> dict:
    with request.app.state.engine.connect() as connection:
        return {
            **BANNER,
            "testnet_execution_enabled": execution_enabled(connection, "TESTNET"),
            "accounts": _rows(connection),
        }


@router.post("/accounts", status_code=201)
def register_account(
    body: AccountRegistration,
    request: Request,
    _: Annotated[None, Depends(verify_backend_service_token)],
) -> dict:
    if body.master_address.lower() == body.agent_address.lower():
        raise HTTPException(409, "Agent address must differ from the master address")
    try:
        with request.app.state.engine.begin() as connection:
            account_id = accounts.register_testnet_account(
                connection, owner_id=body.owner_id,
                master_address=body.master_address)
            agent_wallet_id = accounts.register_agent_wallet(
                connection, account_id=account_id,
                agent_address=body.agent_address)
    except accounts.AgentLifecycleError as exc:
        raise HTTPException(409, str(exc)) from exc
    except DBAPIError as exc:
        raise HTTPException(409, "Address rejected by the database") from exc
    return {**BANNER, "account_id": str(account_id),
            "agent_wallet_id": str(agent_wallet_id), "status": "PENDING"}


@router.post("/agents/{agent_wallet_id}/verify")
def verify_agent(
    agent_wallet_id: UUID,
    request: Request,
    _: Annotated[None, Depends(verify_backend_service_token)],
) -> dict:
    engine = request.app.state.engine
    with engine.connect() as connection:
        row = connection.execute(text("""
            SELECT a.testnet_master_address, w.testnet_agent_address
            FROM testnet_agent_wallets w
            JOIN testnet_accounts a ON a.account_id = w.account_id
            WHERE w.agent_wallet_id = :id
        """), {"id": agent_wallet_id}).one_or_none()
    if row is None:
        raise HTTPException(404, "Unknown agent wallet")
    now = reference_now()
    approval = check_agent_approval(
        row.testnet_master_address, row.testnet_agent_address,
        now_ms=int(now.timestamp() * 1000),
        transport=getattr(request.app.state, "testnet_info_transport", None),
    )
    with engine.begin() as connection:
        status = accounts.apply_agent_verification(
            connection, agent_wallet_id=agent_wallet_id, approval=approval,
            now=now)
    return {**BANNER, "agent_wallet_id": str(agent_wallet_id),
            "verification": approval.verification, "reason": approval.reason,
            "status": status}
