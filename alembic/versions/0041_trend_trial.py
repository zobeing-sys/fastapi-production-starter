"""Trend trial: daily signals, alerts and the owner's one-click orders.

The owner decided on 2026-12-25 to try the daily trend strategy with real
money on BTC and ETH (25 USD each, 1x), each order sent only when the owner
clicks. These tables hold the signals, the alerts, every order sent (written
before it is sent) and the single owner enrolment.

Revision ID: 0041_trend_trial
Revises: 0040_memecoin_paper_copy
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0041_trend_trial"
down_revision: str | None = "0040_memecoin_paper_copy"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

AMOUNT = sa.Numeric(38, 18)
NOW = sa.text("now()")


def upgrade() -> None:
    op.create_table(
        "trend_trial_settings",
        sa.Column("id", sa.SmallInteger(), primary_key=True),
        sa.Column("owner_id", sa.Text(), nullable=False),
        sa.Column("account_address", sa.Text(), nullable=False),
        sa.Column("paused", sa.Boolean(), nullable=False,
                  server_default=sa.false()),
        sa.Column("paused_reason", sa.Text()),
        sa.Column("busy_until", sa.DateTime(timezone=True)),
        sa.Column("enrolled_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=NOW),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=NOW),
        sa.CheckConstraint("id = 1", name="ck_trend_trial_settings_single"),
        sa.CheckConstraint("account_address ~ '^0x[0-9a-f]{40}$'",
                           name="ck_trend_trial_settings_address"),
    )
    op.create_table(
        "trend_trial_signals",
        sa.Column("signal_day", sa.Date(), nullable=False),
        sa.Column("coin", sa.Text(), nullable=False),
        sa.Column("side", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=NOW),
        sa.PrimaryKeyConstraint("signal_day", "coin"),
        sa.CheckConstraint("coin IN ('BTC', 'ETH')",
                           name="ck_trend_trial_signals_coin"),
        sa.CheckConstraint("side IN ('LONG', 'SHORT')",
                           name="ck_trend_trial_signals_side"),
    )
    op.create_table(
        "trend_trial_alerts",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("coin", sa.Text(), nullable=False),
        sa.Column("target_side", sa.Text(), nullable=False),
        sa.Column("previous_side", sa.Text()),
        sa.Column("signal_day", sa.Date(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("result", JSONB()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=NOW),
        sa.Column("decided_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("coin IN ('BTC', 'ETH')",
                           name="ck_trend_trial_alerts_coin"),
        sa.CheckConstraint(
            "status IN ('PENDING', 'EXECUTING', 'EXECUTED', 'FAILED', "
            "'DISMISSED', 'SUPERSEDED')", name="ck_trend_trial_alerts_status"),
    )
    op.create_index("ux_trend_trial_alerts_one_pending", "trend_trial_alerts",
                    ["coin"], unique=True,
                    postgresql_where=sa.text("status = 'PENDING'"))
    op.create_table(
        "trend_trial_orders",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("alert_id", sa.BigInteger(),
                  sa.ForeignKey("trend_trial_alerts.id")),
        sa.Column("purpose", sa.Text(), nullable=False),
        sa.Column("coin", sa.Text(), nullable=False),
        sa.Column("is_buy", sa.Boolean()),
        sa.Column("size", AMOUNT),
        sa.Column("limit_price", AMOUNT),
        sa.Column("cloid", sa.Text(), unique=True),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("filled_size", AMOUNT),
        sa.Column("avg_price", AMOUNT),
        sa.Column("error", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=NOW),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=NOW),
        sa.CheckConstraint("coin IN ('BTC', 'ETH')",
                           name="ck_trend_trial_orders_coin"),
        sa.CheckConstraint(
            "purpose IN ('CLOSE', 'OPEN', 'LEVERAGE', 'EMERGENCY_CLOSE')",
            name="ck_trend_trial_orders_purpose"),
        sa.CheckConstraint(
            "status IN ('SENDING', 'FILLED', 'PARTIAL', 'REJECTED', 'UNKNOWN', "
            "'OK')", name="ck_trend_trial_orders_status"),
        sa.CheckConstraint("size IS NULL OR size * limit_price <= 27 "
                           "OR purpose IN ('CLOSE', 'EMERGENCY_CLOSE')",
                           name="ck_trend_trial_orders_notional_cap"),
    )


def downgrade() -> None:
    op.drop_table("trend_trial_orders")
    op.drop_index("ux_trend_trial_alerts_one_pending",
                  table_name="trend_trial_alerts")
    op.drop_table("trend_trial_alerts")
    op.drop_table("trend_trial_signals")
    op.drop_table("trend_trial_settings")
