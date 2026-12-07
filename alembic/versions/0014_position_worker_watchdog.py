"""Allow the position worker and passive watchdog to publish durable evidence.

Revision ID: 0014_position_worker_watchdog
Revises: 0013_position_recovery
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0014_position_worker_watchdog"
down_revision: str | None = "0013_position_recovery"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint("ck_worker_day1_role", "worker_registry", type_="check")
    op.create_check_constraint(
        "ck_worker_day1_role",
        "worker_registry",
        "state <> 'ACTIVE' OR role IN ('market_data','health','position_monitor')",
    )
    op.drop_constraint("ck_connections_id", "system_connections", type_="check")
    op.create_check_constraint(
        "ck_connections_id",
        "system_connections",
        "id IN ('backend','postgres','nansen','hyperliquid_info','hyperliquid_websocket','position_worker')",
    )
    op.execute(sa.text("""
        INSERT INTO system_connections (id, service, state)
        VALUES ('position_worker', 'Position Monitor Worker', 'NOT_CONFIGURED')
        ON CONFLICT (id) DO NOTHING
    """))


def downgrade() -> None:
    op.execute(sa.text("DELETE FROM service_health WHERE service = 'position_worker'"))
    op.execute(sa.text("DELETE FROM system_connections WHERE id = 'position_worker'"))
    op.drop_constraint("ck_connections_id", "system_connections", type_="check")
    op.create_check_constraint(
        "ck_connections_id",
        "system_connections",
        "id IN ('backend','postgres','nansen','hyperliquid_info','hyperliquid_websocket')",
    )
    op.drop_constraint("ck_worker_day1_role", "worker_registry", type_="check")
    op.create_check_constraint(
        "ck_worker_day1_role",
        "worker_registry",
        "state <> 'ACTIVE' OR role IN ('market_data','health')",
    )
    op.execute(sa.text("DELETE FROM worker_registry WHERE id = 'position-monitor-primary'"))
