"""
FomoCopy V1 - State-convergent position reconciliation for the
authoritative position worker.

Every accepted observation is reconciled against current, validated public
Hyperliquid state:

- BASELINE_INITIALIZED: first observation; the baseline IS current state.
- CONTINUOUS_SNAPSHOT: the durable checkpoint is recent (gap within
  reconciliation_gap_seconds), so the snapshot diff is a complete, live
  reconciliation and its events are live observations.
- FILL_BACKFILL: after a gap (restart, outage), missed transitions are
  replayed from public fills between the durable checkpoint and now, and
  the replayed state must exactly equal current Hyperliquid state.
  Recovered OPEN / INCREASE / REVERSAL events are stored as historical,
  never actionable (replay_policy HISTORICAL_NOT_ACTIONABLE).
- MISMATCH: the replay does not converge. The unreliable replay is rolled
  back, the baseline converges to current verified Hyperliquid state,
  risk-reducing transitions (REDUCE / FULL_CLOSE) are still recorded,
  risk-increasing ones are suppressed, and a CRITICAL incident is opened in
  REQUIRES_REVIEW. The mismatch stays until an operator reviews it.

No step ever blindly replays a missed OPEN or INCREASE as a live signal.

OBSERVATION ONLY. NO TRADING. NO SIGNING. NO ORDERS.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.models.trader_position_event import TraderPositionEvent
from app.services.critical_evidence import (
    RISK_INCREASING_EVENTS,
    RISK_REDUCING_EVENTS,
    EvidenceThresholds,
    classify_wallet_source,
    load_thresholds,
    record_reconciliation,
    utc_now,
)
from app.services.position_backfill_recovery import recover_positions
from app.services.position_event_detector import (
    SOURCE_NORMALIZATION_VERSION,
    detect_position_event,
)
from app.services.position_snapshot_processor import (
    CHANNEL_CONVERGENCE,
    SOURCE,
    as_utc,
    current_positions_by_asset,
    find_event_by_key,
    get_baseline_rows,
    get_candidate,
    get_monitor_state,
    lock_trader,
    make_deduplication_key,
    observation_is_stale,
    record_duplicate_ignored,
    replace_baseline,
    snapshot_row_to_state,
    snapshot_state_hash,
    source_datetime,
    to_position_state,
    update_monitor_state,
    validate_snapshot,
)
from app.services.service_incidents import open_or_observe_incident

INCIDENT_SERVICE = "hyperliquid_info"
FILLS_PAGE_LIMIT = 2000  # userFillsByTime returns at most this many rows


class ReconciliationUnavailable(RuntimeError):
    """Reconciliation could not be performed with trustworthy inputs."""


class _ReplayMismatch(Exception):
    def __init__(self, result: dict):
        super().__init__("replay mismatch")
        self.result = result


def incident_type_for(wallet: str) -> str:
    return f"RECONCILIATION_MISMATCH_{wallet.lower()}"


def time_ms(value: datetime) -> int:
    return int(value.timestamp() * 1000)


def reconciliation_plan(
    session: Session,
    snapshot,
    thresholds: EvidenceThresholds | None = None,
) -> dict:
    """Decide (read-only) whether this observation needs a fill backfill."""
    thresholds = thresholds or load_thresholds()
    validated = validate_snapshot(snapshot)
    candidate = get_candidate(session, validated["wallet"])
    if candidate is None:
        return {"required": False, "method": None}
    monitor = get_monitor_state(session, candidate.id)
    if (
        monitor is None
        or not monitor.baseline_initialized
        or monitor.last_snapshot_at is None
    ):
        return {"required": False, "method": "BASELINE_INITIALIZED"}
    checkpoint = as_utc(monitor.last_snapshot_at)
    gap = (validated["observed_at"] - checkpoint).total_seconds()
    if gap <= thresholds.reconciliation_gap_seconds:
        return {"required": False, "method": "CONTINUOUS_SNAPSHOT",
                "gap_seconds": gap}
    return {
        "required": True,
        "method": "FILL_BACKFILL",
        "gap_seconds": gap,
        "checkpoint_from": checkpoint,
        "checkpoint_to": validated["observed_at"],
        "start_ms": time_ms(checkpoint),
        "end_ms": time_ms(validated["observed_at"]),
    }


def _event_evidence(previous, current) -> dict:
    def state(value):
        if value is None:
            return None
        return {
            "side": value.side,
            "size": str(value.size),
            "entry_price": (
                str(value.entry_price) if value.entry_price is not None else None
            ),
        }

    return {"previous": state(previous), "current": state(current)}


def _converge_with_risk_reducing_events(
    session: Session, candidate, snapshot, previous_rows: dict
) -> tuple[list[dict], list[dict]]:
    """Record only risk-reducing diff transitions; report suppressed ones."""
    validated = validate_snapshot(snapshot)
    event_time = validated["source_at"] or validated["observed_at"]
    current_rows = current_positions_by_asset(snapshot)
    emitted: list[dict] = []
    suppressed: list[dict] = []
    for asset in sorted(set(previous_rows) | set(current_rows)):
        previous = snapshot_row_to_state(previous_rows.get(asset))
        current = to_position_state(current_rows.get(asset))
        event = detect_position_event(previous, current)
        if event is None:
            continue
        summary = {"asset": asset, "event_type": event.event_type}
        if event.event_type not in RISK_REDUCING_EVENTS:
            suppressed.append(summary)
            continue
        key = make_deduplication_key(candidate.id, asset, event, event_time)
        exists = find_event_by_key(session, key)
        if exists is not None:
            record_duplicate_ignored(
                session,
                existing_event_id=exists,
                deduplication_key=key,
                channel=CHANNEL_CONVERGENCE,
                wallet=candidate.wallet_address,
                asset=asset,
                event_type=event.event_type,
            )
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
                source_event_at=validated["source_at"],
                observed_at=validated["observed_at"],
                deduplication_key=key,
                source_normalization_version=SOURCE_NORMALIZATION_VERSION,
                processing_status="CONVERGED",
                source_fill_id=None,
                source_order_id=None,
                detected_price=None,
                raw_evidence={
                    **_event_evidence(previous, current),
                    "kind": "state_convergence",
                    "replay_policy": "RISK_REDUCING_CONVERGENCE",
                },
            )
        )
        emitted.append(summary)
    return emitted, suppressed


def _flag_incident_for_review(connection, incident_id) -> None:
    previous = connection.execute(
        text("""
            SELECT lifecycle_status FROM service_incidents
            WHERE incident_id = :id FOR UPDATE
        """),
        {"id": incident_id},
    ).scalar_one()
    if previous == "REQUIRES_REVIEW":
        return
    connection.execute(
        text("""
            UPDATE service_incidents SET lifecycle_status = 'REQUIRES_REVIEW',
                updated_at = now()
            WHERE incident_id = :id
        """),
        {"id": incident_id},
    )
    connection.execute(
        text("""
            INSERT INTO audit_events
                (actor_type, actor_id, action, target, before_state, after_state)
            VALUES ('service', 'position-monitor-primary',
                    'incident_requires_review', :target,
                    CAST(:before AS jsonb), CAST(:after AS jsonb))
        """),
        {
            "target": str(incident_id),
            "before": json.dumps({"lifecycle_status": previous}),
            "after": json.dumps({"lifecycle_status": "REQUIRES_REVIEW",
                                 "reason": "reconciliation_mismatch"}),
        },
    )


def reconcile_after_gap(
    session: Session,
    snapshot,
    plan: dict,
    fills: list[dict],
    *,
    checked_at: datetime | None = None,
) -> dict:
    """Backfill missed transitions and converge on current verified state.

    Caller owns the transaction and has already prefetched `fills` for
    exactly plan's [start_ms, end_ms] window (no network I/O under locks).
    """
    stamp = checked_at or utc_now()
    validated = validate_snapshot(snapshot)
    wallet = validated["wallet"]
    candidate = get_candidate(session, wallet)
    if candidate is None:
        raise ValueError("Trader wallet not found in candidate cache")
    lock_trader(session, candidate.id)
    monitor = get_monitor_state(session, candidate.id)
    if monitor is None or as_utc(monitor.last_snapshot_at) != plan["checkpoint_from"]:
        raise ReconciliationUnavailable("Durable checkpoint changed during fetch")
    if observation_is_stale(monitor, validated["observed_at"], validated["source_at"]):
        return {"observation_status": "REJECTED_STALE", "initialized": False,
                "events_created": 0}

    previous_rows = get_baseline_rows(session, candidate.id)

    def prefetched_reader(_wallet, start_ms, end_ms):
        if (start_ms, end_ms) != (plan["start_ms"], plan["end_ms"]):
            raise ReconciliationUnavailable("Fill window does not match prefetch")
        return fills

    try:
        with session.begin_nested():
            recovery = recover_positions(
                session,
                wallet,
                snapshot,
                fills_reader=prefetched_reader,
                match_entry_price=False,
            )
            if recovery["completion_status"] != "RECOVERED":
                raise _ReplayMismatch(recovery)
        matched = True
    except _ReplayMismatch as mismatch:
        # Roll back the unreliable replay (its events and checkpoint writes).
        recovery = mismatch.result
        matched = False

    monitor = get_monitor_state(session, candidate.id)
    detail_base = {
        "gap_seconds": plan["gap_seconds"],
        "checkpoint_from": plan["checkpoint_from"].isoformat(),
        "checkpoint_to": plan["checkpoint_to"].isoformat(),
        "fill_count": len(fills),
        "fills_possibly_truncated": len(fills) >= FILLS_PAGE_LIMIT,
        "source_state_hash": snapshot_state_hash(snapshot),
    }
    if matched:
        replace_baseline(session, candidate, snapshot)
        update_monitor_state(monitor, snapshot)
        session.flush()
        record_reconciliation(
            session,
            wallet=wallet,
            status="VERIFIED",
            method="FILL_BACKFILL",
            detail={
                **detail_base,
                "recovered_count": recovery.get("recovered_count", 0),
                "duplicates_ignored": recovery.get("duplicates_ignored", 0),
                "entry_price_matches": recovery.get("reconciliation", {}).get(
                    "entry_price_matches"
                ),
                "entry_price_max_relative_gap": recovery.get(
                    "reconciliation", {}
                ).get("entry_price_max_relative_gap"),
            },
            checked_at=stamp,
        )
        return {
            "observation_status": "RECONCILED_BACKFILL",
            "initialized": False,
            "events_created": recovery.get("recovered_count", 0),
            "reconciliation_status": "VERIFIED",
        }

    emitted, suppressed = _converge_with_risk_reducing_events(
        session, candidate, snapshot, previous_rows
    )
    replace_baseline(session, candidate, snapshot)
    update_monitor_state(monitor, snapshot)
    monitor.processing_status = "RECONCILIATION_FAILED"
    monitor.last_reconciliation_at = stamp
    session.flush()
    reconciliation = recovery.get("reconciliation", {})
    detail = {
        **detail_base,
        "reconstructed_state_hash": reconciliation.get("reconstructed_state_hash"),
        "replay_source_state_hash": reconciliation.get("source_state_hash"),
        "emitted_risk_reducing": emitted,
        "suppressed_risk_increasing": suppressed,
        "baseline_converged_to_current_source_state": True,
    }
    record_reconciliation(
        session,
        wallet=wallet,
        status="MISMATCH",
        method="FILL_BACKFILL",
        detail=detail,
        checked_at=stamp,
    )
    connection = session.connection()
    incident_id = open_or_observe_incident(
        connection,
        service=INCIDENT_SERVICE,
        incident_type=incident_type_for(wallet),
        severity="CRITICAL",
        evidence={"wallet_suffix": wallet[-6:], **detail},
        observed_at=stamp,
    )
    _flag_incident_for_review(connection, incident_id)
    return {
        "observation_status": "RECONCILIATION_MISMATCH",
        "initialized": False,
        "events_created": len(emitted),
        "reconciliation_status": "MISMATCH",
        "incident_id": str(incident_id),
    }


def record_continuous_reconciliation(
    session: Session,
    *,
    wallet: str,
    method: str,
    snapshot,
    result: dict,
    checked_at: datetime | None = None,
) -> str:
    """Record a baseline-initialized or continuous snapshot reconciliation.

    The wallet's monitor state carries the same timestamp, so
    ``last_reconciliation_at`` follows every verified reconciliation and not
    only the backfill path (campaign defect D2).
    """
    stamp = checked_at or utc_now()
    candidate = get_candidate(session, wallet.lower())
    monitor = get_monitor_state(session, candidate.id) if candidate else None
    if monitor is not None:
        monitor.last_reconciliation_at = stamp
    return record_reconciliation(
        session,
        wallet=wallet,
        status="VERIFIED",
        method=method,
        detail={
            "source_state_hash": snapshot_state_hash(snapshot),
            "events_created": result.get("events_created", 0),
            "source_time": (
                source_datetime(snapshot).isoformat()
                if snapshot.source_time_ms is not None
                else None
            ),
        },
        checked_at=stamp,
    )


def resolve_reconciliation_review(
    engine,
    wallet: str,
    *,
    actor_id: str,
    now: datetime | None = None,
    thresholds: EvidenceThresholds | None = None,
) -> dict:
    """Operator review of a reconciliation mismatch.

    Allowed only after fresh, validated source state has been observed
    since the mismatch (the baseline has converged to current Hyperliquid
    state). Resolves the matching incident with an audit record.
    """
    stamp = (now or utc_now()).astimezone(UTC)
    thresholds = thresholds or load_thresholds()
    wallet = wallet.strip().lower()
    with engine.begin() as connection:
        row = connection.execute(
            text("""
                SELECT wallet_address, last_success_at, last_source_time,
                       reconciliation_status, mismatch_detected_at
                FROM wallet_source_evidence
                WHERE wallet_address = :wallet FOR UPDATE
            """),
            {"wallet": wallet},
        ).mappings().first()
        if row is None:
            raise LookupError("No reconciliation evidence for wallet")
        if row["reconciliation_status"] != "MISMATCH":
            raise ValueError("Wallet has no unresolved reconciliation mismatch")
        mismatch_at = row["mismatch_detected_at"]
        success_at = row["last_success_at"]
        if (
            success_at is None
            or mismatch_at is None
            or success_at <= mismatch_at
            or classify_wallet_source(dict(row), stamp, thresholds) != "VERIFIED"
        ):
            raise ValueError(
                "Fresh verified source state since the mismatch is required"
            )
        record_reconciliation(
            connection,
            wallet=wallet,
            status="VERIFIED",
            method="OPERATOR_REVIEWED",
            detail={"actor_id": actor_id,
                    "mismatch_detected_at": mismatch_at.isoformat()},
            checked_at=stamp,
            operator_review=True,
        )
        incidents = connection.execute(
            text("""
                SELECT incident_id, lifecycle_status FROM service_incidents
                WHERE incident_key = :key
                  AND lifecycle_status IN ('OPEN','ACKNOWLEDGED','REQUIRES_REVIEW')
                FOR UPDATE
            """),
            {"key": f"{INCIDENT_SERVICE}:{incident_type_for(wallet)}"},
        ).mappings().all()
        for incident in incidents:
            connection.execute(
                text("""
                    UPDATE service_incidents
                    SET lifecycle_status = 'RESOLVED', resolved_at = :stamp,
                        last_observed_at = :stamp, updated_at = :stamp
                    WHERE incident_id = :id
                """),
                {"stamp": stamp, "id": incident["incident_id"]},
            )
            connection.execute(
                text("""
                    INSERT INTO audit_events
                        (actor_type, actor_id, action, target, before_state,
                         after_state)
                    VALUES ('service', :actor, 'reconciliation_review_resolved',
                            :target, CAST(:before AS jsonb), CAST(:after AS jsonb))
                """),
                {
                    "actor": actor_id,
                    "target": str(incident["incident_id"]),
                    "before": json.dumps(
                        {"lifecycle_status": incident["lifecycle_status"]}
                    ),
                    "after": json.dumps({"lifecycle_status": "RESOLVED",
                                         "wallet_suffix": wallet[-6:]}),
                },
            )
    return {
        "wallet_suffix": wallet[-6:],
        "reconciliation_status": "VERIFIED",
        "method": "OPERATOR_REVIEWED",
        "incidents_resolved": len(incidents),
        "trading": "disabled",
    }


__all__ = [
    "RISK_INCREASING_EVENTS",
    "ReconciliationUnavailable",
    "reconcile_after_gap",
    "reconciliation_plan",
    "record_continuous_reconciliation",
    "resolve_reconciliation_review",
]
