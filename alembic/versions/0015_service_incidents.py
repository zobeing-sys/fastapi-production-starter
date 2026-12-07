"""Add durable incident identity and lifecycle without altering existing evidence.

Revision ID: 0015_service_incidents
Revises: 0014_position_worker_watchdog
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0015_service_incidents"
down_revision: str | None = "0014_position_worker_watchdog"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UUID = postgresql.UUID(as_uuid=True)
JSONB = postgresql.JSONB()
TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    op.create_table(
        "service_incidents",
        sa.Column("incident_id", UUID, primary_key=True, nullable=False),
        sa.Column("incident_key", sa.Text(), nullable=False),
        sa.Column("service", sa.Text(), sa.ForeignKey("system_connections.id"), nullable=False),
        sa.Column("incident_type", sa.Text(), nullable=False),
        sa.Column("severity", sa.Text(), nullable=False),
        sa.Column("lifecycle_status", sa.Text(), nullable=False),
        sa.Column("first_detected_at", TS, nullable=False),
        sa.Column("last_observed_at", TS, nullable=False),
        sa.Column("occurrence_count", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("resolved_at", TS, nullable=True),
        sa.Column("evidence", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("created_at", TS, nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", TS, nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint("severity IN ('INFO','WARNING','CRITICAL')", name="ck_service_incidents_severity"),
        sa.CheckConstraint("lifecycle_status IN ('OPEN','ACKNOWLEDGED','RESOLVED','REQUIRES_REVIEW')", name="ck_service_incidents_lifecycle"),
        sa.CheckConstraint("occurrence_count >= 1", name="ck_service_incidents_occurrences"),
        sa.CheckConstraint("(lifecycle_status = 'RESOLVED') = (resolved_at IS NOT NULL)", name="ck_service_incidents_resolved_at"),
    )
    op.create_index(
        "uq_service_incidents_one_unresolved_key",
        "service_incidents",
        ["incident_key"],
        unique=True,
        postgresql_where=sa.text("lifecycle_status IN ('OPEN','ACKNOWLEDGED','REQUIRES_REVIEW')"),
    )
    op.create_index("ix_service_incidents_service_status", "service_incidents", ["service", "lifecycle_status"])
    op.create_index("ix_service_incidents_detected", "service_incidents", [sa.text("first_detected_at DESC")])
    op.execute(sa.text("""
        ALTER TABLE system_connections DROP CONSTRAINT ck_connections_state;
        ALTER TABLE system_connections ADD CONSTRAINT ck_connections_state
        CHECK (state IN ('NOT_CONFIGURED','CONNECTING','CONNECTED','DEGRADED','UNAVAILABLE','FAILED'));
    """))
    # Existing constraints already enumerate valid service ids; position_worker was
    # added in 0014. Global Health is represented in audit evidence, not a connection.


def downgrade() -> None:
    op.drop_index("ix_service_incidents_detected", table_name="service_incidents")
    op.drop_index("ix_service_incidents_service_status", table_name="service_incidents")
    op.drop_index("uq_service_incidents_one_unresolved_key", table_name="service_incidents")
    op.drop_table("service_incidents")
