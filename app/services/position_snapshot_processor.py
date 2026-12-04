"""
FomoCopy V1 - Safe Position Snapshot Processor.

Processes normalized public Hyperliquid account snapshots
against a persistent PostgreSQL baseline.

SAFETY:

- Transactional PostgreSQL lock per trader.
- Reject stale or repeated observations.
- Reject malformed snapshots.
- Reject duplicate assets.
- Preserve empty initialized baselines.
- Persist events and baseline atomically.
- Prevent duplicate event insertion.

NO ORDER EXECUTION.
NO SIGNING.
NO COPY TRADING.
NO FUNDS MOVEMENT.
"""

import hashlib

from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import delete, select, text

from app.models.trader_candidate import TraderCandidate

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

from app.services.position_event_detector import (
    PositionState,
    detect_position_event,
)


SOURCE = "hyperliquid"


# ============================================================
# TIME HELPERS
# ============================================================

def as_utc(value):
    if value is None:
        return None

    if not isinstance(value, datetime):
        raise ValueError(
            "Invalid observation timestamp"
        )

    if value.tzinfo is None:
        raise ValueError(
            "Observation timestamp must include timezone"
        )

    return value.astimezone(timezone.utc)


def source_datetime(snapshot):
    """
    Convert optional Hyperliquid source timestamp.

    Returns None when the source does not supply
    an account-state timestamp.
    """

    if snapshot.source_time_ms is None:
        return None

    value = snapshot.source_time_ms

    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or value < 0
    ):
        raise ValueError(
            "Invalid source timestamp"
        )

    try:
        return datetime.fromtimestamp(
            value / 1000,
            tz=timezone.utc,
        )

    except (OverflowError, OSError, ValueError) as exc:
        raise ValueError(
            "Invalid source timestamp"
        ) from exc


# ============================================================
# SNAPSHOT VALIDATION
# ============================================================

def validate_snapshot(snapshot):
    """
    Validate the complete snapshot before any write.

    An invalid or incomplete snapshot must never
    be interpreted as a position closure.
    """

    if not isinstance(snapshot, AccountSnapshot):
        raise ValueError(
            "Invalid account snapshot"
        )

    if not isinstance(snapshot.wallet, str):
        raise ValueError(
            "Invalid wallet"
        )

    wallet = snapshot.wallet.strip().lower()

    if (
        len(wallet) != 42
        or not wallet.startswith("0x")
    ):
        raise ValueError(
            "Invalid wallet"
        )

    try:
        int(wallet[2:], 16)

    except ValueError as exc:
        raise ValueError(
            "Invalid wallet"
        ) from exc

    observed_at = as_utc(
        snapshot.observed_at
    )

    source_at = source_datetime(
        snapshot
    )

    if not isinstance(snapshot.positions, tuple):
        raise ValueError(
            "Positions must be a tuple"
        )

    seen_assets = set()

    for position in snapshot.positions:

        asset = position.asset

        if (
            not isinstance(asset, str)
            or not asset
            or asset != asset.strip()
            or len(asset) > 100
        ):
            raise ValueError(
                "Invalid position asset"
            )

        if asset in seen_assets:
            raise ValueError(
                "Duplicate asset in account snapshot"
            )

        seen_assets.add(asset)

        if position.side not in (
            "LONG",
            "SHORT",
        ):
            raise ValueError(
                "Invalid position side"
            )

        size = position.size

        if (
            not isinstance(size, Decimal)
            or not size.is_finite()
            or size <= 0
        ):
            raise ValueError(
                "Invalid position size"
            )

        entry_price = position.entry_price

        if entry_price is not None:

            if (
                not isinstance(entry_price, Decimal)
                or not entry_price.is_finite()
                or entry_price <= 0
            ):
                raise ValueError(
                    "Invalid entry price"
                )

    return {
        "wallet": wallet,
        "observed_at": observed_at,
        "source_at": source_at,
    }


# ============================================================
# POSTGRESQL TRANSACTION LOCK
# ============================================================

def lock_trader(session, trader_candidate_id):
    """
    Acquire a PostgreSQL transaction-level advisory lock.

    The lock is scoped to the trader UUID.

    It remains held until the caller's transaction
    commits or rolls back.

    The caller must use a real database transaction.
    """

    if not session.in_transaction():
        raise RuntimeError(
            "An active database transaction is required"
        )

    session.execute(
        text("""
            SELECT pg_advisory_xact_lock(
                hashtextextended(
                    :candidate_id,
                    0
                )
            )
        """),
        {
            "candidate_id": str(
                trader_candidate_id
            ),
        },
    )


# ============================================================
# DATABASE READ HELPERS
# ============================================================

def get_candidate(session, wallet):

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
            TraderPositionMonitorState.trader_candidate_id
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
            TraderPositionSnapshot.trader_candidate_id
            == trader_candidate_id
        )
    ).scalars().all()

    return {
        row.asset: row
        for row in rows
    }


# ============================================================
# POSITION CONVERSION
# ============================================================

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


def current_positions_by_asset(snapshot):

    return {
        position.asset: position
        for position in snapshot.positions
    }


# ============================================================
# CHRONOLOGICAL PROTECTION
# ============================================================

def observation_is_stale(
    monitor_state,
    observed_at,
    source_at,
):
    """
    Reject observations that are not newer.

    Primary ordering:
        observed_at

    Additional ordering:
        source timestamp when both observations
        provide one.

    A rejected observation must not update
    the baseline or create events.
    """

    if monitor_state is None:
        return False

    previous_observed = as_utc(
        monitor_state.last_observed_at
    )

    if previous_observed is not None:

        if observed_at <= previous_observed:
            return True

    previous_source = as_utc(
        monitor_state.last_source_event_at
    )

    if (
        source_at is not None
        and previous_source is not None
        and source_at <= previous_source
    ):
        return True

    return False


# ============================================================
# EVENT DEDUPLICATION
# ============================================================

def make_deduplication_key(
    trader_candidate_id,
    asset,
    event,
    event_time,
):
    """
    Deterministic event key.

    Includes trader, asset, transition and
    observation identity.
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


# ============================================================
# BASELINE PERSISTENCE
# ============================================================

def replace_baseline(
    session,
    candidate,
    snapshot,
):
    """
    Replace the trader's current open-position baseline.

    An empty position set produces zero snapshot rows.

    The separate monitor state records whether the
    baseline has already been initialized.
    """

    session.execute(
        delete(TraderPositionSnapshot)
        .where(
            TraderPositionSnapshot.trader_candidate_id
            == candidate.id
        )
    )

    source_at = source_datetime(
        snapshot
    )

    observed_at = as_utc(
        snapshot.observed_at
    )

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
                observed_at=observed_at,
            )
        )


# ============================================================
# MONITOR STATE
# ============================================================

def initialize_monitor_state(
    session,
    candidate,
    snapshot,
):

    monitor_state = TraderPositionMonitorState(
        trader_candidate_id=candidate.id,
        wallet_address=candidate.wallet_address,
        baseline_initialized=True,
        last_observed_at=as_utc(
            snapshot.observed_at
        ),
        last_source_event_at=source_datetime(
            snapshot
        ),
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


# ============================================================
# MAIN PROCESSOR
# ============================================================

def process_account_snapshot(
    session,
    snapshot: AccountSnapshot,
):
    """
    Process one public account snapshot.

    IMPORTANT:

    The caller owns the transaction.

    Call this function inside:

        with session_factory.begin() as session:
            process_account_snapshot(session, snapshot)

    Do not commit between processing the event
    and updating the baseline.
    """

    # ------------------------------------------------
    # 1. VALIDATE BEFORE WRITING
    # ------------------------------------------------

    validated = validate_snapshot(
        snapshot
    )

    wallet = validated["wallet"]

    observed_at = validated["observed_at"]

    source_at = validated["source_at"]

    # ------------------------------------------------
    # 2. FIND TRADER
    # ------------------------------------------------

    candidate = get_candidate(
        session,
        wallet,
    )

    if candidate is None:
        raise ValueError(
            "Trader wallet not found in candidate cache"
        )

    # ------------------------------------------------
    # 3. LOCK BEFORE READING BASELINE
    # ------------------------------------------------

    lock_trader(
        session,
        candidate.id,
    )

    # ------------------------------------------------
    # 4. READ MONITOR STATE UNDER LOCK
    # ------------------------------------------------

    monitor_state = get_monitor_state(
        session,
        candidate.id,
    )

    # ------------------------------------------------
    # 5. REJECT STALE OBSERVATIONS
    # ------------------------------------------------

    if observation_is_stale(
        monitor_state,
        observed_at,
        source_at,
    ):

        return {
            "initialized": False,
            "events_created": 0,
            "position_count": len(
                snapshot.positions
            ),
            "observation_status": "REJECTED_STALE",
        }

    # ------------------------------------------------
    # 6. CURRENT POSITIONS
    # ------------------------------------------------

    current_rows = current_positions_by_asset(
        snapshot
    )

    # ------------------------------------------------
    # 7. FIRST OBSERVATION
    # ------------------------------------------------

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

    # ------------------------------------------------
    # 8. LOAD PREVIOUS BASELINE
    # ------------------------------------------------

    previous_rows = get_baseline_rows(
        session,
        candidate.id,
    )

    assets = sorted(
        set(previous_rows)
        | set(current_rows)
    )

    created = 0

    event_time = (
        source_at
        or observed_at
    )

    # ------------------------------------------------
    # 9. DETECT POSITION CHANGES
    # ------------------------------------------------

    for asset in assets:

        previous_state = snapshot_row_to_state(
            previous_rows.get(asset)
        )

        current_state = to_position_state(
            current_rows.get(asset)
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
            select(TraderPositionEvent.id)
            .where(
                TraderPositionEvent.deduplication_key
                == deduplication_key
            )
        ).scalar_one_or_none()

        if existing is not None:
            continue

        # --------------------------------------------
        # PERSIST EVENT
        # --------------------------------------------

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
                observed_at=observed_at,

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
                                str(previous_state.entry_price)
                                if previous_state.entry_price
                                is not None
                                else None
                            ),
                        }
                        if previous_state
                        else None
                    ),

                    "current": (
                        {
                            "side": current_state.side,
                            "size": str(
                                current_state.size
                            ),
                            "entry_price": (
                                str(current_state.entry_price)
                                if current_state.entry_price
                                is not None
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

    # ------------------------------------------------
    # 10. UPDATE BASELINE IN SAME TRANSACTION
    # ------------------------------------------------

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
