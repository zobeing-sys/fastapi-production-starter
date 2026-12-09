"""Day-1 remediation: source-event versioning, backfill evidence and
Nansen discovery budget accounting.

Revision ID: 0019_discovery_lifecycle_audit
Revises: 0018_day1_final_compliance

Additive only. Historical rows are preserved:

- trader_position_events gains source_normalization_version,
  processing_status, source_fill_id, source_order_id and detected_price.
  Rows written before this revision keep source_normalization_version
  NULL (they were produced before versioning existed; no version is
  invented for them). Their processing_status is derived only from the
  evidence they already store (raw_evidence.kind). Fill and order IDs and
  the fill price are copied only from the raw Hyperliquid fill already
  stored on historical backfill events; nothing is fabricated.
- trader_position_backfills gains started_at, snapshots_processed,
  state_before and state_after. They stay NULL on historical runs, which
  did not measure them.
- trader_discovery_refreshes gains trigger, pages_requested and
  credits_reserved so the scheduled refresh can enforce the daily credit
  budget from durable records.

OBSERVATION ONLY. NO TRADING.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0019_discovery_lifecycle_audit"
down_revision: str | None = "0018_day1_final_compliance"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSONB = postgresql.JSONB()
TS = sa.DateTime(timezone=True)

EVENT_PROCESSING_STATUSES = "'APPLIED','RECOVERED','CONVERGED'"
REFRESH_TRIGGERS = "'MANUAL','SCHEDULED'"
NUMERIC_TEXT = r"^[0-9]+(\.[0-9]+)?$"


def upgrade() -> None:
    # ---- source events -------------------------------------------------
    op.add_column(
        "trader_position_events",
        sa.Column("source_normalization_version", sa.String(64), nullable=True),
    )
    op.add_column(
        "trader_position_events",
        sa.Column(
            "processing_status",
            sa.String(24),
            nullable=False,
            server_default="APPLIED",
        ),
    )
    op.add_column(
        "trader_position_events",
        sa.Column("source_fill_id", sa.String(255), nullable=True),
    )
    op.add_column(
        "trader_position_events",
        sa.Column("source_order_id", sa.String(255), nullable=True),
    )
    op.add_column(
        "trader_position_events",
        sa.Column("detected_price", sa.Numeric(36, 18), nullable=True),
    )

    # Derive status for historical rows from evidence they already hold.
    op.execute(sa.text("""
        UPDATE trader_position_events
        SET processing_status = CASE raw_evidence ->> 'kind'
            WHEN 'historical_fill' THEN 'RECOVERED'
            WHEN 'state_convergence' THEN 'CONVERGED'
            ELSE 'APPLIED'
        END
    """))
    # Copy identifiers and price only from the stored raw Hyperliquid fill.
    op.execute(sa.text(f"""
        UPDATE trader_position_events
        SET source_fill_id = NULLIF(raw_evidence -> 'fill' ->> 'tid', ''),
            source_order_id = NULLIF(raw_evidence -> 'fill' ->> 'oid', ''),
            detected_price = CASE
                WHEN (raw_evidence -> 'fill' ->> 'px') ~ '{NUMERIC_TEXT}'
                     AND CAST(raw_evidence -> 'fill' ->> 'px' AS numeric) > 0
                THEN CAST(raw_evidence -> 'fill' ->> 'px' AS numeric)
            END
        WHERE raw_evidence ->> 'kind' = 'historical_fill'
    """))

    op.create_check_constraint(
        "ck_trader_position_events_processing_status",
        "trader_position_events",
        f"processing_status IN ({EVENT_PROCESSING_STATUSES})",
    )
    op.create_check_constraint(
        "ck_trader_position_events_detected_price",
        "trader_position_events",
        "detected_price IS NULL OR detected_price > 0",
    )
    op.create_index(
        "ix_trader_position_events_source_fill_id",
        "trader_position_events",
        ["source_fill_id"],
    )

    # ---- backfill evidence --------------------------------------------
    op.add_column(
        "trader_position_backfills",
        sa.Column("started_at", TS, nullable=True),
    )
    op.add_column(
        "trader_position_backfills",
        sa.Column("snapshots_processed", sa.Integer(), nullable=True),
    )
    op.add_column(
        "trader_position_backfills",
        sa.Column("state_before", JSONB, nullable=True),
    )
    op.add_column(
        "trader_position_backfills",
        sa.Column("state_after", JSONB, nullable=True),
    )
    op.create_check_constraint(
        "ck_trader_position_backfills_snapshots",
        "trader_position_backfills",
        "snapshots_processed IS NULL OR snapshots_processed >= 0",
    )

    # ---- discovery budget accounting ----------------------------------
    op.add_column(
        "trader_discovery_refreshes",
        sa.Column(
            "trigger", sa.String(16), nullable=False, server_default="MANUAL"
        ),
    )
    op.add_column(
        "trader_discovery_refreshes",
        sa.Column(
            "pages_requested", sa.Integer(), nullable=False, server_default="0"
        ),
    )
    op.add_column(
        "trader_discovery_refreshes",
        sa.Column("credits_reserved", sa.Integer(), nullable=True),
    )
    op.create_check_constraint(
        "ck_trader_refresh_trigger",
        "trader_discovery_refreshes",
        f"trigger IN ({REFRESH_TRIGGERS})",
    )
    op.create_check_constraint(
        "ck_trader_refresh_pages",
        "trader_discovery_refreshes",
        "pages_requested >= 0",
    )
    op.create_check_constraint(
        "ck_trader_refresh_credits_reserved",
        "trader_discovery_refreshes",
        "credits_reserved IS NULL OR credits_reserved >= 0",
    )


def downgrade() -> None:
    for name in (
        "ck_trader_refresh_credits_reserved",
        "ck_trader_refresh_pages",
        "ck_trader_refresh_trigger",
    ):
        op.drop_constraint(name, "trader_discovery_refreshes", type_="check")
    op.drop_column("trader_discovery_refreshes", "credits_reserved")
    op.drop_column("trader_discovery_refreshes", "pages_requested")
    op.drop_column("trader_discovery_refreshes", "trigger")

    op.drop_constraint(
        "ck_trader_position_backfills_snapshots",
        "trader_position_backfills",
        type_="check",
    )
    for column in ("state_after", "state_before", "snapshots_processed",
                   "started_at"):
        op.drop_column("trader_position_backfills", column)

    op.drop_index(
        "ix_trader_position_events_source_fill_id",
        table_name="trader_position_events",
    )
    for name in (
        "ck_trader_position_events_detected_price",
        "ck_trader_position_events_processing_status",
    ):
        op.drop_constraint(name, "trader_position_events", type_="check")
    for column in ("detected_price", "source_order_id", "source_fill_id",
                   "processing_status", "source_normalization_version"):
        op.drop_column("trader_position_events", column)
