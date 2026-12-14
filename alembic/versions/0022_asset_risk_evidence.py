"""Asset Risk evidence snapshots (read-only Hyperliquid market evidence).

One row per producer evaluation of one asset: the risk policy version, the
evidence source, the provider source time, when it was collected, when it
expires, the aggregate outcome and every critical check with its measured
inputs. Rows are append-only history; certification and the per-asset risk
gate read the latest row and refuse it once expired or produced under a
different policy version.

Revision ID: 0022_asset_risk_evidence
Revises: 0021_day1_recovery_gap
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID

revision: str = "0022_asset_risk_evidence"
down_revision: str | None = "0021_day1_recovery_gap"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "asset_risk_evidence_snapshots",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column(
            "asset_registry_id",
            PGUUID(as_uuid=True),
            sa.ForeignKey("asset_registry.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("policy_version", sa.Text(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("source_time", TS, nullable=True),
        sa.Column("collected_at", TS, nullable=False),
        sa.Column("expires_at", TS, nullable=False),
        sa.Column("outcome", sa.Text(), nullable=False),
        sa.Column("checks", JSONB, nullable=False),
        sa.Column("created_at", TS, nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint(
            "outcome IN ('PASS','FAIL_SOFT','FAIL_HARD','UNAVAILABLE')",
            name="ck_asset_risk_evidence_snapshots_outcome",
        ),
        sa.CheckConstraint(
            "expires_at > collected_at",
            name="ck_asset_risk_evidence_snapshots_expiry",
        ),
    )
    op.create_index(
        "ix_asset_risk_evidence_snapshots_asset_collected",
        "asset_risk_evidence_snapshots",
        ["asset_registry_id", sa.text("collected_at DESC")],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_asset_risk_evidence_snapshots_asset_collected",
        table_name="asset_risk_evidence_snapshots",
    )
    op.drop_table("asset_risk_evidence_snapshots")
