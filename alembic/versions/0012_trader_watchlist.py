"""
FomoCopy V1 - Durable Trader Watchlist Migration.

Revision ID: 0012_trader_watchlist
Revises: 0011_asset_risk

FOLLOW != MONITORING
MONITORING != TRADING

NO SIGNING.
NO ORDER EXECUTION.
NO FUNDS MOVEMENT.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op
from sqlalchemy.dialects import postgresql


revision: str = "0012_trader_watchlist"

down_revision: str | None = "0011_asset_risk"

branch_labels: str | Sequence[str] | None = None

depends_on: str | Sequence[str] | None = None


UUID = postgresql.UUID(as_uuid=True)

TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    """
    Create the durable trader watchlist.

    Monitoring authorization remains separate
    from trader following and trading.
    """

    op.create_table(
        "trader_watchlist",

        sa.Column(
            "id",
            UUID,
            primary_key=True,
            nullable=False,
        ),

        sa.Column(
            "owner_id",
            sa.String(128),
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
            "wallet_address",
            sa.String(42),
            nullable=False,
        ),

        sa.Column(
            "status",
            sa.String(32),
            nullable=False,
            server_default="AVAILABLE",
        ),

        sa.Column(
            "slot_number",
            sa.Integer(),
            nullable=True,
        ),

        sa.Column(
            "requested_at",
            TS,
            nullable=True,
        ),

        sa.Column(
            "activated_at",
            TS,
            nullable=True,
        ),

        sa.Column(
            "last_heartbeat_at",
            TS,
            nullable=True,
        ),

        sa.Column(
            "last_state_change_at",
            TS,
            nullable=True,
        ),

        sa.Column(
            "released_at",
            TS,
            nullable=True,
        ),

        sa.Column(
            "failure_reason",
            sa.String(255),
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
            "owner_id",
            "trader_candidate_id",
            name="uq_trader_watchlist_owner_candidate",
        ),

        sa.CheckConstraint(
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

        sa.CheckConstraint(
            "slot_number IS NULL OR "
            "(slot_number >= 1 AND slot_number <= 10)",
            name="ck_trader_watchlist_slot_range",
        ),
    )

    op.create_index(
        "ix_trader_watchlist_owner_id",
        "trader_watchlist",
        ["owner_id"],
    )

    op.create_index(
        "ix_trader_watchlist_trader_candidate_id",
        "trader_watchlist",
        ["trader_candidate_id"],
    )

    op.create_index(
        "ix_trader_watchlist_wallet_address",
        "trader_watchlist",
        ["wallet_address"],
    )

    op.create_index(
        "uq_trader_watchlist_owner_slot",
        "trader_watchlist",
        ["owner_id", "slot_number"],
        unique=True,
        postgresql_where=sa.text(
            "slot_number IS NOT NULL"
        ),
    )


def downgrade() -> None:
    """
    Remove the watchlist schema.

    WARNING:
    Downgrade deletes watchlist records.
    """

    op.drop_index(
        "uq_trader_watchlist_owner_slot",
        table_name="trader_watchlist",
    )

    op.drop_index(
        "ix_trader_watchlist_wallet_address",
        table_name="trader_watchlist",
    )

    op.drop_index(
        "ix_trader_watchlist_trader_candidate_id",
        table_name="trader_watchlist",
    )

    op.drop_index(
        "ix_trader_watchlist_owner_id",
        table_name="trader_watchlist",
    )

    op.drop_table(
        "trader_watchlist"
    )
