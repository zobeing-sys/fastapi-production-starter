"""Day-2 (Prompt 3) B1 foundations: policy versions, capital, execution intents.

SHADOW ONLY. Every table is append-only (UPDATE / DELETE / TRUNCATE are
rejected by the ``fomocopy_reject_mutation()`` trigger function owned by
0023), and every execution mode column is CHECKed to ``SHADOW``.

- policy_versions: code-versioned policies (OD-4), one row per version.
- capital_configurations: owner capital setups (A1, D1, OD-2, D3). A change
  is a new row; the current setup is the latest ``effective_from``.
- execution_intents: one row per decision, with the five Master Section 6
  versions (all NOT NULL).

Revision ID: 0024_day2_foundations
Revises: 0023_asset_risk_signed_cert
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID

revision: str = "0024_day2_foundations"
down_revision: str | None = "0023_asset_risk_signed_cert"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TS = sa.DateTime(timezone=True)
MONEY = sa.Numeric(20, 2)
NOTIONAL = sa.Numeric(28, 10)
UUID_PK_DEFAULT = sa.text("gen_random_uuid()")
APPEND_ONLY_TABLES = ("policy_versions", "capital_configurations", "execution_intents")


def _hash_check(column: str, table: str, nullable: bool = False) -> sa.CheckConstraint:
    clause = f"{column} ~ '^[0-9a-f]{{64}}$'"
    if nullable:
        clause = f"{column} IS NULL OR {clause}"
    return sa.CheckConstraint(clause, name=f"ck_{table}_{column}_sha256")


def upgrade() -> None:
    op.create_table(
        "policy_versions",
        sa.Column(
            "id", PGUUID(as_uuid=True), primary_key=True, server_default=UUID_PK_DEFAULT
        ),
        sa.Column("policy_kind", sa.Text(), nullable=False),
        sa.Column("policy_version", sa.Text(), nullable=False, unique=True),
        sa.Column("approved_scope", sa.Text(), nullable=False),
        sa.Column("params", JSONB, nullable=False),
        sa.Column("params_hash", sa.Text(), nullable=False),
        sa.Column("approved_by", sa.Text(), nullable=False),
        sa.Column("approved_on", sa.Date(), nullable=False),
        sa.Column("created_at", TS, nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint(
            "policy_kind IN ('decision_engine','capital','risk','order_sizing')",
            name="ck_policy_versions_kind",
        ),
        sa.CheckConstraint(
            "approved_scope = 'SHADOW'", name="ck_policy_versions_scope"
        ),
        _hash_check("params_hash", "policy_versions"),
    )

    op.create_table(
        "capital_configurations",
        sa.Column(
            "id", PGUUID(as_uuid=True), primary_key=True, server_default=UUID_PK_DEFAULT
        ),
        sa.Column("owner_id", sa.String(50), nullable=False),
        sa.Column("authorized_trading_capital", MONEY, nullable=False),
        sa.Column("allocation_mode", sa.Text(), nullable=False),
        sa.Column("allocation_units", sa.Integer(), nullable=False),
        sa.Column("reserve_units", sa.Integer(), nullable=False),
        sa.Column("fallback_max_pct", sa.Numeric(5, 2), nullable=False),
        sa.Column("max_simultaneous_positions", sa.Integer(), nullable=False),
        sa.Column("auto_profile", sa.Text(), nullable=False),
        sa.Column(
            "capital_policy_version",
            sa.Text(),
            sa.ForeignKey("policy_versions.policy_version", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("execution_mode", sa.Text(), nullable=False, server_default="SHADOW"),
        sa.Column(
            "effective_from",
            TS,
            nullable=False,
            server_default=sa.text("clock_timestamp()"),
        ),
        sa.Column("created_by_actor", sa.Text(), nullable=False),
        sa.Column("created_at", TS, nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint(
            "authorized_trading_capital IN (100.00, 500.00, 1000.00)",
            name="ck_capital_configurations_atc_approved",
        ),
        sa.CheckConstraint(
            "(allocation_mode = 'STANDARD_10' AND allocation_units = 10) OR "
            "(allocation_mode = 'CUSTOM' AND allocation_units = 8 "
            "AND authorized_trading_capital = 100.00)",
            name="ck_capital_configurations_units",
        ),
        sa.CheckConstraint(
            "reserve_units = 1", name="ck_capital_configurations_reserve"
        ),
        sa.CheckConstraint(
            "fallback_max_pct = 25", name="ck_capital_configurations_fallback"
        ),
        sa.CheckConstraint(
            "max_simultaneous_positions BETWEEN 1 AND 3",
            name="ck_capital_configurations_max_positions",
        ),
        sa.CheckConstraint(
            "auto_profile IN ('STANDARD','SELECTIVE','BEST_OPPORTUNITIES_ONLY')",
            name="ck_capital_configurations_profile",
        ),
        sa.CheckConstraint(
            "execution_mode = 'SHADOW'", name="ck_capital_configurations_shadow_only"
        ),
    )
    op.create_index(
        "ix_capital_configurations_owner_effective",
        "capital_configurations",
        ["owner_id", sa.text("effective_from DESC")],
    )

    op.create_table(
        "execution_intents",
        sa.Column(
            "execution_intent_id",
            PGUUID(as_uuid=True),
            primary_key=True,
            server_default=UUID_PK_DEFAULT,
        ),
        # Source
        sa.Column(
            "source_event_id",
            PGUUID(as_uuid=True),
            sa.ForeignKey("trader_position_events.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("source_wallet", sa.String(42), nullable=False),
        sa.Column("source_position_id", sa.Text(), nullable=True),
        sa.Column("copy_relationship_id", PGUUID(as_uuid=True), nullable=True),
        sa.Column(
            "parent_intent_id",
            PGUUID(as_uuid=True),
            sa.ForeignKey("execution_intents.execution_intent_id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column(
            "capital_configuration_id",
            PGUUID(as_uuid=True),
            sa.ForeignKey("capital_configurations.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        # Event and sizing
        sa.Column("asset", sa.Text(), nullable=False),
        sa.Column("direction", sa.Text(), nullable=False),
        sa.Column("normalized_event_type", sa.Text(), nullable=False),
        sa.Column("requested_notional", NOTIONAL, nullable=False),
        sa.Column("base_unit", MONEY, nullable=False),
        sa.Column("fallback_maximum", MONEY, nullable=False),
        sa.Column("user_override_amount", MONEY, nullable=True),
        sa.Column("maximum_allowed_notional", NOTIONAL, nullable=False),
        # T10: the amount the limits allowed, kept for audit even when BLOCK.
        sa.Column("calculated_notional", NOTIONAL, nullable=False),
        # Asset-specific minimum executable notional used for the decision.
        sa.Column("min_executable_notional", NOTIONAL, nullable=True),
        sa.Column("sizing", JSONB, nullable=True),
        # Decision inputs (nullable until their batch produces them)
        sa.Column("trader_authorization_state", sa.Text(), nullable=True),
        sa.Column("trader_score", JSONB, nullable=True),
        sa.Column("copyability", JSONB, nullable=True),
        sa.Column("asset_authorization_state", sa.Text(), nullable=True),
        sa.Column("asset_risk_state", sa.Text(), nullable=False),
        sa.Column("asset_risk_categories", JSONB, nullable=True),
        sa.Column("asset_risk_coverage", JSONB, nullable=True),
        sa.Column("asset_risk_evaluated_at", TS, nullable=True),
        sa.Column("copy_quality", sa.Text(), nullable=True),
        sa.Column("entry_quality", sa.Text(), nullable=True),
        sa.Column("opportunity_score", JSONB, nullable=True),
        sa.Column("auto_profile", sa.Text(), nullable=True),
        sa.Column("signal_status", sa.Text(), nullable=False),
        sa.Column("source_state_version", sa.Text(), nullable=True),
        # Decision outputs
        sa.Column("risk_result", sa.Text(), nullable=False),
        sa.Column(
            "risk_reasons",
            ARRAY(sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::text[]"),
        ),
        sa.Column("decision_outcome", sa.Text(), nullable=False),
        sa.Column("reject_reason_code", sa.Text(), nullable=True),
        sa.Column(
            "live_eligible", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column(
            "live_ineligible_reasons",
            ARRAY(sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::text[]"),
        ),
        sa.Column("input_hash", sa.Text(), nullable=False),
        sa.Column("output_hash", sa.Text(), nullable=False),
        # Mode and versions (Master Section 6)
        sa.Column("execution_mode", sa.Text(), nullable=False, server_default="SHADOW"),
        sa.Column(
            "decision_engine_version",
            sa.Text(),
            sa.ForeignKey("policy_versions.policy_version", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "risk_policy_version",
            sa.Text(),
            sa.ForeignKey("policy_versions.policy_version", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("asset_risk_policy_version", sa.Text(), nullable=False),
        sa.Column(
            "capital_policy_version",
            sa.Text(),
            sa.ForeignKey("policy_versions.policy_version", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "order_sizing_policy_version",
            sa.Text(),
            sa.ForeignKey("policy_versions.policy_version", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("source_normalization_version", sa.Text(), nullable=False),
        # Timing (T0 source, T1 detected, T2 decided)
        sa.Column("t0_source_event_at", TS, nullable=True),
        sa.Column("t1_detected_at", TS, nullable=False),
        sa.Column("t2_decided_at", TS, nullable=False),
        sa.Column(
            "decision_timestamp", TS, nullable=False, server_default=sa.text("now()")
        ),
        sa.Column("created_at", TS, nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint(
            "direction IN ('LONG','SHORT')", name="ck_execution_intents_direction"
        ),
        sa.CheckConstraint(
            "normalized_event_type IN "
            "('OPEN','INCREASE','REDUCE','FULL_CLOSE','REVERSAL')",
            name="ck_execution_intents_event_type",
        ),
        sa.CheckConstraint(
            "risk_result IN ('PASS','PASS_WITH_REDUCED_SIZE','BLOCK')",
            name="ck_execution_intents_risk_result",
        ),
        sa.CheckConstraint(
            "decision_outcome IN ('ACCEPTED','REJECTED')",
            name="ck_execution_intents_outcome",
        ),
        sa.CheckConstraint(
            "(decision_outcome = 'REJECTED') = (reject_reason_code IS NOT NULL)",
            name="ck_execution_intents_reject_reason",
        ),
        sa.CheckConstraint(
            "execution_mode = 'SHADOW'", name="ck_execution_intents_shadow_only"
        ),
        sa.CheckConstraint(
            "live_eligible = false", name="ck_execution_intents_no_live_day2"
        ),
        sa.CheckConstraint(
            "requested_notional >= 0 AND maximum_allowed_notional >= 0 "
            "AND calculated_notional >= 0 AND maximum_allowed_notional <= "
            "calculated_notional",
            name="ck_execution_intents_notional_non_negative",
        ),
        _hash_check("input_hash", "execution_intents"),
        _hash_check("output_hash", "execution_intents"),
    )
    op.create_index(
        "ix_execution_intents_source_event", "execution_intents", ["source_event_id"]
    )
    op.create_index(
        "ix_execution_intents_capital_decision",
        "execution_intents",
        ["capital_configuration_id", "decision_timestamp"],
    )
    op.create_index(
        "ix_execution_intents_type_outcome",
        "execution_intents",
        ["normalized_event_type", "decision_outcome"],
    )

    for table in APPEND_ONLY_TABLES:
        op.execute(f"""
            CREATE TRIGGER {table}_append_only
            BEFORE UPDATE OR DELETE ON {table}
            FOR EACH ROW EXECUTE FUNCTION fomocopy_reject_mutation()
        """)
        op.execute(f"""
            CREATE TRIGGER {table}_no_truncate
            BEFORE TRUNCATE ON {table}
            FOR EACH STATEMENT EXECUTE FUNCTION fomocopy_reject_mutation()
        """)


def downgrade() -> None:
    # fomocopy_reject_mutation() belongs to 0023 and stays.
    for table in reversed(APPEND_ONLY_TABLES):
        op.execute(f"DROP TRIGGER IF EXISTS {table}_no_truncate ON {table}")
        op.execute(f"DROP TRIGGER IF EXISTS {table}_append_only ON {table}")
    op.drop_table("execution_intents")
    op.drop_table("capital_configurations")
    op.drop_table("policy_versions")
