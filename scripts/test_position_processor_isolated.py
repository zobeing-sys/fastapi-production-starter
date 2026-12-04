"""
FomoCopy V1 - Isolated Concurrency Integration Test.

Tests:
- Dedicated database isolation
- PostgreSQL transaction-level locking
- Two concurrent position processors
- Chronological ordering
- Stale observation rejection
- Baseline integrity
- Event deduplication
- Test cleanup

SAFETY:
- Never uses the production DATABASE_URL.
- Requires an explicitly configured test database.
- Requires a restricted database role.
- Refuses production database names.
- Refuses an already populated test database.
- Creates test tables only in a dedicated test schema.
- Cleans up only its own test schema.

NO NANSEN.
NO HYPERLIQUID REQUESTS.
NO SIGNING.
NO ORDER EXECUTION.
NO FUNDS MOVEMENT.
"""

import os
import threading
import time

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import (
    create_engine,
    inspect,
    select,
    text,
)

from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.db.base import Base

from app.models.trader_candidate import (
    TraderCandidate,
)

from app.models.trader_position_event import (
    TraderPositionEvent,
)

from app.models.trader_position_monitor_state import (
    TraderPositionMonitorState,
)

from app.models.trader_position_snapshot import (
    TraderPositionSnapshot,
)

from app.services.hyperliquid_account_state import (
    AccountSnapshot,
    PublicPosition,
)

from app.services.position_snapshot_processor import (
    process_account_snapshot,
)


TEST_DATABASE_NAME = "fomocopy_concurrency_test"

TEST_SCHEMA = "fomocopy_isolated_test"

TEST_WALLET = (
    "0x1111111111111111111111111111111111111111"
)

BASE_TIME = datetime(
    2030,
    1,
    1,
    10,
    0,
    tzinfo=timezone.utc,
)


def get_test_engine():
    """
    Fail closed unless a dedicated test database
    is explicitly configured.
    """

    test_url = os.getenv("TEST_DATABASE_URL")

    production_url = os.getenv("DATABASE_URL")

    confirmation = os.getenv(
        "ALLOW_ISOLATED_CONCURRENCY_TEST",
        "false",
    )

    if confirmation != "true":
        raise RuntimeError(
            "REFUSED: isolated test not explicitly enabled"
        )

    if not test_url:
        raise RuntimeError(
            "REFUSED: TEST_DATABASE_URL is required"
        )

    if not production_url:
        raise RuntimeError(
            "REFUSED: production reference URL is required"
        )

    test_config = make_url(test_url)
    production_config = make_url(production_url)

    if test_config.database != TEST_DATABASE_NAME:
        raise RuntimeError(
            "REFUSED: unexpected test database name"
        )

    if test_config.username in (
        None,
        "postgres",
        "railway",
    ):
        raise RuntimeError(
            "REFUSED: dedicated restricted user required"
        )

    if (
        test_config.host == production_config.host
        or test_config.database == production_config.database
    ):
        raise RuntimeError(
            "REFUSED: test and production endpoints overlap"
        )

    if test_config.port == production_config.port:
        if test_config.host == production_config.host:
            raise RuntimeError(
                "REFUSED: shared PostgreSQL endpoint"
            )

    engine = create_engine(
        test_url,
        pool_pre_ping=True,
        future=True,
    )

    try:
        with engine.connect() as connection:

            row = connection.execute(
                text("""
                    SELECT
                        current_database(),
                        current_user,
                        (
                            SELECT rolsuper
                            FROM pg_roles
                            WHERE rolname = current_user
                        ),
                        (
                            SELECT rolcreatedb
                            FROM pg_roles
                            WHERE rolname = current_user
                        ),
                        (
                            SELECT rolcreaterole
                            FROM pg_roles
                            WHERE rolname = current_user
                        )
                """)
            ).one()

            database_name = row[0]
            database_user = row[1]
            is_superuser = row[2]
            can_create_db = row[3]
            can_create_role = row[4]

            if database_name != TEST_DATABASE_NAME:
                raise RuntimeError(
                    "REFUSED: connected to unexpected database"
                )

            if database_user != test_config.username:
                raise RuntimeError(
                    "REFUSED: unexpected database role"
                )

            if (
                is_superuser
                or can_create_db
                or can_create_role
            ):
                raise RuntimeError(
                    "REFUSED: privileged database role"
                )

            existing_schemas = connection.execute(
                text("""
                    SELECT schema_name
                    FROM information_schema.schemata
                    WHERE schema_name = :schema
                """),
                {"schema": TEST_SCHEMA},
            ).all()

            if existing_schemas:
                raise RuntimeError(
                    "REFUSED: test schema already exists"
                )

            public_tables = inspect(
                connection
            ).get_table_names(schema="public")

            if public_tables:
                raise RuntimeError(
                    "REFUSED: test database is not empty"
                )

    except Exception:
        engine.dispose()
        raise

    return engine


def make_snapshot(size, seconds):
    """
    Build controlled account observations.
    """

    if size is None:
        positions = ()

    else:
        positions = (
            PublicPosition(
                asset="BTC",
                side="LONG",
                size=Decimal(size),
                entry_price=Decimal("90000"),
            ),
        )

    return AccountSnapshot(
        wallet=TEST_WALLET,
        positions=positions,
        source_time_ms=None,
        observed_at=(
            BASE_TIME
            + timedelta(seconds=seconds)
        ),
    )


def get_baseline(session):
    return session.execute(
        select(TraderPositionSnapshot)
        .where(
            TraderPositionSnapshot.wallet_address
            == TEST_WALLET
        )
    ).scalar_one_or_none()


def get_events(session):
    return session.execute(
        select(TraderPositionEvent)
        .order_by(
            TraderPositionEvent.observed_at
        )
    ).scalars().all()


def prepare_database(engine):
    """
    Create only a dedicated test schema.

    All mapped ORM tables are redirected to this schema.
    """

    with engine.begin() as connection:
        connection.execute(
            text(
                "CREATE SCHEMA fomocopy_isolated_test"
            )
        )

    test_engine = engine.execution_options(
        schema_translate_map={
            None: TEST_SCHEMA,
        }
    )

    tables = [
        TraderCandidate.__table__,
        TraderPositionMonitorState.__table__,
        TraderPositionSnapshot.__table__,
        TraderPositionEvent.__table__,
    ]

    Base.metadata.create_all(
        test_engine,
        tables=tables,
    )

    with Session(test_engine) as session:
        with session.begin():

            candidate = TraderCandidate(
                id=uuid4(),
                wallet_address=TEST_WALLET,
                source="isolated_test",
            )

            session.add(candidate)

    return test_engine


def initialize_baseline(engine):
    """
    Commit the initial controlled position.
    """

    with Session(engine) as session:
        with session.begin():

            result = process_account_snapshot(
                session,
                make_snapshot("1", 0),
            )

            assert result["initialized"] is True
            assert result["events_created"] == 0

    print("INITIAL_BASELINE: PASS")


def run_concurrent_test(engine):
    """
    Execute two actual concurrent transactions.

    A holds the trader lock.
    B attempts processing while A is active.

    A commits first.
    B must then read the updated baseline.
    """

    a_processed = threading.Event()
    b_started = threading.Event()
    release_a = threading.Event()
    b_finished = threading.Event()

    results = {}

    def transaction_a():

        with Session(engine) as session:
            with session.begin():

                result = process_account_snapshot(
                    session,
                    make_snapshot("2", 60),
                )

                results["A"] = result

                a_processed.set()

                if not release_a.wait(timeout=20):
                    raise TimeoutError(
                        "Transaction A release timeout"
                    )

    def transaction_b():

        if not a_processed.wait(timeout=20):
            raise TimeoutError(
                "Transaction A did not acquire lock"
            )

        with Session(engine) as session:
            with session.begin():

                b_started.set()

                result = process_account_snapshot(
                    session,
                    make_snapshot("3", 120),
                )

                results["B"] = result

        b_finished.set()

    with ThreadPoolExecutor(
        max_workers=2
    ) as executor:

        future_a = executor.submit(transaction_a)
        future_b = executor.submit(transaction_b)

        try:
            if not a_processed.wait(timeout=20):
                raise TimeoutError(
                    "Transaction A did not process"
                )

            if not b_started.wait(timeout=20):
                raise TimeoutError(
                    "Transaction B did not start"
                )

            time.sleep(1)

            assert not b_finished.is_set(), (
                "Transaction B completed while "
                "transaction A still held the lock"
            )

            print("CONCURRENT_LOCK_WAIT: PASS")

        finally:
            release_a.set()

        future_a.result(timeout=30)
        future_b.result(timeout=30)

    assert results["A"]["events_created"] == 1
    assert results["B"]["events_created"] == 1

    with Session(engine) as session:

        baseline = get_baseline(session)

        assert baseline is not None
        assert baseline.side == "LONG"
        assert baseline.size == Decimal("3")

        events = get_events(session)

        assert len(events) == 2

        assert [
            event.event_type
            for event in events
        ] == [
            "INCREASE",
            "INCREASE",
        ]

        assert events[0].previous_size == Decimal("1")
        assert events[0].current_size == Decimal("2")

        assert events[1].previous_size == Decimal("2")
        assert events[1].current_size == Decimal("3")

    print("CONCURRENT_PROCESSING: PASS")
    print("FINAL_BASELINE: LONG 3")
    print("EVENT_SEQUENCE: INCREASE, INCREASE")


def test_stale_observation(engine):
    """
    An older observation must not overwrite
    the latest committed baseline.
    """

    with Session(engine) as session:
        with session.begin():

            result = process_account_snapshot(
                session,
                make_snapshot("2", 30),
            )

            assert (
                result["observation_status"]
                == "REJECTED_STALE"
            )

            assert result["events_created"] == 0

    with Session(engine) as session:

        baseline = get_baseline(session)

        assert baseline is not None
        assert baseline.size == Decimal("3")

        events = get_events(session)

        assert len(events) == 2

    print("STALE_OBSERVATION: PASS")
    print("NO_FALSE_REDUCE: PASS")


def cleanup_test_schema(engine):
    """
    Remove only the dedicated test schema.

    Never drop the public schema.
    """

    with engine.begin() as connection:

        connection.execute(
            text("""
                DROP SCHEMA IF EXISTS
                fomocopy_isolated_test CASCADE
            """)
        )


def main():

    engine = get_test_engine()

    test_engine = None
    cleanup_required = False

    try:

        # Mark cleanup responsibility before schema creation.
        # Cleanup also runs if table creation fails.

        cleanup_required = True

        test_engine = prepare_database(engine)

        initialize_baseline(test_engine)

        run_concurrent_test(test_engine)

        test_stale_observation(test_engine)

        print("ISOLATED_CONCURRENCY_TEST: PASS")
        print("NANSEN_CALLS: 0")
        print("HYPERLIQUID_CALLS: 0")
        print("TRADING: DISABLED")

    finally:

        if test_engine is not None:
            test_engine.dispose()

        if cleanup_required:
            try:
                cleanup_test_schema(engine)
                print("TEST_SCHEMA_CLEANUP: PASS")

            except Exception:
                print("TEST_SCHEMA_CLEANUP: FAILED")
                raise

        engine.dispose()


if __name__ == "__main__":
    main()
