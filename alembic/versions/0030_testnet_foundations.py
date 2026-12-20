"""Prompt 4 batch 1: Testnet execution foundations (no order path).

Sections 5, 7, 9, 10, 12, 13, 14, 15 and 16. These tables hold execution
state for the TESTNET environment only:

- ``execution_environments``: SHADOW / TESTNET / MAINNET. A CHECK constraint
  makes MAINNET execution impossible to enable. TESTNET starts disabled:
  batch 1 adds no order submission path.
- ``testnet_accounts`` and ``testnet_agent_wallets``: public addresses only.
  The master address is the account identity; the agent address only signs.
  An agent address can never be registered twice (no reuse after
  deregistration, expiry or pruning). No private material is stored.
- ``execution_nonces``: per-signer nonce state, TESTNET only.
- ``execution_locks``: durable lock per financial intent.
- ``financial_worker_leases``: one authoritative financial worker per account.
- ``execution_orders``: stable client order identity per Execution Intent and
  the ORDER_STATUS_UNKNOWN lifecycle.

Revision ID: 0030_testnet_foundations
Revises: 0029_shadow_alerts
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID

revision: str = "0030_testnet_foundations"
down_revision: str | None = "0029_shadow_alerts"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ADDRESS_CHECK = "~ '^0x[0-9a-f]{40}$'"
AGENT_STATUSES = ("PENDING", "ACTIVE", "DEREGISTERED", "EXPIRED", "PRUNED")
ORDER_STATUSES = (
    "PREPARED",
    "SUBMITTED",
    "ORDER_STATUS_UNKNOWN",
    "CONFIRMED_NOT_EXECUTED",
    "RESTING",
    "PARTIALLY_FILLED",
    "FILLED",
    "REJECTED",
    "CANCELLED",
)
EVENT_TYPES = (
    "OPEN",
    "INCREASE",
    "REDUCE",
    "FULL_CLOSE",
    "RECOVERY_CLOSE",
    "REVERSAL",
)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _now() -> sa.TextClause:
    return sa.text("now()")


def upgrade() -> None:
    op.create_table(
        "execution_environments",
        sa.Column("environment", sa.Text(), primary_key=True),
        sa.Column("execution_enabled", sa.Boolean(), nullable=False,
                  server_default=sa.false()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=_now()),
        sa.CheckConstraint(
            _in("environment", ("SHADOW", "TESTNET", "MAINNET")),
            name="ck_execution_environments_known",
        ),
        sa.CheckConstraint(
            "environment <> 'MAINNET' OR execution_enabled = false",
            name="ck_execution_environments_mainnet_disabled",
        ),
    )
    op.execute("""
        INSERT INTO execution_environments (environment, execution_enabled)
        VALUES ('SHADOW', true), ('TESTNET', false), ('MAINNET', false)
    """)

    op.create_table(
        "testnet_accounts",
        sa.Column("account_id", PGUUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("environment", sa.Text(), nullable=False,
                  server_default="TESTNET"),
        sa.Column("owner_id", sa.String(50), nullable=False),
        sa.Column("testnet_master_address", sa.Text(), nullable=False,
                  unique=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=_now()),
        sa.CheckConstraint("environment = 'TESTNET'",
                           name="ck_testnet_accounts_environment"),
        sa.CheckConstraint(f"testnet_master_address {ADDRESS_CHECK}",
                           name="ck_testnet_accounts_master_address"),
    )

    op.create_table(
        "testnet_agent_wallets",
        sa.Column("agent_wallet_id", PGUUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("environment", sa.Text(), nullable=False,
                  server_default="TESTNET"),
        sa.Column("account_id", PGUUID(as_uuid=True),
                  sa.ForeignKey("testnet_accounts.account_id"), nullable=False),
        # Unique for ever: a retired agent address is never registered again.
        sa.Column("testnet_agent_address", sa.Text(), nullable=False,
                  unique=True),
        sa.Column("status", sa.Text(), nullable=False, server_default="PENDING"),
        sa.Column("registered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("retired_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=_now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=_now()),
        sa.CheckConstraint("environment = 'TESTNET'",
                           name="ck_testnet_agent_wallets_environment"),
        sa.CheckConstraint(f"testnet_agent_address {ADDRESS_CHECK}",
                           name="ck_testnet_agent_wallets_address"),
        sa.CheckConstraint(_in("status", AGENT_STATUSES),
                           name="ck_testnet_agent_wallets_status"),
    )
    # At most one ACTIVE or PENDING agent per account.
    op.create_index(
        "uq_testnet_agent_wallets_one_live",
        "testnet_agent_wallets",
        ["account_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('PENDING', 'ACTIVE')"),
    )
    # The agent address is never the account identity.
    op.execute("""
        CREATE FUNCTION testnet_agent_not_master() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM testnet_accounts
                WHERE testnet_master_address = NEW.testnet_agent_address
            ) THEN
                RAISE EXCEPTION 'Agent address must not be an account address';
            END IF;
            RETURN NEW;
        END $$;
        CREATE TRIGGER trg_testnet_agent_not_master
        BEFORE INSERT OR UPDATE OF testnet_agent_address
        ON testnet_agent_wallets
        FOR EACH ROW EXECUTE FUNCTION testnet_agent_not_master();
    """)

    op.create_table(
        "execution_nonces",
        sa.Column("environment", sa.Text(), nullable=False),
        sa.Column("signer_address", sa.Text(), nullable=False),
        sa.Column("last_nonce", sa.BigInteger(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=_now()),
        sa.PrimaryKeyConstraint("environment", "signer_address"),
        sa.CheckConstraint("environment = 'TESTNET'",
                           name="ck_execution_nonces_testnet_only"),
        sa.CheckConstraint(f"signer_address {ADDRESS_CHECK}",
                           name="ck_execution_nonces_signer"),
    )

    op.create_table(
        "execution_locks",
        sa.Column("lock_key", sa.Text(), primary_key=True),
        sa.Column("environment", sa.Text(), nullable=False),
        sa.Column("execution_intent_id", PGUUID(as_uuid=True), nullable=False),
        sa.Column("account_id", PGUUID(as_uuid=True), nullable=False),
        sa.Column("asset", sa.Text(), nullable=False),
        sa.Column("copy_relationship_id", PGUUID(as_uuid=True), nullable=True),
        sa.Column("holder", sa.Text(), nullable=False),
        sa.Column("acquired_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("environment = 'TESTNET'",
                           name="ck_execution_locks_testnet_only"),
    )

    op.create_table(
        "financial_worker_leases",
        sa.Column("environment", sa.Text(), nullable=False),
        sa.Column("account_id", PGUUID(as_uuid=True), nullable=False),
        sa.Column("holder", sa.Text(), nullable=False),
        sa.Column("acquired_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("environment", "account_id"),
        sa.CheckConstraint("environment = 'TESTNET'",
                           name="ck_financial_worker_leases_testnet_only"),
    )

    op.create_table(
        "execution_orders",
        sa.Column("order_id", PGUUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("environment", sa.Text(), nullable=False),
        sa.Column("execution_intent_id", PGUUID(as_uuid=True), nullable=False),
        sa.Column("client_order_id", sa.Text(), nullable=False, unique=True),
        sa.Column("event_type", sa.Text(), nullable=False),
        sa.Column("source_event_id", PGUUID(as_uuid=True), nullable=False),
        sa.Column("copy_relationship_id", PGUUID(as_uuid=True), nullable=True),
        sa.Column("account_id", PGUUID(as_uuid=True), nullable=False),
        sa.Column("asset", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False, server_default="PREPARED"),
        sa.Column("unknown_since", sa.DateTime(timezone=True), nullable=True),
        sa.Column("unknown_reason", sa.Text(), nullable=True),
        sa.Column("resolution", JSONB, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=_now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=_now()),
        sa.UniqueConstraint("environment", "execution_intent_id",
                            name="uq_execution_orders_intent"),
        sa.CheckConstraint("environment = 'TESTNET'",
                           name="ck_execution_orders_testnet_only"),
        sa.CheckConstraint("client_order_id ~ '^0x[0-9a-f]{32}$'",
                           name="ck_execution_orders_cloid"),
        sa.CheckConstraint(_in("status", ORDER_STATUSES),
                           name="ck_execution_orders_status"),
        sa.CheckConstraint(_in("event_type", EVENT_TYPES),
                           name="ck_execution_orders_event_type"),
        sa.CheckConstraint(
            "status <> 'ORDER_STATUS_UNKNOWN' OR unknown_since IS NOT NULL",
            name="ck_execution_orders_unknown_since",
        ),
    )
    op.create_index(
        "ix_execution_orders_unknown",
        "execution_orders",
        ["unknown_since"],
        postgresql_where=sa.text("status = 'ORDER_STATUS_UNKNOWN'"),
    )


def downgrade() -> None:
    op.drop_index("ix_execution_orders_unknown", table_name="execution_orders")
    op.drop_table("execution_orders")
    op.drop_table("financial_worker_leases")
    op.drop_table("execution_locks")
    op.drop_table("execution_nonces")
    op.execute("DROP TRIGGER IF EXISTS trg_testnet_agent_not_master "
               "ON testnet_agent_wallets")
    op.execute("DROP FUNCTION IF EXISTS testnet_agent_not_master()")
    op.drop_index("uq_testnet_agent_wallets_one_live",
                  table_name="testnet_agent_wallets")
    op.drop_table("testnet_agent_wallets")
    op.drop_table("testnet_accounts")
    op.drop_table("execution_environments")
