"""Prompt 6 foundation: withdrawal records, with no way to move money.

Tables of Section 53. Every route and provider starts UNVERIFIED or
NOT_CONFIGURED; nothing in this revision can send a transfer or a payout.

- ``offramp_providers``: provider and its activation state (Section 33);
- ``provider_routes``: settlement route registry (Section 20); the settlement
  asset allowlist is the set of routes that are PRODUCTION_VALIDATED;
- ``beneficiaries``: owner-controlled destinations, owner wallet included
  (Sections 22, 38), masked for display;
- ``withdrawal_quotes``: provider quotes (Section 39);
- ``withdrawals``: one Withdrawal Intent per row (Sections 18, 54);
- ``withdrawal_capital_holds``: at most one ACTIVE hold per intent (17);
- ``withdrawal_events``: state history (Section 72);
- ``provider_webhook_events``: one row per provider event (Section 46).

Revision ID: 0036_withdrawal_foundation
Revises: 0035_testnet_safety
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID

revision: str = "0036_withdrawal_foundation"
down_revision: str | None = "0035_testnet_safety"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PROVIDER_STATES = ("NOT_CONFIGURED", "SANDBOX", "PENDING_COMMERCIAL_APPROVAL",
                   "PENDING_KYB", "PENDING_NETWORK_VALIDATION",
                   "PENDING_PRODUCTION_TEST", "APPROVED", "DEGRADED",
                   "UNAVAILABLE", "DISABLED")
FUNDING_MODELS = ("PREFUNDED_BALANCE", "PER_PAYOUT_DEPOSIT", "DIRECT_SETTLEMENT",
                  "MANUAL_FUNDING", "NOT_CONFIRMED")
ROUTE_STATES = ("UNVERIFIED", "SANDBOX_VALIDATED", "PRODUCTION_VALIDATED",
                "DEGRADED", "BLOCKED", "DISABLED")
DESTINATION_TYPES = ("OWNER_WALLET", "ORANGE_MONEY", "MTN_MOBILE_MONEY",
                     "BANK_ACCOUNT")
BENEFICIARY_STATES = ("UNVERIFIED", "VERIFIED", "REVALIDATION_REQUIRED",
                      "DISABLED")
WITHDRAWAL_STATES = (
    "REQUESTED", "QUOTED", "AWAITING_USER_CONFIRMATION", "AUTHORIZED",
    "CAPITAL_HELD", "CRYPTO_TRANSFER_PENDING", "CRYPTO_TRANSFER_CONFIRMED",
    "OFFRAMP_PROCESSING", "FIAT_PAYOUT_PENDING", "COMPLETED",
    "QUOTE_EXPIRED", "CANCELED", "PROVIDER_UNAVAILABLE", "TRANSFER_FAILED",
    "PAYOUT_FAILED", "STATUS_UNKNOWN", "REQUIRES_REVIEW", "REFUND_PENDING",
    "REFUNDED")
HOLD_STATES = ("CREATED", "ACTIVE", "CONSUMED", "RELEASED", "REQUIRES_REVIEW")
QUOTE_TYPES = ("GUARANTEED_QUOTE", "ESTIMATED_QUOTE")


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN (" + ", ".join(repr(v) for v in values) + ")"


def _created() -> sa.Column:
    return sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                     server_default=sa.text("now()"))


def upgrade() -> None:
    op.create_table(
        "offramp_providers",
        sa.Column("provider", sa.Text(), primary_key=True),
        sa.Column("state", sa.Text(), nullable=False,
                  server_default="NOT_CONFIGURED"),
        sa.Column("funding_model", sa.Text(), nullable=False,
                  server_default="NOT_CONFIRMED"),
        sa.Column("activation_evidence", JSONB, nullable=False,
                  server_default=sa.text("'{}'::jsonb")),
        sa.Column("last_checked_at", sa.DateTime(timezone=True)),
        _created(),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.CheckConstraint(_in("state", PROVIDER_STATES),
                           name="ck_offramp_providers_state"),
        sa.CheckConstraint(_in("funding_model", FUNDING_MODELS),
                           name="ck_offramp_providers_funding_model"),
    )
    op.create_table(
        "provider_routes",
        sa.Column("route_id", PGUUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("settlement_asset", sa.Text(), nullable=False),
        sa.Column("token_identity", sa.Text()),
        sa.Column("source_network", sa.Text(), nullable=False),
        sa.Column("destination_network", sa.Text(), nullable=False),
        sa.Column("destination_type", sa.Text(), nullable=False),
        sa.Column("provider", sa.Text(),
                  sa.ForeignKey("offramp_providers.provider")),
        sa.Column("minimum", sa.Numeric(38, 18)),
        sa.Column("maximum", sa.Numeric(38, 18)),
        sa.Column("fee_model", JSONB, nullable=False,
                  server_default=sa.text("'{}'::jsonb")),
        sa.Column("confirmation_requirement", sa.Text()),
        sa.Column("memo_required", sa.Boolean(), nullable=False,
                  server_default=sa.false()),
        sa.Column("state", sa.Text(), nullable=False, server_default="UNVERIFIED"),
        sa.Column("last_validated_at", sa.DateTime(timezone=True)),
        _created(),
        sa.CheckConstraint(_in("state", ROUTE_STATES),
                           name="ck_provider_routes_state"),
        sa.CheckConstraint(_in("destination_type", DESTINATION_TYPES),
                           name="ck_provider_routes_destination_type"),
        sa.CheckConstraint(
            "state <> 'PRODUCTION_VALIDATED' OR last_validated_at IS NOT NULL",
            name="ck_provider_routes_validated_at"),
        sa.CheckConstraint(
            "destination_type = 'OWNER_WALLET' OR provider IS NOT NULL",
            name="ck_provider_routes_fiat_needs_provider"),
        sa.UniqueConstraint("settlement_asset", "source_network",
                            "destination_network", "destination_type",
                            "provider", name="uq_provider_routes_identity"),
    )
    op.create_table(
        "beneficiaries",
        sa.Column("beneficiary_id", PGUUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("owner_id", sa.String(50), nullable=False),
        sa.Column("destination_type", sa.Text(), nullable=False),
        sa.Column("network", sa.Text()),
        # Public wallet address, or the provider's beneficiary reference:
        # never a phone number or bank number in clear (Section 56).
        sa.Column("destination_reference", sa.Text(), nullable=False),
        sa.Column("masked_destination", sa.Text(), nullable=False),
        sa.Column("state", sa.Text(), nullable=False, server_default="UNVERIFIED"),
        sa.Column("verified_at", sa.DateTime(timezone=True)),
        sa.Column("verification_evidence", JSONB, nullable=False,
                  server_default=sa.text("'{}'::jsonb")),
        _created(),
        sa.CheckConstraint(_in("destination_type", DESTINATION_TYPES),
                           name="ck_beneficiaries_destination_type"),
        sa.CheckConstraint(_in("state", BENEFICIARY_STATES),
                           name="ck_beneficiaries_state"),
        sa.CheckConstraint("(state = 'VERIFIED') = (verified_at IS NOT NULL)",
                           name="ck_beneficiaries_verified_at"),
        sa.CheckConstraint(
            "destination_type <> 'OWNER_WALLET' OR "
            "destination_reference ~ '^0x[0-9a-f]{40}$'",
            name="ck_beneficiaries_owner_wallet_address"),
    )
    op.create_table(
        "withdrawal_quotes",
        sa.Column("quote_id", PGUUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("provider", sa.Text(),
                  sa.ForeignKey("offramp_providers.provider"), nullable=False),
        sa.Column("provider_quote_reference", sa.Text()),
        sa.Column("route_id", PGUUID(as_uuid=True),
                  sa.ForeignKey("provider_routes.route_id"), nullable=False),
        sa.Column("crypto_amount", sa.Numeric(38, 18), nullable=False),
        sa.Column("fiat_currency", sa.Text(), nullable=False),
        sa.Column("fx_rate", sa.Numeric(38, 18), nullable=False),
        sa.Column("provider_fee", sa.Numeric(38, 18), nullable=False),
        sa.Column("network_fee", sa.Numeric(38, 18), nullable=False),
        sa.Column("other_fee", sa.Numeric(38, 18), nullable=False,
                  server_default="0"),
        sa.Column("expected_fiat_amount", sa.Numeric(38, 2), nullable=False),
        sa.Column("quote_type", sa.Text(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True)),
        sa.Column("estimated_settlement", sa.Text()),
        sa.Column("raw_quote", JSONB, nullable=False,
                  server_default=sa.text("'{}'::jsonb")),
        _created(),
        sa.CheckConstraint(_in("quote_type", QUOTE_TYPES),
                           name="ck_withdrawal_quotes_type"),
        sa.CheckConstraint(
            "quote_type <> 'GUARANTEED_QUOTE' OR expires_at IS NOT NULL",
            name="ck_withdrawal_quotes_guaranteed_expiry"),
    )
    op.create_table(
        "withdrawals",
        sa.Column("fomocopy_withdrawal_id", PGUUID(as_uuid=True),
                  primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("user_id", sa.String(50), nullable=False),
        sa.Column("source_account", sa.Text(), nullable=False),
        sa.Column("provider", sa.Text(),
                  sa.ForeignKey("offramp_providers.provider")),
        sa.Column("route_id", PGUUID(as_uuid=True),
                  sa.ForeignKey("provider_routes.route_id")),
        sa.Column("source_asset", sa.Text(), nullable=False),
        sa.Column("source_network", sa.Text(), nullable=False),
        sa.Column("crypto_amount", sa.Numeric(38, 18), nullable=False),
        sa.Column("fiat_currency", sa.Text()),
        sa.Column("destination_type", sa.Text(), nullable=False),
        sa.Column("beneficiary_id", PGUUID(as_uuid=True),
                  sa.ForeignKey("beneficiaries.beneficiary_id"), nullable=False),
        sa.Column("quote_id", PGUUID(as_uuid=True),
                  sa.ForeignKey("withdrawal_quotes.quote_id")),
        sa.Column("quoted_fx_rate", sa.Numeric(38, 18)),
        sa.Column("provider_fee", sa.Numeric(38, 18)),
        sa.Column("network_fee", sa.Numeric(38, 18)),
        sa.Column("expected_fiat_amount", sa.Numeric(38, 2)),
        sa.Column("actual_fiat_amount", sa.Numeric(38, 2)),
        sa.Column("safe_withdrawable_snapshot", JSONB, nullable=False),
        sa.Column("projected_account_equity", sa.Numeric(38, 2)),
        sa.Column("projected_authorized_capital", sa.Numeric(38, 2)),
        sa.Column("status", sa.Text(), nullable=False, server_default="REQUESTED"),
        sa.Column("provider_reference", sa.Text()),
        sa.Column("provider_idempotency_key", sa.Text()),
        sa.Column("source_withdrawal_reference", sa.Text()),
        sa.Column("network_transaction_reference", sa.Text()),
        sa.Column("failure_reason", sa.Text()),
        sa.Column("reconciliation_status", sa.Text()),
        sa.Column("last_reconciliation_at", sa.DateTime(timezone=True)),
        sa.Column("reconciliation_attempts", sa.Integer(), nullable=False,
                  server_default="0"),
        _created(),
        sa.Column("confirmed_at", sa.DateTime(timezone=True)),
        sa.Column("authorized_at", sa.DateTime(timezone=True)),
        sa.Column("submitted_at", sa.DateTime(timezone=True)),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.CheckConstraint(_in("status", WITHDRAWAL_STATES),
                           name="ck_withdrawals_status"),
        sa.CheckConstraint(_in("destination_type", DESTINATION_TYPES),
                           name="ck_withdrawals_destination_type"),
        sa.CheckConstraint("crypto_amount > 0", name="ck_withdrawals_amount"),
        sa.CheckConstraint("(status = 'COMPLETED') = (completed_at IS NOT NULL)",
                           name="ck_withdrawals_completed_at"),
        sa.UniqueConstraint("provider", "provider_idempotency_key",
                            name="uq_withdrawals_provider_idempotency"),
        sa.UniqueConstraint("provider", "provider_reference",
                            name="uq_withdrawals_provider_reference"),
    )
    op.create_table(
        "withdrawal_capital_holds",
        sa.Column("hold_id", PGUUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("fomocopy_withdrawal_id", PGUUID(as_uuid=True),
                  sa.ForeignKey("withdrawals.fomocopy_withdrawal_id"),
                  nullable=False),
        sa.Column("amount", sa.Numeric(38, 18), nullable=False),
        sa.Column("estimated_fees", sa.Numeric(38, 18), nullable=False),
        sa.Column("state", sa.Text(), nullable=False, server_default="CREATED"),
        _created(),
        sa.Column("resolved_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(_in("state", HOLD_STATES),
                           name="ck_withdrawal_capital_holds_state"),
        sa.CheckConstraint("amount > 0 AND estimated_fees >= 0",
                           name="ck_withdrawal_capital_holds_amounts"),
    )
    # Section 17: one intent, at most one ACTIVE (or CREATED) hold.
    op.create_index(
        "uq_withdrawal_capital_holds_one_live", "withdrawal_capital_holds",
        ["fomocopy_withdrawal_id"], unique=True,
        postgresql_where=sa.text("state IN ('CREATED','ACTIVE')"))
    op.create_table(
        "withdrawal_events",
        sa.Column("event_id", PGUUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("fomocopy_withdrawal_id", PGUUID(as_uuid=True),
                  sa.ForeignKey("withdrawals.fomocopy_withdrawal_id"),
                  nullable=False),
        sa.Column("from_status", sa.Text()),
        sa.Column("to_status", sa.Text(), nullable=False),
        sa.Column("actor", sa.Text(), nullable=False),
        sa.Column("detail", JSONB, nullable=False,
                  server_default=sa.text("'{}'::jsonb")),
        _created(),
    )
    op.create_table(
        "provider_webhook_events",
        sa.Column("webhook_event_id", PGUUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("provider", sa.Text(),
                  sa.ForeignKey("offramp_providers.provider"), nullable=False),
        sa.Column("provider_event_id", sa.Text(), nullable=False),
        sa.Column("provider_reference", sa.Text()),
        sa.Column("fomocopy_withdrawal_id", PGUUID(as_uuid=True),
                  sa.ForeignKey("withdrawals.fomocopy_withdrawal_id")),
        sa.Column("provider_status", sa.Text()),
        sa.Column("authenticated", sa.Boolean(), nullable=False),
        sa.Column("payload_hash", sa.Text(), nullable=False),
        sa.Column("state_effect", sa.Text()),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.UniqueConstraint("provider", "provider_event_id",
                            name="uq_provider_webhook_events_event"),
    )


def downgrade() -> None:
    op.drop_table("provider_webhook_events")
    op.drop_table("withdrawal_events")
    op.drop_index("uq_withdrawal_capital_holds_one_live",
                  table_name="withdrawal_capital_holds")
    op.drop_table("withdrawal_capital_holds")
    op.drop_table("withdrawals")
    op.drop_table("withdrawal_quotes")
    op.drop_table("beneficiaries")
    op.drop_table("provider_routes")
    op.drop_table("offramp_providers")
