"""
FomoCopy V1 - Trader Metrics Snapshot

Stores historical trader metrics from Nansen.

Missing metrics remain NULL.
Discovery does not authorize trading.
"""

from datetime import datetime
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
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


class TraderMetricsSnapshot(Base):
    """
    Historical snapshot of a discovered trader.

    All performance metrics are optional.

    NULL means unavailable, not zero.

    top_positions is Nansen enrichment only.
    It must not be interpreted as a complete
    list of currently open positions.
    """

    __tablename__ = "trader_metrics_snapshots"

    __table_args__ = (
        CheckConstraint(
            "total_trades IS NULL OR total_trades >= 0",
            name="ck_trader_snapshots_trades",
        ),
        CheckConstraint(
            "account_value_usd IS NULL "
            "OR account_value_usd >= 0",
            name="ck_trader_snapshots_account_value",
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

    source: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
        default="nansen",
        server_default="nansen",
    )

    total_pnl_usd: Mapped[Decimal | None] = mapped_column(
        Numeric(28, 8),
        nullable=True,
    )

    realized_pnl_usd: Mapped[Decimal | None] = mapped_column(
        Numeric(28, 8),
        nullable=True,
    )

    unrealized_pnl_usd: Mapped[Decimal | None] = mapped_column(
        Numeric(28, 8),
        nullable=True,
    )

    roi: Mapped[Decimal | None] = mapped_column(
        Numeric(28, 12),
        nullable=True,
    )

    volume_usd: Mapped[Decimal | None] = mapped_column(
        Numeric(28, 8),
        nullable=True,
    )

    total_trades: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
    )

    account_value_usd: Mapped[Decimal | None] = mapped_column(
        Numeric(28, 8),
        nullable=True,
    )

    drawdown: Mapped[Decimal | None] = mapped_column(
        Numeric(28, 12),
        nullable=True,
    )

    top_positions: Mapped[list | None] = mapped_column(
        JSONB,
        nullable=True,
    )

    metrics_status: Mapped[str] = mapped_column(
        String(30),
        nullable=False,
        default="PENDING_DATA",
        server_default="PENDING_DATA",
    )

    observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
