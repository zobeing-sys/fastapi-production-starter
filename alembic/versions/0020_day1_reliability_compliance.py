"""Day-1 reliability: signal state machine, transition history, provider
rate-limit evidence and market-feed connection events.

Revision ID: 0020_day1_reliability
Revises: 0019_discovery_lifecycle_audit

Additive only. No existing row is modified and no evidence is seeded:

- market_feed_freshness gains last_connected_at, last_disconnected_at and
  disconnect_count so a disconnect followed by a fast reconnect between two
  evaluations is still visible as an outage (and therefore still needs
  reconciliation before RECOVERED).
- signal_states holds the current signal state per (feed_class, subject).
- signal_state_transitions is the append-only history of meaningful state
  changes (one row per actual change, never one per evaluation).
- provider_rate_limit_status is the shared control row per provider
  (declared budget and unit, provider throttle, recovery flag, last P0
  denial). A provider with no declared budget is stored with
  limit_known = false (fail closed).
- provider_rate_limit_ledger is the durable, cross-process consumption
  ledger: every admitted provider request reserves its documented weight
  here, so every worker process shares one budget.
- wallet_source_evidence gains backfill retry state (failures, next
  attempt, last error) so bounded exponential backoff survives restarts.

OBSERVATION ONLY. NO TRADING.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0020_day1_reliability"
down_revision: str | None = "0019_discovery_lifecycle_audit"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSONB = postgresql.JSONB()
TS = sa.DateTime(timezone=True)

SIGNAL_STATES = (
    "'LIVE','SUSPECTED_STALE','DEGRADED','DISCONNECTED','RECONNECTING',"
    "'BACKFILLING','RECONCILING','RECOVERED'"
)
# RETIRED is only a transition target: monitoring of the subject ended
# (for example consent revoked), so its live row is removed.
TRANSITION_TARGETS = SIGNAL_STATES + ",'RETIRED'"
SIGNAL_FEED_CLASSES = "'MARKET_DATA_FEED','SOURCE_USER_FEED'"


def upgrade() -> None:
    op.add_column(
        "market_feed_freshness", sa.Column("last_connected_at", TS, nullable=True)
    )
    op.add_column(
        "market_feed_freshness",
        sa.Column("last_disconnected_at", TS, nullable=True),
    )
    op.add_column(
        "market_feed_freshness",
        sa.Column(
            "disconnect_count", sa.BigInteger(), nullable=False, server_default="0"
        ),
    )
    op.create_check_constraint(
        "ck_market_feed_freshness_disconnects",
        "market_feed_freshness",
        "disconnect_count >= 0",
    )

    op.create_table(
        "signal_states",
        sa.Column("feed_class", sa.Text(), primary_key=True),
        sa.Column("subject_key", sa.Text(), primary_key=True),
        sa.Column("state", sa.Text(), nullable=False),
        sa.Column("previous_state", sa.Text(), nullable=True),
        sa.Column("entered_at", TS, nullable=False),
        sa.Column("evaluated_at", TS, nullable=False),
        sa.Column("outage_started_at", TS, nullable=True),
        sa.Column("recovery_started_at", TS, nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column(
            "detail", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")
        ),
        sa.CheckConstraint(
            f"feed_class IN ({SIGNAL_FEED_CLASSES})",
            name="ck_signal_states_feed_class",
        ),
        sa.CheckConstraint(
            f"state IN ({SIGNAL_STATES})", name="ck_signal_states_state"
        ),
        sa.CheckConstraint(
            f"previous_state IS NULL OR previous_state IN ({SIGNAL_STATES})",
            name="ck_signal_states_previous_state",
        ),
        # RECOVERED is only reachable from an outage that was reconciled.
        sa.CheckConstraint(
            "state <> 'RECOVERED' OR (outage_started_at IS NOT NULL "
            "AND recovery_started_at IS NOT NULL)",
            name="ck_signal_states_recovered_has_outage",
        ),
    )
    op.create_index(
        "ix_signal_states_state", "signal_states", ["feed_class", "state"]
    )

    op.create_table(
        "signal_state_transitions",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("feed_class", sa.Text(), nullable=False),
        sa.Column("subject_key", sa.Text(), nullable=False),
        sa.Column("from_state", sa.Text(), nullable=True),
        sa.Column("to_state", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("occurred_at", TS, nullable=False),
        sa.Column(
            "evidence", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")
        ),
        sa.CheckConstraint(
            f"feed_class IN ({SIGNAL_FEED_CLASSES})",
            name="ck_signal_state_transitions_feed_class",
        ),
        sa.CheckConstraint(
            f"to_state IN ({TRANSITION_TARGETS})",
            name="ck_signal_state_transitions_to_state",
        ),
        sa.CheckConstraint(
            f"from_state IS NULL OR from_state IN ({SIGNAL_STATES})",
            name="ck_signal_state_transitions_from_state",
        ),
        sa.CheckConstraint(
            "from_state IS DISTINCT FROM to_state",
            name="ck_signal_state_transitions_changed",
        ),
    )
    op.create_index(
        "ix_signal_state_transitions_subject",
        "signal_state_transitions",
        ["feed_class", "subject_key", "occurred_at"],
    )

    op.create_table(
        "provider_rate_limit_status",
        sa.Column("provider", sa.Text(), primary_key=True),
        sa.Column("limit_known", sa.Boolean(), nullable=False),
        sa.Column("budget_per_window", sa.Integer(), nullable=True),
        sa.Column("budget_unit", sa.Text(), nullable=False),
        sa.Column("window_seconds", sa.Integer(), nullable=False),
        sa.Column("used_in_window", sa.Integer(), nullable=False),
        sa.Column("recovery_active", sa.Boolean(), nullable=False),
        sa.Column("throttled_until", TS, nullable=True),
        sa.Column("last_p0_denied_at", TS, nullable=True),
        sa.Column(
            "used_by_priority", JSONB, nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "denied_by_priority", JSONB, nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("producer", sa.Text(), nullable=False),
        sa.Column("updated_at", TS, nullable=False),
        sa.CheckConstraint(
            "limit_known = (budget_per_window IS NOT NULL)",
            name="ck_provider_rate_limit_known",
        ),
        sa.CheckConstraint(
            "budget_per_window IS NULL OR budget_per_window > 0",
            name="ck_provider_rate_limit_positive",
        ),
        sa.CheckConstraint(
            "budget_unit IN ('WEIGHT','REQUESTS')",
            name="ck_provider_rate_limit_unit",
        ),
        sa.CheckConstraint(
            "window_seconds > 0 AND used_in_window >= 0",
            name="ck_provider_rate_limit_window",
        ),
    )


    op.create_table(
        "provider_rate_limit_ledger",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("provider", sa.Text(), nullable=False),
        sa.Column("priority", sa.SmallInteger(), nullable=False),
        sa.Column("work_class", sa.Text(), nullable=False),
        sa.Column("request_type", sa.Text(), nullable=False),
        # reserved_weight is taken before the request (worst case for
        # response-size-dependent endpoints); weight is the settled charge.
        sa.Column("reserved_weight", sa.Integer(), nullable=False),
        sa.Column("weight", sa.Integer(), nullable=False),
        sa.Column("settled", sa.Boolean(), nullable=False,
                  server_default=sa.false()),
        sa.Column("items", sa.Integer(), nullable=True),
        sa.Column("producer", sa.Text(), nullable=False),
        sa.Column("consumed_at", TS, nullable=False),
        sa.CheckConstraint(
            "priority BETWEEN 0 AND 3", name="ck_rate_limit_ledger_priority"
        ),
        sa.CheckConstraint(
            "weight >= 0 AND reserved_weight > 0 AND (items IS NULL OR items >= 0)",
            name="ck_rate_limit_ledger_weights",
        ),
    )
    op.create_index(
        "ix_rate_limit_ledger_window",
        "provider_rate_limit_ledger",
        ["provider", "consumed_at"],
    )

    op.add_column(
        "wallet_source_evidence",
        sa.Column(
            "backfill_failures", sa.Integer(), nullable=False, server_default="0"
        ),
    )
    op.add_column(
        "wallet_source_evidence",
        sa.Column("backfill_next_attempt_at", TS, nullable=True),
    )
    op.add_column(
        "wallet_source_evidence",
        sa.Column("backfill_last_failure_at", TS, nullable=True),
    )
    op.add_column(
        "wallet_source_evidence",
        sa.Column("backfill_last_error", sa.Text(), nullable=True),
    )
    op.create_check_constraint(
        "ck_wallet_source_evidence_backfill",
        "wallet_source_evidence",
        "backfill_failures >= 0 AND (backfill_last_error IS NULL "
        "OR length(backfill_last_error) <= 500)",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_wallet_source_evidence_backfill",
        "wallet_source_evidence",
        type_="check",
    )
    for column in ("backfill_last_error", "backfill_last_failure_at",
                   "backfill_next_attempt_at", "backfill_failures"):
        op.drop_column("wallet_source_evidence", column)
    op.drop_index(
        "ix_rate_limit_ledger_window", table_name="provider_rate_limit_ledger"
    )
    op.drop_table("provider_rate_limit_ledger")
    op.drop_table("provider_rate_limit_status")
    op.drop_index(
        "ix_signal_state_transitions_subject",
        table_name="signal_state_transitions",
    )
    op.drop_table("signal_state_transitions")
    op.drop_index("ix_signal_states_state", table_name="signal_states")
    op.drop_table("signal_states")
    op.drop_constraint(
        "ck_market_feed_freshness_disconnects",
        "market_feed_freshness",
        type_="check",
    )
    for column in ("disconnect_count", "last_disconnected_at", "last_connected_at"):
        op.drop_column("market_feed_freshness", column)
