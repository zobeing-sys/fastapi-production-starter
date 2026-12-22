"""Lot 6: automatic trader selection (owner-approved, Shadow only).

- ``auto_selection_consents``: append-only grant / revoke events. The latest
  event per owner is the current state. No event: automatic selection is off.
- ``trader_selection_evaluations``: one row per evaluation of a candidate
  against the validated selection rule (docs/specs/TRADER_SELECTION_RULE.md),
  with the measured values, the verdict and every failed filter. A value that
  could not be measured stays NULL and its filter fails.
- ``auto_selection_members``: the traders that automatic selection placed in
  Shadow for an owner, and their lifecycle (SELECTED, WINDING_DOWN while a
  Shadow position is still open, RETIRED). Only these rows are ever changed by
  automatic selection: the owner's own follows and monitoring stay theirs.

Revision ID: 0034_auto_trader_selection
Revises: 0033_testnet_mirror
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID

revision: str = "0034_auto_trader_selection"
down_revision: str | None = "0033_testnet_mirror"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TS = sa.DateTime(timezone=True)


def _id(name: str) -> sa.Column:
    return sa.Column(name, PGUUID(as_uuid=True), primary_key=True,
                     server_default=sa.text("gen_random_uuid()"))


def upgrade() -> None:
    op.create_table(
        "auto_selection_consents",
        _id("consent_event_id"),
        sa.Column("sequence", sa.BigInteger(), sa.Identity(), nullable=False,
                  unique=True),
        sa.Column("owner_id", sa.String(128), nullable=False),
        sa.Column("granted", sa.Boolean(), nullable=False),
        sa.Column("actor", sa.Text(), nullable=False),
        sa.Column("recorded_at", TS, nullable=False,
                  server_default=sa.text("now()")),
    )
    op.create_index("ix_auto_selection_consents_owner",
                    "auto_selection_consents", ["owner_id", "sequence"])

    op.create_table(
        "trader_selection_evaluations",
        _id("evaluation_id"),
        sa.Column("trader_candidate_id", PGUUID(as_uuid=True),
                  sa.ForeignKey("trader_candidates.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("wallet_address", sa.String(42), nullable=False),
        sa.Column("policy_version", sa.Text(), nullable=False),
        sa.Column("evaluated_at", TS, nullable=False),
        sa.Column("history_days", sa.Integer(), nullable=True),
        sa.Column("pnl_30d_usd", sa.Numeric(38, 8), nullable=True),
        sa.Column("pnl_90d_usd", sa.Numeric(38, 8), nullable=True),
        sa.Column("return_90d_pct", sa.Numeric(20, 6), nullable=True),
        sa.Column("max_drawdown_pct", sa.Numeric(20, 6), nullable=True),
        sa.Column("top_trade_share_pct", sa.Numeric(20, 6), nullable=True),
        sa.Column("fills_per_day", sa.Numeric(20, 6), nullable=True),
        sa.Column("verdict", sa.Text(), nullable=False),
        sa.Column("fail_reasons", ARRAY(sa.Text()), nullable=False,
                  server_default=sa.text("'{}'::text[]")),
        sa.Column("score", sa.Numeric(20, 6), nullable=True),
        sa.Column("detail", JSONB, nullable=False,
                  server_default=sa.text("'{}'::jsonb")),
        sa.CheckConstraint("verdict IN ('PASS','FAIL')",
                           name="ck_trader_selection_evaluations_verdict"),
        sa.CheckConstraint(
            "(verdict = 'PASS') = (cardinality(fail_reasons) = 0)",
            name="ck_trader_selection_evaluations_reasons"),
        sa.CheckConstraint("verdict = 'FAIL' OR score IS NOT NULL",
                           name="ck_trader_selection_evaluations_score"),
    )
    op.create_index("ix_trader_selection_evaluations_candidate",
                    "trader_selection_evaluations",
                    ["trader_candidate_id", "evaluated_at"])

    op.create_table(
        "auto_selection_members",
        _id("member_id"),
        sa.Column("owner_id", sa.String(128), nullable=False),
        sa.Column("trader_candidate_id", PGUUID(as_uuid=True),
                  sa.ForeignKey("trader_candidates.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("wallet_address", sa.String(42), nullable=False),
        sa.Column("origin", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("evaluation_id", PGUUID(as_uuid=True),
                  sa.ForeignKey("trader_selection_evaluations.evaluation_id"),
                  nullable=False),
        sa.Column("selected_at", TS, nullable=False),
        sa.Column("winding_down_at", TS, nullable=True),
        sa.Column("retired_at", TS, nullable=True),
        sa.Column("retire_reason", sa.Text(), nullable=True),
        sa.CheckConstraint("origin IN ('AUTO','OWNER_FOLLOW')",
                           name="ck_auto_selection_members_origin"),
        sa.CheckConstraint(
            "status IN ('SELECTED','WINDING_DOWN','RETIRED')",
            name="ck_auto_selection_members_status"),
        sa.CheckConstraint(
            "(status = 'RETIRED') = (retired_at IS NOT NULL)",
            name="ck_auto_selection_members_retired"),
        sa.CheckConstraint(
            "status = 'SELECTED' OR retire_reason IS NOT NULL",
            name="ck_auto_selection_members_reason"),
    )
    op.create_index(
        "uq_auto_selection_members_live", "auto_selection_members",
        ["owner_id", "trader_candidate_id"], unique=True,
        postgresql_where=sa.text("status <> 'RETIRED'"))


def downgrade() -> None:
    op.drop_index("uq_auto_selection_members_live",
                  table_name="auto_selection_members")
    op.drop_table("auto_selection_members")
    op.drop_index("ix_trader_selection_evaluations_candidate",
                  table_name="trader_selection_evaluations")
    op.drop_table("trader_selection_evaluations")
    op.drop_index("ix_auto_selection_consents_owner",
                  table_name="auto_selection_consents")
    op.drop_table("auto_selection_consents")
