"""
Create FomoCopy V1 Trader Discovery tables.

Revision ID: 0005_trader_discovery
Revises: 0004_fomocopy_infrastructure

Tables:
- trader_candidates
- trader_metrics_snapshots
- trader_discovery_refreshes

No trading or order execution.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

from sqlalchemy.dialects import postgresql


revision: str = "0005_trader_discovery"

down_revision: str | None = (
    "0004_fomocopy_infrastructure"
)

branch_labels: str | Sequence[str] | None = None

depends_on: str | Sequence[str] | None = None


TS = sa.DateTime(timezone=True)

UUID = postgresql.UUID(as_uuid=True)

JSON = postgresql.JSONB()


def upgrade() -> None:

    # =====================================================
    # 1. TRADER CANDIDATES
    # =====================================================

    op.create_table(
        "trader_candidates",

        sa.Column(
            "id",
            UUID,
            primary_key=True,
            nullable=False,
        ),

        sa.Column(
            "wallet_address",
            sa.String(42),
            nullable=False,
        ),

        sa.Column(
            "source",
            sa.String(50),
            nullable=False,
            server_default="nansen",
        ),

        sa.Column(
            "display_label",
            sa.String(255),
            nullable=True,
        ),

        sa.Column(
            "first_seen_at",
            TS,
            nullable=False,
            server_default=sa.text("now()"),
        ),

        sa.Column(
            "last_seen_at",
            TS,
            nullable=False,
            server_default=sa.text("now()"),
        ),

        sa.Column(
            "created_at",
            TS,
            nullable=False,
            server_default=sa.text("now()"),
        ),

        sa.Column(
            "updated_at",
            TS,
            nullable=False,
            server_default=sa.text("now()"),
        ),

        sa.UniqueConstraint(
            "wallet_address",
            name="uq_trader_candidates_wallet_address",
        ),

        sa.CheckConstraint(
            "wallet_address ~ '^0x[0-9a-f]{40}$'",
            name="ck_trader_candidates_wallet_format",
        ),
    )

    # =====================================================
    # 2. TRADER METRICS SNAPSHOTS
    # =====================================================

    op.create_table(
        "trader_metrics_snapshots",

        sa.Column(
            "id",
            UUID,
            primary_key=True,
            nullable=False,
        ),

        sa.Column(
            "trader_candidate_id",
            UUID,
            sa.ForeignKey(
                "trader_candidates.id",
                ondelete="CASCADE",
            ),
            nullable=False,
        ),

        sa.Column(
            "source",
            sa.String(50),
            nullable=False,
            server_default="nansen",
        ),

        sa.Column(
            "total_pnl_usd",
            sa.Numeric(28, 8),
            nullable=True,
        ),

        sa.Column(
            "realized_pnl_usd",
            sa.Numeric(28, 8),
            nullable=True,
        ),

        sa.Column(
            "unrealized_pnl_usd",
            sa.Numeric(28, 8),
            nullable=True,
        ),

        sa.Column(
            "roi",
            sa.Numeric(28, 12),
            nullable=True,
        ),

        sa.Column(
            "volume_usd",
            sa.Numeric(28, 8),
            nullable=True,
        ),

        sa.Column(
            "total_trades",
            sa.Integer(),
            nullable=True,
        ),

        sa.Column(
            "account_value_usd",
            sa.Numeric(28, 8),
            nullable=True,
        ),

        sa.Column(
            "drawdown",
            sa.Numeric(28, 12),
            nullable=True,
        ),

        sa.Column(
            "top_positions",
            JSON,
            nullable=True,
        ),

        sa.Column(
            "metrics_status",
            sa.String(30),
            nullable=False,
            server_default="PENDING_DATA",
        ),

        sa.Column(
            "observed_at",
            TS,
            nullable=False,
            server_default=sa.text("now()"),
        ),

        sa.Column(
            "created_at",
            TS,
            nullable=False,
            server_default=sa.text("now()"),
        ),

        sa.CheckConstraint(
            "total_trades IS NULL OR total_trades >= 0",
            name="ck_trader_snapshots_trades",
        ),

        sa.CheckConstraint(
            "account_value_usd IS NULL "
            "OR account_value_usd >= 0",
            name="ck_trader_snapshots_account_value",
        ),
    )

    op.create_index(
        "ix_trader_metrics_snapshots_trader_candidate_id",
        "trader_metrics_snapshots",
        ["trader_candidate_id"],
    )

    # =====================================================
    # 3. TRADER DISCOVERY REFRESHES
    # =====================================================

    op.create_table(
        "trader_discovery_refreshes",

        sa.Column(
            "id",
            UUID,
            primary_key=True,
            nullable=False,
        ),

        sa.Column(
            "source",
            sa.String(50),
            nullable=False,
            server_default="nansen",
        ),

        sa.Column(
            "status",
            sa.String(30),
            nullable=False,
            server_default="PENDING",
        ),

        sa.Column(
            "records_received",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),

        sa.Column(
            "records_saved",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),

        sa.Column(
            "credits_used",
            sa.Integer(),
            nullable=True,
        ),

        sa.Column(
            "error_message",
            sa.Text(),
            nullable=True,
        ),

        sa.Column(
            "started_at",
            TS,
            nullable=True,
        ),

        sa.Column(
            "completed_at",
            TS,
            nullable=True,
        ),

        sa.Column(
            "created_at",
            TS,
            nullable=False,
            server_default=sa.text("now()"),
        ),

        sa.Column(
            "updated_at",
            TS,
            nullable=False,
            server_default=sa.text("now()"),
        ),

        sa.CheckConstraint(
            "status IN ("
            "'PENDING',"
            "'RUNNING',"
            "'SUCCESS',"
            "'FAILED',"
            "'SKIPPED_BUDGET',"
            "'SKIPPED_COOLDOWN'"
            ")",
            name="ck_trader_refresh_status",
        ),

        sa.CheckConstraint(
            "records_received >= 0",
            name="ck_trader_refresh_received",
        ),

        sa.CheckConstraint(
            "records_saved >= 0",
            name="ck_trader_refresh_saved",
        ),

        sa.CheckConstraint(
            "credits_used IS NULL OR credits_used >= 0",
            name="ck_trader_refresh_credits",
        ),
    )


def downgrade() -> None:

    # Drop child table before parent table.

    op.drop_table(
        "trader_discovery_refreshes"
    )

    op.drop_index(
        "ix_trader_metrics_snapshots_trader_candidate_id",
        table_name="trader_metrics_snapshots",
    )

    op.drop_table(
        "trader_metrics_snapshots"
    )

    op.drop_table(
        "trader_candidates"
    )
