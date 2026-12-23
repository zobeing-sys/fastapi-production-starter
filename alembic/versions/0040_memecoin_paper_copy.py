"""Memecoin paper copy: what a follower could really have traded. Simulated.

A trader's swap is followed, on paper, at the market price that could be
read on the chain when FomoCopy saw the swap, not at the trader's own price.
Nothing here is an order: FomoCopy still holds no Solana key.

- ``memecoin_paper_entries``: one per followed BUY seen in time, with the
  price the follower would have paid, or why it was not taken;
- ``memecoin_paper_exits``: the part of an entry closed when the trader
  sold, at the market price read when that sell was seen.

Revision ID: 0040_memecoin_paper_copy
Revises: 0039_owner_wallet_registration
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0040_memecoin_paper_copy"
down_revision: str | None = "0039_owner_wallet_registration"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

AMOUNT = sa.Numeric(38, 18)


def upgrade() -> None:
    op.create_table(
        "memecoin_paper_entries",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("owner_id", sa.Text(), nullable=False),
        sa.Column("wallet_address", sa.Text(), nullable=False),
        sa.Column("mint", sa.Text(), nullable=False),
        sa.Column("trader_signature", sa.Text(), nullable=False),
        sa.Column("trader_block_time", sa.DateTime(timezone=True),
                  nullable=False),
        sa.Column("trader_price", AMOUNT, nullable=False),
        sa.Column("trader_unit", sa.Text(), nullable=False),
        sa.Column("trader_tokens", AMOUNT, nullable=False),
        sa.Column("trader_tokens_left", AMOUNT, nullable=False),
        sa.Column("detected_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("detected_via", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("entry_price", AMOUNT),
        sa.Column("entry_unit", sa.Text()),
        sa.Column("entry_sol_usd", AMOUNT),
        sa.Column("entry_price_signature", sa.Text()),
        sa.Column("entry_price_time", sa.DateTime(timezone=True)),
        sa.Column("chase", AMOUNT),
        sa.Column("closed_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.UniqueConstraint("owner_id", "wallet_address", "trader_signature",
                            "mint", name="uq_memecoin_paper_entries_trade"),
        sa.CheckConstraint(
            "status IN ('OPEN', 'CLOSED', 'SKIPPED_CHASE', 'NO_PRICE')",
            name="ck_memecoin_paper_entries_status"),
        sa.CheckConstraint("detected_via IN ('STREAM', 'POLL')",
                           name="ck_memecoin_paper_entries_via"),
        sa.CheckConstraint("trader_unit IN ('SOL', 'USD') AND "
                           "(entry_unit IS NULL OR entry_unit IN ('SOL', 'USD'))",
                           name="ck_memecoin_paper_entries_unit"),
    )
    op.create_index("ix_memecoin_paper_entries_open", "memecoin_paper_entries",
                    ["owner_id", "wallet_address", "mint", "status"])
    op.create_table(
        "memecoin_paper_exits",
        sa.Column("entry_id", sa.BigInteger(),
                  sa.ForeignKey("memecoin_paper_entries.id",
                                ondelete="CASCADE"), nullable=False),
        sa.Column("trader_signature", sa.Text(), nullable=False),
        sa.Column("trader_block_time", sa.DateTime(timezone=True),
                  nullable=False),
        sa.Column("fraction", AMOUNT, nullable=False),
        sa.Column("detected_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("detected_via", sa.Text(), nullable=False),
        sa.Column("exit_price", AMOUNT),
        sa.Column("exit_unit", sa.Text()),
        sa.Column("exit_sol_usd", AMOUNT),
        sa.Column("exit_price_signature", sa.Text()),
        sa.Column("exit_price_time", sa.DateTime(timezone=True)),
        sa.PrimaryKeyConstraint("entry_id", "trader_signature"),
        sa.CheckConstraint("fraction > 0 AND fraction <= 1",
                           name="ck_memecoin_paper_exits_fraction"),
    )


def downgrade() -> None:
    op.drop_table("memecoin_paper_exits")
    op.drop_index("ix_memecoin_paper_entries_open",
                  table_name="memecoin_paper_entries")
    op.drop_table("memecoin_paper_entries")
