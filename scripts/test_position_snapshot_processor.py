"""
FomoCopy V1 - Transactional Position Snapshot Processor Test.

Tests:
1. Empty first observation initializes baseline, 0 events.
2. Repeated empty observation creates 0 events.
3. First real LONG creates OPEN.
4. Repeated identical LONG creates no duplicate.
5. Size increase creates INCREASE.
6. Everything is rolled back.

NO NETWORK.
NO NANSEN.
NO HYPERLIQUID REQUEST.
NO TRADING.
"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import select

from app.core.config import get_settings
from app.db.session import create_engine_from_settings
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

        observed_at=observed(
            base,
            seconds,
        ),
    )


def count_events(session):
    return len(
        session.execute(
            select(TraderPositionEvent)
        ).scalars().all()
    )


def get_events(session):
    return session.execute(
        select(TraderPositionEvent)
        .order_by(
            TraderPositionEvent.observed_at.asc()
        )
    ).scalars().all()


def main():
    engine = create_engine_from_settings(
        get_settings()
    )

    connection = engine.connect()
    transaction = connection.begin()

    session_factory = None
    session = None

    try:
        from sqlalchemy.orm import Session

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
                "Real cached trader candidate not found"
            )

        # The real monitoring tables must still be empty
        # before this controlled test begins.

        monitor_before = len(
            session.execute(
                select(
                    TraderPositionMonitorState
                )
            ).scalars().all()
        )

        snapshots_before = len(
            session.execute(
                select(
                    TraderPositionSnapshot
                )
            ).scalars().all()
        )

        events_before = count_events(
            session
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
        # 1. FIRST EMPTY OBSERVATION
        # ==========================================

        result_1 = process_account_snapshot(
            session,
            empty_snapshot(base, 0),
        )

        print(
            "STEP_1_EMPTY:",
            result_1,
        )

        assert result_1 == {
            "initialized": True,
            "events_created": 0,
            "position_count": 0,
        }

        monitor_state = session.execute(
            select(
                TraderPositionMonitorState
            )
            .where(
                TraderPositionMonitorState
                .trader_candidate_id
                == candidate.id
            )
        ).scalar_one()

        assert (
            monitor_state.baseline_initialized
            is True
        )

        assert count_events(session) == 0

        # ==========================================
        # 2. SECOND EMPTY OBSERVATION
        # ==========================================

        result_2 = process_account_snapshot(
            session,
            empty_snapshot(base, 10),
        )

        print(
            "STEP_2_EMPTY:",
            result_2,
        )

        assert result_2 == {
            "initialized": False,
            "events_created": 0,
            "position_count": 0,
        }

        assert count_events(session) == 0

        # ==========================================
        # 3. FIRST REAL POSITION -> OPEN
        # ==========================================

        result_3 = process_account_snapshot(
            session,
            long_btc_snapshot(
                base,
                20,
                "1",
            ),
        )

        print(
            "STEP_3_OPEN:",
            result_3,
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
        assert events[0].previous_side is None
        assert events[0].current_side == "LONG"
        assert events[0].previous_size == Decimal("0")
        assert events[0].current_size == Decimal("1")

        # ==========================================
        # 4. IDENTICAL POSITION -> NO EVENT
        # ==========================================

        result_4 = process_account_snapshot(
            session,
            long_btc_snapshot(
                base,
                30,
                "1",
            ),
        )

        print(
            "STEP_4_IDENTICAL:",
            result_4,
        )

        assert result_4 == {
            "initialized": False,
            "events_created": 0,
            "position_count": 1,
        }

        assert count_events(session) == 1

        # ==========================================
        # 5. SIZE INCREASE -> INCREASE
        # ==========================================

        result_5 = process_account_snapshot(
            session,
            long_btc_snapshot(
                base,
                40,
                "2",
            ),
        )

        print(
            "STEP_5_INCREASE:",
            result_5,
        )

        assert result_5 == {
            "initialized": False,
            "events_created": 1,
            "position_count": 1,
        }

        events = get_events(session)

        assert len(events) == 2

        assert (
            events[0].event_type
            == "OPEN"
        )

        assert (
            events[1].event_type
            == "INCREASE"
        )

        assert (
            events[1].previous_size
            == Decimal("1")
        )

        assert (
            events[1].current_size
            == Decimal("2")
        )

        print(
            "PROCESSOR_TEST: PASS"
        )

        print(
            "EVENT_SEQUENCE:",
            [
                event.event_type
                for event in events
            ],
        )

        print(
            "NETWORK_CALLS: 0"
        )

        print(
            "TRADING: DISABLED"
        )

    finally:
        if session is not None:
            session.close()

        # Critical safety property:
        # discard every write performed above.
        transaction.rollback()

        connection.close()
        engine.dispose()

    # Re-open a fresh connection specifically
    # to prove rollback actually worked.

    verification_engine = (
        create_engine_from_settings(
            get_settings()
        )
    )

    with verification_engine.connect() as conn:

        from sqlalchemy.orm import Session

        verification_session = Session(
            bind=conn
        )

        try:
            monitor_after = len(
                verification_session.execute(
                    select(
                        TraderPositionMonitorState
                    )
                ).scalars().all()
            )

            snapshots_after = len(
                verification_session.execute(
                    select(
                        TraderPositionSnapshot
                    )
                ).scalars().all()
            )

            events_after = len(
                verification_session.execute(
                    select(
                        TraderPositionEvent
                    )
                ).scalars().all()
            )

        finally:
            verification_session.close()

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

    print(
        "ROLLBACK_TEST: PASS"
    )


if __name__ == "__main__":
    main()
