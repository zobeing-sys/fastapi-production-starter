"""
FomoCopy V1 - Isolated Position Processor Concurrency Test.

Tests two complete concurrent PostgreSQL transactions.

STRICT SAFETY:
- Requires a dedicated test database.
- Refuses the production database.
- Refuses the production database host.
- Refuses the postgres superuser.
- Does not connect to Nansen or Hyperliquid.
- Does not submit orders.
- Does not move funds.

Never run against the FomoCopy production database.
"""

import os
import threading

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

from app.models.trader_candidate import TraderCandidate
from app.models.trader_position_event import TraderPositionEvent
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
    Require an explicitly configured independent database.
    Never fall back to DATABASE_URL.
    """

    test_url = os.getenv("TEST_DATABASE_URL")

    production_url = os.getenv("DATABASE_URL")

    if not test_url:
        raise RuntimeError(
            "TEST_DATABASE_URL is required. "
            "Production database access is prohibited."
        )

    test_config = make_url(test_url)

    if test_config.database != TEST_DATABASE_NAME:
        raise RuntimeError(
            "REFUSED: unexpected test database name"
        )

    if test_config.username == "postgres":
        raise RuntimeError(
            "REFUSED: postgres superuser is not allowed"
        )

    if production_url:
        production_config = make_url(
            production_url
        )

        if (
            test_config.host
            == production_config.host
        ):
            raise RuntimeError(
                "REFUSED: test database shares "
                "the production database host"
            )

    engine = create_engine(
        test_url,
        pool_pre_ping=True,
        future=True,
    )

    with engine.connect() as connection:

        database_name = connection.execute(
            text("SELECT current_database()")
        ).scalar_one()

        database_user = connection.execute(
            text("SELECT current_user")
        ).scalar_one()

        if database_name != TEST_DATABASE_NAME:
            raise RuntimeError(
                "REFUSED: connected to unexpected database"
            )

        if database_user == "postgres":
            raise RuntimeError(
                "REFUSED: privileged database user"
            )

    return engine


def make_snapshot(
    size,
    seconds,
):
    """
    Construct controlled position observations.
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


def get_event_types(session):
    events = session.execute(
        select(TraderPositionEvent)
        .order_by(
            TraderPositionEvent.observed_at
        )
    ).scalars().all()

    return [
        event.event_type
        for event in events
    ]


def prepare_database(engine):
    """
    Create test tables only in a verified empty test database.
    """

    tables = [
        TraderCandidate.__table__,
        TraderPositionMonitorState.__table__,
        TraderPositionSnapshot.__table__,
        TraderPositionEvent.__table__,
    ]

    existing = set(
        inspect(engine).get_table_names()
    )

    if existing:
        raise RuntimeError(
            "REFUSED: test database is not empty"
        )

    Base.metadata.create_all(
        engine,
        tables=tables,
    )

    with Session(engine) as session:

        with session.begin():

            candidate = TraderCandidate(
                id=uuid4(),
                wallet_address=TEST_WALLET,
                source="isolated_test",
            )

            session.add(candidate)

    return tables


def initialize_baseline(engine):
    """
    Persist the initial controlled position.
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
    Run two complete transactions concurrently.

    Transaction A processes LONG 2 at 10:01.
    Transaction B processes LONG 3 at 10:02.

    B must wait until A releases its trader lock.
    """

    lock_acquired = threading.Event()
    release_a = threading.Event()

    results = {}

    def transaction_a():

        with Session(engine) as session:

            with session.begin():

                result = process_account_snapshot(
                    session,
                    make_snapshot("2", 60),
                )

                results["A"] = result

                lock_acquired.set()

                if not release_a.wait(timeout=15):
                    raise TimeoutError(
                        "Transaction A release timeout"
                    )

    def transaction_b():

        if not lock_acquired.wait(timeout=15):
            raise TimeoutError(
                "Transaction A did not start"
            )

        with Session(engine) as session:

            with session.begin():

                result = process_account_snapshot(
                    session,
                    make_snapshot("3", 120),
                )

                results["B"] = result

    with ThreadPoolExecutor(
        max_workers=2
    ) as executor:

        future_a = executor.submit(
            transaction_a
        )

        future_b = executor.submit(
            transaction_b
        )

        try:
            # Give B an opportunity to contend
            # for A's transaction-level lock.
            threading.Event().wait(0.5)

        finally:
            release_a.set()

        future_a.result(timeout=30)
        future_b.result(timeout=30)

    assert results["A"]["events_created"] == 1
    assert results["B"]["events_created"] == 1

    with Session(engine) as session:

        baseline = get_baseline(session)

        assert baseline is not None
        assert baseline.size == Decimal("3")

        events = get_event_types(session)

        assert events == [
            "INCREASE",
            "INCREASE",
        ]

    print("CONCURRENT_PROCESSING: PASS")
    print("FINAL_BASELINE: LONG 3")
    print("EVENT_SEQUENCE:", events)


def test_stale_observation(engine):
    """
    Verify that an older observation cannot overwrite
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

        assert get_event_types(session) == [
            "INCREASE",
            "INCREASE",
        ]

    print("STALE_OBSERVATION: PASS")
    print("NO_FALSE_REDUCE: PASS")


def main():

    engine = get_test_engine()

    tables = None

    try:

        tables = prepare_database(engine)

        initialize_baseline(engine)

        run_concurrent_test(engine)

        test_stale_observation(engine)

        print("ISOLATED_CONCURRENCY_TEST: PASS")
        print("NANSEN_CALLS: 0")
        print("HYPERLIQUID_CALLS: 0")
        print("TRADING: DISABLED")

    finally:

        # Only remove tables that this script created
        # in the verified independent test database.
        if tables is not None:
            Base.metadata.drop_all(
                engine,
                tables=list(reversed(tables)),
            )

        engine.dispose()


if __name__ == "__main__":
    main()
