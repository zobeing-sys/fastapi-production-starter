"""Day-2 (Prompt 3) B4: Shadow executor, positions and Attribution Ledger.

SHADOW ONLY. Every table is append-only (trigger function owned by 0023): a
position's history, its fills and its ledger can never be rewritten.

- shadow_positions: one account-style Shadow position per owner, asset and
  direction, from its first mapped OPEN until it is confirmed closed
  (Prompt 3 Sections 41, 47-49).
- shadow_position_events: the position status (Master Section 69).
- shadow_position_mappings: one source trader's relationship to a position
  (Section 47). Several traders may share one position (Section 49).
- shadow_fills: simulated fills, always labelled SIMULATED, with the observed
  reference price and the estimated fee and slippage (Sections 29-30).
- shadow_mapping_events: the per-trader Attribution Ledger, the mapping state
  after every lifecycle mutation (Sections 43-48).
- shadow_reconciliations: the check run after every mutation (Section 51).
  A mismatch is recorded, never repaired silently.

Attribution sizes and amounts use unbounded NUMERIC so that the ledger keeps
exactly the values the decision recorded.

Revision ID: 0028_shadow_executor_ledger
Revises: 0027_shadow_pending_entries
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID

revision: str = "0028_shadow_executor_ledger"
down_revision: str | None = "0027_shadow_pending_entries"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TS = sa.DateTime(timezone=True)
EXACT = sa.Numeric()
UUID_PK_DEFAULT = sa.text("gen_random_uuid()")
APPEND_ONLY_TABLES = (
    "shadow_positions",
    "shadow_position_events",
    "shadow_position_mappings",
    "shadow_fills",
    "shadow_mapping_events",
    "shadow_reconciliations",
)
POSITION_STATES = (
    "OPEN",
    "INCREASE_PENDING",
    "REDUCE_PENDING",
    "EXIT_REQUESTED",
    "EXIT_PARTIALLY_FILLED",
    "EXIT_PENDING",
    "EXIT_RECONCILING",
    "CLOSED_CONFIRMED",
    "EXIT_FAILED_CRITICAL",
)
SIZING_SOURCES = ("BASE_UNIT", "USER_OVERRIDE", "AUTO_FALLBACK")
ACTIONS = ("OPEN", "INCREASE", "REDUCE", "FULL_CLOSE")
MAPPING_STATES = ("ACTIVE", "REDUCE_DEFERRED", "CLOSED")


def _in(values: Sequence[str]) -> str:
    return ", ".join(f"'{v}'" for v in values)


def _id(name: str) -> sa.Column:
    return sa.Column(
        name, PGUUID(as_uuid=True), primary_key=True, server_default=UUID_PK_DEFAULT
    )


def _sequence() -> sa.Column:
    return sa.Column(
        "sequence", sa.BigInteger(), sa.Identity(always=True), nullable=False,
        unique=True,
    )


def _fk(name: str, target: str, *, nullable: bool = False, **kwargs) -> sa.Column:
    return sa.Column(
        name,
        PGUUID(as_uuid=True),
        sa.ForeignKey(target, ondelete="RESTRICT"),
        nullable=nullable,
        **kwargs,
    )


def _created() -> sa.Column:
    return sa.Column(
        "created_at", TS, nullable=False, server_default=sa.text("clock_timestamp()")
    )


def _shadow_only(table: str) -> sa.CheckConstraint:
    return sa.CheckConstraint(
        "execution_mode = 'SHADOW'", name=f"ck_{table}_shadow_only"
    )


def _mode() -> sa.Column:
    return sa.Column("execution_mode", sa.Text(), nullable=False,
                     server_default="SHADOW")


INTENT = "execution_intents.execution_intent_id"


def upgrade() -> None:
    op.create_table(
        "shadow_positions",
        _id("position_id"),
        _sequence(),
        sa.Column("owner_id", sa.String(50), nullable=False),
        sa.Column("asset", sa.Text(), nullable=False),
        sa.Column("direction", sa.Text(), nullable=False),
        _fk("opened_by_intent_id", INTENT, unique=True),
        sa.Column("opened_at", TS, nullable=False),
        _mode(),
        _created(),
        sa.CheckConstraint(
            "direction IN ('LONG','SHORT')", name="ck_shadow_positions_direction"
        ),
        _shadow_only("shadow_positions"),
    )
    op.create_index(
        "ix_shadow_positions_owner_sequence",
        "shadow_positions",
        ["owner_id", sa.text("sequence DESC")],
    )

    op.create_table(
        "shadow_position_events",
        _id("id"),
        _sequence(),
        _fk("position_id", "shadow_positions.position_id"),
        sa.Column("owner_id", sa.String(50), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        _fk("execution_intent_id", INTENT),
        sa.Column("detail", JSONB, nullable=False,
                  server_default=sa.text("'{}'::jsonb")),
        _mode(),
        _created(),
        sa.CheckConstraint(
            f"status IN ({_in(POSITION_STATES)})",
            name="ck_shadow_position_events_status",
        ),
        _shadow_only("shadow_position_events"),
    )
    op.create_index(
        "uq_shadow_position_events_one_close",
        "shadow_position_events",
        ["position_id"],
        unique=True,
        postgresql_where=sa.text("status = 'CLOSED_CONFIRMED'"),
    )

    op.create_table(
        "shadow_position_mappings",
        _id("mapping_id"),
        _sequence(),
        _fk("position_id", "shadow_positions.position_id"),
        sa.Column("owner_id", sa.String(50), nullable=False),
        _fk("trader_candidate_id", "trader_candidates.id"),
        sa.Column("source_wallet", sa.String(42), nullable=False),
        sa.Column("source_asset", sa.Text(), nullable=False),
        sa.Column("source_direction", sa.Text(), nullable=False),
        # The source event that opened the trader's position (Section 47).
        _fk("source_event_id", "trader_position_events.id"),
        sa.Column("copy_relationship", sa.Text(), nullable=False),
        _fk("opened_by_intent_id", INTENT, unique=True),
        sa.Column("sizing_source", sa.Text(), nullable=False),
        _mode(),
        _created(),
        sa.CheckConstraint(
            "source_direction IN ('LONG','SHORT')",
            name="ck_shadow_position_mappings_direction",
        ),
        sa.CheckConstraint(
            f"sizing_source IN ({_in(SIZING_SOURCES)})",
            name="ck_shadow_position_mappings_sizing_source",
        ),
        _shadow_only("shadow_position_mappings"),
    )
    op.create_index(
        "ix_shadow_position_mappings_owner_chain",
        "shadow_position_mappings",
        ["owner_id", "source_wallet", "source_asset"],
    )

    op.create_table(
        "shadow_fills",
        _id("fill_id"),
        _sequence(),
        sa.Column("owner_id", sa.String(50), nullable=False),
        _fk("position_id", "shadow_positions.position_id"),
        _fk("mapping_id", "shadow_position_mappings.mapping_id"),
        _fk("execution_intent_id", INTENT, unique=True),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("side", sa.Text(), nullable=False),
        sa.Column("size", EXACT, nullable=False),
        # Entry value of the filled part, as counted by the Risk Engine.
        sa.Column("notional", EXACT, nullable=False),
        # KNOWN: priced from an observed market snapshot. UNKNOWN: an exit with
        # no price is still mirrored (exits are never blocked), without costs.
        sa.Column("price_status", sa.Text(), nullable=False),
        sa.Column("reference_price", EXACT, nullable=True),
        sa.Column("simulated_price", EXACT, nullable=True),
        sa.Column("slippage_bps", EXACT, nullable=True),
        sa.Column("slippage_usd", EXACT, nullable=True),
        sa.Column("fee_rate", EXACT, nullable=False),
        sa.Column("fee_usd", EXACT, nullable=True),
        sa.Column("realized_pnl_gross", EXACT, nullable=True),
        sa.Column("market_observed_at", TS, nullable=True),
        sa.Column("decision_latency_seconds", sa.Numeric(20, 6), nullable=True),
        sa.Column("fill_model_version", sa.Text(), nullable=False),
        sa.Column("label", sa.Text(), nullable=False, server_default="SIMULATED"),
        sa.Column("simulated_execution_at", TS, nullable=False),
        sa.Column("detail", JSONB, nullable=False,
                  server_default=sa.text("'{}'::jsonb")),
        _mode(),
        _created(),
        sa.CheckConstraint(f"action IN ({_in(ACTIONS)})",
                           name="ck_shadow_fills_action"),
        sa.CheckConstraint("side IN ('BUY','SELL')", name="ck_shadow_fills_side"),
        sa.CheckConstraint("size > 0 AND notional > 0", name="ck_shadow_fills_amount"),
        sa.CheckConstraint("label = 'SIMULATED'", name="ck_shadow_fills_simulated"),
        sa.CheckConstraint(
            "price_status IN ('KNOWN','UNKNOWN')", name="ck_shadow_fills_price_status"
        ),
        sa.CheckConstraint(
            "(price_status = 'KNOWN') = (reference_price IS NOT NULL "
            "AND simulated_price IS NOT NULL AND slippage_bps IS NOT NULL "
            "AND slippage_usd IS NOT NULL AND fee_usd IS NOT NULL "
            "AND market_observed_at IS NOT NULL)",
            name="ck_shadow_fills_known_price",
        ),
        sa.CheckConstraint(
            "action IN ('OPEN','INCREASE') OR price_status = 'UNKNOWN' "
            "OR realized_pnl_gross IS NOT NULL",
            name="ck_shadow_fills_exit_pnl",
        ),
        # Never price a historical fill with later information (Section 30).
        sa.CheckConstraint(
            "market_observed_at IS NULL "
            "OR market_observed_at <= simulated_execution_at",
            name="ck_shadow_fills_no_future_price",
        ),
        sa.CheckConstraint(
            "fee_rate >= 0 AND (slippage_bps IS NULL OR slippage_bps >= 0)",
            name="ck_shadow_fills_costs",
        ),
        _shadow_only("shadow_fills"),
    )
    op.create_index(
        "ix_shadow_fills_position_sequence", "shadow_fills", ["position_id", "sequence"]
    )

    op.create_table(
        "shadow_mapping_events",
        _id("id"),
        _sequence(),
        _fk("mapping_id", "shadow_position_mappings.mapping_id"),
        sa.Column("owner_id", sa.String(50), nullable=False),
        _fk("execution_intent_id", INTENT),
        _fk("source_event_id", "trader_position_events.id"),
        _fk("fill_id", "shadow_fills.fill_id", nullable=True),
        sa.Column("mapping_status", sa.Text(), nullable=False),
        sa.Column("attribution_size", EXACT, nullable=False),
        sa.Column("attribution_notional", EXACT, nullable=False),
        sa.Column("entry_price", EXACT, nullable=True),
        sa.Column("deferred_notional", EXACT, nullable=False),
        sa.Column("source_event_at", TS, nullable=True),
        _mode(),
        _created(),
        sa.CheckConstraint(
            f"mapping_status IN ({_in(MAPPING_STATES)})",
            name="ck_shadow_mapping_events_status",
        ),
        sa.CheckConstraint(
            "attribution_size >= 0 AND attribution_notional >= 0 "
            "AND deferred_notional >= 0 AND deferred_notional <= attribution_notional",
            name="ck_shadow_mapping_events_amounts",
        ),
        sa.CheckConstraint(
            "(mapping_status = 'CLOSED') = (attribution_notional = 0)",
            name="ck_shadow_mapping_events_closed",
        ),
        sa.CheckConstraint(
            "(mapping_status = 'REDUCE_DEFERRED') = (deferred_notional > 0)",
            name="ck_shadow_mapping_events_deferred",
        ),
        sa.UniqueConstraint(
            "mapping_id", "execution_intent_id",
            name="uq_shadow_mapping_events_mapping_intent",
        ),
        _shadow_only("shadow_mapping_events"),
    )
    op.create_index(
        "uq_shadow_mapping_events_one_close",
        "shadow_mapping_events",
        ["mapping_id"],
        unique=True,
        postgresql_where=sa.text("mapping_status = 'CLOSED'"),
    )

    op.create_table(
        "shadow_reconciliations",
        _id("id"),
        _sequence(),
        sa.Column("owner_id", sa.String(50), nullable=False),
        _fk("position_id", "shadow_positions.position_id"),
        _fk("mapping_id", "shadow_position_mappings.mapping_id"),
        _fk("execution_intent_id", INTENT, unique=True),
        sa.Column("result", sa.Text(), nullable=False),
        sa.Column("mismatch_codes", ARRAY(sa.Text()), nullable=False),
        sa.Column("detail", JSONB, nullable=False,
                  server_default=sa.text("'{}'::jsonb")),
        _mode(),
        _created(),
        sa.CheckConstraint(
            "result IN ('MATCHED','MISMATCH')", name="ck_shadow_reconciliations_result"
        ),
        sa.CheckConstraint(
            "(result = 'MATCHED') = (cardinality(mismatch_codes) = 0)",
            name="ck_shadow_reconciliations_codes",
        ),
        sa.CheckConstraint(
            "mismatch_codes <@ ARRAY['ATTRIBUTION_MISMATCH','SHADOW_POSITION_MISMATCH',"
            "'LIFECYCLE_MISMATCH']::text[]",
            name="ck_shadow_reconciliations_known_codes",
        ),
        _shadow_only("shadow_reconciliations"),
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
    for table in reversed(APPEND_ONLY_TABLES):
        op.drop_table(table)
