"""
FomoCopy V1 - Asset Registry and Risk Events.

Phase: 2D/5

Revision ID: 0011_asset_risk
Revises: 0010_monitor_states

Creates:
- asset_registry
- asset_risk_events

Authorization and risk remain independent.

NO TRADING.
NO SIGNING.
NO ORDER EXECUTION.
NO FUNDS MOVEMENT.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

from sqlalchemy.dialects import postgresql


# ==================================================
# ALEMBIC REVISION
# ==================================================

revision: str = "0011_asset_risk"

down_revision: str | None = "0010_monitor_states"

branch_labels: str | Sequence[str] | None = None

depends_on: str | Sequence[str] | None = None


# ==================================================
# DATABASE TYPES
# ==================================================

UUID = postgresql.UUID(as_uuid=True)

TS = sa.DateTime(timezone=True)


# ==================================================
# UPGRADE
# ==================================================

def upgrade() -> None:

    # ==============================================
    # 1. ASSET REGISTRY
    # ==============================================

    op.create_table(
        "asset_registry",

        sa.Column(
            "id",
            UUID,
            primary_key=True,
            nullable=False,
        ),

        sa.Column(
            "asset_symbol",
            sa.String(100),
            nullable=False,
        ),

        sa.Column(
            "market_identifier",
            sa.String(255),
            nullable=False,
        ),

        sa.Column(
            "market_status",
            sa.String(50),
            nullable=False,
            server_default="UNKNOWN",
        ),

        # Authorization must be explicitly supplied.
        # The registry service applies initial policy.
        #
        # BTC, ETH, SOL -> LIVE_ELIGIBLE
        # Other assets -> SHADOW_ONLY
        #
        # LIVE_AUTHORIZED is never an initial state.

        sa.Column(
            "authorization_state",
            sa.String(50),
            nullable=False,
        ),

        sa.Column(
            "risk_state",
            sa.String(50),
            nullable=False,
            server_default="RISK_UNKNOWN",
        ),

        # JSON values are initialized by the
        # SQLAlchemy model or registry service.
        #
        # Missing risk evidence must never imply
        # RISK_NORMAL.

        sa.Column(
            "risk_coverage",
            sa.JSON(),
            nullable=False,
        ),

        sa.Column(
            "risk_categories",
            sa.JSON(),
            nullable=False,
        ),

        sa.Column(
            "first_seen_at",
            TS,
            nullable=False,
            server_default=sa.text("now()"),
        ),

        sa.Column(
            "last_market_update_at",
            TS,
            nullable=True,
        ),

        sa.Column(
            "last_risk_evaluated_at",
            TS,
            nullable=True,
        ),

        sa.Column(
            "risk_recheck_at",
            TS,
            nullable=True,
        ),

        sa.Column(
            "authorization_changed_at",
            TS,
            nullable=True,
        ),

        sa.Column(
            "authorization_changed_by",
            sa.String(255),
            nullable=True,
        ),

        sa.Column(
            "risk_policy_version",
            sa.String(50),
            nullable=False,
            server_default="2D-v1",
        ),

        sa.Column(
            "created_at",
            TS,
            nullable=False,
            server_default=sa.text("now()"),
        ),

        sa.Column(
            "updated_at",
            TS,
            nullable=False,
            server_default=sa.text("now()"),
        ),

        # ==========================================
        # REGISTRY CONSTRAINTS
        # ==========================================

        sa.UniqueConstraint(
            "market_identifier",
            name="uq_asset_registry_market_identifier",
        ),

        sa.CheckConstraint(
            "authorization_state IN ("
            "'DISCOVERED',"
            "'SHADOW_ONLY',"
            "'UNDER_REVIEW',"
            "'LIVE_ELIGIBLE',"
            "'LIVE_AUTHORIZED',"
            "'LIVE_AUTHORIZATION_REVOKED'"
            ")",
            name="ck_asset_registry_authorization",
        ),

        sa.CheckConstraint(
            "risk_state IN ("
            "'RISK_UNKNOWN',"
            "'RISK_NORMAL',"
            "'RISK_CAUTION',"
            "'RISK_HIGH',"
            "'RISK_BLOCKED'"
            ")",
            name="ck_asset_registry_risk",
        ),
    )

    # Index defined in AssetRegistry model.

    op.create_index(
        "ix_asset_registry_asset_symbol",
        "asset_registry",
        ["asset_symbol"],
    )

    # ==============================================
    # 2. ASSET RISK EVENTS
    # ==============================================

    op.create_table(
        "asset_risk_events",

        sa.Column(
            "id",
            UUID,
            primary_key=True,
            nullable=False,
        ),

        sa.Column(
            "asset_registry_id",
            UUID,
            sa.ForeignKey(
                "asset_registry.id",
                ondelete="RESTRICT",
            ),
            nullable=False,
        ),

        sa.Column(
            "asset",
            sa.String(100),
            nullable=False,
        ),

        sa.Column(
            "risk_category",
            sa.String(100),
            nullable=False,
        ),

        sa.Column(
            "severity",
            sa.String(20),
            nullable=False,
        ),

        sa.Column(
            "source",
            sa.String(100),
            nullable=False,
        ),

        sa.Column(
            "source_reference",
            sa.String(500),
            nullable=True,
        ),

        sa.Column(
            "observed_at",
            TS,
            nullable=False,
        ),

        sa.Column(
            "expires_at",
            TS,
            nullable=True,
        ),

        sa.Column(
            "evidence_summary",
            sa.Text(),
            nullable=False,
        ),

        sa.Column(
            "previous_risk_state",
            sa.String(30),
            nullable=True,
        ),

        sa.Column(
            "new_risk_state",
            sa.String(30),
            nullable=False,
        ),

        sa.Column(
            "review_status",
            sa.String(30),
            nullable=False,
            server_default="OPEN",
        ),

        sa.Column(
            "event_fingerprint",
            sa.String(64),
            nullable=False,
        ),

        sa.Column(
            "created_at",
            TS,
            nullable=False,
            server_default=sa.text("now()"),
        ),

        sa.Column(
            "updated_at",
            TS,
            nullable=False,
            server_default=sa.text("now()"),
        ),

        # ==========================================
        # RISK EVENT CONSTRAINTS
        # ==========================================

        sa.UniqueConstraint(
            "event_fingerprint",
            name="uq_asset_risk_events_fingerprint",
        ),

        sa.CheckConstraint(
            "severity IN ("
            "'CRITICAL',"
            "'HIGH',"
            "'WARNING',"
            "'INFO'"
            ")",
            name="ck_asset_risk_events_severity",
        ),

        sa.CheckConstraint(
            "review_status IN ("
            "'OPEN',"
            "'ACKNOWLEDGED',"
            "'RESOLVED',"
            "'REQUIRES_REVIEW'"
            ")",
            name="ck_asset_risk_events_review_status",
        ),

        sa.CheckConstraint(
            "previous_risk_state IS NULL OR "
            "previous_risk_state IN ("
            "'RISK_UNKNOWN',"
            "'RISK_NORMAL',"
            "'RISK_CAUTION',"
            "'RISK_HIGH',"
            "'RISK_BLOCKED'"
            ")",
            name="ck_asset_risk_events_previous_state",
        ),

        sa.CheckConstraint(
            "new_risk_state IN ("
            "'RISK_UNKNOWN',"
            "'RISK_NORMAL',"
            "'RISK_CAUTION',"
            "'RISK_HIGH',"
            "'RISK_BLOCKED'"
            ")",
            name="ck_asset_risk_events_new_state",
        ),
    )

    # ==============================================
    # RISK EVENT INDEXES
    # ==============================================

    op.create_index(
        "ix_asset_risk_events_asset_registry_id",
        "asset_risk_events",
        ["asset_registry_id"],
    )

    op.create_index(
        "ix_asset_risk_events_asset",
        "asset_risk_events",
        ["asset"],
    )

    op.create_index(
        "ix_asset_risk_events_risk_category",
        "asset_risk_events",
        ["risk_category"],
    )


# ==================================================
# DOWNGRADE
# ==================================================

def downgrade() -> None:

    # ==============================================
    # REMOVE RISK EVENTS FIRST
    # ==============================================

    op.drop_index(
        "ix_asset_risk_events_risk_category",
        table_name="asset_risk_events",
    )

    op.drop_index(
        "ix_asset_risk_events_asset",
        table_name="asset_risk_events",
    )

    op.drop_index(
        "ix_asset_risk_events_asset_registry_id",
        table_name="asset_risk_events",
    )

    op.drop_table(
        "asset_risk_events"
    )

    # ==============================================
    # REMOVE ASSET REGISTRY
    # ==============================================

    op.drop_index(
        "ix_asset_registry_asset_symbol",
        table_name="asset_registry",
    )

    op.drop_table(
        "asset_registry"
    )
