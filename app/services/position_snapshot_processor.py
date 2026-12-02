"""
FomoCopy V1 - Position Snapshot Processor.

Compares a persistent PostgreSQL baseline with a new
public Hyperliquid account snapshot.

FIRST OBSERVATION = BASELINE ONLY.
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
from app.models.trader_position_snapshot import TraderPositionSnapshot

from app.services.hyperliquid_account_state import (
    AccountSnapshot,
    PublicPosition,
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
    Convert Hyperliquid source timestamp when available.

    Otherwise returns None.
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


def make_deduplication_key(
    trader_candidate_id,
    asset,
    event,
    observed_at,
):
    """
    Produce a stable event identity.

    The key includes the transition contents and the
    source observation time.

    Duplicate processing of the same observation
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
            observed_at.isoformat(),
        ]
    )

    return hashlib.sha256(
        material.encode("utf-8")
    ).hexdigest()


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


def get_baseline_rows(
    session,
    trader_candidate_id,
):
    rows = session.execute(
        select(TraderPositionSnapshot)
        .where(
            TraderPositionSnapshot.trader_candidate_id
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


def persist_current_baseline(
    session,
    candidate,
    snapshot,
):
    """
    Replace the trader baseline atomically.

    Only currently open positions receive rows.
    Closed positions have no snapshot row.
    """

    session.execute(
        delete(TraderPositionSnapshot)
        .where(
            TraderPositionSnapshot.trader_candidate_id
            == candidate.id
        )
    )

    source_at = source_datetime(snapshot)

    for position in snapshot.positions:

        session.add(
            TraderPositionSnapshot(
                trader_candidate_id=candidate.id,
                wallet_address=candidate.wallet_address,
                asset=position.asset,
                side=position.side,
                size=position.size,
                entry_price=position.entry_price,
                source=SOURCE,
                source_event_at=source_at,
                observed_at=snapshot.observed_at,
            )
        )


def process_account_snapshot(
    session,
    snapshot: AccountSnapshot,
):
    """
    Process one normalized public account snapshot.

    Returns a summary.

    IMPORTANT:

    If no baseline rows exist, this function initializes
    the baseline and emits ZERO events.

    Only subsequent observations may create lifecycle
    events.
    """

    candidate = get_candidate(
        session,
        snapshot.wallet,
    )

    if candidate is None:
        raise ValueError(
            "Trader wallet not found in candidate cache"
        )

    previous_rows = get_baseline_rows(
        session,
        candidate.id,
    )

    current_rows = current_positions_by_asset(
        snapshot
    )

    # ------------------------------------------------
    # FIRST OBSERVATION
    # ------------------------------------------------

    if not previous_rows:

        persist_current_baseline(
            session,
            candidate,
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

    # ------------------------------------------------
    # SUBSEQUENT OBSERVATION
    # ------------------------------------------------

    assets = sorted(
        set(previous_rows)
        | set(current_rows)
    )

    created = 0

    source_at = source_datetime(snapshot)

    evidence_time = (
        source_at
        or as_utc(snapshot.observed_at)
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
            evidence_time,
        )

        existing = session.execute(
            select(TraderPositionEvent.id)
            .where(
                TraderPositionEvent.deduplication_key
                == deduplication_key
            )
        ).scalar_one_or_none()

        if existing is not None:
            continue

        session.add(
            TraderPositionEvent(
                trader_candidate_id=candidate.id,
                wallet_address=candidate.wallet_address,
                asset=asset,
                event_type=event.event_type,

                previous_side=event.previous_side,
                current_side=event.current_side,

                previous_size=event.previous_size,
                current_size=event.current_size,

                previous_entry_price=(
                    event.previous_entry_price
                ),

                current_entry_price=(
                    event.current_entry_price
                ),

                source=SOURCE,
                source_event_at=source_at,

                observed_at=snapshot.observed_at,

                deduplication_key=(
                    deduplication_key
                ),

                raw_evidence={
                    "previous": (
                        {
                            "side": previous_state.side,
                            "size": str(
                                previous_state.size
                            ),
                            "entry_price": (
                                str(
                                    previous_state.entry_price
                                )
                                if (
                                    previous_state.entry_price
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
                            "side
