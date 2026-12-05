"""
FomoCopy V1 - Asset Risk Event Model
Phase 2D/5

Durable risk evidence and deduplicated warnings.

OBSERVATION != TRADING AUTHORIZATION

NO TRADING.
NO SIGNING.
NO ORDER EXECUTION.
NO FUNDS MOVEMENT.
"""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    String,
    Text,
    UniqueConstraint,
    func,
)

from sqlalchemy.dialects.postgresql import (
    UUID as PGUUID,
)

from sqlalchemy.orm import (
    Mapped,
    mapped_column,
)

from app.db.base import Base


RISK_EVENT_CATEGORIES = (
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

RISK_EVENT_SEVERITIES = (
    "CRITICAL",
    "HIGH",
    "WARNING",
    "INFO",
)

RISK_REVIEW_STATES = (
    "OPEN",
    "ACKNOWLEDGED",
    "RESOLVED",
    "REQUIRES_REVIEW",
)

RISK_STATES = (
    "RISK_UNKNOWN",
    "RISK_NORMAL",
    "RISK_CAUTION",
    "RISK_HIGH",
    "RISK_BLOCKED",
)


class AssetRiskEvent(Base):
    """
    Immutable evidence of an observed asset risk warning.

    Duplicate event fingerprints are prohibited.

    Risk events do not authorize or execute trades.
    """

    __tablename__ = "asset_risk_events"

    __table_args__ = (
        UniqueConstraint(
            "event_fingerprint",
            name="uq_asset_risk_events_fingerprint",
        ),
        CheckConstraint(
            "severity IN ("
            "'CRITICAL',"
            "'HIGH',"
            "'WARNING',"
            "'INFO'"
            ")",
            name="ck_asset_risk_events_severity",
        ),
        CheckConstraint(
            "review_status IN ("
            "'OPEN',"
            "'ACKNOWLEDGED',"
            "'RESOLVED',"
            "'REQUIRES_REVIEW'"
            ")",
            name="ck_asset_risk_events_review_status",
        ),
        CheckConstraint(
            "previous_risk_state IS NULL OR "
            "previous_risk_state IN ("
            "'RISK_UNKNOWN',"
            "'RISK_NORMAL',"
            "'RISK_CAUTION',"
            "'RISK_HIGH',"
            "'RISK_BLOCKED'"
            ")",
            name="ck_asset_risk_events_previous_state",
        ),
        CheckConstraint(
            "new_risk_state IN ("
            "'RISK_UNKNOWN',"
            "'RISK_NORMAL',"
            "'RISK_CAUTION',"
            "'RISK_HIGH',"
            "'RISK_BLOCKED'"
            ")",
            name="ck_asset_risk_events_new_state",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
    )

    asset_registry_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey(
            "asset_registry.id",
            ondelete="RESTRICT",
        ),
        nullable=False,
        index=True,
    )

    asset: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
        index=True,
    )

    risk_category: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
        index=True,
    )

    severity: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
    )

    source: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
    )

    source_reference: Mapped[str | None] = mapped_column(
        String(500),
        nullable=True,
    )

    observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
    )

    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    evidence_summary: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )

    previous_risk_state: Mapped[str | None] = mapped_column(
        String(30),
        nullable=True,
    )

    new_risk_state: Mapped[str] = mapped_column(
        String(30),
        nullable=False,
    )

    review_status: Mapped[str] = mapped_column(
        String(30),
        nullable=False,
        default="OPEN",
        server_default="OPEN",
    )

    event_fingerprint: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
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
