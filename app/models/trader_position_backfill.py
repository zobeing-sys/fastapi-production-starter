"""Durable historical recovery metadata for monitored traders."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import DateTime, ForeignKey, Integer, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB, UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class TraderPositionBackfill(Base):
    """Auditable, durable record of one historical reconciliation run."""

    __tablename__ = "trader_position_backfills"
    __table_args__ = (
        UniqueConstraint("trader_candidate_id", "run_key", name="uq_position_backfill_candidate_run"),
    )

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    trader_candidate_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("trader_candidates.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    source_wallet: Mapped[str] = mapped_column(String(42), nullable=False, index=True)
    run_key: Mapped[str] = mapped_column(String(64), nullable=False)
    checkpoint_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    checkpoint_to: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    recovered_events: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    duplicates_ignored: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    reconciliation_result: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    completion_status: Mapped[str] = mapped_column(String(24), nullable=False, default="PENDING")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
