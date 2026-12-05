"""
FomoCopy V1 - Asset Registry Service
Phase 2D/5

Responsibilities:
- Register observed assets.
- Apply initial authorization policy.
- Initialize unknown risk state.
- Initialize incomplete risk coverage.
- Preserve existing authorization and risk states.
- Prevent duplicate market registration.
- Provide read-only Asset Risk display data.

NO NETWORK REQUESTS.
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


# ==================================================
# CONSTANTS
# ==================================================

INITIAL_RISK_STATE = "RISK_UNKNOWN"

INITIAL_MARKET_STATUS = "UNKNOWN"

INITIAL_POLICY_VERSION = "2D-v1"

INITIAL_APPROVED_SYMBOLS = frozenset(
    {
        "BTC",
        "ETH",
        "SOL",
    }
)

ALLOWED_INITIAL_AUTHORIZATIONS = frozenset(
    {
        "LIVE_ELIGIBLE",
        "SHADOW_ONLY",
    }
)

BLOCKING_RISK_STATES = frozenset(
    {
        "RISK_UNKNOWN",
        "RISK_CAUTION",
        "RISK_HIGH",
        "RISK_BLOCKED",
    }
)


# ==================================================
# SYMBOL VALIDATION
# ==================================================

def normalize_asset_symbol(
    symbol: str,
) -> str:
    """
    Normalize a market asset symbol.

    Reject invalid or empty values.
    """

    if not isinstance(symbol, str):
        raise ValueError(
            "Asset symbol must be a string"
        )

    normalized = symbol.strip().upper()

    if not normalized:
        raise ValueError(
            "Asset symbol cannot be empty"
        )

    if len(normalized) > 100:
        raise ValueError(
            "Asset symbol exceeds maximum length"
        )

    for character in normalized:

        if not character.isascii():
            raise ValueError(
                "Asset symbol must be ASCII"
            )

        if not (
            character.isalnum()
            or character in "._-"
        ):
            raise ValueError(
                "Invalid asset symbol"
            )

    return normalized


# ==================================================
# MARKET IDENTIFIER VALIDATION
# ==================================================

def normalize_market_identifier(
    market_identifier: str,
) -> str:
    """
    Validate an exact market identifier.

    Preserve case because identifiers
    may be case-sensitive.

    This function does not establish
    that the market exists on Hyperliquid.
    """

    if not isinstance(
        market_identifier,
        str,
    ):
        raise ValueError(
            "Market identifier must be a string"
        )

    normalized = market_identifier.strip()

    if not normalized:
        raise ValueError(
            "Market identifier cannot be empty"
        )

    if len(normalized) > 255:
        raise ValueError(
            "Market identifier exceeds maximum length"
        )

    for character in normalized:

        code = ord(character)

        if code < 33 or code > 126:
            raise ValueError(
                "Invalid market identifier"
            )

    return normalized


# ==================================================
# INITIAL AUTHORIZATION
# ==================================================

def get_initial_authorization(
    asset_symbol: str,
) -> str:
    """
    BTC, ETH and SOL start LIVE_ELIGIBLE.

    Every other symbol starts SHADOW_ONLY.

    LIVE_ELIGIBLE does not authorize
    Mainnet execution.
    """

    symbol = normalize_asset_symbol(
        asset_symbol
    )

    authorization = initial_authorization(
        symbol
    )

    if (
        authorization
        not in ALLOWED_INITIAL_AUTHORIZATIONS
    ):
        raise RuntimeError(
            "Unsafe initial authorization"
        )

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


# ==================================================
# INITIAL RISK
# ==================================================

def get_initial_risk_state() -> str:
    """
    No asset starts RISK_NORMAL.
    """

    return INITIAL_RISK_STATE


def get_initial_coverage() -> dict:
    """
    Missing risk evidence remains explicit.
    """

    coverage = initial_risk_coverage()

    if not isinstance(coverage, dict):
        raise RuntimeError(
            "Invalid initial coverage"
        )

    if (
        coverage.get("status")
        != "RISK_COVERAGE_INCOMPLETE"
    ):
        raise RuntimeError(
            "Unsafe initial coverage"
        )

    return coverage


# ==================================================
# ASSET LOOKUP
# ==================================================

def get_asset_by_market(
    session: Session,
    market_identifier: str,
) -> AssetRegistry | None:
    """
    Retrieve one registered market.
    """

    identifier = normalize_market_identifier(
        market_identifier
    )

    statement = (
        select(AssetRegistry)
        .where(
            AssetRegistry.market_identifier
            == identifier
        )
    )

    return session.execute(
        statement
    ).scalar_one_or_none()


def get_assets_by_symbol(
    session: Session,
    asset_symbol: str,
) -> list[AssetRegistry]:
    """
    Retrieve all markets sharing a symbol.

    A symbol alone is not a unique
    market identity.
    """

    symbol = normalize_asset_symbol(
        asset_symbol
    )

    statement = (
        select(AssetRegistry)
        .where(
            AssetRegistry.asset_symbol
            == symbol
        )
        .order_by(
            AssetRegistry.market_identifier
        )
    )

    return list(
        session.execute(
            statement
        ).scalars().all()
    )


# ==================================================
# EXISTING ASSET IDENTITY
# ==================================================

def validate_existing_asset(
    asset: AssetRegistry,
    expected_symbol: str,
) -> AssetRegistry:
    """
    Prevent a market identifier from
    silently changing asset identity.

    Never reset existing authorization,
    risk state or risk coverage.
    """

    if asset.asset_symbol != expected_symbol:
        raise ValueError(
            "Market identifier belongs "
            "to a different asset symbol"
        )

    return asset


# ==================================================
# REGISTER ASSET
# ==================================================

def register_asset(
    session: Session,
    *,
    asset_symbol: str,
    market_identifier: str,
) -> AssetRegistry:
    """
    Register one observed market.

    Initial authorization:

    BTC / ETH / SOL:
        LIVE_ELIGIBLE

    Other assets:
        SHADOW_ONLY

    Initial risk:
        RISK_UNKNOWN

    Initial coverage:
        RISK_COVERAGE_INCOMPLETE

    The caller owns the transaction.

    No commit is performed here.
    """

    symbol = normalize_asset_symbol(
        asset_symbol
    )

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

    # Validate constructor-enforced policy.

    if (
        asset.authorization_state
        != expected_authorization
    ):
        raise RuntimeError(
            "Authorization initialization failed"
        )

    if (
        asset.risk_state
        != INITIAL_RISK_STATE
    ):
        raise RuntimeError(
            "Risk initialization failed"
        )

    coverage = asset.risk_coverage

    if not isinstance(coverage, dict):
        raise RuntimeError(
            "Invalid asset risk coverage"
        )

    if (
        coverage.get("status")
        != "RISK_COVERAGE_INCOMPLETE"
    ):
        raise RuntimeError(
            "Risk coverage initialization failed"
        )

    if (
        asset.authorization_state
        == "LIVE_AUTHORIZED"
    ):
        raise RuntimeError(
            "Registration cannot authorize trading"
        )

    # Use a savepoint to contain an
    # insertion conflict without aborting
    # the caller's outer transaction.

    try:

        with session.begin_nested():

            session.add(asset)

            session.flush()

    except IntegrityErrorUE constraint on
        # market_identifier is authoritative.
        #
        # Re-read the existing record after
        # the failed savepoint.
        #
        # Do not silently suppress unrelated
        # database integrity failures.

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


# ==================================================
# REGISTER OBSERVED ASSETS
# ==================================================

def register_observed_assets(
    session: Session,
    observed_assets: list[dict[str, str]],
) -> list"""
    Register markets observed from
    read-only monitoring sources.

    Following a trader never changes
    asset authorization.

    No network calls are made here.

    The caller owns the transaction.
    """

    if not isinstance(
        observed_assets,
        list,
    ):
        raise ValueError(
            "Observed assets must be a list"
        )

    # Validate the entire input before
    # performing any database writes.

    normalized_records = []

    seen_markets = {}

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

        previous_symbol = seen_markets.get(
            identifier
        )

        if previous_symbol is not None:

            if previous_symbol != symbol:
                raise ValueError(
                    "Conflicting asset identities "
                    "in the same observation"
                )

            continue

        seen_markets[identifier] = symbol

        normalized_records.append(
            (symbol, identifier)
        )

    registered = []

    for symbol, identifier in normalized_records:

        asset = register_asset(
            session,
            asset_symbol=symbol,
            market_identifier=identifier,
        )

        registered.append(asset)

    return registered


# ==================================================
# MAINNET ELIGIBILITY
# ==================================================

def get_mainnet_eligibility(
    asset: AssetRegistry,
) -> str:
    """
    Conservative informational status.

    This is NOT an execution authorization.

    Day-1 trading remains disabled.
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

    if (
        coverage.get("status")
        != "RISK_COVERAGE_COMPLETE"
    ):
        return "BLOCKED_INCOMPLETE_COVERAGE"

    # Even a future fully authorized asset
    # cannot activate financial execution
    # during phase 2D.

    return "FOUNDATION_ONLY_TRADING_DISABLED"


# ==================================================
# SERIALIZATION
# ==================================================

def asset_registry_to_dict(
    asset: AssetRegistry,
) -> dict[str, Any]:
    """
    Serialize one registered asset.

    Do not fabricate risk evidence.
    """

    return {
        "asset_symbol": (
            asset.asset_symbol
        ),
        "market_identifier": (
            asset.market_identifier
        ),
        "market_status": (
            asset.market_status
        ),
        "authorization_state": (
            asset.authorization_state
        ),
        "risk_state": (
            asset.risk_state
        ),
        "risk_coverage": (
            asset.risk_coverage or {}
        ),
        "risk_categories": (
            asset.risk_categories or []
        ),
        "first_seen_at": (
            asset.first_seen_at.isoformat()
            if asset.first_seen_at
            else None
        ),
        "last_market_update_at": (
            asset.last_market_update_at.isoformat()
            if asset.last_market_update_at
            else None
        ),
        "last_risk_evaluated_at": (
            asset.last_risk_evaluated_at.isoformat()
            if asset.last_risk_evaluated_at
            else None
        ),
        "risk_recheck_at": (
            asset.risk_recheck_at.isoformat()
            if asset.risk_recheck_at
            else None
        ),
        "authorization_changed_at": (
            asset.authorization_changed_at.isoformat()
            if asset.authorization_changed_at
            else None
        ),
        "authorization_changed_by": (
            asset.authorization_changed_by
        ),
        "risk_policy_version": (
            asset.risk_policy_version
        ),
        "mainnet_eligibility": (
            get_mainnet_eligibility(asset)
        ),
        "trading_enabled": False,
    }


# ==================================================
# LIST REGISTERED ASSETS
# ==================================================

def list_registered_assets(
    session: Session,
    *,
    limit: int = 100,
) -> list[dict[str, Any]]:
    """
    Return registered asset information.

    Read-only operation.
    """

    if isinstance(limit, bool):
        raise ValueError(
            "Invalid asset list limit"
        )

    if not isinstance(limit, int):
        raise ValueError(
            "Invalid asset list limit"
        )

    if limit < 1 or limit > 500:
        raise ValueError(
            "Asset list limit must be 1..500"
        )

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
