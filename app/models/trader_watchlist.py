"""
FomoCopy V1 - Durable Trader Watchlist.

Explicit monitoring authorization.

FOLLOW != MONITORING
MONITORING != TRADING

NO SIGNING.
NO ORDER EXECUTION.
NO FUNDS MOVEMENT.
"""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


WATCHLIST_STATES = frozenset(
    {
        "AVAILABLE",
        "REQUESTED",
        "SUBSCRIBING",
        "ACTIVE",
        "DEGRADED",
        "RELEASING",
        "RELEASED",
        "FAILED",
    }
)

MAX_ACTIVE_WALLETS = 10


class TraderWatchlist(Base):
    """
    Persistent watchlist authorization and lifecycle.

    Following a trader does not authorize monitoring.

    Monitoring requires explicit owner consent.

    Monitoring never authorizes trading.
    """

    __tablename__ = "trader_watchlist"

    __table_args__ = (
        UniqueConstraint(
            "owner_id",
            "trader_candidate_id",
            name="uq_trader_watchlist_owner_candidate",
        ),
        CheckConstraint(
            "status IN ("
            "'AVAILABLE',"
            "'REQUESTED',"
            "'SUBSCRIBING',"
            "'ACTIVE',"
            "'DEGRADED',"
            "'RELEASING',"
            "'RELEASED',"
            "'FAILED'"
            ")",
            name="ck_trader_watchlist_status",
        ),
        CheckConstraint(
            "slot_number IS NULL OR "
            "(slot_number >= 1 AND slot_number <= 10)",
            name="ck_trader_watchlist_slot_range",
        ),
        CheckConstraint(
            "monitoring_authorized = FALSE "
            "OR ("
            "consent_granted_at IS NOT NULL "
            "AND consent_revoked_at IS NULL"
            ")",
            name="ck_watchlist_monitoring_consent",
        ),
        Index(
            "uq_trader_watchlist_owner_slot",
            "owner_id",
            "slot_number",
            unique=True,
            postgresql_where=text(
                "slot_number IS NOT NULL"
            ),
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
    )

    owner_id: Mapped[str] = mapped_column(
        String(128),
        nullable=False,
        index=True,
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

    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="AVAILABLE",
        server_default="AVAILABLE",
    )

    slot_number: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
    )

    monitoring_authorized: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )

    consent_granted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    consent_revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    requested_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    activated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    last_heartbeat_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    last_state_change_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    released_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    failure_reason: Mapped[str | None] = mapped_column(
        String(255),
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
