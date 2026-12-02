"""
Create FomoCopy trader position events table.

Revision ID: 0008_trader_position_events
Revises: 0007_follow_owner_identity

Stores observed position lifecycle evidence only.

OBSERVATION != COPY
OBSERVATION != ORDER
OBSERVATION != TRADING AUTHORIZATION
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op
from sqlalchemy.dialects import postgresql


revision: str = "0008_trader_position_events"

down_revision: str | None = (
    "0007_follow_owner_identity"
)

branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


TS = sa.DateTime(timezone=True)
UUID = postgresql.UUID(as_uuid=True)
JSON = postgresql.JSONB()


def upgrade() -> None:

    op.create_table(
        "trader_position_events",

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
            "event_type",
            sa.String(20),
            nullable=False,
        ),

        sa.Column(
            "previous_side",
            sa.String(10),
            nullable=True,
        ),

        sa.Column(
            "current_side",
            sa.String(10),
            nullable=True,
        ),

        sa.Column(
            "previous_size",
            sa.Numeric(36, 18),
            nullable=True,
        ),

        sa.Column(
            "current_size",
            sa.Numeric(36, 18),
            nullable=True,
        ),

        sa.Column(
            "previous_entry_price",
            sa.Numeric(36, 18),
            nullable=True,
        ),

        sa.Column(
            "current_entry_price",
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
            "deduplication_key",
            sa.String(255),
            nullable=False,
        ),

        sa.Column(
            "raw_evidence",
            JSON,
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),

        sa.Column(
            "created_at",
            TS,
            nullable=False,
            server_default=sa.text("now()"),
        ),

        sa.CheckConstraint(
            "event_type IN ("
            "'OPEN',"
            "'INCREASE',"
            "'REDUCE',"
            "'FULL_CLOSE',"
            "'REVERSAL'"
            ")",
            name="ck_trader_position_events_type",
        ),

        sa.CheckConstraint(
            "previous_side IS NULL "
            "OR previous_side IN ('LONG','SHORT')",
            name="ck_trader_position_events_previous_side",
        ),

        sa.CheckConstraint(
            "current_side IS NULL "
            "OR current_side IN ('LONG','SHORT')",
            name="ck_trader_position_events_current_side",
        ),

        sa.CheckConstraint(
            "previous_size IS NULL "
            "OR previous_size >= 0",
            name="ck_trader_position_events_previous_size",
        ),

        sa.CheckConstraint(
            "current_size IS NULL "
            "OR current_size >= 0",
            name="ck_trader_position_events_current_size",
        ),

        sa.UniqueConstraint(
            "deduplication_key",
            name=(
                "uq_trader_position_events_"
                "deduplication_key"
            ),
        ),
    )

    op.create_index(
        "ix_trader_position_events_candidate",
        "trader_position_events",
        ["trader_candidate_id"],
    )

    op.create_index(
        "ix_trader_position_events_wallet",
        "trader_position_events",
        ["wallet_address"],
    )

    op.create_index(
        "ix_trader_position_events_asset",
        "trader_position_events",
        ["asset"],
    )

    op.create_index(
        "ix_trader_position_events_type",
        "trader_position_events",
        ["event_type"],
    )

    op.create_index(
        "ix_trader_position_events_wallet_observed",
        "trader_position_events",
        [
            "wallet_address",
            sa.text("observed_at DESC"),
        ],
    )


def downgrade() -> None:

    op.drop_index(
        "ix_trader_position_events_wallet_observed",
        table_name="trader_position_events",
    )

    op.drop_index(
        "ix_trader_position_events_type",
        table_name="trader_position_events",
    )

    op.drop_index(
        "ix_trader_position_events_asset",
        table_name="trader_position_events",
    )

    op.drop_index(
        "ix_trader_position_events_wallet",
        table_name="trader_position_events",
    )

    op.drop_index(
        "ix_trader_position_events_candidate",
        table_name="trader_position_events",
    )

    op.drop_table(
        "trader_position_events"
    )
