"""
FomoCopy V1 - Trader Position Monitor State.

Stores monitoring initialization state for one trader.

This prevents an empty first snapshot from being
mistaken for "no baseline exists" on the next observation.

MONITOR STATE != POSITION EVENT
MONITOR STATE != COPY
MONITOR STATE != ORDER
"""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    DateTime,
    ForeignKey,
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


class TraderPositionMonitorState(Base):
    """
    Persistent monitoring state for one trader.

    baseline_initialized=True means FomoCopy has already
    observed this trader at least once.

    This remains true even when the trader had zero
    open positions during that first observation.
    """

    __tablename__ = "trader_position_monitor_states"

    __table_args__ = (
        UniqueConstraint(
            "trader_candidate_id",
            name=(
                "uq_trader_position_monitor_states_"
                "candidate"
            ),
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

    baseline_initialized: Mapped[bool] = mapped_column(
        nullable=False,
        default=False,
        server_default="false",
    )

    last_observed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    last_source_event_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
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
