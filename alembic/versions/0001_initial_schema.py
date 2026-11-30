"""Initial Alembic schema baseline.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-10-17

Application tables are added in later stages. This revision installs
Alembic version tracking without creating domain tables.
"""

from collections.abc import Sequence

revision: str = "0001_initial_schema"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
