"""
FomoCopy V1 - PostgreSQL Concurrency Safety Test.

Tests transaction-level advisory locking for
the same trader across two database connections.

TESTS:
1. Clean monitoring baseline.
2. Transaction A acquires trader lock.
3. Transaction B cannot acquire the same lock.
4. Transaction A rolls back.
5. Transaction B can acquire the released lock.
6. Transaction B processes an empty baseline.
7. Transaction B rolls back.
8. No test data remains.

NO NETWORK REQUESTS.
NO NANSEN.
NO HYPERLIQUID API CALLS.
NO TRADING.
NO ORDER EXECUTION.
"""

from datetime import datetime, timezone

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core.config import get_settings

from app.db.session import (
    create_engine_from_settings,
)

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
)

from app.services.position_snapshot_processor import (
    process_account_snapshot,
)


WALLET = (
    "0x5b5d51203a0f9079f8aeb098a6523a13f298c060"
)


def count_rows(connection, table_name):

    allowed_tables = {
        "trader_position_monitor_states",
        "trader_position_snapshots",
        "trader_position_events",
    }

    if table_name not in allowed_tables:
        raise ValueError(
            "Unexpected table name"
        )

    return connection.execute(
        text(
            f"SELECT count(*) FROM {table_name}"
        )
    ).scalar_one()


def read_counts(connection):

    return (
        count_rows(
            connection,
            "trader_position_monitor_states",
        ),
        count_rows(
            connection,
            "trader_position_snapshots",
        ),
        count_rows(
            connection,
            "trader_position_events",
        ),
    )


def empty_snapshot():

    return AccountSnapshot(
        wallet=WALLET,
        positions=(),
        source_time_ms=None,
        observed_at=datetime(
            2030,
            1,
            1,
            12,
            0,
            0,
            tzinfo=timezone.utc,
        ),
    )


def main():

    engine = create_engine_from_settings(
        get_settings()
    )

    connection_a = None
    connection_b = None

    transaction_a = None
    transaction_b = None

    session_a = None
    session_b = None

    try:

        # ==========================================
        # 1. OPEN TWO INDEPENDENT CONNECTIONS
        # ==========================================

        connection_a = engine.connect()
        connection_b = engine.connect()

        pid_a = connection_a.execute(
            text("SELECT pg_backend_pid()")
        ).scalar_one()

        pid_b = connection_b.execute(
            text("SELECT pg_backend_pid()")
        ).scalar_one()

        assert pid_a != pid_b, (
            "Two distinct PostgreSQL sessions required"
        )

        connection_a.commit()
        connection_b.commit()

        print("CONNECTION_A:", pid_a)
        print("CONNECTION_B:", pid_b)

        print(
            "DISTINCT_CONNECTIONS: PASS"
        )

        # ==========================================
        # 2. VERIFY CLEAN BASELINE
        # ==========================================

        before = read_counts(
            connection_a
        )

        print(
            "BEFORE:",
            *before,
        )

        assert before == (0, 0, 0), (
            "Monitoring tables must be empty"
        )

        connection_a.commit()

        # ==========================================
        # 3. FIND REAL CACHED CANDIDATE
        # ==========================================

        transaction_a = connection_a.begin()

        session_a = Session(
            bind=connection_a,
            expire_on_commit=False,
        )

        candidate = session_a.execute(
            select(TraderCandidate)
            .where(
                TraderCandidate.wallet_address
                == WALLET
            )
        ).scalar_one_or_none()

        if candidate is None:
            raise RuntimeError(
                "Cached trader candidate not found"
            )

        candidate_id = candidate.id

        print(
            "CANDIDATE_FOUND: PASS"
        )

        # ==========================================
        # 4. TRANSACTION A PROCESSES BASELINE
        # ==========================================

        result_a = process_account_snapshot(
            session_a,
            empty_snapshot(),
        )

        assert result_a["initialized"] is True
        assert result_a["events_created"] == 0

        print(
            "TRANSACTION_A_BASELINE: PASS"
        )

        # Transaction A remains open.
        # Its advisory lock must still be held.

        # ==========================================
        # 5. TRANSACTION B TESTS SAME LOCK
        # ==========================================

        transaction_b = connection_b.begin()

        session_b = Session(
            bind=connection_b,
            expire_on_commit=False,
        )

        acquired_b = connection_b.execute(
            text("""
                SELECT pg_try_advisory_xact_lock(
                    hashtextextended(
                        :candidate_id,
                        0
                    )
                )
            """),
            {
                "candidate_id": str(
                    candidate_id
                ),
            },
        ).scalar_one()

        assert acquired_b is False, (
            "Concurrent transaction acquired "
            "an already-held trader lock"
        )

        print(
            "CONCURRENT_LOCK_BLOCK: PASS"
        )

        # ==========================================
        # 6. ROLLBACK TRANSACTION A
        # ==========================================

        session_a.close()
        session_a = None

        transaction_a.rollback()
        transaction_a = None

        print(
            "TRANSACTION_A_ROLLBACK: PASS"
        )

        # ==========================================
        # 7. TRANSACTION B RETRIES LOCK
        # ==========================================

        acquired_after_release = (
            connection_b.execute(
                text("""
                    SELECT pg_try_advisory_xact_lock(
                        hashtextextended(
                            :candidate_id,
                            0
                        )
                    )
                """),
                {
                    "candidate_id": str(
                        candidate_id
                    ),
                },
            ).scalar_one()
        )

        assert acquired_after_release is True, (
            "Trader lock was not released"
        )

        print(
            "LOCK_RELEASE_TEST: PASS"
        )

        # ==========================================
        # 8. TRANSACTION B PROCESSES BASELINE
        # ==========================================

        result_b = process_account_snapshot(
            session_b,
            empty_snapshot(),
        )

        assert result_b["initialized"] is True
        assert result_b["events_created"] == 0

        print(
            "TRANSACTION_B_PROCESSING: PASS"
        )

        # ==========================================
        # 9. ROLLBACK TRANSACTION B
        # ==========================================

        session_b.close()
        session_b = None

        transaction_b.rollback()
        transaction_b = None

        print(
            "TRANSACTION_B_ROLLBACK: PASS"
        )

    finally:

        if session_a is not None:
            session_a.close()

        if session_b is not None:
            session_b.close()

        if (
            transaction_a is not None
            and transaction_a.is_active
        ):
            transaction_a.rollback()

        if (
            transaction_b is not None
            and transaction_b.is_active
        ):
            transaction_b.rollback()

        if connection_a is not None:
            connection_a.close()

        if connection_b is not None:
            connection_b.close()

        engine.dispose()

    # ==============================================
    # 10. VERIFY DATABASE AFTER ROLLBACK
    # ==============================================

    verification_engine = (
        create_engine_from_settings(
            get_settings()
        )
    )

    try:

        with verification_engine.connect() as conn:

            after = read_counts(
                conn
            )

    finally:
        verification_engine.dispose()

    print(
        "AFTER_ROLLBACK:",
        *after,
    )

    assert after == (0, 0, 0), (
        "Test data remained after rollback"
    )

    print(
        "CONCURRENCY_LOCK_TEST: PASS"
    )

    print(
        "ROLLBACK_TEST: PASS"
    )

    print(
        "NETWORK_CALLS: 0"
    )

    print(
        "TRADING: DISABLED"
    )


if __name__ == "__main__":
    main()
