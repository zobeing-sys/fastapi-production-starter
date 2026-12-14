"""Day-2 B1 migration 0024 round trip (T27). Leaves the database at head."""

from __future__ import annotations

import pytest
from alembic import command
from sqlalchemy import inspect, text

from app.db.session import create_engine_from_settings
from tests.helpers import alembic_config

pytestmark = pytest.mark.integration
DAY2_TABLES = {"policy_versions", "capital_configurations", "execution_intents"}


def test_day2_migration_downgrades_to_0023_and_back(migrated_postgres) -> None:
    config = alembic_config()
    engine = create_engine_from_settings(migrated_postgres)
    try:
        command.downgrade(config, "0023_asset_risk_signed_cert")
        engine.dispose()
        assert not DAY2_TABLES & set(inspect(engine).get_table_names())
        with engine.connect() as connection:
            assert (
                connection.execute(
                    text(
                        "SELECT count(*) FROM pg_proc "
                        "WHERE proname = 'fomocopy_reject_mutation'"
                    )
                ).scalar_one()
                == 1
            )
            triggers = set(
                connection.execute(
                    text("SELECT tgname FROM pg_trigger WHERE NOT tgisinternal")
                ).scalars()
            )
            assert {
                "audit_events_append_only",
                "asset_risk_certifications_append_only",
            } <= triggers
    finally:
        command.upgrade(config, "head")
        engine.dispose()
    assert DAY2_TABLES <= set(inspect(engine).get_table_names())
    with engine.connect() as connection:
        triggers = set(
            connection.execute(
                text("SELECT tgname FROM pg_trigger WHERE NOT tgisinternal")
            ).scalars()
        )
    engine.dispose()
    for table in DAY2_TABLES:
        assert {f"{table}_append_only", f"{table}_no_truncate"} <= triggers
