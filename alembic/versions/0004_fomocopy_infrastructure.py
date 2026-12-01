"""Create FomoCopy Day-1 infrastructure tables.

Revision ID: 0004_fomocopy_infrastructure
Revises: 0003_create_tasks
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


revision: str = "0004_fomocopy_infrastructure"
down_revision: str | None = "0003_create_tasks"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


TS = sa.DateTime(timezone=True)
JSON = postgresql.JSONB()

STATES = (
    "'NOT_CONFIGURED','CONNECTING','CONNECTED',"
    "'DEGRADED','UNAVAILABLE','FAILED'"
)


def upgrade() -> None:

    # 1. SYSTEM CONNECTIONS

    op.create_table(
        "system_connections",

        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("service", sa.Text(), nullable=False, unique=True),

        sa.Column(
            "state",
            sa.Text(),
            nullable=False,
            server_default="NOT_CONFIGURED",
        ),

        sa.Column("endpoint", sa.Text()),
        sa.Column("last_checked_at", TS),
        sa.Column("last_connected_at", TS),
        sa.Column("last_error", sa.Text()),

        sa.Column(
            "updated_at",
            TS,
            nullable=False,
            server_default=sa.text("now()"),
        ),

        sa.CheckConstraint(
            f"state IN ({STATES})",
            name="ck_connections_state",
        ),

        sa.CheckConstraint(
            "state <> 'CONNECTED' OR last_connected_at IS NOT NULL",
            name="ck_connections_connected_at",
        ),

        sa.CheckConstraint(
            "state NOT IN ('DEGRADED','UNAVAILABLE','FAILED') "
            "OR last_error IS NOT NULL",
            name="ck_connections_error",
        ),

        sa.CheckConstraint(
            "last_error IS NULL OR length(last_error) <= 500",
            name="ck_connections_error_length",
        ),

        sa.CheckConstraint(
            "id IN ("
            "'backend','postgres','nansen',"
            "'hyperliquid_info','hyperliquid_websocket'"
            ")",
            name="ck_connections_id",
        ),
    )

    # 2. SERVICE HEALTH

    op.create_table(
        "service_health",

        sa.Column(
            "id",
            sa.BigInteger(),
            sa.Identity(),
            primary_key=True,
        ),

        sa.Column(
            "service",
            sa.Text(),
            sa.ForeignKey("system_connections.id"),
            nullable=False,
        ),

        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("latency_ms", sa.Integer()),

        sa.Column(
            "detail",
            JSON,
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),

        sa.Column(
            "checked_at",
            TS,
            nullable=False,
            server_default=sa.text("now()"),
        ),

        sa.CheckConstraint(
            f"state IN ({STATES})",
            name="ck_service_health_state",
        ),

        sa.CheckConstraint(
            "latency_ms IS NULL OR latency_ms >= 0",
            name="ck_service_health_latency",
        ),
    )

    op.create_index(
        "ix_service_health_service_checked",
        "service_health",
        ["service", sa.text("checked_at DESC")],
    )

    # 3. INFRASTRUCTURE EVENTS

    op.create_table(
        "infrastructure_events",

        sa.Column(
            "id",
            sa.BigInteger(),
            sa.Identity(),
            primary_key=True,
        ),

        sa.Column("event_type", sa.Text(), nullable=False),
        sa.Column("severity", sa.Text(), nullable=False),
        sa.Column("service", sa.Text()),
        sa.Column("message", sa.Text(), nullable=False),

        sa.Column(
            "detail",
            JSON,
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),

        sa.Column(
            "occurred_at",
            TS,
            nullable=False,
            server_default=sa.text("now()"),
        ),

        sa.CheckConstraint(
            "severity IN ('info','warning','error','critical')",
            name="ck_infra_severity",
        ),

        sa.CheckConstraint(
            "length(message) BETWEEN 1 AND 500",
            name="ck_infra_message",
        ),
    )

    op.create_index(
        "ix_infra_occurred",
        "infrastructure_events",
        [sa.text("occurred_at DESC")],
    )

    op.create_index(
        "ix_infra_severity_occurred",
        "infrastructure_events",
        ["severity", sa.text("occurred_at DESC")],
    )

    # 4. AUDIT EVENTS

    op.create_table(
        "audit_events",

        sa.Column(
            "id",
            sa.BigInteger(),
            sa.Identity(),
            primary_key=True,
        ),

        sa.Column("actor_type", sa.Text(), nullable=False),
        sa.Column("actor_id", sa.Text()),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("target", sa.Text()),
        sa.Column("before_state", JSON),
        sa.Column("after_state", JSON),

        sa.Column(
            "occurred_at",
            TS,
            nullable=False,
            server_default=sa.text("now()"),
        ),

        sa.CheckConstraint(
            "actor_type IN ('service','system','user')",
            name="ck_audit_actor_type",
        ),

        sa.CheckConstraint(
            "actor_type <> 'user' OR actor_id IS NOT NULL",
            name="ck_audit_user_actor",
        ),
    )

    op.create_index(
        "ix_audit_occurred",
        "audit_events",
        [sa.text("occurred_at DESC")],
    )

    op.create_index(
        "ix_audit_target_occurred",
        "audit_events",
        ["target", sa.text("occurred_at DESC")],
    )

    # 5. WORKER REGISTRY

    op.create_table(
        "worker_registry",

        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("instance_id", sa.Text(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("heartbeat_at", TS),

        sa.Column(
            "started_at",
            TS,
            nullable=False,
            server_default=sa.text("now()"),
        ),

        sa.Column(
            "metadata",
            JSON,
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),

        sa.CheckConstraint(
            "state IN ("
            "'STARTING','ACTIVE','STANDBY','STOPPED','FAILED'"
            ")",
            name="ck_worker_state",
        ),

        sa.CheckConstraint(
            "state <> 'ACTIVE' OR heartbeat_at IS NOT NULL",
            name="ck_worker_heartbeat",
        ),

        sa.CheckConstraint(
            "state <> 'ACTIVE' OR role IN ('market_data','health')",
            name="ck_worker_day1_role",
        ),
    )

    op.create_index(
        "worker_registry_single_active",
        "worker_registry",
        ["role"],
        unique=True,
        postgresql_where=sa.text("state = 'ACTIVE'"),
    )

    # 6. RUNTIME CONFIGURATION METADATA

    op.create_table(
        "runtime_configuration_metadata",

        sa.Column("key", sa.Text(), primary_key=True),
        sa.Column("value", JSON, nullable=False),
        sa.Column("description", sa.Text()),

        sa.Column(
            "updated_at",
            TS,
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )

    # INITIAL CONNECTION STATES

    connections = sa.table(
        "system_connections",
        sa.column("id", sa.Text()),
        sa.column("service", sa.Text()),
        sa.column("state", sa.Text()),
    )

    op.bulk_insert(
        connections,
        [
            {
                "id": "backend",
                "service": "External Backend",
                "state": "NOT_CONFIGURED",
            },
            {
                "id": "postgres",
                "service": "PostgreSQL",
                "state": "NOT_CONFIGURED",
            },
            {
                "id": "nansen",
                "service": "Nansen",
                "state": "NOT_CONFIGURED",
            },
            {
                "id": "hyperliquid_info",
                "service": "Hyperliquid Info",
                "state": "NOT_CONFIGURED",
            },
            {
                "id": "hyperliquid_websocket",
                "service": "Hyperliquid WebSocket",
                "state": "NOT_CONFIGURED",
            },
        ],
    )


def downgrade() -> None:

    op.drop_table("runtime_configuration_metadata")

    op.drop_index(
        "worker_registry_single_active",
        table_name="worker_registry",
    )
    op.drop_table("worker_registry")

    op.drop_index(
        "ix_audit_target_occurred",
        table_name="audit_events",
    )
    op.drop_index(
        "ix_audit_occurred",
        table_name="audit_events",
    )
    op.drop_table("audit_events")

    op.drop_index(
        "ix_infra_severity_occurred",
        table_name="infrastructure_events",
    )
    op.drop_index(
        "ix_infra_occurred",
        table_name="infrastructure_events",
    )
    op.drop_table("infrastructure_events")

    op.drop_index(
        "ix_service_health_service_checked",
        table_name="service_health",
    )
    op.drop_table("service_health")

    op.drop_table("system_connections")
