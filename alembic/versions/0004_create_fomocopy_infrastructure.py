"""Create FomoCopy infrastructure tables.

Revision ID: 0004_create_fomocopy_infrastructure
Revises: 0003_create_tasks

Adds the FomoCopy 2A-F2 persistence foundation.
No trading functionality or secret storage is introduced.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision: str = "0004_create_fomocopy_infrastructure"
down_revision: str | None = "0003_create_tasks"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "system_connections",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("service_name", sa.String(length=100), nullable=False),
        sa.Column("provider", sa.String(length=100), nullable=False),
        sa.Column("environment", sa.String(length=50), nullable=False),
        sa.Column(
            "configuration_state",
            sa.String(length=50),
            nullable=False,
        ),
        sa.Column(
            "connection_state",
            sa.String(length=50),
            nullable=False,
        ),
        sa.Column(
            "last_checked_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
        sa.Column(
            "last_success_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
        sa.Column(
            "metadata",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("service_name"),
    )
    op.create_index(
        "ix_system_connections_service_name",
        "system_connections",
        ["service_name"],
        unique=True,
    )

    op.create_table(
        "service_health",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("service_name", sa.String(length=100), nullable=False),
        sa.Column("status", sa.String(length=50), nullable=False),
        sa.Column("check_name", sa.String(length=100), nullable=False),
        sa.Column(
            "details",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "checked_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_service_health_service_name",
        "service_health",
        ["service_name"],
        unique=False,
    )
    op.create_index(
        "ix_service_health_status",
        "service_health",
        ["status"],
        unique=False,
    )
    op.create_index(
        "ix_service_health_checked_at",
        "service_health",
        ["checked_at"],
        unique=False,
    )

    op.create_table(
        "infrastructure_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("event_type", sa.String(length=100), nullable=False),
        sa.Column("severity", sa.String(length=30), nullable=False),
        sa.Column("source", sa.String(length=100), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column(
            "details",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "occurred_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_infrastructure_events_event_type",
        "infrastructure_events",
        ["event_type"],
        unique=False,
    )
    op.create_index(
        "ix_infrastructure_events_severity",
        "infrastructure_events",
        ["severity"],
        unique=False,
    )
    op.create_index(
        "ix_infrastructure_events_source",
        "infrastructure_events",
        ["source"],
        unique=False,
    )
    op.create_index(
        "ix_infrastructure_events_occurred_at",
        "infrastructure_events",
        ["occurred_at"],
        unique=False,
    )

    op.create_table(
        "audit_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("actor_type", sa.String(length=50), nullable=False),
        sa.Column("actor_id", sa.String(length=200), nullable=True),
        sa.Column("action", sa.String(length=100), nullable=False),
        sa.Column("resource_type", sa.String(length=100), nullable=False),
        sa.Column("resource_id", sa.String(length=200), nullable=True),
        sa.Column("outcome", sa.String(length=50), nullable=False),
        sa.Column("correlation_id", sa.String(length=200), nullable=True),
        sa.Column(
            "metadata",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_audit_events_actor_type",
        "audit_events",
        ["actor_type"],
        unique=False,
    )
    op.create_index(
        "ix_audit_events_actor_id",
        "audit_events",
        ["actor_id"],
        unique=False,
    )
    op.create_index(
        "ix_audit_events_action",
        "audit_events",
        ["action"],
        unique=False,
    )
    op.create_index(
        "ix_audit_events_resource_type",
        "audit_events",
        ["resource_type"],
        unique=False,
    )
    op.create_index(
        "ix_audit_events_resource_id",
        "audit_events",
        ["resource_id"],
        unique=False,
    )
    op.create_index(
        "ix_audit_events_outcome",
        "audit_events",
        ["outcome"],
        unique=False,
    )
    op.create_index(
        "ix_audit_events_correlation_id",
        "audit_events",
        ["correlation_id"],
        unique=False,
    )
    op.create_index(
        "ix_audit_events_created_at",
        "audit_events",
        ["created_at"],
        unique=False,
    )

    op.create_table(
        "worker_registry",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("worker_name", sa.String(length=100), nullable=False),
        sa.Column("worker_type", sa.String(length=50), nullable=False),
        sa.Column("status", sa.String(length=50), nullable=False),
        sa.Column("instance_id", sa.String(length=200), nullable=True),
        sa.Column("version", sa.String(length=50), nullable=True),
        sa.Column(
            "capabilities",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "last_heartbeat_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("worker_name"),
    )
    op.create_index(
        "ix_worker_registry_worker_name",
        "worker_registry",
        ["worker_name"],
        unique=True,
    )
    op.create_index(
        "ix_worker_registry_worker_type",
        "worker_registry",
        ["worker_type"],
        unique=False,
    )
    op.create_index(
        "ix_worker_registry_status",
        "worker_registry",
        ["status"],
        unique=False,
    )
    op.create_index(
        "ix_worker_registry_last_heartbeat_at",
        "worker_registry",
        ["last_heartbeat_at"],
        unique=False,
    )

    op.create_table(
        "runtime_configuration_metadata",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "configuration_key",
            sa.String(length=150),
            nullable=False,
        ),
        sa.Column("value_type", sa.String(length=50), nullable=False),
        sa.Column("source", sa.String(length=100), nullable=False),
        sa.Column("state", sa.String(length=50), nullable=False),
        sa.Column("description", sa.String(length=500), nullable=True),
        sa.Column(
            "is_secret",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "is_required",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "last_validated_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("configuration_key"),
    )
    op.create_index(
        "ix_runtime_configuration_metadata_configuration_key",
        "runtime_configuration_metadata",
        ["configuration_key"],
        unique=True,
    )
    op.create_index(
        "ix_runtime_configuration_metadata_state",
        "runtime_configuration_metadata",
        ["state"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        "ix_runtime_configuration_metadata_state",
        table_name="runtime_configuration_metadata",
    )
    op.drop_index(
        "ix_runtime_configuration_metadata_configuration_key",
        table_name="runtime_configuration_metadata",
    )
    op.drop_table("runtime_configuration_metadata")

    op.drop_index(
        "ix_worker_registry_last_heartbeat_at",
        table_name="worker_registry",
    )
    op.drop_index(
        "ix_worker_registry_status",
        table_name="worker_registry",
    )
    op.drop_index(
        "ix_worker_registry_worker_type",
        table_name="worker_registry",
    )
    op.drop_index(
        "ix_worker_registry_worker_name",
        table_name="worker_registry",
    )
    op.drop_table("worker_registry")

    op.drop_index(
        "ix_audit_events_created_at",
        table_name="audit_events",
    )
    op.drop_index(
        "ix_audit_events_correlation_id",
        table_name="audit_events",
    )
    op.drop_index(
        "ix_audit_events_outcome",
        table_name="audit_events",
    )
    op.drop_index(
        "ix_audit_events_resource_id",
        table_name="audit_events",
    )
    op.drop_index(
        "ix_audit_events_resource_type",
        table_name="audit_events",
    )
    op.drop_index(
        "ix_audit_events_action",
        table_name="audit_events",
    )
    op.drop_index(
        "ix_audit_events_actor_id",
        table_name="audit_events",
    )
    op.drop_index(
        "ix_audit_events_actor_type",
        table_name="audit_events",
    )
    op.drop_table("audit_events")

    op.drop_index(
        "ix_infrastructure_events_occurred_at",
        table_name="infrastructure_events",
    )
    op.drop_index(
        "ix_infrastructure_events_source",
        table_name="infrastructure_events",
    )
    op.drop_index(
        "ix_infrastructure_events_severity",
        table_name="infrastructure_events",
    )
    op.drop_index(
        "ix_infrastructure_events_event_type",
        table_name="infrastructure_events",
    )
    op.drop_table("infrastructure_events")

    op.drop_index(
        "ix_service_health_checked_at",
        table_name="service_health",
    )
    op.drop_index(
        "ix_service_health_status",
        table_name="service_health",
    )
    op.drop_index(
        "ix_service_health_service_name",
        table_name="service_health",
    )
    op.drop_table("service_health")

    op.drop_index(
        "ix_system_connections_service_name",
        table_name="system_connections",
    )
    op.drop_table("system_connections")
