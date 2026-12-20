"""Prompt 4 batch 2: Testnet Agent Wallet approval evidence.

Adds the last read-only verification of each Testnet Agent Wallet against
Hyperliquid Testnet (``userRole`` and ``extraAgents``): when it ran, what it
found and until when the exchange says the agent is valid. No private
material is stored.

Revision ID: 0031_testnet_agent_verification
Revises: 0030_testnet_foundations
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0031_testnet_agent_verification"
down_revision: str | None = "0030_testnet_foundations"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

VERIFICATIONS = (
    "APPROVED", "NOT_AN_AGENT", "WRONG_MASTER", "NOT_LISTED", "EXPIRED",
    "UNVERIFIED",
)


def upgrade() -> None:
    op.add_column("testnet_agent_wallets",
                  sa.Column("last_verified_at", sa.DateTime(timezone=True)))
    op.add_column("testnet_agent_wallets",
                  sa.Column("last_verification", sa.Text()))
    op.add_column("testnet_agent_wallets",
                  sa.Column("exchange_valid_until", sa.DateTime(timezone=True)))
    values = ", ".join(f"'{v}'" for v in VERIFICATIONS)
    op.create_check_constraint(
        "ck_testnet_agent_wallets_verification",
        "testnet_agent_wallets",
        f"last_verification IS NULL OR last_verification IN ({values})",
    )


def downgrade() -> None:
    op.drop_constraint("ck_testnet_agent_wallets_verification",
                       "testnet_agent_wallets", type_="check")
    op.drop_column("testnet_agent_wallets", "exchange_valid_until")
    op.drop_column("testnet_agent_wallets", "last_verification")
    op.drop_column("testnet_agent_wallets", "last_verified_at")
