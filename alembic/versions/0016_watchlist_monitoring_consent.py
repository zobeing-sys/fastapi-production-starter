"""Add explicit watchlist monitoring consent.

Revision ID: 0016_watchlist_monitoring_consent
Revises: 0015_service_incidents
"""

from alembic import op
import sqlalchemy as sa


revision = "0016_watchlist_monitoring_consent"
down_revision = "0015_service_incidents"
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
