"""
FomoCopy V1 - Trader Position Snapshot Model.

Stores the latest known public position state
for a followed trader and asset.

SNAPSHOT != EVENT
SNAPSHOT != COPY
SNAPSHOT != ORDER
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
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class TraderPositionSnapshot(Base):
    """
    Persistent baseline for one trader + asset.

    One row represents the latest position state
    known by FomoCopy for that asset.

    A missing row means no baseline has yet been
    established for that trader + asset.

    This model does not authorize or execute trades.
    """

    __tablename__ = "trader_position_snapshots"

    __table_args__ = (
        UniqueConstraint(
            "trader_candidate_id",
            "asset",
            name=(
                "uq_trader_position_snapshots_"
                "candidate_asset"
            ),
        ),

        CheckConstraint(
            "side IN ('LONG','SHORT')",
            name="ck_trader_position_snapshots_side",
        ),

        CheckConstraint(
            "size > 0",
            name="ck_trader_position_snapshots_size",
        ),

        CheckConstraint(
            "entry_price IS NULL OR entry_price > 0",
            name=(
                "ck_trader_position_snapshots_"
                "entry_price"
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

    asset: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
        index=True,
    )

    side: Mapped[str] = mapped_column(
        String(10),
        nullable=False,
    )

    size: Mapped[Decimal] = mapped_column(
        Numeric(36, 18),
        nullable=False,
    )

    entry_price: Mapped[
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
