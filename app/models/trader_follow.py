"""
FomoCopy V1 - Trader Follow Model.

Stores a Follow / Unfollow relationship between
a FomoCopy owner and a cached trader candidate.

FOLLOW != COPY
FOLLOW != LIVE MONITORING
FOLLOW != ASSET AUTHORIZATION
FOLLOW != ORDER EXECUTION
"""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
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


PRIMARY_OWNER_ID = "primary"


class TraderFollow(Base):
    """
    Persistent Follow relationship for FomoCopy V1.

    owner_id identifies the application owner.

    For the current personal V1 application:

        owner_id = "primary"

    This model records user intent only.

    It does not:
    - authorize trading;
    - start copy trading;
    - start live wallet monitoring;
    - authorize any asset;
    - submit an order;
    - move funds.
    """

    __tablename__ = "trader_follows"

    __table_args__ = (
        UniqueConstraint(
            "owner_id",
            "trader_candidate_id",
            name="uq_trader_follows_owner_trader",
        ),

        CheckConstraint(
            "owner_id = 'primary'",
            name="ck_trader_follows_owner_v1",
        ),

        CheckConstraint(
            "status IN ('FOLLOWED', 'UNFOLLOWED')",
            name="ck_trader_follows_status",
        ),

        CheckConstraint(
            "("
            "status = 'FOLLOWED' "
            "AND unfollowed_at IS NULL"
            ") OR ("
            "status = 'UNFOLLOWED' "
            "AND unfollowed_at IS NOT NULL"
            ")",
            name="ck_trader_follows_status_timestamp",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        primary_key=True,
        default=uuid4,
    )

    owner_id: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
        default=PRIMARY_OWNER_ID,
        server_default=PRIMARY_OWNER_ID,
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

    status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="FOLLOWED",
        server_default="FOLLOWED",
    )

    followed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    unfollowed_at: Mapped[datetime | None] = mapped_column(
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
