"""Prompt 4 lot 5a: Testnet mirror of Shadow fills.

``testnet_mirror_records`` holds one row per Shadow fill that the Testnet
mirror has looked at, whatever the outcome: the order it placed, or why it
placed none. A fill is looked at once (UNIQUE on the Execution Intent and on
the fill sequence), so a restart never sends a second order for one decision.
The order itself lives in ``execution_orders``, whose client order id is
derived from the same Execution Intent.

Revision ID: 0033_testnet_mirror
Revises: 0032_testnet_order_submission
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID

revision: str = "0033_testnet_mirror"
down_revision: str | None = "0032_testnet_order_submission"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OUTCOMES = ("SUBMITTED", "SKIPPED", "REFUSED", "FAILED")


def upgrade() -> None:
    op.create_table(
        "testnet_mirror_records",
        sa.Column("record_id", PGUUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("fill_sequence", sa.BigInteger(), nullable=False, unique=True),
        sa.Column("execution_intent_id", PGUUID(as_uuid=True), nullable=False,
                  unique=True),
        sa.Column("account_id", PGUUID(as_uuid=True),
                  sa.ForeignKey("testnet_accounts.account_id"), nullable=True),
        sa.Column("asset", sa.Text(), nullable=False),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("side", sa.Text(), nullable=False),
        sa.Column("shadow_size", sa.Numeric(38, 18), nullable=False),
        sa.Column("outcome", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("client_order_id", sa.Text(), nullable=True),
        sa.Column("order_status", sa.Text(), nullable=True),
        sa.Column("detail", JSONB, nullable=False,
                  server_default=sa.text("'{}'::jsonb")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.CheckConstraint(
            "outcome IN (" + ", ".join(repr(o) for o in OUTCOMES) + ")",
            name="ck_testnet_mirror_records_outcome"),
        sa.CheckConstraint(
            "action IN ('OPEN','INCREASE','REDUCE','FULL_CLOSE')",
            name="ck_testnet_mirror_records_action"),
        sa.CheckConstraint("side IN ('BUY','SELL')",
                           name="ck_testnet_mirror_records_side"),
        sa.CheckConstraint(
            "(outcome = 'SUBMITTED') = (client_order_id IS NOT NULL)",
            name="ck_testnet_mirror_records_order"),
        sa.CheckConstraint("outcome = 'SUBMITTED' OR reason IS NOT NULL",
                           name="ck_testnet_mirror_records_reason"),
    )
    op.create_index("ix_testnet_mirror_records_created_at",
                    "testnet_mirror_records", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_testnet_mirror_records_created_at",
                  table_name="testnet_mirror_records")
    op.drop_table("testnet_mirror_records")
