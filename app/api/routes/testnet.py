"""Testnet account, Agent Wallet and manual order routes (Prompt 4).

Service-token protected. Public addresses only: no private key, seed or
signing material is ever accepted or returned. Verification is read-only
against Hyperliquid Testnet ``/info``.

Batch 4 adds ONE manual order per request (``POST /orders``), the order
list, a read-only refresh for orders whose result is not known, and a public
market snapshot. Orders stay impossible until the operator sets the
submission flag, configures the Testnet key and enables TESTNET execution in
the database; every refusal names its gate.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.core.dependencies import verify_backend_service_token
from app.core.reference_clock import reference_now
from app.execution import (
    accounts,
    manual_orders,
    testnet_evidence,
    testnet_safety,
)
from app.execution.environment import execution_enabled
from app.execution.testnet_info import check_agent_approval

router = APIRouter(prefix="/service/testnet", tags=["testnet"])
BANNER = {"environment": "TESTNET", "notice": "TESTNET - NO REAL MAINNET FUNDS"}


DECIMAL = r"^[0-9]{1,12}(\.[0-9]{1,8})?$"


class ManualOrder(BaseModel):
    account_id: UUID
    asset: str = Field(min_length=1, max_length=20, pattern=r"^[A-Za-z0-9]+$")
    side: Literal["BUY", "SELL"]
    size: str = Field(pattern=DECIMAL)
    limit_price: str = Field(pattern=DECIMAL)
    event_type: Literal["OPEN", "REDUCE", "FULL_CLOSE"] = "OPEN"


def _order_json(row: dict) -> dict:
    out = dict(row)
    for key in ("account_id",):
        out[key] = str(out[key]) if out.get(key) else None
    for key in ("submitted_at", "created_at", "updated_at"):
        out[key] = out[key].isoformat() if out.get(key) else None
    return out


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


@router.get("/markets/{asset}")
def market(
    asset: str,
    request: Request,
    _: Annotated[None, Depends(verify_backend_service_token)],
) -> dict:
    try:
        snapshot = manual_orders.market_snapshot(
            asset, transport=getattr(request.app.state,
                                     "testnet_info_transport", None))
    except manual_orders.ManualOrderRefused as exc:
        code = 404 if exc.reason == "unknown_asset" else 503
        raise HTTPException(code, exc.reason) from exc
    return {**BANNER, **snapshot}


@router.get("/orders")
def list_orders(
    request: Request,
    _: Annotated[None, Depends(verify_backend_service_token)],
    limit: int = 20,
) -> dict:
    limit = max(1, min(limit, 100))
    with request.app.state.engine.connect() as connection:
        cloids = connection.execute(text("""
            SELECT client_order_id FROM execution_orders
            ORDER BY created_at DESC LIMIT :limit
        """), {"limit": limit}).scalars().all()
        rows = [manual_orders.order_view(connection, c) for c in cloids]
    return {**BANNER, "orders": [_order_json(r) for r in rows]}


@router.post("/orders", status_code=201)
def create_manual_order(
    body: ManualOrder,
    request: Request,
    _: Annotated[None, Depends(verify_backend_service_token)],
) -> dict:
    order = manual_orders.ManualOrderRequest(
        account_id=body.account_id, asset=body.asset,
        is_buy=body.side == "BUY", size=Decimal(body.size),
        limit_price=Decimal(body.limit_price), event_type=body.event_type)
    try:
        row = manual_orders.place_manual_order(
            request.app.state.engine, order, clock=reference_now,
            info_transport=getattr(request.app.state,
                                   "testnet_info_transport", None),
            exchange_transport=getattr(request.app.state, "order_transport",
                                       None))
    except manual_orders.ManualOrderRefused as exc:
        code = 422 if exc.reason.startswith("order_invalid") else 409
        raise HTTPException(code, exc.reason) from exc
    return {**BANNER, "order": _order_json(row)}


@router.post("/orders/{cloid}/refresh")
def refresh_order(
    cloid: str,
    request: Request,
    _: Annotated[None, Depends(verify_backend_service_token)],
) -> dict:
    if not manual_orders.CLOID.fullmatch(cloid):
        raise HTTPException(422, "Invalid client order id")
    try:
        row = manual_orders.refresh_order(
            request.app.state.engine, cloid, clock=reference_now,
            transport=getattr(request.app.state, "testnet_info_transport",
                              None))
    except LookupError as exc:
        raise HTTPException(404, "Unknown order") from exc
    return {**BANNER, "order": _order_json(row)}


# --- reconciliation and emergency controls (Prompt 4 blockers B3, B5) -------


class StopNewRisk(BaseModel):
    stopped: bool
    reason: str | None = Field(default=None, max_length=200)


class TraderControl(BaseModel):
    wallet_address: str = Field(pattern=r"^0[xX][0-9a-fA-F]{40}$")


def _known_account(connection, account_id: UUID) -> None:
    if connection.execute(text(
        "SELECT 1 FROM testnet_accounts WHERE account_id = :a"),
        {"a": account_id}).first() is None:
        raise HTTPException(404, "Unknown Testnet account")


@router.get("/accounts/{account_id}/evidence")
def account_evidence(
    account_id: UUID,
    request: Request,
    _: Annotated[None, Depends(verify_backend_service_token)],
    hours: int = 24,
) -> dict:
    """What happened on the Testnet account over the last ``hours`` (B6)."""
    with request.app.state.engine.connect() as connection:
        _known_account(connection, account_id)
        now = connection.execute(text("SELECT now()")).scalar_one()
        return {**BANNER, **testnet_evidence.evidence(
            connection, account_id, now=now, hours=max(1, min(hours, 24 * 30)))}


@router.get("/accounts/{account_id}/safety")
def account_safety(
    account_id: UUID,
    request: Request,
    _: Annotated[None, Depends(verify_backend_service_token)],
) -> dict:
    """Latest reconciliation, STOP NEW RISK and the stopped traders."""
    with request.app.state.engine.connect() as connection:
        _known_account(connection, account_id)
        latest = testnet_safety.latest_reconciliation(connection, account_id)
        stopped = connection.execute(text(
            "SELECT stop_new_risk, reason, updated_at FROM testnet_risk_controls "
            "WHERE account_id = :a"), {"a": account_id}).mappings().first()
        traders = connection.execute(text(
            "SELECT wallet_address, stopped_at FROM testnet_stopped_traders "
            "WHERE account_id = :a ORDER BY stopped_at"),
            {"a": account_id}).mappings().all()
    return {
        **BANNER,
        "reconciliation": None if latest is None else {
            "status": latest["status"], "reason": latest["reason"],
            "detail": latest["detail"],
            "checked_at": latest["checked_at"].isoformat()},
        "stop_new_risk": bool(stopped and stopped["stop_new_risk"]),
        "stop_reason": stopped["reason"] if stopped else None,
        "stopped_traders": [{"wallet_address": t["wallet_address"],
                             "stopped_at": t["stopped_at"].isoformat()}
                            for t in traders],
    }


@router.post("/accounts/{account_id}/stop-new-risk")
def stop_new_risk(
    account_id: UUID,
    body: StopNewRisk,
    request: Request,
    _: Annotated[None, Depends(verify_backend_service_token)],
) -> dict:
    with request.app.state.engine.begin() as connection:
        _known_account(connection, account_id)
        testnet_safety.set_stop_new_risk(connection, account_id,
                                         stopped=body.stopped,
                                         actor="service:operator",
                                         reason=body.reason)
    return {**BANNER, "stop_new_risk": body.stopped}


@router.post("/accounts/{account_id}/close-all")
def close_all(
    account_id: UUID,
    request: Request,
    _: Annotated[None, Depends(verify_backend_service_token)],
) -> dict:
    with request.app.state.engine.connect() as connection:
        _known_account(connection, account_id)
    result = testnet_safety.close_all(
        request.app.state.engine, account_id, actor="service:operator",
        clock=reference_now,
        info_transport=getattr(request.app.state, "testnet_info_transport", None),
        exchange_transport=getattr(request.app.state, "order_transport", None))
    return {**BANNER, **result}


@router.post("/accounts/{account_id}/traders/close-and-stop")
def close_and_stop_trader(
    account_id: UUID,
    body: TraderControl,
    request: Request,
    _: Annotated[None, Depends(verify_backend_service_token)],
) -> dict:
    with request.app.state.engine.connect() as connection:
        _known_account(connection, account_id)
    result = testnet_safety.close_and_stop_trader(
        request.app.state.engine, account_id, body.wallet_address,
        actor="service:operator", clock=reference_now,
        info_transport=getattr(request.app.state, "testnet_info_transport", None),
        exchange_transport=getattr(request.app.state, "order_transport", None))
    return {**BANNER, **result}


@router.post("/accounts/{account_id}/traders/resume")
def resume_trader(
    account_id: UUID,
    body: TraderControl,
    request: Request,
    _: Annotated[None, Depends(verify_backend_service_token)],
) -> dict:
    with request.app.state.engine.begin() as connection:
        _known_account(connection, account_id)
        resumed = testnet_safety.resume_trader(
            connection, account_id, body.wallet_address,
            actor="service:operator")
    return {**BANNER, "resumed": resumed}
