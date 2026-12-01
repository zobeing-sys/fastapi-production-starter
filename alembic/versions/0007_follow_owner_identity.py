"""
Replace starter user identity with FomoCopy owner identity.

Revision ID: 0007_follow_owner_identity
Revises: 0006_trader_follows

This migration is allowed only while trader_follows
contains no Follow relationships.

FOLLOW != COPY
FOLLOW != LIVE MONITORING
FOLLOW != TRADING
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op
from sqlalchemy.dialects import postgresql


revision: str = "0007_follow_owner_identity"

down_revision: str | None = "0006_trader_follows"

branch_labels: str | Sequence[str] | None = None

depends_on: str | Sequence[str] | None = None


def _require_empty_table() -> None:
    """
    Fail safely if Follow data already exists.

    Existing relationships must never be silently
    reassigned to another owner.
    """

    connection = op.get_bind()

    count = connection.execute(
        sa.text(
            "SELECT count(*) "
            "FROM trader_follows"
        )
    ).scalar_one()

    if count != 0:
        raise RuntimeError(
            "Migration 0007 requires an empty "
            "trader_follows table"
        )


def upgrade() -> None:
    """
    Replace starter user_id with the FomoCopy V1 owner_id.

    Current personal V1 owner:
        primary
    """

    _require_empty_table()

    op.drop_index(
        "ix_trader_follows_user_status",
        table_name="trader_follows",
    )

    op.drop_index(
        "ix_trader_follows_user_id",
        table_name="trader_follows",
    )

    op.drop_constraint(
        "uq_trader_follows_user_trader",
        "trader_follows",
        type_="unique",
    )

    op.drop_constraint(
        "trader_follows_user_id_fkey",
        "trader_follows",
        type_="foreignkey",
    )

    op.drop_column(
        "trader_follows",
        "user_id",
    )

    op.add_column(
        "trader_follows",
        sa.Column(
            "owner_id",
            sa.String(length=50),
            nullable=False,
            server_default="primary",
        ),
    )

    op.create_unique_constraint(
        "uq_trader_follows_owner_trader",
        "trader_follows",
        [
            "owner_id",
            "trader_candidate_id",
        ],
    )

    op.create_check_constraint(
        "ck_trader_follows_owner_v1",
        "trader_follows",
        "owner_id = 'primary'",
    )

    op.create_index(
        "ix_trader_follows_owner_status",
        "trader_follows",
        [
            "owner_id",
            "status",
        ],
    )


def downgrade() -> None:
    """
    Restore the starter user relationship.

    Downgrade is permitted only while trader_follows
    remains empty because no users.id value can be
    inferred safely.
    """

    _require_empty_table()

    op.drop_index(
        "ix_trader_follows_owner_status",
        table_name="trader_follows",
    )

    op.drop_constraint(
        "ck_trader_follows_owner_v1",
        "trader_follows",
        type_="check",
    )

    op.drop_constraint(
        "uq_trader_follows_owner_trader",
        "trader_follows",
        type_="unique",
    )

    op.drop_column(
        "trader_follows",
        "owner_id",
    )

    op.add_column(
        "trader_follows",
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            nullable=False,
        ),
    )

    op.create_foreign_key(
        "trader_follows_user_id_fkey",
        "trader_follows",
        "users",
        ["user_id"],
        ["id"],
        ondelete="CASCADE",
    )

    op.create_unique_constraint(
        "uq_trader_follows_user_trader",
        "trader_follows",
        [
            "user_id",
            "trader_candidate_id",
        ],
    )

    op.create_index(
        "ix_trader_follows_user_id",
        "trader_follows",
        ["user_id"],
    )

    op.create_index(
        "ix_trader_follows_user_status",
        "trader_follows",
        [
            "user_id",
            "status",
        ],
    )
