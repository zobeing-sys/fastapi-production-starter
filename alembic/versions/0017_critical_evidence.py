"""Persist Day-1 critical evidence: per-wallet source state, reconciliation,
clock health and asset-risk producer checks.

Revision ID: 0017_critical_evidence
Revises: 0016_watchlist_consent

Additive only. No existing row is modified, and no evidence is seeded:
until a producer writes real measurements, Global Health keeps reporting
these items as UNVERIFIED / NOT_AVAILABLE.

OBSERVATION ONLY. NO TRADING.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0017_critical_evidence"
down_revision: str | None = "0016_watchlist_consent"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)
JSONB = postgresql.JSONB()
TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "wallet_source_evidence",
        sa.Column("wallet_address", sa.String(42), primary_key=True),
        sa.Column(
            "trader_candidate_id",
            UUID,
            sa.ForeignKey("trader_candidates.id", ondelete="SET NULL"),
            nullable=True,
        ),
        # Source-state evidence. last_success_at is the local time of the
        # last validated public snapshot; last_source_time is the time
        # Hyperliquid itself reported for that snapshot.
        sa.Column("last_attempt_at", TS, nullable=True),
        sa.Column("last_success_at", TS, nullable=True),
        sa.Column("last_source_time", TS, nullable=True),
        sa.Column("last_persisted_at", TS, nullable=True),
        sa.Column("last_failure_at", TS, nullable=True),
        sa.Column("last_failure_reason", sa.Text(), nullable=True),
        sa.Column(
            "consecutive_failures", sa.Integer(), nullable=False,
            server_default="0",
        ),
        sa.Column("last_observation_status", sa.Text(), nullable=True),
        sa.Column("last_state_hash", sa.String(64), nullable=True),
        # Reconciliation evidence.
        sa.Column(
            "reconciliation_status", sa.Text(), nullable=False,
            server_default="UNVERIFIED",
        ),
        sa.Column("reconciliation_method", sa.Text(), nullable=True),
        sa.Column("reconciliation_checked_at", TS, nullable=True),
        sa.Column("last_reconciled_at", TS, nullable=True),
        sa.Column("mismatch_detected_at", TS, nullable=True),
        sa.Column(
            "reconciliation_detail", JSONB, nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "updated_at", TS, nullable=False, server_default=sa.text("now()")
        ),
        sa.CheckConstraint(
            "wallet_address = lower(wallet_address)",
            name="ck_wallet_source_evidence_wallet_lower",
        ),
        sa.CheckConstraint(
            "consecutive_failures >= 0",
            name="ck_wallet_source_evidence_failures",
        ),
        sa.CheckConstraint(
            "last_failure_reason IS NULL OR length(last_failure_reason) <= 500",
            name="ck_wallet_source_evidence_reason_length",
        ),
        sa.CheckConstraint(
            "reconciliation_status IN "
            "('UNVERIFIED','VERIFIED','UNAVAILABLE','MISMATCH')",
            name="ck_wallet_source_evidence_reconciliation_status",
        ),
        sa.CheckConstraint(
            "reconciliation_status <> 'MISMATCH' "
            "OR mismatch_detected_at IS NOT NULL",
            name="ck_wallet_source_evidence_mismatch_at",
        ),
    )

    op.create_table(
        "critical_evidence_checks",
        sa.Column("evidence_key", sa.Text(), primary_key=True),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("producer", sa.Text(), nullable=False),
        sa.Column("checked_at", TS, nullable=False),
        sa.Column("last_success_at", TS, nullable=True),
        sa.Column(
            "measurement", JSONB, nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "updated_at", TS, nullable=False, server_default=sa.text("now()")
        ),
        sa.CheckConstraint(
            "evidence_key IN ('clock','asset_risk')",
            name="ck_critical_evidence_checks_key",
        ),
        sa.CheckConstraint(
            "status IN ('VERIFIED','WARNING','CRITICAL','UNAVAILABLE','AVAILABLE')",
            name="ck_critical_evidence_checks_status",
        ),
    )


def downgrade() -> None:
    op.drop_table("critical_evidence_checks")
    op.drop_table("wallet_source_evidence")
