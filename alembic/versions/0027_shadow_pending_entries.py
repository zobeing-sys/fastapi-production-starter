"""Day-2 (Prompt 3) B3: durable Pending Entries and the 60-second timer.

SHADOW ONLY. Both tables are append-only (trigger function owned by 0023), so
an entry's history can never be rewritten.

- shadow_pending_entries: one row per accepted NEW OPEN (Prompt 3 Section 31).
  The timer is two stored timestamps from the database clock, exactly 60 s
  apart (Section 32), so it survives Base44, browser and worker restarts.
- shadow_pending_entry_events: what happened to an entry. An entry with no
  event is PENDING_ENTRY. At most one USER_OVERRIDE_RECEIVED (contract A3) and
  at most one terminal status per entry, both enforced by unique indexes, so a
  canceled entry can never be revived (Sections 36, 40).

Revision ID: 0027_shadow_pending_entries
Revises: 0026_shadow_decision_pipeline
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID

revision: str = "0027_shadow_pending_entries"
down_revision: str | None = "0026_shadow_decision_pipeline"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TS = sa.DateTime(timezone=True)
MONEY = sa.Numeric(20, 2)
NOTIONAL = sa.Numeric(28, 10)
UUID_PK_DEFAULT = sa.text("gen_random_uuid()")
APPEND_ONLY_TABLES = ("shadow_pending_entries", "shadow_pending_entry_events")

OVERRIDE = "USER_OVERRIDE_RECEIVED"
TERMINAL_STATUSES = (
    "EXECUTED_SHADOW",
    "CANCELED_SIGNAL_UNRELIABLE",
    "CANCELED_ASSET_RISK_CHANGED",
    "CANCELED_ASSET_NOT_AUTHORIZED",
    "CANCELED_SOURCE_CLOSED",
    "CANCELED_SOURCE_CHANGED",
    "CANCELED_TOO_LATE",
    "CANCELED_RISK",
    "CANCELED_UNIT_TOO_SMALL",
    "EXPIRED",
)


def _in(values: Sequence[str]) -> str:
    return ", ".join(f"'{v}'" for v in values)


def upgrade() -> None:
    op.create_table(
        "shadow_pending_entries",
        sa.Column(
            "pending_entry_id",
            PGUUID(as_uuid=True),
            primary_key=True,
            server_default=UUID_PK_DEFAULT,
        ),
        sa.Column(
            "sequence",
            sa.BigInteger(),
            sa.Identity(always=True),
            nullable=False,
            unique=True,
        ),
        sa.Column("owner_id", sa.String(50), nullable=False),
        sa.Column(
            "execution_intent_id",
            PGUUID(as_uuid=True),
            sa.ForeignKey("execution_intents.execution_intent_id", ondelete="RESTRICT"),
            nullable=False,
            unique=True,
        ),
        sa.Column(
            "source_event_id",
            PGUUID(as_uuid=True),
            sa.ForeignKey("trader_position_events.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "trader_candidate_id",
            PGUUID(as_uuid=True),
            sa.ForeignKey("trader_candidates.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("source_wallet", sa.String(42), nullable=False),
        sa.Column("asset", sa.Text(), nullable=False),
        sa.Column("direction", sa.Text(), nullable=False),
        sa.Column("timer_started_at", TS, nullable=False),
        sa.Column("timer_expires_at", TS, nullable=False),
        sa.Column("base_unit", MONEY, nullable=False),
        sa.Column("fallback_maximum", MONEY, nullable=False),
        # Counted against capacity while the entry is active.
        sa.Column("reserved_notional", NOTIONAL, nullable=False),
        sa.Column("asset_authorization_state", sa.Text(), nullable=True),
        sa.Column("asset_risk_state", sa.Text(), nullable=False),
        sa.Column("asset_risk_evaluated_at", TS, nullable=False),
        sa.Column("signal_status", sa.Text(), nullable=False),
        sa.Column("entry_quality", sa.Text(), nullable=True),
        sa.Column("risk_result", sa.Text(), nullable=False),
        # Source freshness at the decision; T+60 never re-ages the source event.
        sa.Column("decision_event_age_seconds", sa.Numeric(20, 6), nullable=True),
        sa.Column("execution_mode", sa.Text(), nullable=False, server_default="SHADOW"),
        sa.Column(
            "created_at",
            TS,
            nullable=False,
            server_default=sa.text("clock_timestamp()"),
        ),
        sa.CheckConstraint(
            "direction IN ('LONG','SHORT')", name="ck_shadow_pending_entries_direction"
        ),
        sa.CheckConstraint(
            "timer_expires_at = timer_started_at + interval '60 seconds'",
            name="ck_shadow_pending_entries_timer_60s",
        ),
        sa.CheckConstraint(
            "reserved_notional > 0", name="ck_shadow_pending_entries_reserved"
        ),
        sa.CheckConstraint(
            "execution_mode = 'SHADOW'", name="ck_shadow_pending_entries_shadow_only"
        ),
    )
    op.create_index(
        "ix_shadow_pending_entries_owner_sequence",
        "shadow_pending_entries",
        ["owner_id", sa.text("sequence DESC")],
    )

    op.create_table(
        "shadow_pending_entry_events",
        sa.Column(
            "id", PGUUID(as_uuid=True), primary_key=True, server_default=UUID_PK_DEFAULT
        ),
        sa.Column(
            "sequence",
            sa.BigInteger(),
            sa.Identity(always=True),
            nullable=False,
            unique=True,
        ),
        sa.Column(
            "pending_entry_id",
            PGUUID(as_uuid=True),
            sa.ForeignKey(
                "shadow_pending_entries.pending_entry_id", ondelete="RESTRICT"
            ),
            nullable=False,
        ),
        sa.Column("owner_id", sa.String(50), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        # USER_OVERRIDE_RECEIVED only (contract 3.6).
        sa.Column("client_request_id", PGUUID(as_uuid=True), nullable=True),
        sa.Column("sizing_choice", sa.Text(), nullable=True),
        sa.Column("preset_id", sa.Text(), nullable=True),
        sa.Column("requested_amount", MONEY, nullable=True),
        sa.Column("execute_now", sa.Boolean(), nullable=True),
        # The T+60 re-evaluation (a child execution intent), when there was one.
        sa.Column(
            "result_intent_id",
            PGUUID(as_uuid=True),
            sa.ForeignKey("execution_intents.execution_intent_id", ondelete="RESTRICT"),
            nullable=True,
        ),
        sa.Column(
            "detail", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")
        ),
        sa.Column("execution_mode", sa.Text(), nullable=False, server_default="SHADOW"),
        sa.Column(
            "created_at",
            TS,
            nullable=False,
            server_default=sa.text("clock_timestamp()"),
        ),
        sa.CheckConstraint(
            f"status IN ('{OVERRIDE}', {_in(TERMINAL_STATUSES)})",
            name="ck_shadow_pending_entry_events_status",
        ),
        sa.CheckConstraint(
            f"(status = '{OVERRIDE}') = (client_request_id IS NOT NULL "
            "AND sizing_choice IS NOT NULL AND execute_now IS NOT NULL)",
            name="ck_shadow_pending_entry_events_override_fields",
        ),
        sa.CheckConstraint(
            "sizing_choice IS NULL OR sizing_choice IN ('BASE_UNIT','PRESET','CUSTOM')",
            name="ck_shadow_pending_entry_events_sizing_choice",
        ),
        sa.CheckConstraint(
            "(sizing_choice = 'PRESET' AND preset_id IS NOT NULL) "
            "OR (sizing_choice IS DISTINCT FROM 'PRESET' AND preset_id IS NULL)",
            name="ck_shadow_pending_entry_events_preset",
        ),
        sa.CheckConstraint(
            "preset_id IS NULL OR preset_id IN ('BASE_UNIT','FALLBACK_MAX')",
            name="ck_shadow_pending_entry_events_preset_id",
        ),
        sa.CheckConstraint(
            "requested_amount IS NULL OR requested_amount > 0",
            name="ck_shadow_pending_entry_events_amount",
        ),
        sa.CheckConstraint(
            "result_intent_id IS NULL OR status <> 'USER_OVERRIDE_RECEIVED'",
            name="ck_shadow_pending_entry_events_result",
        ),
        sa.CheckConstraint(
            "status <> 'EXECUTED_SHADOW' OR result_intent_id IS NOT NULL",
            name="ck_shadow_pending_entry_events_executed_result",
        ),
        sa.CheckConstraint(
            "execution_mode = 'SHADOW'",
            name="ck_shadow_pending_entry_events_shadow_only",
        ),
    )
    op.create_index(
        "uq_shadow_pending_entry_events_one_override",
        "shadow_pending_entry_events",
        ["pending_entry_id"],
        unique=True,
        postgresql_where=sa.text(f"status = '{OVERRIDE}'"),
    )
    op.create_index(
        "uq_shadow_pending_entry_events_one_terminal",
        "shadow_pending_entry_events",
        ["pending_entry_id"],
        unique=True,
        postgresql_where=sa.text(f"status <> '{OVERRIDE}'"),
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
