"""
FomoCopy V1 - Asset Registry Service
Phase 2D/5

Asset registration and conservative authorization.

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


INITIAL_RISK_STATE = "RISK_UNKNOWN"
INITIAL_MARKET_STATUS = "UNKNOWN"
INITIAL_POLICY_VERSION = "2D-v1"

INITIAL_APPROVED_SYMBOLS = frozenset({
    "BTC",
    "ETH",
    "SOL",
})


def normalize_asset_symbol(symbol: str) -> str:
    if not isinstance(symbol, str):
        raise ValueError("Asset symbol must be a string")

    normalized = symbol.strip().upper()

    if not normalized:
        raise ValueError("Asset symbol cannot be empty")

    if len(normalized) > 100:
        raise ValueError("Asset symbol too long")

    for character in normalized:
        if not character.isascii():
            raise ValueError("Asset symbol must be ASCII")

        if not (
            character.isalnum()
            or character in "._-"
        ):
            raise ValueError("Invalid asset symbol")

    return normalized


def normalize_market_identifier(
    market_identifier: str,
) -> str:
    if not isinstance(market_identifier, str):
        raise ValueError("Invalid market identifier")

    identifier = market_identifier.strip()

    if not identifier:
        raise ValueError("Empty market identifier")

    if len(identifier) > 255:
        raise ValueError("Market identifier too long")

    for character in identifier:
        code = ord(character)

        if code < 33 or code > 126:
            raise ValueError("Invalid market identifier")

    return identifier


def get_initial_authorization(
    asset_symbol: str,
) -> str:
    symbol = normalize_asset_symbol(asset_symbol)

    authorization = initial_authorization(symbol)

    expected = (
        "LIVE_ELIGIBLE"
        if symbol in INITIAL_APPROVED_SYMBOLS
        else "SHADOW_ONLY"
    )

    if authorization != expected:
        raise RuntimeError(
            "Initial authorization mismatch"
        )

    return authorization


def get_initial_risk_state() -> str:
    return INITIAL_RISK_STATE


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
    identifier = normalize_market_identifier(
        market_identifier
    )

    statement = select(AssetRegistry).where(
        AssetRegistry.market_identifier == identifier
    )

    return session.execute(
        statement
    ).scalar_one_or_none()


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

    return list(
        session.execute(statement).scalars().all()
    )


def validate_existing_asset(
    asset: AssetRegistry,
    expected_symbol: str,
) -> AssetRegistry:
    if asset.asset_symbol != expected_symbol:
        raise ValueError(
            "Market identifier belongs to another asset"
        )

    return asset


def register_asset(
    session: Session,
    *,
    asset_symbol: str,
    market_identifier: str,
) -> AssetRegistry:
    """
    Register an asset without authorizing trading.

    BTC, ETH, SOL -> LIVE_ELIGIBLE
    Others -> SHADOW_ONLY

    All assets -> RISK_UNKNOWN

    The caller owns the transaction.
    """

    symbol = normalize_asset_symbol(asset_symbol)

    identifier = normalize_market_identifier(
        market_identifier
    )

    existing = get_asset_by_market(
        session,
        identifier,
    )

    if existing is not None:
        return validate_existing_asset(
            existing,
            symbol,
        )

    expected_authorization = (
        get_initial_authorization(symbol)
    )

    asset = AssetRegistry(
        asset_symbol=symbol,
        market_identifier=identifier,
        market_status=INITIAL_MARKET_STATUS,
        risk_categories=[],
        risk_policy_version=INITIAL_POLICY_VERSION,
    )

    if asset.authorization_state != expected_  raise RuntimeError(
            "Authorization initialization failed"
        )

    if asset.risk_state != INITIAL_RISK_STATE:
        raise RuntimeError(
            "Risk initialization failed"
        )

    coverage = asset.risk_coverage

    if not isinstance(coverage, dict):
        raise RuntimeError(
            "Invalid risk coverage"
        )

    if coverage.get("status") != "RISK_COVERAGE_INCOMPLETE":
        raise RuntimeError(
            "Risk coverage initialization failed"
        )

    if asset.authorization_state == "LIVE_AUTHORIZED":
        raise RuntimeError(
            "Registration cannot authorize trading"
        )

    try:
        with session.begin_nested():
            session.add(asset)
            session.flush()

    except IntegrityError:
        existing = get_asset_by_market(
            session,
            identifier,
        )

        if existing is None:
            raise

        return validate_existing_asset(
            existing,
            symbol,
        )

    return asset


def register_observed_assets(
    session: Session,
    observed_assets: list[dict[str, str]],
) -> list"""
    Register observed markets.

    Duplicate identities are ignored.
    Conflicting identities are rejected.

    Following a trader never authorizes assets.
    """

    if not isinstance(observed_assets, list):
        raise ValueError(
            "Observed assets must be a list"
        )

    normalized_records: list[tuple[str, str]] = []
    seen_markets: dict[str, str] = {}

    for item in observed_assets:
        if not isinstance(item, dict):
            raise ValueError(
                "Invalid observed asset record"
            )

        symbol = normalize_asset_symbol(
            item["asset_symbol"]
        )

        identifier = normalize_market_identifier(
            item["market_identifier"]
        )

        previous_symbol = seen_markets.get(identifier)

        if previous_symbol is not None:
            if previous_symbol != symbol:
                raise ValueError(
                    "Conflicting asset identities"
                )

            continue

        seen_markets[identifier] = symbol
        normalized_records.append(
            (symbol, identifier)
        )

    registered: list[AssetRegistry] = []

    for symbol, identifier in normalized_records:
        asset = register_asset(
            session,
            asset_symbol=symbol,
            market_identifier=identifier,
        )

        registered.append(asset)

    return registered


def get_mainnet_eligibility(
    asset: AssetRegistry,
) -> str:
    """
    Informational status only.

    Never enables trading.
    """

    authorization = asset.authorization_state
    risk = asset.risk_state
    coverage = asset.risk_coverage

    if authorization != "LIVE_AUTHORIZED":
        if authorization == "LIVE_ELIGIBLE":
            return "NOT_YET_AUTHORIZED"

        return "BLOCKED"

    if risk in (
        "RISK_HIGH",
        "RISK_BLOCKED",
        "RISK_CAUTION",
    ):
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
        "risk_recheck_at": timestamp(
            asset.risk_recheck_at
        ),
        "authorization_changed_at": timestamp(
            asset.authorization_changed_at
        ),
        "authorization_changed_by": (
            asset.authorization_changed_by
        ),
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

    if limit < 1 or limit > 500:
        raise ValueError("Limit must be between 1 and 500")

    statement = (
        select(AssetRegistry)
        .order_by(
            AssetRegistry.asset_symbol,
            AssetRegistry.market_identifier,
        )
        .limit(limit)
    )

    assets = session.execute(
        statement
    ).scalars().all()

    return [
        asset_registry_to_dict(asset)
        for asset in assets
    ]
