"""Prompt 6 Section 22: register and verify the owner's withdrawal wallet.

- ``beneficiaries.custody``: SELF_CUSTODY (a wallet only the owner holds the
  key of) or EXCHANGE_ACCOUNT (a deposit address of an exchange account in
  the owner's own name, such as Binance);
- ``beneficiaries.label``: the owner's own name for it;
- at most one live (not DISABLED) destination per owner, type and network,
  so a wallet can never be changed silently: a new one disables the old one,
  on an owner-signed request only;
- the 6A route USDC Hyperliquid -> Arbitrum (native USDC) is registered
  UNVERIFIED. It becomes PRODUCTION_VALIDATED only after the 6A test, which
  is not built: nothing in this revision can move money.

Revision ID: 0039_owner_wallet_registration
Revises: 0038_memecoin_shadow
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0039_owner_wallet_registration"
down_revision: str | None = "0038_memecoin_shadow"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Native USDC issued by Circle on Arbitrum One, the asset Hyperliquid's
# bridge pays out.
ARBITRUM_USDC = "0xaf88d065e77c8cc2239327c5edb3a432268e5831"


def upgrade() -> None:
    op.add_column("beneficiaries", sa.Column("custody", sa.Text()))
    op.add_column("beneficiaries", sa.Column("label", sa.Text()))
    op.create_check_constraint(
        "ck_beneficiaries_custody", "beneficiaries",
        "custody IS NULL OR custody IN ('SELF_CUSTODY', 'EXCHANGE_ACCOUNT')")
    op.create_index(
        "uq_beneficiaries_one_live", "beneficiaries",
        ["owner_id", "destination_type", "network"], unique=True,
        postgresql_where=sa.text("state <> 'DISABLED'"))
    op.execute(sa.text("""
        INSERT INTO provider_routes (settlement_asset, token_identity,
            source_network, destination_network, destination_type,
            confirmation_requirement, state)
        SELECT 'USDC', :usdc, 'hyperliquid', 'arbitrum', 'OWNER_WALLET',
               'arbitrum_receipt_success', 'UNVERIFIED'
        WHERE NOT EXISTS (
            SELECT 1 FROM provider_routes
            WHERE settlement_asset = 'USDC' AND source_network = 'hyperliquid'
              AND destination_network = 'arbitrum'
              AND destination_type = 'OWNER_WALLET' AND provider IS NULL)
    """).bindparams(usdc=ARBITRUM_USDC))


def downgrade() -> None:
    op.execute(sa.text("""
        DELETE FROM provider_routes
        WHERE settlement_asset = 'USDC' AND source_network = 'hyperliquid'
          AND destination_network = 'arbitrum'
          AND destination_type = 'OWNER_WALLET' AND provider IS NULL
          AND state = 'UNVERIFIED'
          AND NOT EXISTS (SELECT 1 FROM withdrawals w
                          WHERE w.route_id = provider_routes.route_id)
    """))
    op.drop_index("uq_beneficiaries_one_live", table_name="beneficiaries")
    op.drop_constraint("ck_beneficiaries_custody", "beneficiaries")
    op.drop_column("beneficiaries", "label")
    op.drop_column("beneficiaries", "custody")
