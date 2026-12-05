"""
FomoCopy V1 - Asset Registry Service
Phase 2D/5

NO TRADING.
NO SIGNING.
NO ORDER EXECUTION.
NO FUNDS MOVEMENT.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.asset_registry import (
    AssetRegistry,
    initial_authorization,
    initial_risk_coverage,
)


APPROVED_ASSETS = frozenset({"BTC", "ETH", "SOL"})


def normalize_asset_symbol(symbol: str) -> str:
    if not isinstance(symbol, str):
        raise ValueError("Invalid asset symbol")

    symbol = symbol.strip().upper()

    if not symbol or len(symbol) > 100:
        raise ValueError("Invalid asset symbol")

    allowed = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-"

    if any(char not in allowed for char in symbol):
        raise ValueError("Invalid asset symbol")

    return symbol


def normalize_market_identifier(identifier: str) -> str:
    if not isinstance(identifier, str):
        raise ValueError("Invalid market identifier")

    identifier = identifier.strip()

    if not identifier or len(identifier) > 255:
        raise ValueError("Invalid market identifier")

    if any(ord(char) < 33 or ord(char) > 126 for char in identifier):
        raise ValueError("Invalid market identifier")

    return identifier


def get_initial_authorization(symbol: str) -> str:
    symbol = normalize_asset_symbol(symbol)

    expected = (
        "LIVE_ELIGIBLE"
        if symbol in APPROVED_ASSETS
        else "SHADOW_ONLY"
    )

    actual = initial_authorization(symbol)

    if actual != expected:
        raise RuntimeError("Authorization policy mismatch")

    return expected


def get_initial_risk_state() -> str:
    return "RISK_UNKNOWN"


def get_initial_coverage() -> dict[str, Any]:
    coverage = initial_risk_coverage()

    if not isinstance(coverage, dict):
        raise RuntimeError("Invalid risk coverage")

    if coverage.get("status") != "RISK_COVERAGE_INCOMPLETE":
        raise RuntimeError("Unsafe initial coverage")

    return coverage


def get_asset_by_market(
    session: Session,
    market_identifier: str,
) -> AssetRegistry | None:
    identifier = normalize_market_identifier(market_identifier)

    statement = select(AssetRegistry).where(
        AssetRegistry.market_identifier == identifier
    )

    return session.execute(statement).scalar_one_or_none()


def get_assets_by_symbol(
    session: Session,
    asset_symbol: str,
) -> list[AssetRegistry]:
    symbol = normalize_asset_symbol(asset_symbol)

    statement = (
        select(AssetRegistry)
        .where(AssetRegistry.asset_symbol == symbol)
        .order_by(AssetRegistry.market_identifier)
    )

    return list(session.execute(statement).scalars().all())


def validate_existing_asset(
    asset: AssetRegistry,
    expected_symbol: str,
) -> AssetRegistry:
    if asset.asset_symbol != expected_symbol:
        raise ValueError("Conflicting market identity")

    return asset


def register_asset(
    session: Session,
    *,
    asset_symbol: str,
    market_identifier: str,
) -> AssetRegistry:
    symbol = normalize_asset_symbol(asset_symbol)
    identifier = normalize_market_identifier(market_identifier)

    existing = get_asset_by_market(session, identifier)

    if existing is not None:
        return validate_existing_asset(existing, symbol)

   expected_authorization = get_initial_authorization(symbol)

    asset = AssetRegistry(
        asset_symbol=symbol,
        market_identifier=identifier,
        market_status="UNKNOWN",
        risk_categories=[],
        risk_policy_version="2D-v1",
    )

    if asset.authorization_state != expected_authorization:
        raise RuntimeError("Authorization initialization failed")

    if asset.risk_state != "RISK_UNKNOWN":
        raise RuntimeError("Risk initialization failed")

    coverage = asset.risk_coverage

    if not isinstance(coverage, dict):
        raise RuntimeError("Invalid risk coverage")

    if coverage.get("status") != "RISK_COVERAGE_INCOMPLETE":
        raise RuntimeError("Risk coverage initialization failed")

    if asset.authorization_state == "LIVE_AUTHORIZED":
        raise RuntimeError("Automatic live authorization prohibited")

    try:
        with session.begin_nested():
            session.add(asset)
            session.flush()

    except IntegrityError:
        existing = get_asset_by_market(session, identifier)

        if existing is None:
            raise

        return validate_existing_asset(existing, symbol)

    return asset


def register_observed_assets(
    session: Session,
    observed_assets: list[dict[str, str]],
) -> list[AssetRegistry]:
    if not isinstance(observed_assets, list):
        raise ValueError("Expected a list of assets")

    normalized: list[tuple[str, str]] = []
    seen: dict[str, str] = {}

    for item in observed_assets:
        if not isinstance(item, dict):
            raise ValueError("Invalid asset record")

        symbol = normalize_asset_symbol(item["asset_symbol"])
        identifier = normalize_market_identifier(
            item["market_identifier"]
        )

        if identifier in seen:
            if seen[identifier] != symbol:
                raise ValueError("Conflicting market identity")
            continue

        seen[identifier] = symbol
        normalized.append((symbol, identifier))

    registered: list[AssetRegistry] = []

    for symbol, identifier in normalized:
        asset = register_asset(
            session,
            asset_symbol=symbol,
            market_identifier=identifier,
        )
        registered.append(asset)

    return registered


def get_mainnet_eligibility(asset: AssetRegistry) -> str:
    authorization = asset.authorization_state
    risk = asset.risk_state
    coverage = asset.risk_coverage

    if authorization != "LIVE_AUTHORIZED":
        if authorization == "LIVE_ELIGIBLE":
            return "NOT_YET_AUTHORIZED"
        return "BLOCKED"

    if risk in ("RISK_CAUTION", "RISK_HIGH", "RISK_BLOCKED"):
        return "BLOCKED_ASSET_RISK"

    if risk == "RISK_UNKNOWN":
        return "BLOCKED_UNKNOWN_RISK"

    if risk != "RISK_NORMAL":
        return "BLOCKED"

    if not isinstance(coverage, dict):
        return "BLOCKED_INCOMPLETE_COVERAGE"

    if coverage.get("status") != "RISK_COVERAGE_COMPLETE":
        return "BLOCKED_INCOMPLETE_COVERAGE"

    return "FOUNDATION_ONLY_TRADING_DISABLED"


def asset_registry_to_dict(
    asset: AssetRegistry,
) -> dict[str, Any]:
    def timestamp(value):
        return value.isoformat() if value is not None else None

    return {
        "asset_symbol": asset.asset_symbol,
        "market_identifier": asset.market_identifier,
        "market_status": asset.market_status,
        "authorization_state": asset.authorization_state,
        "risk_state": asset.risk_state,
        "risk_coverage": asset.risk_coverage or {},
        "risk_categories": asset.risk_categories or [],
        "first_seen_at": timestamp(asset.first_seen_at),
        "last_market_update_at": timestamp(
            asset.last_market_update_at
        ),
        "last_risk_evaluated_at": timestamp(
            asset.last_risk_evaluated_at
        ),
        "risk_recheck_at": timestamp(asset.risk_recheck_at),
        "authorization_changed_at": timestamp(
            asset.authorization_changed_at
        ),
        "authorization_changed_by": asset.authorization_changed_by,
        "risk_policy_version": asset.risk_policy_version,
        "mainnet_eligibility": get_mainnet_eligibility(asset),
        "trading_enabled": False,
    }


def list_registered_assets(
    session: Session,
    *,
    limit: int = 100,
) -> list[dict[str, Any]]:
    if isinstance(limit, bool) or not isinstance(limit, int):
        raise ValueError("Invalid limit")

    if not 1 <= limit <= 500:
        raise ValueError("Limit must be between 1 and 500")

    statement = (
        select(AssetRegistry)
        .order_by(
            AssetRegistry.asset_symbol,
            AssetRegistry.market_identifier,
        )
        .limit(limit)
    )

    assets = session.execute(statement).scalars().all()

    return [asset_registry_to_dict(asset) for asset in assets]
