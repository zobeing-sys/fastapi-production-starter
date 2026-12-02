"""
FomoCopy V1 - Persistent Position Snapshot Processor.

Processes normalized public Hyperliquid account snapshots
against a durable PostgreSQL baseline.

FIRST OBSERVATION = BASELINE INITIALIZATION ONLY.

An empty first observation is still a valid initialized
baseline.

NO FALSE OPEN EVENTS.
NO ORDER EXECUTION.
NO SIGNING.
NO COPY TRADING.
"""

import hashlib

from datetime import datetime, timezone

from sqlalchemy import delete, select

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
)

from app.services.position_event_detector import (
    PositionState,
    detect_position_event,
)


SOURCE = "hyperliquid"


def as_utc(value):
    if value is None:
        return None

    if value.tzinfo is None:
        return value.replace(
            tzinfo=timezone.utc
        )

    return value.astimezone(
        timezone.utc
    )


def source_datetime(snapshot):
    """
    Convert Hyperliquid source timestamp to UTC
    when one is available.
    """

    if snapshot.source_time_ms is None:
        return None

    return datetime.fromtimestamp(
        snapshot.source_time_ms / 1000,
        tz=timezone.utc,
    )


def to_position_state(position):
    if position is None:
        return None

    return PositionState(
        side=position.side,
        size=position.size,
        entry_price=position.entry_price,
    )


def snapshot_row_to_state(row):
    if row is None:
        return None

    return PositionState(
        side=row.side,
        size=row.size,
        entry_price=row.entry_price,
    )


def get_candidate(
    session,
    wallet,
):
    return session.execute(
        select(TraderCandidate)
        .where(
            TraderCandidate.wallet_address
            == wallet
        )
    ).scalar_one_or_none()


def get_monitor_state(
    session,
    trader_candidate_id,
):
    return session.execute(
        select(TraderPositionMonitorState)
        .where(
            TraderPositionMonitorState
            .trader_candidate_id
            == trader_candidate_id
        )
    ).scalar_one_or_none()


def get_baseline_rows(
    session,
    trader_candidate_id,
):
    rows = session.execute(
        select(TraderPositionSnapshot)
        .where(
            TraderPositionSnapshot
            .trader_candidate_id
            == trader_candidate_id
        )
    ).scalars().all()

    return {
        row.asset: row
        for row in rows
    }


def current_positions_by_asset(
    snapshot,
):
    return {
        position.asset: position
        for position in snapshot.positions
    }


def evidence_time(snapshot):
    """
    Stable time used for event deduplication.

    Prefer source time when Hyperliquid supplies it.
    Otherwise use the observation timestamp.
    """

    source_at = source_datetime(snapshot)

    return (
        source_at
        or as_utc(snapshot.observed_at)
    )


def make_deduplication_key(
    trader_candidate_id,
    asset,
    event,
    event_time,
):
    """
    Produce a stable event identity.

    Re-processing the same observation and transition
    produces the same key.
    """

    material = "|".join(
        [
            str(trader_candidate_id),
            asset,
            event.event_type,
            str(event.previous_side),
            str(event.current_side),
            str(event.previous_size),
            str(event.current_size),
            str(event.previous_entry_price),
            str(event.current_entry_price),
            event_time.isoformat(),
        ]
    )

    return hashlib.sha256(
        material.encode("utf-8")
    ).hexdigest()


def replace_baseline(
    session,
    candidate,
    snapshot,
):
    """
    Atomically replace the open-position baseline.

    Only currently open positions have snapshot rows.

    A trader with zero open positions therefore has
    zero TraderPositionSnapshot rows, while its separate
    monitor state still records that the baseline has
    been initialized.
    """

    session.execute(
        delete(TraderPositionSnapshot)
        .where(
            TraderPositionSnapshot
            .trader_candidate_id
            == candidate.id
        )
    )

    source_at = source_datetime(
        snapshot
    )

    for position in snapshot.positions:

        session.add(
            TraderPositionSnapshot(
                trader_candidate_id=candidate.id,
                wallet_address=(
                    candidate.wallet_address
                ),
                asset=position.asset,
                side=position.side,
                size=position.size,
                entry_price=position.entry_price,
                source=SOURCE,
                source_event_at=source_at,
                observed_at=as_utc(
                    snapshot.observed_at
                ),
            )
        )


def initialize_monitor_state(
    session,
    candidate,
    snapshot,
):
    """
    Mark the trader as observed at least once.

    This is required even when snapshot.positions is
    empty.
    """

    source_at = source_datetime(
        snapshot
    )

    monitor_state = TraderPositionMonitorState(
        trader_candidate_id=candidate.id,
        wallet_address=candidate.wallet_address,
        baseline_initialized=True,
        last_observed_at=as_utc(
            snapshot.observed_at
        ),
        last_source_event_at=source_at,
    )

    session.add(
        monitor_state
    )

    return monitor_state


def update_monitor_state(
    monitor_state,
    snapshot,
):
    monitor_state.baseline_initialized = True

    monitor_state.last_observed_at = as_utc(
        snapshot.observed_at
    )

    monitor_state.last_source_event_at = (
        source_datetime(snapshot)
    )


def process_account_snapshot(
    session,
    snapshot: AccountSnapshot,
):
    """
    Process one normalized public account snapshot.

    FIRST OBSERVATION:

        Persist baseline.
        Mark baseline_initialized=True.
        Emit ZERO lifecycle events.

    SUBSEQUENT OBSERVATIONS:

        Load persistent baseline.
        Compare every affected asset.
        Persist genuine lifecycle events.
        Replace baseline in the same transaction.
        Update monitoring state.

    The caller owns the transaction.
    """

    candidate = get_candidate(
        session,
        snapshot.wallet,
    )

    if candidate is None:
        raise ValueError(
            "Trader wallet not found in candidate cache"
        )

    monitor_state = get_monitor_state(
        session,
        candidate.id,
    )

    current_rows = current_positions_by_asset(
        snapshot
    )

    # ==================================================
    # FIRST OBSERVATION
    # ==================================================

    if (
        monitor_state is None
        or not monitor_state.baseline_initialized
    ):

        replace_baseline(
            session,
            candidate,
            snapshot,
        )

        if monitor_state is None:

            initialize_monitor_state(
                session,
                candidate,
                snapshot,
            )

        else:

            update_monitor_state(
                monitor_state,
                snapshot,
            )

        session.flush()

        return {
            "initialized": True,
            "events_created": 0,
            "position_count": len(
                current_rows
            ),
        }

    # ==================================================
    # SUBSEQUENT OBSERVATION
    # ==================================================

    previous_rows = get_baseline_rows(
        session,
        candidate.id,
    )

    assets = sorted(
        set(previous_rows)
        | set(current_rows)
    )

    created = 0

    source_at = source_datetime(
        snapshot
    )

    event_time = evidence_time(
        snapshot
    )

    for asset in assets:

        previous_row = previous_rows.get(
            asset
        )

        current_position = current_rows.get(
            asset
        )

        previous_state = snapshot_row_to_state(
            previous_row
        )

        current_state = to_position_state(
            current_position
        )

        event = detect_position_event(
            previous_state,
            current_state,
        )

        if event is None:
            continue

        deduplication_key = make_deduplication_key(
            candidate.id,
            asset,
            event,
            event_time,
        )

        existing = session.execute(
            select(
                TraderPositionEvent.id
            )
            .where(
                TraderPositionEvent
                .deduplication_key
                == deduplication_key
            )
        ).scalar_one_or_none()

        if existing is not None:
            continue

        session.add(
            TraderPositionEvent(
                trader_candidate_id=(
                    candidate.id
                ),
                wallet_address=(
                    candidate.wallet_address
                ),
                asset=asset,
                event_type=event.event_type,

                previous_side=(
                    event.previous_side
                ),
                current_side=(
                    event.current_side
                ),

                previous_size=(
                    event.previous_size
                ),
                current_size=(
                    event.current_size
                ),

                previous_entry_price=(
                    event.previous_entry_price
                ),
                current_entry_price=(
                    event.current_entry_price
                ),

                source=SOURCE,
                source_event_at=source_at,

                observed_at=as_utc(
                    snapshot.observed_at
                ),

                deduplication_key=(
                    deduplication_key
                ),

                raw_evidence={
                    "previous": (
                        {
                            "side": (
                                previous_state.side
                            ),
                            "size": str(
                                previous_state.size
                            ),
                            "entry_price": (
                                str(
                                    previous_state
                                    .entry_price
                                )
                                if (
                                    previous_state
                                    .entry_price
                                    is not None
                                )
                                else None
                            ),
                        }
                        if previous_state
                        else None
                    ),

                    "current": (
                        {
                            "side": (
                                current_state.side
                            ),
                            "size": str(
                                current_state.size
                            ),
                            "entry_price": (
                                str(
                                    current_state
                                    .entry_price
                                )
                                if (
                                    current_state
                                    .entry_price
                                    is not None
                                )
                                else None
                            ),
                        }
                        if current_state
                        else None
                    ),
                },
            )
        )

        created += 1

    # ==================================================
    # BASELINE + MONITOR STATE UPDATE
    # ==================================================

    replace_baseline(
        session,
        candidate,
        snapshot,
    )

    update_monitor_state(
        monitor_state,
        snapshot,
    )

    session.flush()

    return {
        "initialized": False,
        "events_created": created,
        "position_count": len(
            current_rows
        ),
    }
