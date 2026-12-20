"""Durable recovery of missed Hyperliquid fill-derived position transitions."""

import hashlib
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import select

from app.core.reference_clock import reference_now
from app.models.trader_candidate import TraderCandidate
from app.models.trader_position_backfill import TraderPositionBackfill
from app.models.trader_position_event import TraderPositionEvent
from app.models.trader_position_monitor_state import TraderPositionMonitorState
from app.models.trader_position_snapshot import TraderPositionSnapshot
from app.services.critical_evidence import RISK_INCREASING_EVENTS
from app.services.hyperliquid_historical_fills import fetch_user_fills
from app.services.position_event_detector import (
    SOURCE_NORMALIZATION_VERSION,
    PositionState,
    detect_position_event,
)
from app.services.position_snapshot_processor import (
    CHANNEL_BACKFILL,
    find_event_by_key,
    lock_trader,
    make_deduplication_key,
    record_duplicate_ignored,
)

# Each recovery run reconciles against exactly one validated current account
# snapshot (the durable checkpoint baseline is loaded from PostgreSQL, not
# received as a snapshot message).
SNAPSHOTS_PER_RUN = 1


def _source_id(raw: dict, field: str) -> str | None:
    """Return a fill/order identifier only when Hyperliquid supplied one."""
    value = raw.get(field) if isinstance(raw, dict) else None
    if value is None or isinstance(value, bool):
        return None
    value = str(value)
    return value if value and len(value) <= 255 else None


def _state_record(positions: dict[str, PositionState]) -> dict:
    """Serializable position state plus its stable hash."""
    return {
        "state_hash": _position_hash(positions),
        "positions": {
            asset: {
                "side": value.side,
                "size": _decimal_hash_value(value.size),
                "entry_price": (
                    None
                    if value.entry_price is None
                    else _decimal_hash_value(value.entry_price)
                ),
            }
            for asset, value in sorted(positions.items())
        },
    }


def _decimal_hash_value(value: Decimal | None) -> str:
    """Return a stable fixed-point representation for an optional Decimal."""
    if value is None:
        return "null"
    if value == 0:
        return "0"
    return format(value.normalize(), "f")


def _position_hash(positions: dict[str, PositionState]) -> str:
    """Hash positions without depending on Decimal scale or exponent."""
    material = "\n".join(
        "|".join(
            (
                asset,
                value.side,
                _decimal_hash_value(value.size),
                _decimal_hash_value(value.entry_price),
            )
        )
        for asset, value in sorted(positions.items())
    )
    return hashlib.sha256(material.encode()).hexdigest()


def _time_ms(value: datetime) -> int:
    return int(value.timestamp() * 1000)


def _state_from_fills(
    positions: dict[str, PositionState], fill: dict
) -> PositionState | None:
    previous = positions.get(fill["asset"])
    signed_before = Decimal("0")
    if previous is not None:
        signed_before = previous.size if previous.side == "LONG" else -previous.size
    delta = fill["size"] if fill["side"] == "B" else -fill["size"]
    signed_after = signed_before + delta
    if signed_after == 0:
        return None
    if previous is not None and signed_before * signed_after > 0:
        # Weighted average entry on increases; preserve basis on reductions.
        if abs(signed_after) > abs(signed_before):
            opened = abs(signed_after) - abs(signed_before)
            old_basis = previous.entry_price or fill["price"]
            entry = (
                abs(signed_before) * old_basis + opened * fill["price"]
            ) / abs(signed_after)
        else:
            entry = previous.entry_price
    else:
        entry = fill["price"]
    return PositionState(
        side="LONG" if signed_after > 0 else "SHORT",
        size=abs(signed_after),
        entry_price=entry,
    )


def _max_entry_price_gap(
    reconstructed: dict[str, PositionState], source: dict[str, PositionState]
) -> Decimal | None:
    """Largest |replayed - venue| / venue entry price over shared assets.

    None when no asset has both entry prices to compare.
    """
    gaps = [
        abs(reconstructed[asset].entry_price - value.entry_price)
        / abs(value.entry_price)
        for asset, value in source.items()
        if asset in reconstructed
        and value.entry_price
        and reconstructed[asset].entry_price is not None
    ]
    return max(gaps).quantize(Decimal("1e-8")) if gaps else None


def _exposure_hash(positions: dict[str, PositionState]) -> str:
    """Hash asset/side/size only (entry price is derived and venue-rounded)."""
    return _position_hash(
        {
            asset: PositionState(value.side, value.size, None)
            for asset, value in positions.items()
        }
    )


def recover_positions(
    session,
    wallet: str,
    current_snapshot,
    *,
    fills_reader=fetch_user_fills,
    match_entry_price: bool = True,
) -> dict:
    """Replay fills after the last snapshot checkpoint and reconcile atomically.

    With match_entry_price=False the replay must match current exposure
    (asset, side, size) exactly; entry-price agreement is still reported
    (entry_price_matches) but a venue-rounded entry price alone is not a
    mismatch.

    Caller owns the database transaction. RECOVERED is assigned only after the
    replayed state exactly matches the current validated public account snapshot.
    """
    wallet = wallet.strip().lower()
    candidate = session.execute(
        select(TraderCandidate).where(TraderCandidate.wallet_address == wallet)
    ).scalar_one_or_none()
    if candidate is None:
        raise ValueError("Trader wallet not found in candidate cache")
    lock_trader(session, candidate.id)
    monitor = session.execute(
        select(TraderPositionMonitorState).where(
            TraderPositionMonitorState.trader_candidate_id == candidate.id
        )
    ).scalar_one_or_none()
    if (
        monitor is None
        or not monitor.baseline_initialized
        or monitor.last_snapshot_at is None
    ):
        raise RuntimeError("A durable position snapshot checkpoint is required")

    started_at = reference_now()
    checkpoint_from = monitor.last_snapshot_at
    checkpoint_to = current_snapshot.observed_at.astimezone(timezone.utc)
    run_key = hashlib.sha256(
        f"{candidate.id}|{checkpoint_from.isoformat()}|{checkpoint_to.isoformat()}".encode()
    ).hexdigest()
    existing_run = session.execute(
        select(TraderPositionBackfill).where(
            TraderPositionBackfill.trader_candidate_id == candidate.id,
            TraderPositionBackfill.run_key == run_key,
        )
    ).scalar_one_or_none()
    if existing_run is not None and existing_run.completion_status == "RECOVERED":
        return {
            "completion_status": "RECOVERED",
            "recovered_count": len(existing_run.recovered_events),
            "duplicates_ignored": existing_run.duplicates_ignored,
        }

    checkpoint_rows = session.execute(
        select(TraderPositionSnapshot).where(
            TraderPositionSnapshot.trader_candidate_id == candidate.id
        )
    ).scalars().all()
    positions = {
        row.asset: PositionState(row.side, row.size, row.entry_price)
        for row in checkpoint_rows
    }
    state_before = _state_record(positions)
    fills = fills_reader(wallet, _time_ms(checkpoint_from), _time_ms(checkpoint_to))
    recovered = []
    duplicates = 0
    latest_identity = monitor.last_confirmed_event_identity
    latest_fill_at = monitor.last_confirmed_fill_at
    for fill in fills:
        if fill["timestamp"] <= checkpoint_from or fill["timestamp"] > checkpoint_to:
            continue
        asset = fill["asset"]
        before = positions.get(asset)
        after = _state_from_fills(positions, fill)
        event = detect_position_event(before, after)
        if after is None:
            positions.pop(asset, None)
        else:
            positions[asset] = after
        if event is None:
            continue
        dedup_key = make_deduplication_key(
            candidate.id, asset, event, fill["timestamp"]
        )
        fill_id = _source_id(fill["raw"], "tid")
        already = find_event_by_key(session, dedup_key)
        if already is not None:
            record_duplicate_ignored(
                session,
                existing_event_id=already,
                deduplication_key=dedup_key,
                channel=CHANNEL_BACKFILL,
                wallet=wallet,
                asset=asset,
                event_type=event.event_type,
                source_fill_id=fill_id,
            )
            duplicates += 1
            latest_identity = fill["identity"]
            latest_fill_at = fill["timestamp"]
            continue
        session.add(
            TraderPositionEvent(
                trader_candidate_id=candidate.id,
                wallet_address=wallet,
                asset=asset,
                event_type=event.event_type,
                previous_side=event.previous_side,
                current_side=event.current_side,
                previous_size=event.previous_size,
                current_size=event.current_size,
                previous_entry_price=event.previous_entry_price,
                current_entry_price=event.current_entry_price,
                source="hyperliquid",
                source_event_at=fill["timestamp"],
                observed_at=fill["timestamp"],
                deduplication_key=dedup_key,
                source_normalization_version=SOURCE_NORMALIZATION_VERSION,
                processing_status="RECOVERED",
                source_fill_id=fill_id,
                source_order_id=_source_id(fill["raw"], "oid"),
                detected_price=fill["price"],
                raw_evidence={
                    "kind": "historical_fill",
                    "fill_identity": fill["identity"],
                    "fill": fill["raw"],
                    # Missed risk-increasing transitions are history only and
                    # must never be replayed as live signals.
                    "replay_policy": (
                        "HISTORICAL_NOT_ACTIONABLE"
                        if event.event_type in RISK_INCREASING_EVENTS
                        else "RISK_REDUCING_RECOVERED"
                    ),
                },
            )
        )
        recovered.append(
            {
                "identity": fill["identity"],
                "asset": asset,
                "timestamp": fill["timestamp"].isoformat(),
                "event_type": event.event_type,
            }
        )
        latest_identity = fill["identity"]
        latest_fill_at = fill["timestamp"]

    current = {
        position.asset: PositionState(
            position.side, position.size, position.entry_price
        )
        for position in current_snapshot.positions
    }
    reconstructed_hash = _position_hash(positions)
    source_hash = _position_hash(current)
    entry_price_matches = reconstructed_hash == source_hash
    exposure_matches = _exposure_hash(positions) == _exposure_hash(current)
    entry_gap = _max_entry_price_gap(positions, current)
    matches = entry_price_matches if match_entry_price else exposure_matches
    result = {
        "matches_source": matches,
        "exposure_matches": exposure_matches,
        "entry_price_matches": entry_price_matches,
        # Campaign defect D4: show how far the replayed entry is from the
        # venue's rounded entry, so a false entry_price_matches can be read.
        "entry_price_max_relative_gap": (
            None if entry_gap is None else format(entry_gap, "f")
        ),
        "match_entry_price": match_entry_price,
        "reconstructed_state_hash": reconstructed_hash,
        "source_state_hash": source_hash,
        "checkpoint_from": checkpoint_from.isoformat(),
        "checkpoint_to": checkpoint_to.isoformat(),
        "fill_count": len(fills),
    }
    completion_status = "RECOVERED" if matches else "RECONCILIATION_FAILED"
    state_after = {
        **_state_record(positions),
        "source_state_hash": source_hash,
        "matches_source": matches,
    }
    completed_at = reference_now()
    if existing_run is None:
        session.add(
            TraderPositionBackfill(
                trader_candidate_id=candidate.id,
                source_wallet=wallet,
                run_key=run_key,
                checkpoint_from=checkpoint_from,
                checkpoint_to=checkpoint_to,
                recovered_events=recovered,
                duplicates_ignored=duplicates,
                reconciliation_result=result,
                completion_status=completion_status,
                started_at=started_at,
                snapshots_processed=SNAPSHOTS_PER_RUN,
                state_before=state_before,
                state_after=state_after,
                completed_at=completed_at,
            )
        )
    else:
        existing_run.recovered_events = recovered
        existing_run.duplicates_ignored = duplicates
        existing_run.reconciliation_result = result
        existing_run.completion_status = completion_status
        existing_run.started_at = started_at
        existing_run.snapshots_processed = SNAPSHOTS_PER_RUN
        existing_run.state_before = state_before
        existing_run.state_after = state_after
        existing_run.completed_at = completed_at
    monitor.processing_status = completion_status
    monitor.last_reconciliation_at = reference_now()
    if matches:
        monitor.last_confirmed_event_identity = latest_identity
        monitor.last_confirmed_fill_at = latest_fill_at
        monitor.state_hash = source_hash
        monitor.state_version += 1
    session.flush()
    return {
        "completion_status": completion_status,
        "recovered_count": len(recovered),
        "duplicates_ignored": duplicates,
        "reconciliation": result,
    }
