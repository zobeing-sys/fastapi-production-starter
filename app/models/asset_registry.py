"""
FomoCopy V1 - Asset Registry
Phase 2D/5

Asset identity, authorization, risk and coverage.

NO TRADING.
NO SIGNING.
NO ORDER EXECUTION.
"""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    JSON,
    String,
    UniqueConstraint,
    func,
)

from sqlalchemy.dialects.postgresql import UUID as PGUUID

from sqlalchemy.orm import (
    Mapped,
    mapped_column,
)

from app.db.base import Base


AUTHORIZATION_STATES = (
    "DISCOVERED",
    "SHADOW_ONLY",
    "UNDER_REVIEW",
    "LIVE_ELIGIBLE",
    "LIVE_AUTHORIZED",
    "LIVE_AUTHORIZATION_REVOKED",
)

RISK_STATES = (
    "RISK_UNKNOWN",
    "RISK_NORMAL",
    "RISK_CAUTION",
    "RISK_HIGH",
    "RISK_BLOCKED",
)

COVERAGE_STATES = (
    "SUPPORTED",
    "PARTIALLY_SUPPORTED",
    "NOT_CONFIGURED",
    "NOT_AVAILABLE",
)

RISK_CATEGORIES = (
    "LIQUIDITY_RISK",
    "MARKET_DEPTH_RISK",
    "SPREAD_RISK",
    "SLIPPAGE_RISK",
    "ABNORMAL_VOLATILITY",
    "MARKET_MANIPULATION_RISK",
    "PRICE_INTEGRITY_RISK",
    "CONCENTRATION_RISK",
    "OPEN_INTEREST_RISK",
    "LIQUIDATION_RISK",
    "MARKET_AGE_RISK",
    "MARKET_SUSPENSION",
    "UNVERIFIED_ASSET",
    "SECURITY_RISK",
    "EXTERNAL_RISK_ALERT",
    "EXTERNAL_SCAM_WARNING",
)


def initial_authorization(symbol: str) -> str:
    """
    Initial authorization never enables trading.
    """

    normalized = symbol.strip().upper()

    if normalized in {"BTC", "ETH", "SOL"}:
        return "LIVE_ELIGIBLE"

    return "SHADOW_ONLY"


def initial_risk_coverage() -> dict:
    """
    No risk check is considered completed initially.
    """

    return {
        "status": "RISK_COVERAGE_INCOMPLETE",
        "inputs": {},
        "missing_evidence": [],
    }


class AssetRegistry(Base):
    """
    Durable registry of observed assets.

    Authorization and risk are independent.

    Asset registration never authorizes trading.
    """

    __tablename__ = "asset_registry"

    __table_args__ = (
        UniqueConstraint(
            "market_identifier",
            name="uq_asset_registry_market_identifier",
        ),
        CheckConstraint(
            "authorization_state IN ("
            "'DISCOVERED',"
            "'SHADOW_ONLY',"
            "'UNDER_REVIEW',"
            "'LIVE_ELIGIBLE',"
            "'LIVE_AUTHORIZED',"
            "'LIVE_AUTHORIZATION_REVOKED'"
            ")",
            name="ck_asset_registry_authorization",
        ),
        CheckConstraint(
            "risk_state IN ("
            "'RISK_UNKNOWN',"
            "'RISK_NORMAL',"
            "'RISK_CAUTION',"
            "'RISK_HIGH',"
            "'RISK_BLOCKED'"
            ")",
            name="ck_asset_registry_risk",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
    )

    asset_symbol: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
        index=True,
    )

    market_identifier: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
    )

    market_status: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
        default="UNKNOWN",
        server_default="UNKNOWN",
    )

    authorization_state: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
    )

    risk_state: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
        default="RISK_UNKNOWN",
        server_default="RISK_UNKNOWN",
    )

    risk_coverage: Mapped[dict] = mapped_column(
        JSON,
        nullable=False,
        default=initial_risk_coverage,
    )

    risk_categories: Mapped[list] = mapped_column(
        JSON,
        nullable=False,
        default=list,
    )

    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    last_market_update_at: Mapped[
        datetime | None
    ] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    last_risk_evaluated_at: Mapped[
        datetime | None
    ] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    risk_recheck_at: Mapped[
        datetime | None
    ] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    authorization_changed_at: Mapped[
        datetime | None
    ] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    authorization_changed_by: Mapped[
        str | None
    ] = mapped_column(
        String(255),
        nullable=True,
    )

    risk_policy_version: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
        default="2D-v1",
        server_default="2D-v1",
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    def __init__(self, **kwargs):
        symbol = kwargs.get("asset_symbol")

        if not isinstance(symbol, str) or not symbol.strip():
            raise ValueError("Valid asset_symbol required")

        kwargs["asset_symbol"] = symbol.strip().upper()

        if "authorization_state" in kwargs:
            raise ValueError(
                "Initial authorization cannot be overridden"
            )

        if "risk_state" in kwargs:
            raise ValueError(
                "Initial risk state cannot be overridden"
            )

        if "risk_coverage" in kwargs:
            raise ValueError(
                "Initial risk coverage cannot be overridden"
            )

        kwargs["authorization_state"] = initial_authorization(
            kwargs["asset_symbol"]
        )

        kwargs["risk_state"] = "RISK_UNKNOWN"

        kwargs["risk_coverage"] = initial_risk_coverage()

        super().__init__(**kwargs)
