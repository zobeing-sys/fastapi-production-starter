"""Memecoin Shadow module: Solana spot trades of followed wallets.

Observation only. FomoCopy holds no Solana key and sends no Solana
transaction; these tables record public on-chain swaps and nothing else.

- ``memecoin_wallets``: Solana wallets the owner follows (Fomo, pump.fun or
  added by hand), with the newest signature already read;
- ``memecoin_trades``: one row per (signature, wallet, token) swap read from
  the chain, quote side in SOL and/or USDC.

Revision ID: 0038_memecoin_shadow
Revises: 0037_mainnet_foundation
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0038_memecoin_shadow"
down_revision: str | None = "0037_mainnet_foundation"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

BASE58 = "~ '^[1-9A-HJ-NP-Za-km-z]{32,44}$'"


def upgrade() -> None:
    op.create_table(
        "memecoin_wallets",
        sa.Column("owner_id", sa.Text(), nullable=False),
        sa.Column("wallet_address", sa.Text(), nullable=False),
        sa.Column("label", sa.Text()),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False,
                  server_default=sa.text("true")),
        sa.Column("last_signature", sa.Text()),
        sa.Column("last_read_at", sa.DateTime(timezone=True)),
        sa.Column("last_error", sa.Text()),
        sa.Column("actor", sa.Text(), nullable=False),
        sa.Column("added_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.PrimaryKeyConstraint("owner_id", "wallet_address"),
        sa.CheckConstraint(f"wallet_address {BASE58}",
                           name="ck_memecoin_wallets_address"),
        sa.CheckConstraint("source IN ('FOMO', 'PUMPFUN', 'MANUAL')",
                           name="ck_memecoin_wallets_source"),
    )
    op.create_table(
        "memecoin_trades",
        sa.Column("signature", sa.Text(), nullable=False),
        sa.Column("wallet_address", sa.Text(), nullable=False),
        sa.Column("mint", sa.Text(), nullable=False),
        sa.Column("side", sa.Text(), nullable=False),
        sa.Column("token_amount", sa.Numeric(38, 18), nullable=False),
        sa.Column("sol_amount", sa.Numeric(38, 18), nullable=False),
        sa.Column("usdc_amount", sa.Numeric(38, 18), nullable=False),
        sa.Column("fee_sol", sa.Numeric(38, 18), nullable=False),
        sa.Column("slot", sa.BigInteger(), nullable=False),
        sa.Column("block_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("sol_usd", sa.Numeric(38, 18)),
        sa.Column("sol_usd_source", sa.Text()),
        sa.Column("captured_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.PrimaryKeyConstraint("signature", "wallet_address", "mint"),
        sa.CheckConstraint("side IN ('BUY', 'SELL')",
                           name="ck_memecoin_trades_side"),
        sa.CheckConstraint("token_amount > 0 AND sol_amount >= 0 "
                           "AND usdc_amount >= 0 AND fee_sol >= 0",
                           name="ck_memecoin_trades_amounts"),
    )
    op.create_index("ix_memecoin_trades_wallet_time", "memecoin_trades",
                    ["wallet_address", "block_time"])


def downgrade() -> None:
    op.drop_index("ix_memecoin_trades_wallet_time",
                  table_name="memecoin_trades")
    op.drop_table("memecoin_trades")
    op.drop_table("memecoin_wallets")
