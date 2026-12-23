"""Prompt 5 foundation: Mainnet activation records, locked to DISABLED.

Nothing in this revision can trade on Mainnet. It records what Prompt 5
needs before any real money, every value starting at its safe default:

- ``mainnet_activation``: the Section 3 state per owner. A CHECK constraint
  allows only MAINNET_DISABLED and MAINNET_STOPPED: any other state needs a
  new migration, i.e. the owner's explicit approval after the Prompt 4
  re-audit is GO. The runtime role cannot drop the constraint;
- ``mainnet_activation_events``: every requested transition, refused or not;
- ``mainnet_prerequisites``: the Section 0 verdict of the independent
  Prompt 4 audit, NO_GO until recorded otherwise (one row);
- ``jurisdiction_assessments``: Section 17. No row means UNRESOLVED;
- ``mainnet_trader_authorizations``: Section 25 (FOLLOW is not enough);
- ``mainnet_asset_authorizations``: Section 26-27. BTC, ETH and SOL are
  seeded as candidates, all SHADOW_ONLY.

Revision ID: 0037_mainnet_foundation
Revises: 0036_withdrawal_foundation
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0037_mainnet_foundation"
down_revision: str | None = "0036_withdrawal_foundation"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

STATES = ("MAINNET_DISABLED", "MAINNET_INFRASTRUCTURE_READY",
          "AWAITING_USER_FUNDING", "MAINNET_FUNDED",
          "AWAITING_LIVE_AUTHORIZATION", "MAINNET_LIVE_AUTHORIZED",
          "MAINNET_NEW_RISK_PAUSED", "MAINNET_SAFE_MODE", "MAINNET_STOPPED")
LOCKED_STATES = ("MAINNET_DISABLED", "MAINNET_STOPPED")
VERDICTS = ("NO_GO", "CONDITIONAL_GO", "GO")
JURISDICTION = ("UNRESOLVED", "ELIGIBLE", "INELIGIBLE")
TRADER_STATES = ("LIVE_ELIGIBLE", "LIVE_AUTHORIZED", "REVOKED")
ASSET_STATES = ("SHADOW_ONLY", "LIVE_AUTHORIZED")


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN (" + ", ".join(repr(v) for v in values) + ")"


def _at(name: str = "created_at") -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=False,
                     server_default=sa.text("now()"))


def upgrade() -> None:
    op.create_table(
        "mainnet_activation",
        sa.Column("owner_id", sa.Text(), primary_key=True),
        sa.Column("state", sa.Text(), nullable=False,
                  server_default="MAINNET_DISABLED"),
        sa.Column("reason", sa.Text()),
        _at("updated_at"),
        sa.CheckConstraint(_in("state", STATES),
                           name="ck_mainnet_activation_state"),
        sa.CheckConstraint(_in("state", LOCKED_STATES),
                           name="ck_mainnet_activation_locked"),
    )
    op.create_table(
        "mainnet_activation_events",
        sa.Column("event_id", sa.BigInteger(), primary_key=True,
                  autoincrement=True),
        sa.Column("owner_id", sa.Text(), nullable=False),
        sa.Column("from_state", sa.Text(), nullable=False),
        sa.Column("to_state", sa.Text(), nullable=False),
        sa.Column("applied", sa.Boolean(), nullable=False),
        sa.Column("blockers", JSONB, nullable=False,
                  server_default=sa.text("'[]'::jsonb")),
        sa.Column("actor", sa.Text(), nullable=False),
        _at(),
    )
    op.create_table(
        "mainnet_prerequisites",
        sa.Column("id", sa.SmallInteger(), primary_key=True),
        sa.Column("prompt4_verdict", sa.Text(), nullable=False,
                  server_default="NO_GO"),
        sa.Column("audit_reference", sa.Text()),
        _at("updated_at"),
        sa.CheckConstraint("id = 1", name="ck_mainnet_prerequisites_single"),
        sa.CheckConstraint(_in("prompt4_verdict", VERDICTS),
                           name="ck_mainnet_prerequisites_verdict"),
    )
    op.execute("INSERT INTO mainnet_prerequisites (id, audit_reference) VALUES "
               "(1, 'docs/reports/prompt4-testnet-readiness-2026-12-22.md')")
    op.create_table(
        "jurisdiction_assessments",
        sa.Column("assessment_id", sa.BigInteger(), primary_key=True,
                  autoincrement=True),
        sa.Column("owner_id", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("basis", sa.Text(), nullable=False),
        sa.Column("actor", sa.Text(), nullable=False),
        _at("assessed_at"),
        sa.CheckConstraint(_in("status", JURISDICTION),
                           name="ck_jurisdiction_assessments_status"),
    )
    op.create_table(
        "mainnet_trader_authorizations",
        sa.Column("owner_id", sa.Text(), nullable=False),
        sa.Column("wallet_address", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("actor", sa.Text(), nullable=False),
        _at("updated_at"),
        sa.PrimaryKeyConstraint("owner_id", "wallet_address"),
        sa.CheckConstraint(_in("status", TRADER_STATES),
                           name="ck_mainnet_trader_authorizations_status"),
        sa.CheckConstraint("wallet_address ~ '^0x[0-9a-f]{40}$'",
                           name="ck_mainnet_trader_authorizations_wallet"),
    )
    op.create_table(
        "mainnet_asset_authorizations",
        sa.Column("asset", sa.Text(), primary_key=True),
        sa.Column("status", sa.Text(), nullable=False,
                  server_default="SHADOW_ONLY"),
        sa.Column("initial_candidate", sa.Boolean(), nullable=False,
                  server_default=sa.text("false")),
        sa.Column("actor", sa.Text()),
        _at("updated_at"),
        sa.CheckConstraint(_in("status", ASSET_STATES),
                           name="ck_mainnet_asset_authorizations_status"),
    )
    op.execute("INSERT INTO mainnet_asset_authorizations (asset, "
               "initial_candidate) VALUES ('BTC', true), ('ETH', true), "
               "('SOL', true)")


def downgrade() -> None:
    for table in ("mainnet_asset_authorizations",
                  "mainnet_trader_authorizations", "jurisdiction_assessments",
                  "mainnet_prerequisites", "mainnet_activation_events",
                  "mainnet_activation"):
        op.drop_table(table)
