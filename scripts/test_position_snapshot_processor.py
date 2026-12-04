"""
FomoCopy V1 - Position Snapshot Processor Tests.

Tests:
1. Empty baseline initialization.
2. Repeated empty observation.
3. First OPEN after empty baseline.
4. Identical position produces no event.
5. Position increase produces INCREASE.
6. Older observation is rejected.
7. Repeated timestamp is rejected.
8. Baseline remains unchanged after rejection.
9. No false REDUCE.
10. Complete PostgreSQL rollback.

NO NETWORK.
NO NANSEN.
NO HYPERLIQUID REQUEST.
NO TRADING.
"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import func, select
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
    PublicPosition,
)

from app.services.position_snapshot_processor import (
    process_account_snapshot,
)


WALLET = (
    "0x5b5d51203a0f9079f8aeb098a6523a13f298c060"
)


def observed(base, seconds):
    return base + timedelta(seconds=seconds)


def empty_snapshot(base, seconds):
    return AccountSnapshot(
        wallet=WALLET,
        positions=(),
        source_time_ms=None,
        observed_at=observed(base, seconds),
    )


def long_btc_snapshot(
    base,
    seconds,
    size,
):
    return AccountSnapshot(
        wallet=WALLET,
        positions=(
            PublicPosition(
                asset="BTC",
                side="LONG",
                size=Decimal(size),
                entry_price=Decimal("90000"),
            ),
        ),
        source_time_ms=None,
        observed_at=observed(base, seconds),
    )


def count_rows(session, model):
    return session.execute(
        select(func.count()).select_from(model)
    ).scalar_one()


def get_events(session):
    return session.execute(
        select(TraderPositionEvent)
        .order_by(
            TraderPositionEvent.observed_at.asc()
        )
    ).scalars().all()


def get_btc_baseline(session, candidate_id):
    return session.execute(
        select(TraderPositionSnapshot)
        .where(
            TraderPositionSnapshot.trader_candidate_id
            == candidate_id
        )
        .where(
            TraderPositionSnapshot.asset == "BTC"
        )
    ).scalar_one_or_none()


def main():

    engine = create_engine_from_settings(
        get_settings()
    )

    connection = engine.connect()

    transaction = connection.begin()

    session = None

    try:

        session = Session(
            bind=connection,
            expire_on_commit=False,
        )

        candidate = session.execute(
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

        # ==========================================
        # BASELINE VERIFICATION
        # ==========================================

        monitor_before = count_rows(
            session,
            TraderPositionMonitorState,
        )

        snapshots_before = count_rows(
            session,
            TraderPositionSnapshot,
        )

        events_before = count_rows(
            session,
            TraderPositionEvent,
        )

        print(
            "BEFORE:",
            monitor_before,
            snapshots_before,
            events_before,
        )

        assert monitor_before == 0
        assert snapshots_before == 0
        assert events_before == 0

        base = datetime(
            2030,
            1,
            1,
            12,
            0,
            0,
            tzinfo=timezone.utc,
        )

        # ==========================================
        # TEST 1 - FIRST EMPTY BASELINE
        # ==========================================

        result_1 = process_account_snapshot(
            session,
            empty_snapshot(base, 0),
        )

        assert result_1 == {
            "initialized": True,
            "events_created": 0,
            "position_count": 0,
        }

        monitor_state = session.execute(
            select(TraderPositionMonitorState)
            .where(
                TraderPositionMonitorState
                .trader_candidate_id
                == candidate_id
            )
        ).scalar_one()

        assert monitor_state.baseline_initialized is True

        assert count_rows(
            session,
            TraderPositionEvent,
        ) == 0

        print("STEP_1_EMPTY: PASS")

        # ==========================================
        # TEST 2 - REPEATED EMPTY OBSERVATION
        # ==========================================

        result_2 = process_account_snapshot(
            session,
            empty_snapshot(base, 10),
        )

        assert result_2 == {
            "initialized": False,
            "events_created": 0,
            "position_count": 0,
        }

        assert count_rows(
            session,
            TraderPositionEvent,
        ) == 0

        print("STEP_2_EMPTY: PASS")

        # ==========================================
        # TEST 3 - FIRST OPEN
        # ==========================================

        result_3 = process_account_snapshot(
            session,
            long_btc_snapshot(
                base,
                20,
                "1",
            ),
        )

        assert result_3 == {
            "initialized": False,
            "events_created": 1,
            "position_count": 1,
        }

        events = get_events(session)

        assert len(events) == 1
        assert events[0].event_type == "OPEN"
        assert events[0].asset == "BTC"
        assert events[0].current_size == Decimal("1")

        print("STEP_3_OPEN: PASS")

        # ==========================================
        # TEST 4 - IDENTICAL POSITION
        # ==========================================

        result_4 = process_account_snapshot(
            session,
            long_btc_snapshot(
                base,
                30,
                "1",
            ),
        )

        assert result_4 == {
            "initialized": False,
            "events_created": 0,
            "position_count": 1,
        }

        assert count_rows(
            session,
            TraderPositionEvent,
        ) == 1

        print("STEP_4_IDENTICAL: PASS")

        # ==========================================
        # TEST 5 - INCREASE
        # ==========================================

        result_5 = process_account_snapshot(
            session,
            long_btc_snapshot(
                base,
                40,
                "2",
            ),
        )

        assert result_5 == {
            "initialized": False,
            "events_created": 1,
            "position_count": 1,
        }

        events = get_events(session)

        assert len(events) == 2

        assert [
            event.event_type
            for event in events
        ] == [
            "OPEN",
            "INCREASE",
        ]

        baseline = get_btc_baseline(
            session,
            candidate_id,
        )

        assert baseline is not None
        assert baseline.size == Decimal("2")

        print("STEP_5_INCREASE: PASS")

        # ==========================================
        # TEST 6 - STALE OBSERVATION
        # ==========================================

        stale_result = process_account_snapshot(
            session,
            long_btc_snapshot(
                base,
                15,
                "1",
            ),
        )

        assert stale_result == {
            "initialized": False,
            "events_created": 0,
            "position_count": 1,
            "observation_status": "REJECTED_STALE",
        }

        assert count_rows(
            session,
            TraderPositionEvent,
        ) == 2

        baseline = get_btc_baseline(
            session,
            candidate_id,
        )

        assert baseline is not None
        assert baseline.size == Decimal("2")

        print("STALE_SNAPSHOT_TEST: PASS")

        # ==========================================
        # TEST 7 - REPEATED TIMESTAMP
        # ==========================================

        repeated_result = process_account_snapshot(
            session,
            long_btc_snapshot(
                base,
                40,
                "3",
            ),
        )

        assert repeated_result == {
            "initialized": False,
            "events_created": 0,
            "position_count": 1,
            "observation_status": "REJECTED_STALE",
        }

        assert count_rows(
            session,
            TraderPositionEvent,
        ) == 2

        baseline = get_btc_baseline(
            session,
            candidate_id,
        )

        assert baseline is not None
        assert baseline.size == Decimal("2")

        print("REPEATED_TIMESTAMP_TEST: PASS")

        # ==========================================
        # TEST 8 - FINAL BASELINE INTEGRITY
        # ==========================================

        monitor_state = session.execute(
            select(TraderPositionMonitorState)
            .where(
                TraderPositionMonitorState
                .trader_candidate_id
                == candidate_id
            )
        ).scalar_one()

        assert monitor_state.last_observed_at == (
            base + timedelta(seconds=40)
        )

        baseline = get_btc_baseline(
            session,
            candidate_id,
        )

        assert baseline is not None
        assert baseline.side == "LONG"
        assert baseline.size == Decimal("2")
        assert baseline.entry_price == Decimal("90000")

        assert count_rows(
            session,
            TraderPositionSnapshot,
        ) == 1

        print("BASELINE_INTEGRITY_TEST: PASS")

        # ==========================================
        # TEST 9 - NO FALSE REDUCE
        # ==========================================

        events = get_events(session)

        event_types = [
            event.event_type
            for event in events
        ]

        assert event_types == [
            "OPEN",
            "INCREASE",
        ]

        assert "REDUCE" not in event_types

        print("NO_FALSE_REDUCE_TEST: PASS")

        # ==========================================
        # PROCESSOR SUMMARY
        # ==========================================

        print("PROCESSOR_TEST: PASS")

        print(
            "EVENT_SEQUENCE:",
            event_types,
        )

        print("NETWORK_CALLS: 0")
        print("TRADING: DISABLED")

    finally:

        if session is not None:
            session.close()

        # Discard every test write.
        try:
            if transaction.is_active:
                transaction.rollback()
        finally:
            connection.close()
            engine.dispose()

    # ==============================================
    # VERIFY ROLLBACK WITH A NEW CONNECTION
    # ==============================================

    verification_engine = create_engine_from_settings(
        get_settings()
    )

    try:
        with verification_engine.connect() as conn:

            verification_session = Session(
                bind=conn
            )

            try:

                monitor_after = count_rows(
                    verification_session,
                    TraderPositionMonitorState,
                )

                snapshots_after = count_rows(
                    verification_session,
                    TraderPositionSnapshot,
                )

                events_after = count_rows(
                    verification_session,
                    TraderPositionEvent,
                )

            finally:
                verification_session.close()

    finally:
        verification_engine.dispose()

    print(
        "AFTER_ROLLBACK:",
        monitor_after,
        snapshots_after,
        events_after,
    )

    assert monitor_after == 0
    assert snapshots_after == 0
    assert events_after == 0

    print("ROLLBACK_TEST: PASS")


if __name__ == "__main__":
    main()
