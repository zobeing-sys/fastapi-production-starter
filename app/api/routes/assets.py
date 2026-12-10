"""
FomoCopy 2E - Asset Registry and Risk API.

Authenticated read-only endpoints for Base44.

NO TRADING.
NO SIGNING.
NO ORDER EXECUTION.
NO FUNDS MOVEMENT.
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import select

from app.core.dependencies import verify_backend_bearer_token
from app.models.asset_registry import AssetRegistry
from app.models.asset_risk_event import AssetRiskEvent


router = APIRouter(
    prefix="/service/assets",
    tags=["asset-risk"],
    dependencies=[Depends(verify_backend_bearer_token)],
)

MAX_RESULTS = 100


def serialize_value(value: Any) -> Any:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat().replace(
            "+00:00", "Z"
        )

    if isinstance(value, Decimal):
        return str(value)

    if isinstance(value, list):
        return [serialize_value(item) for item in value]

    if isinstance(value, dict):
        return {
            key: serialize_value(item)
            for key, item in value.items()
        }

    return value


def serialize_asset(asset: AssetRegistry) -> dict[str, Any]:
    return {
        "id": str(asset.id),
        "asset_symbol": asset.asset_symbol,
        "market_identifier": asset.market_identifier,
        "market_status": asset.market_status,
        "authorization_state": asset.authorization_state,
        "risk_state": asset.risk_state,
        "risk_coverage": serialize_value(asset.risk_coverage),
        "risk_categories": serialize_value(asset.risk_categories),
        "first_seen_at": serialize_value(asset.first_seen_at),
        "last_market_update_at": serialize_value(
            asset.last_market_update_at
        ),
        "last_risk_evaluated_at": serialize_value(
            asset.last_risk_evaluated_at
        ),
        "risk_recheck_at": serialize_value(asset.risk_recheck_at),
        "risk_policy_version": asset.risk_policy_version,
        "created_at": serialize_value(asset.created_at),
        "updated_at": serialize_value(asset.updated_at),
        "trading_enabled": False,
    }


def serialize_event(event: AssetRiskEvent) -> dict[str, Any]:
    return {
        "id": str(event.id),
        "asset_registry_id": str(event.asset_registry_id),
        "asset": event.asset,
        "risk_category": event.risk_category,
        "severity": event.severity,
        "source": event.source,
        "source_reference": event.source_reference,
        "observed_at": serialize_value(event.observed_at),
        "expires_at": serialize_value(event.expires_at),
        "evidence_summary": event.evidence_summary,
        "previous_risk_state": event.previous_risk_state,
        "new_risk_state": event.new_risk_state,
        "review_status": event.review_status,
        "created_at": serialize_value(event.created_at),
        "updated_at": serialize_value(event.updated_at),
    }


@router.get(
    "",
    summary="List registered assets",
)
def list_assets(
    request: Request,
    limit: int = Query(default=50, ge=1, le=MAX_RESULTS),
) -> dict[str, Any]:
    session_factory = request.app.state.session_factory

    with session_factory() as session:
        assets = session.execute(
            select(AssetRegistry)
            .order_by(
                AssetRegistry.asset_symbol,
                AssetRegistry.id,
            )
            .limit(limit)
        ).scalars().all()

        data = [serialize_asset(asset) for asset in assets]

    return {
        "data": data,
        "count": len(data),
        "max_results": MAX_RESULTS,
        "trading": "disabled",
    }


@router.get(
    "/risk-events",
    summary="List asset risk warnings",
)
def list_risk_events(
    request: Request,
    limit: int = Query(default=50, ge=1, le=MAX_RESULTS),
) -> dict[str, Any]:
    session_factory = request.app.state.session_factory

    with session_factory() as session:
        events = session.execute(
            select(AssetRiskEvent)
            .order_by(
                AssetRiskEvent.observed_at.desc(),
                AssetRiskEvent.id.desc(),
            )
            .limit(limit)
        ).scalars().all()

        data = [serialize_event(event) for event in events]

    return {
        "data": data,
        "count": len(data),
        "max_results": MAX_RESULTS,
        "trading": "disabled",
    }


@router.get(
    "/{asset_id}",
    summary="Get registered asset",
)
def get_asset(
    asset_id: str,
    request: Request,
) -> dict[str, Any]:
    session_factory = request.app.state.session_factory

    with session_factory() as session:
        asset = session.execute(
            select(AssetRegistry).where(
                AssetRegistry.id == asset_id
            )
        ).scalar_one_or_none()

        if asset is None:
            raise HTTPException(
                status_code=404,
                detail="Asset not found",
            )

        data = serialize_asset(asset)

    return {
        "asset": data,
        "trading": "disabled",
    }


@router.get(
    "/{asset_id}/risk-events",
    summary="Get risk warnings for one asset",
)
def get_asset_risk_events(
    asset_id: str,
    request: Request,
    limit: int = Query(default=50, ge=1, le=MAX_RESULTS),
) -> dict[str, Any]:
    session_factory = request.app.state.session_factory

    with session_factory() as session:
        asset = session.execute(
            select(AssetRegistry).where(
                AssetRegistry.id == asset_id
            )
        ).scalar_one_or_none()

        if asset is None:
            raise HTTPException(
                status_code=404,
                detail="Asset not found",
            )

        events = session.execute(
            select(AssetRiskEvent)
            .where(
                AssetRiskEvent.asset_registry_id == asset.id
            )
            .order_by(
                AssetRiskEvent.observed_at.desc(),
                AssetRiskEvent.id.desc(),
            )
            .limit(limit)
        ).scalars().all()

        data = [serialize_event(event) for event in events]

    return {
        "asset_id": str(asset.id),
        "data": data,
        "count": len(data),
        "trading": "disabled",
    }


@router.get(
    "/{asset_id}/risk-gate",
    summary="Per-asset Asset Risk gate decision (evidence only)",
)
def get_asset_risk_gate(
    asset_id: str,
    request: Request,
    action: str = Query(default="NEW_OPEN_LIVE"),
) -> dict[str, Any]:
    """Read-only. Separate from Global Health: a healthy Asset Risk service
    never implies that this asset is safe. Execution stays disabled."""
    from uuid import UUID

    from app.services.asset_risk_gate import ACTIONS, evaluate_asset_risk_gate

    if action not in ACTIONS:
        raise HTTPException(status_code=422, detail="Unknown action")
    try:
        key = UUID(asset_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="Asset not found") from exc
    with request.app.state.engine.connect() as connection:
        decision = evaluate_asset_risk_gate(connection, asset_id=key, action=action)
    if action not in ("REDUCE", "FULL_CLOSE", "RECOVERY_CLOSE", "RECONCILIATION") and (
        "asset_not_registered" in decision.get("reasons", [])
    ):
        raise HTTPException(status_code=404, detail="Asset not found")
    return {"gate": serialize_value(decision), "trading": "disabled"}

