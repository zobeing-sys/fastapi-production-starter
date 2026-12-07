"""PostgreSQL regression tests for advisory-lock evidence verification."""

import pytest
from sqlalchemy import text

from app.db.session import create_engine_from_settings
from app.workers.position_monitor_worker import advisory_lock_is_held


@pytest.mark.integration
def test_advisory_lock_evidence_query_executes_and_verifies_lock(migrated_postgres):
    """The parameterized pg_locks query must execute against real PostgreSQL."""
    engine = create_engine_from_settings(migrated_postgres)
    lock_key = 74021998
    try:
        with engine.connect() as owner_connection:
            backend_pid = owner_connection.execute(
                text("SELECT pg_backend_pid()")
            ).scalar_one()
            acquired = owner_connection.execute(
                text("SELECT pg_try_advisory_lock(:key)"),
                {"key": lock_key},
            ).scalar_one()
            owner_connection.commit()
            assert acquired is True
            try:
                with engine.connect() as observer_connection:
                    assert advisory_lock_is_held(
                        observer_connection, backend_pid, lock_key
                    ) is True
                    assert advisory_lock_is_held(
                        observer_connection, backend_pid, lock_key + 1
                    ) is False
            finally:
                owner_connection.execute(
                    text("SELECT pg_advisory_unlock(:key)"),
                    {"key": lock_key},
                )
                owner_connection.commit()
    finally:
        engine.dispose()
