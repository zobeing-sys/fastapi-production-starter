"""
FomoCopy V1 - Trader Discovery Refresh Model

Tracks backend-controlled trader discovery refreshes.

No automatic Nansen API calls.
No trading or order execution.
"""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Integer,
    String,
    Text,
    func,
)

from sqlalchemy.dialects.postgresql import UUID as PGUUID

from sqlalchemy.orm import (
    Mapped,
    mapped_column,
)

from app.db.base import Base


class TraderDiscoveryRefresh(Base):
    """
    Records a trader discovery refresh attempt.

    The backend controls when Nansen is called.

    A successful refresh must be distinguished
    from a skipped, failed or incomplete attempt.

    This model does not trigger API requests.
    """

    __tablename__ = "trader_discovery_refreshes"

    __table_args__ = (
        CheckConstraint(
            "status IN ("
            "'PENDING', "
            "'RUNNING', "
            "'SUCCESS', "
            "'FAILED', "
            "'SKIPPED_BUDGET', "
            "'SKIPPED_COOLDOWN'"
            ")",
            name="ck_trader_refresh_status",
        ),
        CheckConstraint(
            "records_received >= 0",
            name="ck_trader_refresh_received",
        ),
        CheckConstraint(
            "records_saved >= 0",
            name="ck_trader_refresh_saved",
        ),
        CheckConstraint(
            "credits_used IS NULL OR credits_used >= 0",
            name="ck_trader_refresh_credits",
        ),
        CheckConstraint(
            "trigger IN ('MANUAL','SCHEDULED')",
            name="ck_trader_refresh_trigger",
        ),
        CheckConstraint(
            "pages_requested >= 0",
            name="ck_trader_refresh_pages",
        ),
        CheckConstraint(
            "credits_reserved IS NULL OR credits_reserved >= 0",
            name="ck_trader_refresh_credits_reserved",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
    )

    source: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
        default="nansen",
        server_default="nansen",
    )

    status: Mapped[str] = mapped_column(
        String(30),
        nullable=False,
        default="PENDING",
        server_default="PENDING",
    )

    records_received: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )

    records_saved: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )

    credits_used: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
    )

    # Who started the refresh: an operator (MANUAL) or the scheduler.
    trigger: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="MANUAL",
        server_default="MANUAL",
    )

    # Nansen page requests actually sent for this refresh.
    pages_requested: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )

    # Credits reserved against the daily budget before the HTTP calls.
    # Billed credits are not measured (credits_used stays NULL).
    credits_reserved: Mapped[int | None] = mapped_column(
        Integer,
        nullable=True,
    )

    error_message: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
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
