"""Day-2 (Prompt 3) B5b: Day-2 alerts (Section 62).

SHADOW ONLY. ``shadow_alerts`` is append-only (trigger function owned by
0023). One row per alert occurrence; ``dedup_key`` is unique, so the same
occurrence (one decision, one reconciliation, one reserve state per capital
configuration, one health state per hour) is stored once however often it is
seen. The Shadow Lab groups occurrences by code (deduplicated incidents).

Revision ID: 0029_shadow_alerts
Revises: 0028_shadow_executor_ledger
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID

revision: str = "0029_shadow_alerts"
down_revision: str | None = "0028_shadow_executor_ledger"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SEVERITIES = ("CRITICAL", "HIGH", "WARNING", "INFO")


def upgrade() -> None:
    op.create_table(
        "shadow_alerts",
        sa.Column("alert_id", PGUUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("sequence", sa.BigInteger(), sa.Identity(always=True),
                  nullable=False, unique=True),
        sa.Column("owner_id", sa.String(50), nullable=False),
        sa.Column("alert_code", sa.Text(), nullable=False),
        sa.Column("severity", sa.Text(), nullable=False),
        sa.Column("dedup_key", sa.Text(), nullable=False, unique=True),
        sa.Column("subject", sa.Text(), nullable=True),
        sa.Column("detail", JSONB, nullable=False,
                  server_default=sa.text("'{}'::jsonb")),
        sa.Column("execution_mode", sa.Text(), nullable=False,
                  server_default="SHADOW"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("clock_timestamp()")),
        sa.CheckConstraint(
            "severity IN (" + ", ".join(f"'{s}'" for s in SEVERITIES) + ")",
            name="ck_shadow_alerts_severity",
        ),
        sa.CheckConstraint("execution_mode = 'SHADOW'",
                           name="ck_shadow_alerts_shadow_only"),
    )
    op.create_index("ix_shadow_alerts_owner_created", "shadow_alerts",
                    ["owner_id", "created_at"])
    op.execute("""
        CREATE TRIGGER shadow_alerts_append_only
        BEFORE UPDATE OR DELETE ON shadow_alerts
        FOR EACH ROW EXECUTE FUNCTION fomocopy_reject_mutation()
    """)
    op.execute("""
        CREATE TRIGGER shadow_alerts_no_truncate
        BEFORE TRUNCATE ON shadow_alerts
        FOR EACH STATEMENT EXECUTE FUNCTION fomocopy_reject_mutation()
    """)


def downgrade() -> None:
    op.drop_table("shadow_alerts")
