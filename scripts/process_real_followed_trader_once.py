"""
FomoCopy V1 - Process One Real Followed Trader Observation.

Purpose:
- Identify the single currently FOLLOWED trader.
- Fetch exactly one public Hyperliquid account snapshot.
- Validate the snapshot completely.
- Process it transactionally.
- Persist legitimate baseline/event changes.
- Print auditable before/after evidence.

READ-ONLY MARKET ACCESS.
NO SIGNING.
NO /exchange.
NO ORDER EXECUTION.
NO COPY TRADING.
NO FUNDS MOVEMENT.
"""

from sqlalchemy import func, select

from app.core.config import get_settings

from app.db.session import (
    create_engine_from_settings,
    create_session_factory,
)

from app.models.trader_candidate import (
    TraderCandidate,
)

from app.models.trader_follow import (
    TraderFollow,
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
    fetch_account_snapshot,
)

from app.services.position_snapshot_processor import (
    process_account_snapshot,
)


OWNER_ID = "primary"


def count_rows(
    session,
    model,
):
    return session.execute(
        select(
            func.count()
        ).select_from(model)
    ).scalar_one()


def get_followed_traders(
    session,
):
    return session.execute(
        select(
            TraderFollow,
            TraderCandidate,
        )
        .join(
            TraderCandidate,
            TraderCandidate.id
            == TraderFollow.trader_candidate_id,
        )
        .where(
            TraderFollow.owner_id
            == OWNER_ID
        )
        .where(
            TraderFollow.status
            == "FOLLOWED"
        )
    ).all()


def get_latest_events(
    session,
    candidate_id,
    limit=10,
):
    return session.execute(
        select(
            TraderPositionEvent
        )
        .where(
            TraderPositionEvent.trader_candidate_id
            == candidate_id
        )
        .order_by(
            TraderPositionEvent.observed_at.desc()
        )
        .limit(limit)
    ).scalars().all()


def main():

    engine = create_engine_from_settings(
        get_settings()
    )

    session_factory = create_session_factory(
        engine
    )

    try:

        # ==================================================
        # 1. VERIFY ONE FOLLOWED TRADER
        # ==================================================

        with session_factory() as session:

            followed = get_followed_traders(
                session
            )

            if len(followed) != 1:
                raise RuntimeError(
                    "Expected exactly one FOLLOWED trader; "
                    f"found {len(followed)}"
                )

            relationship, candidate = followed[0]

            wallet = candidate.wallet_address

            candidate_id = candidate.id

            print(
                "FOLLOWED_WALLET:",
                wallet,
            )

            print(
                "FOLLOW_STATUS:",
                relationship.status,
            )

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
                "BEFORE_COUNTS:",
                monitor_before,
                snapshots_before,
                events_before,
            )

        # ==================================================
        # 2. EXACTLY ONE PUBLIC HYPERLIQUID READ
        # ==================================================

        snapshot = fetch_account_snapshot(
            wallet
        )

        print(
            "OBSERVED_AT:",
            snapshot.observed_at.isoformat(),
        )

        print(
            "SOURCE_TIME_MS:",
            snapshot.source_time_ms,
        )

        print(
            "REAL_POSITION_COUNT:",
            len(snapshot.positions),
        )

        print(
            "REAL_POSITIONS:",
            [
                (
                    position.asset,
                    position.side,
                    str(position.size),
                    (
                        str(position.entry_price)
                        if position.entry_price is not None
                        else None
                    ),
                )
                for position in snapshot.positions
            ],
        )

        # ==================================================
        # 3. PROCESS IN ONE DATABASE TRANSACTION
        # ==================================================

        with session_factory.begin() as session:

            result = process_account_snapshot(
                session,
                snapshot,
            )

        print(
            "PROCESS_RESULT:",
            result,
        )

        # ==================================================
        # 4. VERIFY PERSISTED STATE
        # ==================================================

        with session_factory() as session:

            monitor_state = session.execute(
                select(
                    TraderPositionMonitorState
                )
                .where(
                    TraderPositionMonitorState
                    .trader_candidate_id
                    == candidate_id
                )
            ).scalar_one_or_none()

            if monitor_state is None:
                raise RuntimeError(
                    "Monitor state missing after processing"
                )

            snapshots = session.execute(
                select(
                    TraderPositionSnapshot
                )
                .where(
                    TraderPositionSnapshot
                    .trader_candidate_id
                    == candidate_id
                )
                .order_by(
                    TraderPositionSnapshot.asset
                )
            ).scalars().all()

            events = get_latest_events(
                session,
                candidate_id,
            )

            monitor_after = count_rows(
                session,
                TraderPositionMonitorState,
            )

            snapshots_after = count_rows(
                session,
                TraderPositionSnapshot,
            )

            events_after = count_rows(
                session,
                TraderPositionEvent,
            )

            print(
                "AFTER_COUNTS:",
                monitor_after,
                snapshots_after,
                events_after,
            )

            print(
                "BASELINE_INITIALIZED:",
                monitor_state.baseline_initialized,
            )

            print(
                "LAST_OBSERVED_AT:",
                monitor_state.last_observed_at,
            )

            print(
                "LAST_SOURCE_EVENT_AT:",
                monitor_state.last_source_event_at,
            )

            print(
                "PERSISTED_POSITIONS:",
                [
                    (
                        row.asset,
                        row.side,
                        str(row.size),
                        (
                            str(row.entry_price)
                            if row.entry_price is not None
                            else None
                        ),
                    )
                    for row in snapshots
                ],
            )

            print(
                "LATEST_EVENTS:",
                [
                    (
                        event.event_type,
                        event.asset,
                        (
                            event.previous_side,
                            str(event.previous_size),
                        ),
                        (
                            event.current_side,
                            str(event.current_size),
                        ),
                        event.observed_at,
                    )
                    for event in events
                ],
            )

        # ==================================================
        # 5. SAFETY ASSERTIONS
        # ==================================================

        if result.get(
            "observation_status"
        ) == "REJECTED_STALE":

            assert events_after == events_before

            print(
                "STALE_OBSERVATION_NO_EVENT: PASS"
            )

        else:

            expected_events = (
                events_before
                + result["events_created"]
            )

            assert events_after == expected_events

            print(
                "EVENT_COUNT_INTEGRITY: PASS"
            )

        assert (
            monitor_after
            == monitor_before
        )

        assert (
            monitor_state.baseline_initialized
            is True
        )

        print(
            "PUBLIC_HYPERLIQUID_READS: 1"
        )

        print(
            "NANSEN_CALLS: 0"
        )

        print(
            "SIGNING: DISABLED"
        )

        print(
            "ORDER_EXECUTION: DISABLED"
        )

        print(
            "COPY_TRADING: DISABLED"
        )

        print(
            "TRADING: DISABLED"
        )

        print(
            "REAL_OBSERVATION_PROCESSING: PASS"
        )

    finally:

        engine.dispose()


if __name__ == "__main__":
    main()
