"""Day-1 final compliance: HIGH incident severity, feed-specific freshness
and per-category asset risk coverage.

Revision ID: 0018_day1_final_compliance
Revises: 0017_critical_evidence

Additive except for the incident severity constraint, which is widened to
INFO / WARNING / HIGH / CRITICAL. No evidence is seeded: until producers
write real measurements, Global Health keeps reporting these items as
unverified.

OBSERVATION ONLY. NO TRADING.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0018_day1_final_compliance"
down_revision: str | None = "0017_critical_evidence"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)
JSONB = postgresql.JSONB()
TS = sa.DateTime(timezone=True)

CATEGORY_STATUSES = "'VERIFIED','NOT_CONFIGURED','NOT_AVAILABLE','FAILED'"


def upgrade() -> None:
    op.drop_constraint(
        "ck_service_incidents_severity", "service_incidents", type_="check"
    )
    op.create_check_constraint(
        "ck_service_incidents_severity",
        "service_incidents",
        "severity IN ('INFO','WARNING','HIGH','CRITICAL')",
    )

    op.create_table(
        "market_feed_freshness",
        sa.Column("feed_key", sa.Text(), primary_key=True),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("channel", sa.Text(), nullable=False),
        sa.Column("producer", sa.Text(), nullable=False),
        sa.Column("socket_state", sa.Text(), nullable=True),
        sa.Column("last_message_at", TS, nullable=True),
        sa.Column(
            "message_count", sa.BigInteger(), nullable=False, server_default="0"
        ),
        sa.Column("last_published_at", TS, nullable=False),
        sa.Column(
            "updated_at", TS, nullable=False, server_default=sa.text("now()")
        ),
        sa.CheckConstraint(
            "message_count >= 0", name="ck_market_feed_freshness_count"
        ),
    )

    op.create_table(
        "asset_risk_category_coverage",
        sa.Column(
            "asset_registry_id",
            UUID,
            sa.ForeignKey("asset_registry.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("risk_category", sa.Text(), primary_key=True),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("source", sa.Text(), nullable=True),
        sa.Column("source_reference", sa.Text(), nullable=True),
        sa.Column("verified_at", TS, nullable=True),
        sa.Column("expires_at", TS, nullable=True),
        sa.Column("recorded_by", sa.Text(), nullable=False),
        sa.Column(
            "detail", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")
        ),
        sa.Column(
            "updated_at", TS, nullable=False, server_default=sa.text("now()")
        ),
        sa.CheckConstraint(
            f"status IN ({CATEGORY_STATUSES})",
            name="ck_asset_risk_category_coverage_status",
        ),
        sa.CheckConstraint(
            "status <> 'VERIFIED' OR (verified_at IS NOT NULL "
            "AND expires_at IS NOT NULL AND source IS NOT NULL "
            "AND expires_at > verified_at)",
            name="ck_asset_risk_category_coverage_verified",
        ),
    )
    op.create_index(
        "ix_asset_risk_category_coverage_category",
        "asset_risk_category_coverage",
        ["risk_category", "status"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_asset_risk_category_coverage_category",
        table_name="asset_risk_category_coverage",
    )
    op.drop_table("asset_risk_category_coverage")
    op.drop_table("market_feed_freshness")
    # Fail safe: HIGH incidents become CRITICAL rather than disappearing.
    op.execute(sa.text(
        "UPDATE service_incidents SET severity = 'CRITICAL' "
        "WHERE severity = 'HIGH'"
    ))
    op.drop_constraint(
        "ck_service_incidents_severity", "service_incidents", type_="check"
    )
    op.create_check_constraint(
        "ck_service_incidents_severity",
        "service_incidents",
        "severity IN ('INFO','WARNING','CRITICAL')",
    )
