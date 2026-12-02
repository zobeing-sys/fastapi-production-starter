"""
Create FomoCopy trader position monitor states table.

Revision ID: 0010_trader_position_monitor_states
Revises: 0009_trader_position_snapshots

Persists whether a trader baseline has already
been initialized, including when the first observed
position set is empty.

MONITOR STATE != EVENT
MONITOR STATE != COPY
MONITOR STATE != ORDER
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op
from sqlalchemy.dialects import postgresql


revision: str = "0010_trader_position_monitor_states"

down_revision: str | None = (
    "0009_trader_position_snapshots"
)

branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


TS = sa.DateTime(timezone=True)
UUID = postgresql.UUID(as_uuid=True)


def upgrade() -> None:

    op.create_table(
        "trader_position_monitor_states",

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
            "baseline_initialized",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),

        sa.Column(
            "last_observed_at",
            TS,
            nullable=True,
        ),

        sa.Column(
            "last_source_event_at",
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
            "trader_candidate_id",
            name=(
                "uq_trader_position_monitor_states_"
                "candidate"
            ),
        ),
    )

    op.create_index(
        "ix_trader_position_monitor_states_candidate",
        "trader_position_monitor_states",
        ["trader_candidate_id"],
    )

    op.create_index(
        "ix_trader_position_monitor_states_wallet",
        "trader_position_monitor_states",
        ["wallet_address"],
    )


def downgrade() -> None:

    op.drop_index(
        "ix_trader_position_monitor_states_wallet",
        table_name="trader_position_monitor_states",
    )

    op.drop_index(
        "ix_trader_position_monitor_states_candidate",
        table_name="trader_position_monitor_states",
    )

    op.drop_table(
        "trader_position_monitor_states"
    )
