"""
FomoCopy V1 - Trader Candidate Model

Stores real Hyperliquid trader wallets discovered
through authorized data sources.

Discovery does not authorize copy trading.
"""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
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


class TraderCandidate(Base):
    """
    Represents a discovered Hyperliquid trader wallet.

    This model stores identity and discovery metadata only.

    Trading performance belongs in separate snapshots.

    A discovered trader is not automatically followed,
    monitored, approved or authorized for trading.
    """

    __tablename__ = "trader_candidates"

    __table_args__ = (
        UniqueConstraint(
            "wallet_address",
            name="uq_trader_candidates_wallet_address",
        ),
        CheckConstraint(
            "wallet_address ~ '^0x[0-9a-f]{40}$'",
            name="ck_trader_candidates_wallet_format",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
    )

    wallet_address: Mapped[str] = mapped_column(
        String(42),
        nullable=False,
    )

    source: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
        default="nansen",
        server_default="nansen",
    )

    display_label: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
    )

    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        nullable=False,
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
