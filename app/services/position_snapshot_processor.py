"""
FomoCopy V1 - Safe Position Snapshot Processor.

Processes normalized public Hyperliquid account snapshots against a persistent
PostgreSQL baseline. This service is observation-only; it never places orders.
"""

import hashlib
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import delete, select, text

from app.models.trader_candidate import TraderCandidate
from app.models.trader_position_event import TraderPositionEvent
from app.models.trader_position_monitor_state import TraderPositionMonitorState
from app.models.trader_position_snapshot import TraderPositionSnapshot
from app.services.audit_journal import DUPLICATE_IGNORED, record_audit
from app.services.hyperliquid_account_state import AccountSnapshot
from app.services.position_event_detector import (
    SOURCE_NORMALIZATION_VERSION,
    PositionState,
    detect_position_event,
)

SOURCE = "hyperliquid"
AUDIT_ACTOR = "position-monitor-primary"

# Channels through which the same source event can be received again.
CHANNEL_LIVE_SNAPSHOT = "LIVE_SNAPSHOT"
CHANNEL_BACKFILL = "BACKFILL"
CHANNEL_CONVERGENCE = "STATE_CONVERGENCE"


def as_utc(value):
    if value is None:
        return None
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError("Observation timestamp must include timezone")
    return value.astimezone(timezone.utc)


def source_datetime(snapshot):
    """Convert the optional source-state timestamp to UTC."""
    if snapshot.source_time_ms is None:
        return None
    value = snapshot.source_time_ms
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("Invalid source timestamp")
    try:
        return datetime.fromtimestamp(value / 1000, tz=timezone.utc)
    except (OverflowError, OSError, ValueError) as exc:
        raise ValueError("Invalid source timestamp") from exc


def validate_snapshot(snapshot):
    """Validate the complete snapshot before any database writes."""
    if not isinstance(snapshot, AccountSnapshot):
        raise ValueError("Invalid account snapshot")
    if not isinstance(snapshot.wallet, str):
        raise ValueError("Invalid wallet")
    wallet = snapshot.wallet.strip().lower()
    if len(wallet) != 42 or not wallet.startswith("0x"):
        raise ValueError("Invalid wallet")
    try:
        int(wallet[2:], 16)
    except ValueError as exc:
        raise ValueError("Invalid wallet") from exc
    observed_at = as_utc(snapshot.observed_at)
    source_at = source_datetime(snapshot)
    if not isinstance(snapshot.positions, tuple):
        raise ValueError("Positions must be a tuple")
    seen_assets = set()
    for position in snapshot.positions:
        asset = position.asset
        if not isinstance(asset, str) or not asset or asset != asset.strip() or len(asset) > 100:
            raise ValueError("Invalid position asset")
        if asset in seen_assets:
            raise ValueError("Duplicate asset in account snapshot")
        seen_assets.add(asset)
        if position.side not in ("LONG", "SHORT"):
            raise ValueError("Invalid position side")
        size = position.size
        if not isinstance(size, Decimal) or not size.is_finite() or size <= 0:
            raise ValueError("Invalid position size")
        entry_price = position.entry_price
        if entry_price is not None and (
            not isinstance(entry_price, Decimal)
            or not entry_price.is_finite()
            or entry_price <= 0
        ):
            raise ValueError("Invalid entry price")
    return {"wallet": wallet, "observed_at": observed_at, "source_at": source_at}


def lock_trader(session, trader_candidate_id):
    """Take the existing PostgreSQL transaction advisory lock for one trader."""
    if not session.in_transaction():
        raise RuntimeError("An active database transaction is required")
    session.execute(
        text(
            "SELECT pg_advisory_xact_lock("
            "hashtextextended(:candidate_id, 0))"
        ),
        {"candidate_id": str(trader_candidate_id)},
    )


def get_candidate(session, wallet):
    return session.execute(
        select(TraderCandidate).where(TraderCandidate.wallet_address == wallet)
    ).scalar_one_or_none()


def get_monitor_state(session, trader_candidate_id):
    return session.execute(
        select(TraderPositionMonitorState).where(
            TraderPositionMonitorState.trader_candidate_id == trader_candidate_id
        )
    ).scalar_one_or_none()


def get_baseline_rows(session, trader_candidate_id):
    rows = session.execute(
        select(TraderPositionSnapshot).where(
            TraderPositionSnapshot.trader_candidate_id == trader_candidate_id
        )
    ).scalars().all()
    return {row.asset: row for row in rows}


def to_position_state(position):
    if position is None:
        return None
    return PositionState(position.side, position.size, position.entry_price)


def snapshot_row_to_state(row):
    if row is None:
        return None
    return PositionState(row.side, row.size, row.entry_price)


def current_positions_by_asset(snapshot):
    return {position.asset: position for position in snapshot.positions}


def observation_is_stale(monitor_state, observed_at, source_at):
    """Reject non-chronological observations without mutating state."""
    if monitor_state is None:
        return False
    previous_observed = as_utc(monitor_state.last_observed_at)
    if previous_observed is not None and observed_at <= previous_observed:
        return True
    previous_source = as_utc(monitor_state.last_source_event_at)
    return (
        source_at is not None
        and previous_source is not None
        and source_at <= previous_source
    )


def make_deduplication_key(trader_candidate_id, asset, event, event_time):
    """Build the existing deterministic event deduplication identity."""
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
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def find_event_by_key(session, deduplication_key):
    """Return the id of the event already holding this identity, if any."""
    return session.execute(
        select(TraderPositionEvent.id).where(
            TraderPositionEvent.deduplication_key == deduplication_key
        )
    ).scalar_one_or_none()


def record_duplicate_ignored(
    session,
    *,
    existing_event_id,
    deduplication_key,
    channel,
    wallet,
    asset,
    event_type,
    source_fill_id=None,
):
    """Durably record that a repeated source event was ignored.

    The repeated event creates no second event row and no state effect; this
    journal entry is its only trace (Prompt 2C section 12).
    """
    record_audit(
        session,
        action=DUPLICATE_IGNORED,
        target=str(existing_event_id),
        actor_id=AUDIT_ACTOR,
        after={
            "processing_status": DUPLICATE_IGNORED,
            "channel": channel,
            "deduplication_key": deduplication_key,
            "wallet_address": wallet,
            "asset": asset,
            "event_type": event_type,
            "source_fill_id": source_fill_id,
            "original_event_id": str(existing_event_id),
        },
    )


def snapshot_state_hash(snapshot):
    """Hash the normalized open-position set for durable checkpoint recovery."""
    material = "\n".join(
        f"{position.asset}|{position.side}|{position.size}|{position.entry_price}"
        for position in sorted(snapshot.positions, key=lambda item: item.asset)
    )
    return hashlib.sha256(material.encode()).hexdigest()


def replace_baseline(session, candidate, snapshot):
    """Replace open-position snapshot rows atomically."""
    session.execute(
        delete(TraderPositionSnapshot).where(
            TraderPositionSnapshot.trader_candidate_id == candidate.id
        )
    )
    source_at = source_datetime(snapshot)
    observed_at = as_utc(snapshot.observed_at)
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


def initialize_monitor_state(session, candidate, snapshot):
    monitor_state = TraderPositionMonitorState(
        trader_candidate_id=candidate.id,
        wallet_address=candidate.wallet_address,
        baseline_initialized=True,
        last_observed_at=as_utc(snapshot.observed_at),
        last_source_event_at=source_datetime(snapshot),
        last_snapshot_at=as_utc(snapshot.observed_at),
        state_version=1,
        state_hash=snapshot_state_hash(snapshot),
        processing_status="OBSERVED",
    )
    session.add(monitor_state)
    return monitor_state


def update_monitor_state(monitor_state, snapshot):
    monitor_state.baseline_initialized = True
    monitor_state.last_observed_at = as_utc(snapshot.observed_at)
    monitor_state.last_source_event_at = source_datetime(snapshot)
    monitor_state.last_snapshot_at = as_utc(snapshot.observed_at)
    monitor_state.state_hash = snapshot_state_hash(snapshot)
    monitor_state.state_version += 1
    monitor_state.processing_status = "OBSERVED"


def process_account_snapshot(session, snapshot: AccountSnapshot):
    """Process a validated account snapshot inside the caller-owned transaction."""
    validated = validate_snapshot(snapshot)
    wallet = validated["wallet"]
    observed_at = validated["observed_at"]
    source_at = validated["source_at"]
    candidate = get_candidate(session, wallet)
    if candidate is None:
        raise ValueError("Trader wallet not found in candidate cache")
    lock_trader(session, candidate.id)
    monitor_state = get_monitor_state(session, candidate.id)
    if observation_is_stale(monitor_state, observed_at, source_at):
        return {
            "initialized": False,
            "events_created": 0,
            "position_count": len(snapshot.positions),
            "observation_status": "REJECTED_STALE",
        }

    current_rows = current_positions_by_asset(snapshot)
    if monitor_state is None or not monitor_state.baseline_initialized:
        replace_baseline(session, candidate, snapshot)
        if monitor_state is None:
            initialize_monitor_state(session, candidate, snapshot)
        else:
            update_monitor_state(monitor_state, snapshot)
        session.flush()
        return {"initialized": True, "events_created": 0, "position_count": len(current_rows)}

    previous_rows = get_baseline_rows(session, candidate.id)
    assets = sorted(set(previous_rows) | set(current_rows))
    created = 0
    duplicates = 0
    event_time = source_at or observed_at
    for asset in assets:
        previous_state = snapshot_row_to_state(previous_rows.get(asset))
        current_state = to_position_state(current_rows.get(asset))
        event = detect_position_event(previous_state, current_state)
        if event is None:
            continue
        deduplication_key = make_deduplication_key(
            candidate.id, asset, event, event_time
        )
        existing = find_event_by_key(session, deduplication_key)
        if existing is not None:
            record_duplicate_ignored(
                session,
                existing_event_id=existing,
                deduplication_key=deduplication_key,
                channel=CHANNEL_LIVE_SNAPSHOT,
                wallet=candidate.wallet_address,
                asset=asset,
                event_type=event.event_type,
            )
            duplicates += 1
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
                previous_entry_price=event.previous_entry_price,
                current_entry_price=event.current_entry_price,
                source=SOURCE,
                source_event_at=source_at,
                observed_at=observed_at,
                deduplication_key=deduplication_key,
                source_normalization_version=SOURCE_NORMALIZATION_VERSION,
                processing_status="APPLIED",
                # A snapshot diff carries no fill, order or execution price.
                source_fill_id=None,
                source_order_id=None,
                detected_price=None,
                raw_evidence={
                    "previous": (
                        {
                            "side": previous_state.side,
                            "size": str(previous_state.size),
                            "entry_price": str(previous_state.entry_price)
                            if previous_state.entry_price is not None
                            else None,
                        }
                        if previous_state
                        else None
                    ),
                    "current": (
                        {
                            "side": current_state.side,
                            "size": str(current_state.size),
                            "entry_price": str(current_state.entry_price)
                            if current_state.entry_price is not None
                            else None,
                        }
                        if current_state
                        else None
                    ),
                },
            )
        )
        created += 1

    replace_baseline(session, candidate, snapshot)
    update_monitor_state(monitor_state, snapshot)
    session.flush()
    return {
        "initialized": False,
        "events_created": created,
        "duplicates_ignored": duplicates,
        "position_count": len(current_rows),
    }
