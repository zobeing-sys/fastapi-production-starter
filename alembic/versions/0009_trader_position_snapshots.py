"""
Create FomoCopy trader position snapshots table.

Revision ID: 0009_trader_position_snapshots
Revises: 0008_trader_position_events

Stores the latest known public position baseline
for each trader + asset.

SNAPSHOT != EVENT
SNAPSHOT != COPY
SNAPSHOT != ORDER
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op
from sqlalchemy.dialects import postgresql


revision: str = "0009_trader_position_snapshots"

down_revision: str | None = (
    "0008_trader_position_events"
)

branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


TS = sa.DateTime(timezone=True)

UUID = postgresql.UUID(as_uuid=True)


def upgrade() -> None:

    op.create_table(
        "trader_position_snapshots",

        sa.Column(
            "id",
            UUID,
            primary_key=True,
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
            "asset",
            sa.String(100),
            nullable=False,
        ),

        sa.Column(
            "side",
            sa.String(10),
            nullable=False,
        ),

        sa.Column(
            "size",
            sa.Numeric(36, 18),
            nullable=False,
        ),

        sa.Column(
            "entry_price",
            sa.Numeric(36, 18),
            nullable=True,
        ),

        sa.Column(
            "source",
            sa.String(50),
            nullable=False,
            server_default="hyperliquid",
        ),

        sa.Column(
            "source_event_at",
            TS,
            nullable=True,
        ),

        sa.Column(
            "observed_at",
            TS,
            nullable=False,
            server_default=sa.text("now()"),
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
            "trader_candidate_id",
            "asset",
            name=(
                "uq_trader_position_snapshots_"
                "candidate_asset"
            ),
        ),

        sa.CheckConstraint(
            "side IN ('LONG','SHORT')",
            name=(
                "ck_trader_position_snapshots_side"
            ),
        ),

        sa.CheckConstraint(
            "size > 0",
            name=(
                "ck_trader_position_snapshots_size"
            ),
        ),

        sa.CheckConstraint(
            "entry_price IS NULL "
            "OR entry_price > 0",
            name=(
                "ck_trader_position_snapshots_"
                "entry_price"
            ),
        ),
    )

    op.create_index(
        "ix_trader_position_snapshots_candidate",
        "trader_position_snapshots",
        ["trader_candidate_id"],
    )

    op.create_index(
        "ix_trader_position_snapshots_wallet",
        "trader_position_snapshots",
        ["wallet_address"],
    )

    op.create_index(
        "ix_trader_position_snapshots_asset",
        "trader_position_snapshots",
        ["asset"],
    )

    op.create_index(
        "ix_trader_position_snapshots_wallet_asset",
        "trader_position_snapshots",
        [
            "wallet_address",
            "asset",
        ],
    )


def downgrade() -> None:

    op.drop_index(
        "ix_trader_position_snapshots_wallet_asset",
        table_name="trader_position_snapshots",
    )

    op.drop_index(
        "ix_trader_position_snapshots_asset",
        table_name="trader_position_snapshots",
    )

    op.drop_index(
        "ix_trader_position_snapshots_wallet",
        table_name="trader_position_snapshots",
    )

    op.drop_index(
        "ix_trader_position_snapshots_candidate",
        table_name="trader_position_snapshots",
    )

    op.drop_table(
        "trader_position_snapshots"
    )
