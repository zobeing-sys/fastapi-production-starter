"""Prompt 4 batch 3: Testnet order submission evidence.

Adds to ``execution_orders`` what a signed Testnet submission leaves behind:
the nonce, the signer (Agent Wallet) public address, the action hash that was
signed, when it was submitted, the exchange order id and a short parsed
exchange answer. The signature and the key are never stored.

A SUBMITTED order must carry that evidence: the submitter writes it in the
same statement that marks the order SUBMITTED.

Revision ID: 0032_testnet_order_submission
Revises: 0031_testnet_agent_verification
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0032_testnet_order_submission"
down_revision: str | None = "0031_testnet_agent_verification"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

def upgrade() -> None:
    op.add_column("execution_orders", sa.Column("nonce", sa.BigInteger()))
    op.add_column("execution_orders", sa.Column("signer_address", sa.Text()))
    op.add_column("execution_orders", sa.Column("action_hash", sa.Text()))
    op.add_column("execution_orders",
                  sa.Column("submitted_at", sa.DateTime(timezone=True)))
    op.add_column("execution_orders", sa.Column("exchange_oid", sa.BigInteger()))
    op.add_column("execution_orders", sa.Column("exchange_detail", JSONB))
    op.create_check_constraint(
        "ck_execution_orders_signer_address",
        "execution_orders",
        "signer_address IS NULL OR signer_address ~ '^0x[0-9a-f]{40}$'",
    )
    op.create_check_constraint(
        "ck_execution_orders_action_hash",
        "execution_orders",
        "action_hash IS NULL OR action_hash ~ '^0x[0-9a-f]{64}$'",
    )
    op.create_check_constraint(
        "ck_execution_orders_submission_evidence",
        "execution_orders",
        "status <> 'SUBMITTED' OR (nonce IS NOT NULL AND "
        "signer_address IS NOT NULL AND action_hash IS NOT NULL AND "
        "submitted_at IS NOT NULL)",
    )


def downgrade() -> None:
    for name in ("ck_execution_orders_submission_evidence",
                 "ck_execution_orders_action_hash",
                 "ck_execution_orders_signer_address"):
        op.drop_constraint(name, "execution_orders", type_="check")
    for column in ("exchange_detail", "exchange_oid", "submitted_at",
                   "action_hash", "signer_address", "nonce"):
        op.drop_column("execution_orders", column)
