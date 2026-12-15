"""Day-2 (Prompt 3) B2 decision pipeline columns on execution_intents.

SHADOW ONLY. Additive. The table stays append-only (triggers from 0024).

- decision_sequence: the order in which decisions were recorded. It pages the
  Opportunities endpoint and finds the newest projected position per trader
  and asset.
- decision_detail: the evidence, scores inputs and projected Shadow position
  before and after the decision. NULL on rows written before this revision.

Adding the identity column rewrites the table, which is empty in production.

Revision ID: 0026_shadow_decision_pipeline
Revises: 0025_shadow_api_foundations
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0026_shadow_decision_pipeline"
down_revision: str | None = "0025_shadow_api_foundations"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "execution_intents",
        sa.Column(
            "decision_sequence",
            sa.BigInteger(),
            sa.Identity(always=True),
            nullable=False,
        ),
    )
    op.create_unique_constraint(
        "uq_execution_intents_decision_sequence",
        "execution_intents",
        ["decision_sequence"],
    )
    op.add_column(
        "execution_intents", sa.Column("decision_detail", JSONB, nullable=True)
    )
    op.create_index(
        "ix_execution_intents_wallet_asset_sequence",
        "execution_intents",
        ["source_wallet", "asset", sa.text("decision_sequence DESC")],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_execution_intents_wallet_asset_sequence", table_name="execution_intents"
    )
    op.drop_column("execution_intents", "decision_detail")
    op.drop_column("execution_intents", "decision_sequence")
