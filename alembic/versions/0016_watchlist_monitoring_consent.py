"""Add explicit watchlist monitoring consent.

Revision ID: 0016_watchlist_consent
Revises: 0015_service_incidents

The revision ID must fit alembic_version.version_num (VARCHAR(32)).

Existing watchlist rows are NOT granted consent: monitoring_authorized
defaults to FALSE, so legacy ACTIVE rows stop being observed until the
owner explicitly authorizes monitoring again. No data is deleted.

FOLLOW != MONITORING. MONITORING != TRADING.
"""

import sqlalchemy as sa
from alembic import op

revision: str = "0016_watchlist_consent"
down_revision: str | None = "0015_service_incidents"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "trader_watchlist",
        sa.Column(
            "monitoring_authorized",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )

    op.add_column(
        "trader_watchlist",
        sa.Column(
            "consent_granted_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
    )

    op.add_column(
        "trader_watchlist",
        sa.Column(
            "consent_revoked_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
    )

    op.create_check_constraint(
        "ck_watchlist_monitoring_consent",
        "trader_watchlist",
        """
        monitoring_authorized = FALSE
        OR (
            consent_granted_at IS NOT NULL
            AND consent_revoked_at IS NULL
        )
        """,
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_watchlist_monitoring_consent",
        "trader_watchlist",
        type_="check",
    )

    op.drop_column(
        "trader_watchlist",
        "consent_revoked_at",
    )

    op.drop_column(
        "trader_watchlist",
        "consent_granted_at",
    )

    op.drop_column(
        "trader_watchlist",
        "monitoring_authorized",
    )
