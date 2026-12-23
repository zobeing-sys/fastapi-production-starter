"""Prompt 4 blockers B3 and B5: Testnet reconciliation and emergency controls.

- ``testnet_reconciliations``: one row per check of the Testnet account
  against FomoCopy's own order ledger (MATCH, MISMATCH or UNVERIFIED).
- ``testnet_risk_controls``: STOP NEW RISK per Testnet account.
- ``testnet_stopped_traders``: traders whose new entries are no longer copied
  on Testnet (CLOSE & STOP TRADER).

Revision ID: 0035_testnet_safety
Revises: 0034_auto_trader_selection
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID

revision: str = "0035_testnet_safety"
down_revision: str | None = "0034_auto_trader_selection"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "testnet_reconciliations",
        sa.Column("reconciliation_id", PGUUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("account_id", PGUUID(as_uuid=True),
                  sa.ForeignKey("testnet_accounts.account_id"), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("detail", JSONB, nullable=False,
                  server_default=sa.text("'{}'::jsonb")),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status IN ('MATCH','MISMATCH','UNVERIFIED')",
                           name="ck_testnet_reconciliations_status"),
    )
    op.create_index("ix_testnet_reconciliations_account_checked",
                    "testnet_reconciliations", ["account_id", "checked_at"])
    op.create_table(
        "testnet_risk_controls",
        sa.Column("account_id", PGUUID(as_uuid=True),
                  sa.ForeignKey("testnet_accounts.account_id"),
                  primary_key=True),
        sa.Column("stop_new_risk", sa.Boolean(), nullable=False,
                  server_default=sa.false()),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("actor", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
    )
    op.create_table(
        "testnet_stopped_traders",
        sa.Column("account_id", PGUUID(as_uuid=True),
                  sa.ForeignKey("testnet_accounts.account_id"),
                  primary_key=True),
        sa.Column("wallet_address", sa.Text(), primary_key=True),
        sa.Column("actor", sa.Text(), nullable=False),
        sa.Column("stopped_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.CheckConstraint("wallet_address ~ '^0x[0-9a-f]{40}$'",
                           name="ck_testnet_stopped_traders_wallet"),
    )


def downgrade() -> None:
    op.drop_table("testnet_stopped_traders")
    op.drop_table("testnet_risk_controls")
    op.drop_index("ix_testnet_reconciliations_account_checked",
                  table_name="testnet_reconciliations")
    op.drop_table("testnet_reconciliations")
