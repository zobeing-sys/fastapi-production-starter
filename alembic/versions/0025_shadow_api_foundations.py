"""Day-2 (Prompt 3) B2 foundations: Shadow API idempotency, trader pause,
restart-safe decision identity.

SHADOW ONLY. Both new tables are append-only (trigger function owned by 0023).

- shadow_api_requests: one row per accepted Shadow POST. The same
  ``client_request_id`` returns the stored result instead of acting twice.
- shadow_trader_pause_events: owner pause / resume of new Shadow risk per
  trader. The current state is the row with the highest ``sequence``.
- uq_execution_intents_primary_decision: one primary decision per source event
  and normalized type, so a restarted consumer cannot decide an event twice. A
  REVERSAL still yields two rows (FULL_CLOSE, then OPEN), and later
  re-evaluations link to their primary row through ``parent_intent_id``.

Revision ID: 0025_shadow_api_foundations
Revises: 0024_day2_foundations
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID

revision: str = "0025_shadow_api_foundations"
down_revision: str | None = "0024_day2_foundations"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TS = sa.DateTime(timezone=True)
UUID_PK_DEFAULT = sa.text("gen_random_uuid()")
APPEND_ONLY_TABLES = ("shadow_api_requests", "shadow_trader_pause_events")


def upgrade() -> None:
    op.create_table(
        "shadow_api_requests",
        sa.Column(
            "id", PGUUID(as_uuid=True), primary_key=True, server_default=UUID_PK_DEFAULT
        ),
        sa.Column("owner_id", sa.String(50), nullable=False),
        sa.Column("client_request_id", PGUUID(as_uuid=True), nullable=False),
        sa.Column("operation", sa.Text(), nullable=False),
        sa.Column("request_hash", sa.Text(), nullable=False),
        sa.Column("response_status", sa.Integer(), nullable=False),
        sa.Column("response_data", JSONB, nullable=False),
        sa.Column(
            "created_at",
            TS,
            nullable=False,
            server_default=sa.text("clock_timestamp()"),
        ),
        sa.UniqueConstraint(
            "owner_id", "client_request_id", name="uq_shadow_api_requests_owner_request"
        ),
        sa.CheckConstraint(
            "request_hash ~ '^[0-9a-f]{64}$'",
            name="ck_shadow_api_requests_hash_sha256",
        ),
        sa.CheckConstraint(
            "response_status BETWEEN 200 AND 299",
            name="ck_shadow_api_requests_success_only",
        ),
    )

    op.create_table(
        "shadow_trader_pause_events",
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
        sa.Column("owner_id", sa.String(50), nullable=False),
        sa.Column(
            "trader_candidate_id",
            PGUUID(as_uuid=True),
            sa.ForeignKey("trader_candidates.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("new_risk_paused", sa.Boolean(), nullable=False),
        sa.Column("client_request_id", PGUUID(as_uuid=True), nullable=False),
        sa.Column("execution_mode", sa.Text(), nullable=False, server_default="SHADOW"),
        sa.Column(
            "created_at",
            TS,
            nullable=False,
            server_default=sa.text("clock_timestamp()"),
        ),
        sa.CheckConstraint(
            "execution_mode = 'SHADOW'",
            name="ck_shadow_trader_pause_events_shadow_only",
        ),
    )
    op.create_index(
        "ix_shadow_trader_pause_events_current",
        "shadow_trader_pause_events",
        ["owner_id", "trader_candidate_id", sa.text("sequence DESC")],
    )

    op.create_index(
        "uq_execution_intents_primary_decision",
        "execution_intents",
        ["source_event_id", "normalized_event_type"],
        unique=True,
        postgresql_where=sa.text("parent_intent_id IS NULL"),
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
    op.drop_index(
        "uq_execution_intents_primary_decision", table_name="execution_intents"
    )
    for table in reversed(APPEND_ONLY_TABLES):
        op.drop_table(table)
