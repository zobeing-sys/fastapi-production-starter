"""Memecoin rug check: one verdict per paper entry. Simulated, read-only.

Revision ID: 0042_memecoin_rug_check
Revises: 0041_trend_trial
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0042_memecoin_rug_check"
down_revision: str | None = "0041_trend_trial"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "memecoin_entry_checks",
        sa.Column("entry_id", sa.BigInteger(),
                  sa.ForeignKey("memecoin_paper_entries.id",
                                ondelete="CASCADE"), primary_key=True),
        sa.Column("verdict", sa.Text(), nullable=False),
        sa.Column("reasons", sa.Text(), nullable=False),
        sa.Column("top10_share", sa.Numeric(38, 18)),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("verdict IN ('PASS', 'BLOCK', 'UNKNOWN')",
                           name="ck_memecoin_entry_checks_verdict"),
    )


def downgrade() -> None:
    op.drop_table("memecoin_entry_checks")
