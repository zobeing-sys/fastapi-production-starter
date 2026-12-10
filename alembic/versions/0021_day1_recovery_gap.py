"""Day-1 recovery gap evidence on wallet_source_evidence.

When a position-worker observation finds a gap since the last persisted
checkpoint that forces a fill backfill, the worker records when the gap
started (the checkpoint) and when it was detected. The signal-state
evaluator turns a detection newer than its last evaluation into an outage,
so every gap-triggered recovery is audited as
outage -> RECONCILING -> RECOVERED -> LIVE, even when the gap is shorter
than the evaluator gap.

Revision ID: 0021_day1_recovery_gap
Revises: 0020_day1_reliability
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0021_day1_recovery_gap"
down_revision: str | None = "0020_day1_reliability"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "wallet_source_evidence",
        sa.Column("recovery_gap_started_at", sa.DateTime(timezone=True),
                  nullable=True),
    )
    op.add_column(
        "wallet_source_evidence",
        sa.Column("recovery_gap_detected_at", sa.DateTime(timezone=True),
                  nullable=True),
    )
    op.create_check_constraint(
        "ck_wallet_source_evidence_recovery_gap_order",
        "wallet_source_evidence",
        "recovery_gap_detected_at IS NULL OR recovery_gap_started_at IS NULL "
        "OR recovery_gap_started_at <= recovery_gap_detected_at",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_wallet_source_evidence_recovery_gap_order",
        "wallet_source_evidence",
        type_="check",
    )
    op.drop_column("wallet_source_evidence", "recovery_gap_detected_at")
    op.drop_column("wallet_source_evidence", "recovery_gap_started_at")
