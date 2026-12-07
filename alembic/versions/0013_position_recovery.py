"""Persist restart-safe position checkpoints and backfill audit records.

Revision ID: 0013_position_recovery
Revises: 0012_trader_watchlist
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0013_position_recovery"
down_revision: str | None = "0012_trader_watchlist"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)
TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.add_column("trader_position_monitor_states", sa.Column("last_confirmed_event_identity", sa.String(255), nullable=True))
    op.add_column("trader_position_monitor_states", sa.Column("last_confirmed_fill_at", TS, nullable=True))
    op.add_column("trader_position_monitor_states", sa.Column("last_snapshot_at", TS, nullable=True))
    op.add_column("trader_position_monitor_states", sa.Column("state_version", sa.Integer(), nullable=False, server_default="1"))
    op.add_column("trader_position_monitor_states", sa.Column("state_hash", sa.String(64), nullable=True))
    op.add_column("trader_position_monitor_states", sa.Column("processing_status", sa.String(24), nullable=False, server_default="READY"))
    op.add_column("trader_position_monitor_states", sa.Column("last_reconciliation_at", TS, nullable=True))
    op.create_check_constraint(
        "ck_position_monitor_processing_status",
        "trader_position_monitor_states",
        "processing_status IN ('READY','RECOVERING','RECOVERED','RECONCILIATION_FAILED','OBSERVED')",
    )
    op.create_table(
        "trader_position_backfills",
        sa.Column("id", UUID, primary_key=True, nullable=False),
        sa.Column("trader_candidate_id", UUID, sa.ForeignKey("trader_candidates.id", ondelete="CASCADE"), nullable=False),
        sa.Column("source_wallet", sa.String(42), nullable=False),
        sa.Column("run_key", sa.String(64), nullable=False),
        sa.Column("checkpoint_from", TS, nullable=True),
        sa.Column("checkpoint_to", TS, nullable=False),
        sa.Column("recovered_events", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("duplicates_ignored", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("reconciliation_result", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("completion_status", sa.String(24), nullable=False, server_default="PENDING"),
        sa.Column("created_at", TS, nullable=False, server_default=sa.text("now()")),
        sa.Column("completed_at", TS, nullable=True),
        sa.UniqueConstraint("trader_candidate_id", "run_key", name="uq_position_backfill_candidate_run"),
    )
    op.create_index("ix_trader_position_backfills_candidate", "trader_position_backfills", ["trader_candidate_id"])
    op.create_index("ix_trader_position_backfills_wallet", "trader_position_backfills", ["source_wallet"])


def downgrade() -> None:
    op.drop_index("ix_trader_position_backfills_wallet", table_name="trader_position_backfills")
    op.drop_index("ix_trader_position_backfills_candidate", table_name="trader_position_backfills")
    op.drop_table("trader_position_backfills")
    op.drop_constraint("ck_position_monitor_processing_status", "trader_position_monitor_states", type_="check")
    op.drop_column("trader_position_monitor_states", "last_reconciliation_at")
    op.drop_column("trader_position_monitor_states", "processing_status")
    op.drop_column("trader_position_monitor_states", "state_hash")
    op.drop_column("trader_position_monitor_states", "state_version")
    op.drop_column("trader_position_monitor_states", "last_snapshot_at")
    op.drop_column("trader_position_monitor_states", "last_confirmed_fill_at")
    op.drop_column("trader_position_monitor_states", "last_confirmed_event_identity")
