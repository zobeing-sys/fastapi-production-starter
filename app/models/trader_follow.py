"""
FomoCopy V1 - Trader Follow Model

Stores a user's Follow / Unfollow relationship
with a cached trader candidate.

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
    UniqueConstraint,
    func,
)

from sqlalchemy.dialects.postgresql import UUID as PGUUID

from sqlalchemy.orm import (
    Mapped,
    mapped_column,
)

from app.db.base import Base


class TraderFollow(Base):
    """
    Persistent Follow relationship.

    This model records user intent only.

    It does not:
    - authorize trading;
    - start copy trading;
    - subscribe the wallet to live monitoring;
    - authorize any asset;
    - move funds.
    """

    __tablename__ = "trader_follows"

    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "trader_candidate_id",
            name="uq_trader_follows_user_trader",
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

    user_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey(
            "users.id",
            ondelete="CASCADE",
        ),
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

    status: Mapped[str] = mapped_column(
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
