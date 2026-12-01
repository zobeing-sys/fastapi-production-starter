"""
Create FomoCopy trader follow table.

Revision ID: 0006_trader_follows
Revises: 0005_trader_discovery

FOLLOW != COPY
FOLLOW != LIVE MONITORING
FOLLOW != TRADING
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

from sqlalchemy.dialects import postgresql


revision: str = "0006_trader_follows"

down_revision: str | None = "0005_trader_discovery"

branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


TS = sa.DateTime(timezone=True)

UUID = postgresql.UUID(as_uuid=True)


def upgrade() -> None:

    op.create_table(
        "trader_follows",

        sa.Column(
            "id",
            UUID,
            primary_key=True,
            nullable=False,
        ),

        sa.Column(
            "user_id",
            UUID,
            sa.ForeignKey(
                "users.id",
                ondelete="CASCADE",
            ),
            nullable=False,
        ),

        sa.Column(
            "trader_candidate_id",
            UUID,
            sa.ForeignKey(
                "trader_candidates.id",
                ondelete="CASCADE",
            ),
            nullable=False,
        ),

        sa.Column(
            "status",
            sa.String(),
            nullable=False,
            server_default="FOLLOWED",
        ),

        sa.Column(
            "followed_at",
            TS,
            nullable=False,
            server_default=sa.text("now()"),
        ),

        sa.Column(
            "unfollowed_at",
            TS,
            nullable=True,
        ),

        sa.Column(
            "created_at",
            TS,
            nullable=False,
            server_default=sa.text("now()"),
        ),

        sa.Column(
            "updated_at",
            TS,
            nullable=False,
            server_default=sa.text("now()"),
        ),

        sa.UniqueConstraint(
            "user_id",
            "trader_candidate_id",
            name="uq_trader_follows_user_trader",
        ),

        sa.CheckConstraint(
            "status IN ('FOLLOWED','UNFOLLOWED')",
            name="ck_trader_follows_status",
        ),

        sa.CheckConstraint(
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

    op.create_index(
        "ix_trader_follows_user_id",
        "trader_follows",
        ["user_id"],
    )

    op.create_index(
        "ix_trader_follows_trader_candidate_id",
        "trader_follows",
        ["trader_candidate_id"],
    )

    op.create_index(
        "ix_trader_follows_user_status",
        "trader_follows",
        ["user_id", "status"],
    )


def downgrade() -> None:

    op.drop_index(
        "ix_trader_follows_user_status",
        table_name="trader_follows",
    )

    op.drop_index(
        "ix_trader_follows_trader_candidate_id",
        table_name="trader_follows",
    )

    op.drop_index(
        "ix_trader_follows_user_id",
        table_name="trader_follows",
    )

    op.drop_table(
        "trader_follows"
    )
