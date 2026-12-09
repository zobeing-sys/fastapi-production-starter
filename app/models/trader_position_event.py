"""
FomoCopy V1 - Trader Position Event Model.

Stores observed position lifecycle events for followed traders.

OBSERVATION != COPY
OBSERVATION != ORDER
OBSERVATION != TRADING AUTHORIZATION
"""

from datetime import datetime
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Numeric,
    String,
    UniqueConstraint,
    func,
)

from sqlalchemy.dialects.postgresql import (
    JSONB,
    UUID as PGUUID,
)

from sqlalchemy.orm import (
    Mapped,
    mapped_column,
)

from app.db.base import Base


class TraderPositionEvent(Base):
    """
    Immutable evidence of an observed trader-position change.

    Supported lifecycle events:

    OPEN
    INCREASE
    REDUCE
    FULL_CLOSE
    REVERSAL

    This model does not submit or authorize trades.
    """

    __tablename__ = "trader_position_events"

    __table_args__ = (
        CheckConstraint(
            "event_type IN ("
            "'OPEN',"
            "'INCREASE',"
            "'REDUCE',"
            "'FULL_CLOSE',"
            "'REVERSAL'"
            ")",
            name="ck_trader_position_events_type",
        ),

        CheckConstraint(
            "previous_side IS NULL "
            "OR previous_side IN ('LONG','SHORT')",
            name="ck_trader_position_events_previous_side",
        ),

        CheckConstraint(
            "current_side IS NULL "
            "OR current_side IN ('LONG','SHORT')",
            name="ck_trader_position_events_current_side",
        ),

        CheckConstraint(
            "previous_size IS NULL "
            "OR previous_size >= 0",
            name="ck_trader_position_events_previous_size",
        ),

        CheckConstraint(
            "current_size IS NULL "
            "OR current_size >= 0",
            name="ck_trader_position_events_current_size",
        ),

        CheckConstraint(
            "processing_status IN ('APPLIED','RECOVERED','CONVERGED')",
            name="ck_trader_position_events_processing_status",
        ),

        CheckConstraint(
            "detected_price IS NULL OR detected_price > 0",
            name="ck_trader_position_events_detected_price",
        ),

        UniqueConstraint(
            "deduplication_key",
            name="uq_trader_position_events_deduplication_key",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
    )

    trader_candidate_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey(
            "trader_candidates.id",
            ondelete="CASCADE",
        ),
        nullable=False,
        index=True,
    )

    wallet_address: Mapped[str] = mapped_column(
        String(42),
        nullable=False,
        index=True,
    )

    asset: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
        index=True,
    )

    event_type: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        index=True,
    )

    previous_side: Mapped[str | None] = mapped_column(
        String(10),
        nullable=True,
    )

    current_side: Mapped[str | None] = mapped_column(
        String(10),
        nullable=True,
    )

    previous_size: Mapped[Decimal | None] = mapped_column(
        Numeric(36, 18),
        nullable=True,
    )

    current_size: Mapped[Decimal | None] = mapped_column(
        Numeric(36, 18),
        nullable=True,
    )

    previous_entry_price: Mapped[
        Decimal | None
    ] = mapped_column(
        Numeric(36, 18),
        nullable=True,
    )

    current_entry_price: Mapped[
        Decimal | None
    ] = mapped_column(
        Numeric(36, 18),
        nullable=True,
    )

    source: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
        default="hyperliquid",
        server_default="hyperliquid",
    )

    source_event_at: Mapped[
        datetime | None
    ] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    deduplication_key: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
    )

    raw_evidence: Mapped[dict] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        server_default="{}",
    )

    # Version of the normalization rules that classified this event.
    # NULL only on rows recorded before versioning existed (migration 0019).
    source_normalization_version: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
    )

    # APPLIED: live snapshot transition; RECOVERED: historical fill backfill;
    # CONVERGED: risk-reducing state convergence after a replay mismatch.
    processing_status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default="APPLIED",
        server_default="APPLIED",
    )

    # Only set when the source supplied them; never inferred.
    source_fill_id: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
        index=True,
    )

    source_order_id: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
    )

    detected_price: Mapped[Decimal | None] = mapped_column(
        Numeric(36, 18),
        nullable=True,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
