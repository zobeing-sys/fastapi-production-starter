"""
FomoCopy V1 - Trader Position Monitor State.

Stores monitoring initialization state and durable position-recovery
checkpoints for one trader.

MONITOR STATE != EVENT
MONITOR STATE != COPY
MONITOR STATE != ORDER
"""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    DateTime,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class TraderPositionMonitorState(Base):
    """Persistent monitoring state and recovery checkpoint for one trader."""

    __tablename__ = "trader_position_monitor_states"

    __table_args__ = (
        UniqueConstraint(
            "trader_candidate_id",
            name="uq_trader_position_monitor_states_candidate",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, default=uuid4
    )
    trader_candidate_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("trader_candidates.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    wallet_address: Mapped[str] = mapped_column(
        String(42), nullable=False, index=True
    )
    baseline_initialized: Mapped[bool] = mapped_column(
        nullable=False, default=False, server_default="false"
    )
    last_observed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_source_event_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # Prompt 2C/2E durable recovery checkpoint fields (migration 0013).
    last_confirmed_event_identity: Mapped[str | None] = mapped_column(
        String(255), nullable=True
    )
    last_confirmed_fill_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_snapshot_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    state_version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )
    state_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    processing_status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="READY", server_default="READY"
    )
    last_reconciliation_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
